"""Run fresh pytest processes in a restricted Linux filesystem and PID namespace."""
import ctypes
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET


def sha(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def now():
    return datetime.now(timezone.utc).isoformat()


def filter_fd():
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    context = lib.seccomp_init(0x7fff0000)
    if not context:
        raise RuntimeError("seccomp_init")
    with tempfile.TemporaryFile(prefix="ar-seccomp-") as program:
        fd = os.dup(program.fileno())
    try:
        for name in ("socket", "socketpair", "socketcall", "io_uring_setup", "io_uring_enter",
                     "io_uring_register", "clone", "clone3", "fork", "vfork", "ptrace",
                     "unshare", "setns", "mount", "bpf", "keyctl", "add_key", "request_key"):
            number = lib.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and lib.seccomp_rule_add(context, 0x50000 | errno.EPERM, number, 0):
                raise RuntimeError(f"seccomp rule {name}")
        if lib.seccomp_export_bpf(context, fd):
            raise RuntimeError("seccomp_export_bpf")
        os.lseek(fd, 0, os.SEEK_SET)
    except BaseException:
        os.close(fd)
        raise
    finally:
        lib.seccomp_release(context)
    return fd


def limits():
    for kind, maximum in ((resource.RLIMIT_CPU, 16), (resource.RLIMIT_FSIZE, 8 << 20),
                          (resource.RLIMIT_AS, 1 << 30), (resource.RLIMIT_NOFILE, 128),
                          (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(kind, (maximum, maximum))


def case_status(phases):
    call = phases.get("call", {})
    if any(phases.get(stage, {}).get("outcome") == "failed" for stage in ("setup", "teardown")):
        return "infra_error"
    if call.get("wasxfail"):
        return "xfail" if call["outcome"] == "skipped" else "xpass"
    if call.get("outcome") == "failed" and call.get("reason", "").startswith("[XPASS(strict)]"):
        return "xpass"
    if phases.get("setup", {}).get("outcome") == "skipped":
        return "xfail" if phases["setup"]["wasxfail"] else "skipped"
    return call.get("outcome", "not_run")


def process_status(code, cases, collection, xml_count):
    if code is None:
        return "timeout", "wall clock"
    if code in (2, 5) and not cases:
        return ("collection_error" if code == 2 else "not_run"), "pytest exit"
    if code not in (0, 1) or not collection or xml_count < len(cases):
        return "infra_error", "exit, collection or XML inconsistent"
    totals = {case_status(phases) for phases in cases.values()}
    if code == 0 and "passed" not in totals:
        return "not_run", "no active passed tests"
    if len(cases) != len(collection) or "infra_error" in totals:
        return "infra_error", "setup, teardown or incomplete case records"
    if code == 1:
        return ("failed" if "failed" in totals else "xpass"), "pytest exit"
    return "passed", ""


class Executor:
    def __init__(self, output, runtime, dependencies):
        self.output = output
        self.runtime = runtime
        self.dependencies = dependencies
        self.fd = filter_fd()

    def close(self):
        os.close(self.fd)

    def run(self, experiment, label, files, tests, *, tb="auto", trace=(), metadata=None):
        parent = self.output / "raw" / experiment / label
        normalized = {name: source.encode() if isinstance(source, str) else source
                      for name, source in files.items()}
        hashes = {name: sha(data) for name, data in sorted(normalized.items())}
        request = {"inputs": hashes, "test_selection": list(tests), "tb": tb,
                   "trace": list(trace), "metadata": metadata or {}}
        attempts = sorted(parent.glob("*/process.json"))
        if attempts:
            previous = read(attempts[-1])
            if previous["request"] != request:
                raise ValueError(f"request changed at {label}")
            return previous
        event = parent / f"{len(list(parent.glob('*'))) + 1:03}"
        event.mkdir(parents=True, exist_ok=False)
        raw = event / "reports"
        raw.mkdir()
        args = ["/runtime/bin/python3.12", "-B", "-m", "pytest", "-c", "/work/pytest.ini",
                "-p", "pytest_probe", "-p", "no:cacheprovider", "-vv", "--color=no",
                f"--tb={tb}", "--junitxml=/out/pytest.xml", *tests]
        started = now()
        timer = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="ar-input-") as temp:
            work = Path(temp)
            for name, content in normalized.items():
                path = work / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            (work / "pytest.ini").write_text("[pytest]\n")
            shutil.copyfile(Path(__file__).with_name("pytest_probe.py"), work / "pytest_probe.py")
            command = ["bwrap", "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
                       "--die-with-parent", "--new-session", "--cap-drop", "ALL", "--clearenv",
                       "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
                       "--symlink", "usr/lib", "/lib64", "--dev", "/dev", "--tmpfs", "/tmp",
                       "--ro-bind", str(self.runtime), "/runtime", "--ro-bind",
                       str(self.dependencies), "/deps", "--ro-bind", temp, "/work",
                       "--bind", str(raw.resolve()), "/out", "--chdir", "/work",
                       "--setenv", "HOME", "/tmp", "--setenv", "PYTHONPATH", "/work:/deps",
                       "--setenv", "PATH", "/usr/bin", "--setenv", "LC_ALL", "C.UTF-8",
                       "--setenv", "PYTHONHASHSEED", "0", "--setenv", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1",
                       "--setenv", "AR_TRACE", ":".join("/work/" + p for p in trace),
                       "--seccomp", str(self.fd), "--", *args]
            os.lseek(self.fd, 0, os.SEEK_SET)
            with (raw / "stdout.txt").open("wb") as stdout, (raw / "stderr.txt").open("wb") as stderr:
                child = subprocess.Popen(command, stdout=stdout, stderr=stderr,
                                         pass_fds=(self.fd,), preexec_fn=limits, start_new_session=True)
                try:
                    code = child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                    code = None
        probe = read(raw / "pytest.json") if (raw / "pytest.json").is_file() else {}
        cases = probe.get("cases", {})
        collection = probe.get("collection", [])
        xml_path = raw / "pytest.xml"
        try:
            xml_count = len(ET.parse(xml_path).findall(".//testcase")) if xml_path.is_file() else 0
        except ET.ParseError:
            xml_count = 0
        status, cause = process_status(code, cases, collection, xml_count)
        imports = probe.get("imports", {})
        if status in ("passed", "failed") and any(
            name in hashes and hashes[name] != imports.get("/work/" + name)
            for name in ("examples.py", "boltons/iterutils.py")
        ):
            status, cause = "infra_error", "import hash mismatch"
        record = {"experiment_id": experiment, "label": label, "request": request,
                  "started_utc": started, "duration_s": round(time.monotonic() - timer, 6),
                  "timeout_s": 15, "exit_code": code, "command": command, "cwd": "work",
                  "versions": read(self.output / "manifest.json")["versions"],
                  "input_sha256": sha(json.dumps(hashes, sort_keys=True)),
                  "status": status, "cause": cause, "nodeids": collection, "cases": cases,
                  "imports": imports, "xml_cases": xml_count,
                  "evidence_path": str((event / "process.json").relative_to(self.output)),
                  "stdout_path": str((raw / "stdout.txt").relative_to(self.output))}
        dump(event / "process.json", record)
        return record
