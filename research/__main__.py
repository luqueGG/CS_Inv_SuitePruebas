"""Offline research entry point."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from importlib.metadata import distributions
from pathlib import Path
import platform
import subprocess
import sys
from uuid import uuid4

from . import controls, corpus, failures, mutation
from .isolated import Executor, dump, now, read, sha

ROOT = Path.cwd()
PACKAGE = Path(__file__).resolve().parent
CHECK = '''
import errno, os, socket
import pytest

def test_sandbox_denies_socket_and_hides_corpus():
    assert not os.path.exists("/home")
    assert not os.path.exists("/proc")
    with pytest.raises(OSError) as err:
        socket.socket()
    assert err.value.errno == errno.EPERM
    assert "OPENAI_API_KEY" not in os.environ
    with pytest.raises(OSError):
        open("/work/forbidden", "w")
'''


class Context:
    def __init__(self, output, history, external, runtime, dependencies, resume):
        self.output, self.history, self.external = output, history, external
        self.rows = defaultdict(list)
        self.history_manifest = read(history / "manifest.json")
        self.inventory = read(PACKAGE / "inventory.json")
        self.commit = self.inventory["source_commit"]
        self.corpus_id = "codex-" + sha((history / "generations.jsonl").read_bytes())[:16]
        self.external_manifest = {p: read(external / p / "origin.json") for p in controls.EXTERNAL
                                  if (external / p / "origin.json").exists()}
        versions = {d.name.lower(): d.version for d in distributions(path=[str(dependencies)])}
        versions["python"] = subprocess.check_output([runtime / "bin/python3.12", "--version"],
                                                      text=True).strip().split()[-1]
        expected = {"python": "3.12.12", "pytest": "8.4.2", "mutmut": "3.3.1"}
        if any(versions.get(k) != v for k, v in expected.items()):
            raise ValueError(f"environment differs from {expected}")
        compatibility = {"code": {str(p.relative_to(PACKAGE)): sha(p.read_bytes())
                                  for p in sorted(PACKAGE.rglob("*")) if p.is_file() and p.name != "report.py"
                                  and ("protocol" in p.parts or "environment" in p.parts
                                       or p.parent == PACKAGE and p.suffix == ".py")},
                         "historical": {str(p.relative_to(history)): sha(p.read_bytes())
                                        for p in sorted(history.rglob("*"))
                                        if p.is_file() and p.name != ".run.lock"},
                         "external": {str(p.relative_to(external)): sha(p.read_bytes())
                                      for p in sorted(external.rglob("*")) if p.is_file()},
                         "runtime_sha256": sha((runtime / "bin/python3.12").read_bytes()),
                         "dependency_packages": versions}
        if resume:
            self.manifest = read(output / "manifest.json")
            if self.manifest["compatibility"] != compatibility:
                raise ValueError("resume rejected: incompatible code, corpus, protocol or environment")
            self.load_rows()
        else:
            output.mkdir(parents=True, exist_ok=False)
            self.manifest = {"run_id": output.name, "started_utc": now(), "source_commit": self.commit,
                             "corpus_id": self.corpus_id, "history": str(history.relative_to(ROOT)),
                             "versions": versions, "compatibility": compatibility,
                             "kernel": platform.release(), "machine": platform.machine(),
                             "sandbox": subprocess.check_output(["bwrap", "--version"], text=True).strip(),
                             "invocation": sys.argv, "time_limit_seconds": 15}
            self.json("manifest.json", self.manifest)
            self.json("raw/protocol/scenarios.json", failures.plan())
            self.json("raw/protocol/external_selection.json", {"scope": controls.EXTERNAL,
                                                               "tasks": controls.BOLTONS_TASKS,
                                                               "origins": self.external_manifest})
            self.save("raw/protocol/test_detector_cases.py", controls.DETECTOR)
            self.save("raw/protocol/common.md", (PACKAGE / "protocol/common.md").read_bytes())
        self.executor = Executor(output, runtime, dependencies)

    def load_rows(self):
        for path in sorted((self.output / "raw" / "derived").glob("E?.json")):
            for name, rows in read(path).items():
                self.rows[name].extend(rows)

    def save(self, relative, data):
        p = self.output / relative
        content = data.encode() if isinstance(data, str) else data
        if p.exists():
            if p.read_bytes() != content:
                raise ValueError(f"refusing to overwrite {relative}")
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    def json(self, relative, data):
        import json

        self.save(relative, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def read(self, relative):
        return read(self.output / relative)

    def text(self, relative):
        return (self.output / relative).read_text()

    def source(self, fun, condition="v0"):
        return self.text(f"raw/corpus/{fun}/{condition}/examples.py")

    def suite(self, fun, condition):
        return self.text(f"raw/corpus/{fun}/{condition}/test_gen.py")

    def baseline(self, fun, condition):
        return self.read(f"raw/E0/{fun}-{condition}/001/process.json")

    def run(self, *args, **kwargs):
        return self.executor.run(*args, **kwargs)

    def row(self, table, experiment, evidence, **fields):
        if isinstance(evidence, dict):
            fields.setdefault("status", evidence["status"])
            evidence = evidence["evidence_path"]
        path = self.output / evidence if evidence else None
        if path and not path.exists():
            path = ROOT / evidence
        if path and path.is_file():
            digest = sha(path.read_bytes())
        else:
            digest = None
        record = {"row_id": f"{table}:{len(self.rows[table])+1:04}", "run_id": self.output.name,
                  "experiment_id": experiment, "corpus_id": self.corpus_id, "source_commit": self.commit,
                  "evidence_path": evidence, "evidence_sha256": digest, **fields}
        self.rows[table].append(record)
        return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, help="local historical Codex run")
    parser.add_argument("--external", type=Path, default=Path("/tmp/ar-extern"))
    parser.add_argument("--runtime", type=Path, default=Path("/tmp/ar-python/cpython-3.12.12-linux-x86_64-gnu"))
    parser.add_argument("--dependencies", type=Path, default=Path("/tmp/ar-deps"))
    parser.add_argument("--phase", action="append", choices=[f"E{i}" for i in range(6)])
    parser.add_argument("--output", required=True, type=Path, help="parent directory or exact run on resume/rebuild")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--rebuild", action="store_true", help="derive deliverables using only preserved records")
    args = parser.parse_args()
    if args.rebuild:
        from .report import export

        export(args.output.resolve())
        return
    if args.corpus is None:
        parser.error("--corpus is required for execution")
    output = args.output.resolve()
    if not args.resume:
        output /= datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    ctx = Context(output, args.corpus.resolve(), args.external.resolve(), args.runtime.resolve(),
                  args.dependencies.resolve(), args.resume)
    print(f"Run {output}", flush=True)
    phases = {"E0": corpus.baseline, "E1": failures.run_failures, "E2": mutation.run_mutation,
              "E3": mutation.run_survivors, "E4": controls.detector, "E5": controls.run_external}
    prerequisites = {"E1": "E0", "E2": "E0", "E3": "E2"}
    try:
        check = ctx.run("check", "isolated", {"test_sandbox.py": CHECK}, ["test_sandbox.py"])
        if check["status"] != "passed":
            raise RuntimeError(f"Isolation check failed: {check['evidence_path']}")
        for name, run in phases.items():
            path = f"raw/derived/{name}.json"
            if (output / path).exists() or args.phase and name not in args.phase:
                continue
            required = prerequisites.get(name)
            if required and not (output / f"raw/derived/{required}.json").exists():
                raise RuntimeError(f"{name} needs {required} in the same run")
            print(f"{name} started", flush=True)
            before = {table: len(rows) for table, rows in ctx.rows.items()}
            run(ctx)
            ctx.json(path, {table: rows[before.get(table, 0):] for table, rows in ctx.rows.items()
                            if len(rows) > before.get(table, 0)})
            print(f"{name} recorded", flush=True)
    finally:
        ctx.executor.close()
    from .report import export

    export(output)


if __name__ == "__main__":
    main()
