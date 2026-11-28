"""Isolated execution of pytest and mutmut via subprocess."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class PytestResult:
    status: str  # passed | failed | error | timeout | collection_error
    returncode: int | None
    passed: int
    failed: int
    errors: int
    skipped: int
    log: str
    elapsed: float


@dataclass
class MutationResult:
    status: str
    verdicts: dict[str, str]


def _run(cmd: list[str], cwd: Path, timeout: int, log_path: Path) -> tuple[int | None, str, float]:
    import time
    start = time.time()
    try:
        env = {name: value for name, value in os.environ.items() if not name.startswith("LLM_")}
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, errors="replace", timeout=timeout)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        log_path.write_text(out, encoding="utf-8")
        return proc.returncode, out, time.time() - start
    except subprocess.TimeoutExpired as e:
        out = f"{_timeout_text(e.stdout)}\n{_timeout_text(e.stderr)}\nTIMEOUT"
        log_path.write_text(out, encoding="utf-8")
        return None, out, time.time() - start


def _timeout_text(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return output or ""


def run_pytest(workdir: Path, test_file: str, timeout: int = 120, log_path: Path | None = None) -> PytestResult:
    workdir.mkdir(parents=True, exist_ok=True)
    if log_path is None:
        log_path = workdir / "pytest.log"
    cmd = [sys.executable, "-m", "pytest", "-q", "--no-header"]
    if (workdir / "pyproject.toml").is_file():
        cmd.extend(["-c", "pyproject.toml"])
    cmd.append(test_file)
    rc, out, elapsed = _run(cmd, workdir, timeout, log_path)
    if rc is None:
        return PytestResult("timeout", None, 0, 0, 0, 0, out, elapsed)
    counts = {}
    for line in reversed(out.splitlines()):
        if re.search(r" in [0-9.]+s(?: =+)?$", line):
            counts = {
                kind: int(count)
                for count, kind in re.findall(r"(\d+)\s+(passed|failed|errors?|skipped)\b", line)
            }
            break
    passed = counts.get("passed", 0)
    failed = counts.get("failed", 0)
    errors = counts.get("error", counts.get("errors", 0))
    skipped = counts.get("skipped", 0)
    if rc == 0:
        status = "passed" if passed else "no_passed_tests"
    elif rc == 1:
        status = "failed"
    elif rc == 2:
        status = "collection_error" if ("error" in out.lower() or "cannot collect" in out.lower()) else "error"
    elif rc == 5:
        status = "no_tests"
    else:
        status = "error"
    # collection error detection
    if "SyntaxError" in out or "ImportError" in out or "ModuleNotFoundError" in out or "CollectionError" in out:
        if rc not in (0, 1):
            status = "collection_error"
    return PytestResult(status, rc, passed, failed, errors, skipped, out, elapsed)


def prepare_workdir(dest: Path, source_path: Path, test_code: str, test_filename: str = "test_gen.py") -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    # copy full examples module as examples.py
    shutil.copyfile(source_path, dest / "examples.py")
    (dest / test_filename).write_text(test_code, encoding="utf-8")
    # mutmut config
    cfg = """[tool.mutmut]
source_paths = ["examples.py"]
mutate_only_covered_lines = false
pytest_add_cli_args = ["-q"]
pytest_add_cli_args_test_selection = ["%s"]
""" % test_filename
    (dest / "pyproject.toml").write_text(cfg, encoding="utf-8")
    return dest


def run_mutmut(workdir: Path, function_id: str, timeout: int = 300) -> MutationResult:
    mutants = workdir / "mutants"
    if mutants.exists():
        shutil.rmtree(mutants)
    prefix = f"examples.x_{function_id}__mutmut_"
    cmd = [sys.executable, "-m", "mutmut"]
    rc, output, _ = _run(
        [*cmd, "run", "--max-children", "2", f"{prefix}*"], workdir, timeout, workdir / "mutmut.log"
    )
    if rc is None:
        return MutationResult("timeout", {})
    if rc != 0:
        status = "no_mutants" if "Filtered for specific mutants, but nothing matches" in output else "error"
        return MutationResult(status, {})

    rc, output, _ = _run([*cmd, "results", "--all", "true"], workdir, timeout, workdir / "mutmut-results.log")
    if rc != 0:
        return MutationResult("timeout" if rc is None else "error", {})
    verdicts = {}
    for line in output.splitlines():
        name, sep, verdict = line.strip().partition(": ")
        if sep and name.startswith(prefix):
            verdicts[name] = verdict
    return MutationResult("ok" if verdicts else "no_mutants", verdicts)
