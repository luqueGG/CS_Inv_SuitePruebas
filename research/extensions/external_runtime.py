"""Supplemental E5 runtime verification of the already-declared static sample."""
from collections import Counter
import ctypes as C
import errno
from importlib.metadata import distributions
import os
from pathlib import Path
import socket
import tempfile
from uuid import uuid4

from ar_pilot.detector import analyze_source
from research.isolated import Executor, case_status, dump, now, read, sha

SAMPLE = {"fastapi": ("test_query", "test_path"),
          "cookiecutter": ("test_generate_files", "test_find", "test_generate_context")}
CONTROL = '''
import errno
import os
import socket
import threading
import pytest

def test_only_local_thread_and_socket_pair():
    results = []
    local = threading.Thread(target=results.append, args=(True,))
    local.start()
    local.join()
    assert results == [True]
    with pytest.raises(OSError) as err:
        socket.socket(socket.AF_INET)
    assert err.value.errno == errno.EPERM
    left, right = socket.socketpair()
    try:
        left.sendall(b'ok')
        assert right.recv(2) == b'ok'
    finally:
        left.close()
        right.close()
    with pytest.raises(OSError):
        os.fork()
    assert not os.path.exists("/home")
'''


class ArgComparison(C.Structure):
    _fields_ = [("arg", C.c_uint), ("op", C.c_uint),
                ("mask_or_value", C.c_uint64), ("value", C.c_uint64)]


def local_async_filter():
    """Permit POSIX threads and anonymous AF_UNIX pairs for asyncio, deny network sockets."""
    lib = C.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [C.c_uint32]
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    lib.seccomp_rule_add_array.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint,
                                          C.POINTER(ArgComparison)]
    lib.seccomp_export_bpf.argtypes = [C.c_void_p, C.c_int]
    lib.seccomp_release.argtypes = [C.c_void_p]
    ctx = lib.seccomp_init(0x7fff0000)
    if not ctx:
        raise RuntimeError("seccomp_init")
    with tempfile.TemporaryFile() as program:
        fd = os.dup(program.fileno())
    denied = ("socket", "socketcall", "io_uring_setup", "io_uring_enter", "io_uring_register",
              "fork", "vfork", "ptrace", "unshare", "setns", "mount", "bpf", "keyctl", "add_key",
              "request_key")
    rules = [(name, errno.EPERM, None) for name in denied]
    # Old-style clone may create threads only. Force libc to fall back from clone3.
    rules.extend([("clone", errno.EPERM, ArgComparison(0, 7, 0x10000, 0)),
                  ("clone3", errno.ENOSYS, None),
                  ("socketpair", errno.EPERM, ArgComparison(0, 1, socket.AF_UNIX, 0))])
    try:
        for syscall, error, comparison in rules:
            number = lib.seccomp_syscall_resolve_name(syscall.encode())
            if number >= 0 and lib.seccomp_rule_add_array(
                ctx, 0x50000 | error, number, int(comparison is not None),
                C.byref(comparison) if comparison is not None else None,
            ):
                raise RuntimeError(f"seccomp rule {syscall}")
        if lib.seccomp_export_bpf(ctx, fd):
            raise RuntimeError("seccomp_export_bpf")
        os.lseek(fd, 0, os.SEEK_SET)
    except BaseException:
        os.close(fd)
        raise
    finally:
        lib.seccomp_release(ctx)
    return fd


def source_files(static, fixtures, project):
    filenames = [f"tests/{name}.py" for name in SAMPLE[project]]
    files = {name: (static / project / name).read_bytes() for name in filenames}
    if project == "fastapi":
        for name in ("tests/main.py", "tests/__init__.py"):
            files[name] = (fixtures / project / name).read_bytes()
        # FastAPI uses its direct ASGI TestClient transport.
    else:
        files["tests/conftest.py"] = (static / project / "tests/conftest.py").read_bytes()
        allowed = ("test-generate-context", "test-generate-files", "test-generate-files-nontemplated",
                   "test-generate-files-permissions", "test-generate-binaries", "fake-repo-pre",
                   "fake-repo-pre2", "fake-repo-bad", "undefined-variable")
        for folder in allowed:
            for path in sorted((fixtures / project / "tests" / folder).rglob("*")):
                if path.is_file():
                    relative = path.relative_to(fixtures / project)
                    if "hooks" in relative.parts:
                        raise ValueError(relative)
                    content = path.read_bytes()
                    # The pinned checkout specifies eol=crlf for *crlf* paths.
                    if "crlf" in path.name:
                        content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                    files[str(relative)] = content
    return files, filenames


def run(output, static, fixtures, runtime, dependencies, only=None):
    """Create an append-only supplemental run inside a primary campaign directory."""
    root = output / "extensions" / ("E5-runtime-" + uuid4().hex[:8])
    root.mkdir(parents=True)
    inputs = {}
    for project in (only,) if only else SAMPLE:
        files, filenames = source_files(static, fixtures, project)
        for name, content in files.items():
            path = root / "inputs" / project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        plan = read(static / project / "origin.json")
        inputs[project] = dict(commit=plan["commit"], url=plan["url"], selected=filenames,
                               hashes={name: sha(content) for name, content in sorted(files.items())},
                               fixture_checkout_attributes="*crlf* eol=crlf" if project == "cookiecutter" else None)
    dump(root / "manifest.json", dict(started_utc=now(), classification="new_extension", inputs=inputs,
         source_sha256=sha(Path(__file__).read_bytes()),
         versions=dict(python="3.12.12", **{d.name: d.version for d in distributions(path=[str(dependencies)])}),
         variation="threaded local asyncio allowed; IP sockets and fork forbidden"))
    exe = Executor(root, runtime, dependencies)
    strict = exe.fd
    asynchronous = local_async_filter()
    try:
        exe.fd = asynchronous
        check = exe.run("E5x", "isolation", {"test_sandbox.py": CONTROL},
                        ["test_sandbox.py"]) if "fastapi" in inputs else None
        rows = []
        for project, plan in inputs.items():
            exe.fd = asynchronous if project == "fastapi" else strict
            if project == "fastapi" and check["status"] != "passed":
                rows.append(dict(project=project, status="blocked", reason="local async sandbox control failed",
                                 evidence_path=str((root / check["evidence_path"]).relative_to(output))))
                continue
            selected = plan["selected"]
            files = {name: (root / "inputs" / project / name).read_bytes() for name in plan["hashes"]}
            result = exe.run("E5x", project, files, selected, trace=tuple(selected))
            observed = []
            definitions = {name: {r.name: r for r in analyze_source(files[name].decode()).tests}
                           for name in selected}
            for nodeid, phases in result["cases"].items():
                path = nodeid.split("::")[0]
                test = definitions.get(path, {}).get(nodeid.split("::")[-1].split("[")[0])
                if not test:
                    continue
                lines = {a["line"] for a in test.asserts}
                seen = sorted({line for _, owner, line in phases["trace"]
                               if owner == test.name and line in lines})
                observed.append(dict(nodeid=nodeid, candidate=test.ar_candidate,
                                     reached_own_assert_lines=seen, status=case_status(phases)))
            state = Counter(case_status(p) for p in result["cases"].values())
            rows.append(dict(project=project, status=result["status"], commit=plan["commit"],
                             collected=len(result["nodeids"]), cases_by_status=dict(state),
                             candidates_with_multiple_reached_lines=sum(r["candidate"] and
                                 len(r["reached_own_assert_lines"]) >= 2 for r in observed),
                             evidence_path=str((root / result["evidence_path"]).relative_to(output)),
                             stdout_path=str((root / result["stdout_path"]).relative_to(output))))
            dump(root / "raw" / f"{project}_reachability.json", observed)
        dump(root / "summary.json", rows)
        return root
    finally:
        os.close(strict)
        os.close(asynchronous)
