"""Structured run records (CSV/JSON/JSONL/manifest)."""

from __future__ import annotations

import csv
import json
import os
from contextlib import contextmanager
from tempfile import NamedTemporaryFile
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


CSV_FIELDS = [
    "run_id", "pair_id", "function_id", "condition", "stage", "model", "temperature",
    "max_tokens", "prompt_sha256", "source_sha256", "test_sha256", "pytest_status",
    "pytest_passed", "pytest_failed", "pytest_errors", "ar_flagged_tests",
    "ar_unlabeled_asserts", "ar_total_asserts", "mutants_killed", "mutants_survived",
    "mutants_other", "mutation_score", "mutation_status", "elapsed_seconds", "artifact_dir",
    "generation_status", "generation_error", "detector_status", "pytest_skipped",
    "panel_size", "panel_sha256", "ms_panel", "http_status", "failure_kind",
]


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class RunRecord:
    run_id: str
    pair_id: str
    function_id: str
    condition: str  # v0 | control | D | DS
    stage: str
    model: str
    temperature: float | None
    max_tokens: int | None
    prompt_sha256: str | None
    source_sha256: str
    test_sha256: str
    pytest_status: str | None = None
    pytest_passed: int | None = None
    pytest_failed: int | None = None
    pytest_errors: int | None = None
    ar_flagged_tests: int | None = None
    ar_unlabeled_asserts: int | None = None
    ar_total_asserts: int | None = None
    mutants_killed: int | None = None
    mutants_survived: int | None = None
    mutants_other: int | None = None
    mutation_score: float | None = None
    mutation_status: str | None = None
    elapsed_seconds: float | None = None
    artifact_dir: str | None = None
    generation_status: str | None = None
    generation_error: str | None = None
    detector_status: str | None = None
    pytest_skipped: int | None = None
    panel_size: int | None = None
    panel_sha256: str | None = None
    ms_panel: float | None = None
    http_status: int | None = None
    failure_kind: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def write_csv(path: Path, records: list[RunRecord]) -> None:
    with _atomic_writer(path) as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in records:
            d = asdict(r)
            # flatten extra into row? keep known fields only
            row = {k: d.get(k) for k in CSV_FIELDS}
            w.writerow(row)


@contextmanager
def _atomic_writer(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(mode="w", newline="", encoding="utf-8",
                                dir=path.parent, delete=False) as f:
            temp_path = Path(f.name)
            yield f
            f.flush()
            os.fsync(f.fileno())
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def write_jsonl(path: Path, entries: list[dict[str, Any]]) -> None:
    with _atomic_writer(path) as f:
        for entry in entries:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def write_json(path: Path, obj: Any) -> None:
    with _atomic_writer(path) as f:
        json.dump(obj, f, indent=2, ensure_ascii=False, default=str)
