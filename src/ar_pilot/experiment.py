"""Orchestration of the paired pilot experiment."""

from __future__ import annotations

import inspect
import re
import shutil
import uuid
from dataclasses import asdict
from pathlib import Path

from . import examples, prompting, records
from .detector import analyze_source
from .llm import GenerationProvider, LLMConfig, LLMResponse
from .mutations import score_panel
from .policies import revision_error
from .runner import MutationResult, prepare_workdir, run_mutmut, run_pytest

CODE_BLOCK_RE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL)
CONDITIONS = ("control", "D", "DS")
RULES = {
    "D": "In each flagged test, add messages to exactly all but one of its unlabeled assertions.",
    "DS": "In each flagged test, add messages to every unlabeled assertion.",
}
AR_SCOPE = "Add messages only to the listed assertion lines within flagged tests."


def extract_code(text: str) -> str:
    match = CODE_BLOCK_RE.search(text)
    code = match.group(1) if match else text
    return code.strip() + "\n"


def _findings(source: str) -> str:
    lines = []
    for test in analyze_source(source).tests:
        if test.ar_candidate:
            positions = ", ".join(str(assertion["line"]) for assertion in test.asserts if not assertion["has_msg"])
            lines.append(f"- {test.name} (line {test.lineno}): unlabeled assertion lines {positions}")
    return "\n".join(lines) or "- No tests flagged."


PROMPT_FILES = ("initial.txt", "generic_feedback.txt", "ar_feedback.txt")
RETRYABLE_GENERATION = {"rate_limit", "daily_quota", "service_unavailable", "transport_error", "codex_timeout", "codex_process_error"}
RETRYABLE_EVALUATION = {"error", "timeout"}


def stage_prompt(function_id: str, condition: str, v0_code: str, prompts_dir: Path) -> str:
    values = {"function_name": function_id}
    if condition == "v0":
        template = "initial.txt"
        values["source"] = inspect.getsource(examples.get_function(function_id))
    elif condition == "control":
        template = "generic_feedback.txt"
        values["v0_code"] = v0_code
    else:
        template = "ar_feedback.txt"
        values.update(v0_code=v0_code, condition=condition, findings=_findings(v0_code),
                      rule=f"{RULES[condition]} {AR_SCOPE}")
    return prompting.render(prompting.load_prompt(prompts_dir / template), **values)


def _generation(function_id, pair_id, condition, v0_code, prompt, response, config):
    stage = "v0" if condition == "v0" else f"v1_{condition}"
    text = (response.text or "") if response else ""
    code = extract_code(text) if text.strip() else ""
    det = analyze_source(code) if code.strip() else None
    status, error = "ok", None
    if response is None:
        status, error = "blocked_by_v0", "Initial suite unavailable"
    elif response.error:
        status, error = "provider_error", response.error
    elif not code.strip():
        status, error = "empty_response", "No code extracted"
    elif det.status != "ok":
        status, error = "parse_error", det.error
    elif condition in RULES:
        error = revision_error(v0_code, code, condition)
        if error:
            status = "policy_rejected"
    return {
        "id": f"{pair_id}_{stage}", "parent_id": None if condition == "v0" else f"{pair_id}_v0",
        "function_id": function_id, "stage": stage, "condition": condition,
        "model": config.model, "provider": config.provider,
        "reported_model": (response.raw.get("modelVersion") or response.raw.get("model")) if response else None,
        "temperature": config.temperature, "max_tokens": config.max_tokens,
        "prompt_sha256": prompting.sha256_text(prompt) if prompt is not None else None,
        "prompt": prompt, "raw_response": text, "extracted_code": code,
        "test_sha256": prompting.sha256_text(code),
        "prompt_tokens": response.prompt_tokens if response else None,
        "completion_tokens": response.completion_tokens if response else None,
        "elapsed_seconds": response.elapsed_seconds if response else None,
        "http_status": response.http_status if response else None,
        "failure_kind": response.failure_kind if response else None,
        "retry_at": response.retry_at if response else None,
        "request_id": response.request_id if response else None,
        **({"provider_metadata": response.metadata} if response and response.metadata else {}),
        "generation_status": status, "error": error, "timestamp_utc": records.now_utc(),
    }


def _evaluate(out, pair_id, state, mutate, save):
    gen = state["generation"]
    run_id = gen["id"]
    path = out / "tests_generated" / pair_id / gen["stage"]
    code = gen["extracted_code"]
    old = state.get("record")
    if old is None:
        path.mkdir(parents=True, exist_ok=True)
        (path / f"test_{gen['stage']}.py").write_text(code, encoding="utf-8")
        (path / "raw_response.txt").write_text(gen["raw_response"], encoding="utf-8")
        status = gen["generation_status"]
        rec = records.RunRecord(
            run_id=run_id, pair_id=pair_id, function_id=gen["function_id"], condition=gen["condition"],
            stage=gen["stage"], model=gen["model"], temperature=gen["temperature"], max_tokens=gen["max_tokens"],
            prompt_sha256=gen["prompt_sha256"], source_sha256=prompting.sha256_file(examples.__file__),
            test_sha256=gen["test_sha256"], generation_status=status, generation_error=gen["error"],
            http_status=gen["http_status"], failure_kind=gen["failure_kind"],
            detector_status=analyze_source(code).status if code.strip() else None,
            elapsed_seconds=gen["elapsed_seconds"], artifact_dir=str(path),
        )
        if status != "ok":
            rec.pytest_status, rec.mutation_status = "skipped", status
        else:
            det = analyze_source(code)
            rec.ar_flagged_tests = det.ar_flagged_tests
            rec.ar_unlabeled_asserts = det.ar_unlabeled_asserts
            rec.ar_total_asserts = det.ar_total_asserts
        state["record"] = asdict(rec)
        save()
    else:
        rec = records.RunRecord(**old)

    if rec.generation_status != "ok":
        return
    workdir = out / "exec" / run_id
    if rec.pytest_status is None or rec.pytest_status in RETRYABLE_EVALUATION:
        wd = prepare_workdir(workdir, Path(examples.__file__), code)
        baseline = run_pytest(wd, "test_gen.py")
        rec.artifact_dir = str(wd)
        rec.pytest_status = baseline.status
        rec.pytest_passed, rec.pytest_failed = baseline.passed, baseline.failed
        rec.pytest_errors, rec.pytest_skipped = baseline.errors, baseline.skipped
        rec.elapsed_seconds = (gen["elapsed_seconds"] or 0) + baseline.elapsed
        rec.mutation_status = "skipped" if not mutate else ("pending" if baseline.status == "passed" else "baseline_failed")
        log_dir = out / "pytest_logs"
        log_dir.mkdir(exist_ok=True)
        shutil.copyfile(wd / "pytest.log", log_dir / f"{run_id}.log")
        state["record"] = asdict(rec)
        save()

    if mutate and rec.pytest_status == "passed" and rec.mutation_status in {None, "pending", *RETRYABLE_EVALUATION}:
        mutation = run_mutmut(workdir, rec.function_id)
        log_dir = out / "mutation_logs"
        log_dir.mkdir(exist_ok=True)
        shutil.copyfile(workdir / "mutmut.log", log_dir / f"{run_id}.log")
        rec.mutation_status = mutation.status
        state.update(record=asdict(rec), mutation=asdict(mutation))
        save()


def _save_panel(out, function_id, pair, save):
    states = pair["stages"]
    evaluated = [
        (records.RunRecord(**state["record"]), MutationResult(**state["mutation"]))
        for state in states.values() if "record" in state and "mutation" in state
    ]
    if not evaluated:
        return
    identities = score_panel(evaluated)
    for rec, _ in evaluated:
        states[rec.condition]["record"] = asdict(rec)
    save()
    records.write_json(out / "panels" / f"{pair['pair_id']}.json", {
        "function_id": function_id, "source_sha256": evaluated[0][0].source_sha256,
        "identities": identities,
        "verdicts": {rec.condition: result.verdicts for rec, result in evaluated},
    })


def run_function_pair(
    function_id: str,
    output_dir: Path,
    llm: GenerationProvider,
    config: LLMConfig,
    prompts_dir: Path,
    run_mutations: bool = True,
    stage_v0_mutations: bool = False,
    *,
    pair: dict | None = None,
    save=lambda: None,
    defer=lambda retry_at: None,
) -> list[records.RunRecord]:
    """Generate or resume v0 and its independent revisions."""
    out = Path(output_dir)
    standalone = pair is None
    if standalone:
        pair = {"pair_id": f"pair_{function_id}_{uuid.uuid4().hex[:8]}", "stages": {}}
    stages = pair["stages"]
    v0_code, v0_ready = "", False
    for condition in ("v0", *CONDITIONS):
        state = stages.setdefault(condition, {})
        previous = state.get("generation")
        can_generate = condition == "v0" or v0_ready
        needs_generation = previous is None or (
            can_generate and (previous.get("failure_kind") in RETRYABLE_GENERATION
                              or previous["generation_status"] == "blocked_by_v0")
        )
        if needs_generation:
            prompt = stage_prompt(function_id, condition, v0_code, prompts_dir) if can_generate else None
            response = llm.complete(prompt) if prompt is not None else None
            gen = _generation(function_id, pair["pair_id"], condition, v0_code, prompt, response, config)
            if previous is not None:
                records.append_jsonl(out / "generation_history.jsonl", previous)
            state.clear()
            state["generation"] = gen
            if gen["retry_at"]:
                defer(gen["retry_at"])
            save()
            if standalone:
                records.append_jsonl(out / "generations.jsonl", gen)
        gen = state["generation"]
        _evaluate(out, pair["pair_id"], state, run_mutations and (condition != "v0" or stage_v0_mutations), save)
        _save_panel(out, function_id, pair, save)
        if needs_generation and gen["retry_at"] and not standalone:
            break
        if condition == "v0":
            v0_code, v0_ready = gen["extracted_code"], gen["generation_status"] == "ok"
    return [records.RunRecord(**state["record"]) for state in stages.values() if "record" in state]
