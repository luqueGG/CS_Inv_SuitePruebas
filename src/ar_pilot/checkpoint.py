"""Atomic checkpoints and migration of completed runs from the original pilot."""

from __future__ import annotations

import csv
import fcntl
import json
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from . import records

RETRYABLE_HTTP = {"429": "rate_limit", "503": "service_unavailable"}
INT_FIELDS = {
    "max_tokens", "pytest_passed", "pytest_failed", "pytest_errors", "pytest_skipped",
    "ar_flagged_tests", "ar_unlabeled_asserts", "ar_total_asserts", "mutants_killed",
    "mutants_survived", "mutants_other", "panel_size", "http_status",
}
FLOAT_FIELDS = {"temperature", "mutation_score", "elapsed_seconds", "ms_panel"}


@contextmanager
def lock_output(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Another process is using {out}") from None
        yield


class Checkpoint:
    def __init__(self, out: Path, plan: dict, resume: bool):
        self.out = out
        self.path = out / "checkpoint.json"
        existing = self.path.exists() or any(
            (out / name).exists() for name in ("manifest.json", "runs.csv", "generations.jsonl")
        )
        if existing and not resume:
            raise ValueError(f"Use --resume to continue the existing run in {out}")
        if resume and not existing:
            raise ValueError(f"No run found in {out}")
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            if self.data.get("version") != 1 or self.data.get("plan") != plan:
                raise ValueError("Checkpoint differs from the requested experimental plan")
        else:
            self.data = {"version": 1, "plan": plan, "pairs": {}, "retry_at": None}
            if existing:
                self._import_legacy(plan)

    def save(self):
        records.write_json(self.path, self.data)

    def _import_legacy(self, plan):
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        if (
            manifest.get("mode") != "run" or manifest.get("real_or_synthetic") != "real"
            or manifest["functions"] != plan["functions"] or manifest["conditions"] != plan["conditions"]
            or manifest["mutations_enabled"] != plan["mutations_enabled"]
            or manifest["include_v0_mutations"] != plan["include_v0_mutations"]
            or any(manifest["llm"].get(k) != value for k, value in plan["llm"].items())
        ):
            raise ValueError("Existing run differs from the requested experimental plan")

        with (self.out / "runs.csv").open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
        generations = {
            item["id"]: item
            for line in (self.out / "generations.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip() and (item := json.loads(line))
        }
        for row in rows:
            if row["source_sha256"] != plan["source_sha256"]:
                raise ValueError(f"Source changed since {row['run_id']}")
            pair = self.data["pairs"].setdefault(
                row["function_id"], {"pair_id": row["pair_id"], "stages": {}}
            )
            if pair["pair_id"] != row["pair_id"]:
                raise ValueError("Legacy import requires exactly one pair per function")
            generation = generations[row["run_id"]]
            if generation.get("generation_status") == "provider_error":
                for code, kind in RETRYABLE_HTTP.items():
                    if f"'{code} " in (generation.get("error") or ""):
                        generation.update(http_status=int(code), failure_kind=kind)
                        break
                if generation.get("error") in {
                    "timed out", "The read operation timed out",
                    "[Errno -3] Temporary failure in name resolution",
                }:
                    generation["failure_kind"] = "transport_error"
            row = {name: row.get(name) or None for name in records.CSV_FIELDS}
            for fields, convert in ((INT_FIELDS, int), (FLOAT_FIELDS, float)):
                for name in fields:
                    if row[name] is not None:
                        row[name] = convert(row[name])
            if generation.get("failure_kind"):
                row.update(http_status=generation.get("http_status"),
                           failure_kind=generation["failure_kind"])
            stage = {"generation": generation, "record": asdict(records.RunRecord(**row))}
            panel_path = self.out / "panels" / f"{pair['pair_id']}.json"
            if panel_path.exists():
                panel = json.loads(panel_path.read_text(encoding="utf-8"))
                verdicts = panel["verdicts"].get(row["condition"])
                if verdicts is not None:
                    stage["mutation"] = {"status": "ok", "verdicts": verdicts}
            pair["stages"][row["condition"]] = stage
        if not rows:
            raise ValueError("The legacy run has no checkpointable rows")

    def export(self) -> list[records.RunRecord]:
        generations = []
        rows = []
        for function in self.data["plan"]["functions"]:
            pair = self.data["pairs"].get(function, {})
            for condition in ("v0", *self.data["plan"]["conditions"]):
                stage = pair.get("stages", {}).get(condition, {})
                if "generation" in stage:
                    generations.append(stage["generation"])
                if "record" in stage:
                    rows.append(records.RunRecord(**stage["record"]))
        records.write_jsonl(self.out / "generations.jsonl", generations)
        records.write_csv(self.out / "runs.csv", rows)
        return rows
