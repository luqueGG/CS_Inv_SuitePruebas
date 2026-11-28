"""CLI for the pilot."""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from dataclasses import replace
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from . import detector, examples, policies, prompting, records, runner
from .checkpoint import Checkpoint, lock_output
from .codex_provider import CodexProvider
from .detector import analyze_files
from .experiment import AR_SCOPE, CONDITIONS, PROMPT_FILES, RULES, run_function_pair, stage_prompt
from .llm import LLMClient, LLMConfig
from . import reporting


EXPERIMENTAL_LLM_FIELDS = ("provider", "model", "base_url", "temperature", "max_tokens", "timeout", "seed")


def _instant(value):
    return datetime.fromisoformat(value).timestamp() if value else 0.0


def _audit_timing(path):
    last, wait_until = 0.0, 0.0
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item["event"] == "finished":
                last = _instant(item["timestamp_utc"])
                wait_until = last + item["next_wait_seconds"]
            elif item["event"] == "started":
                last = _instant(item["timestamp_utc"])
    return last, wait_until


def _tool_versions():
    result = {}
    for name in ("pytest", "mutmut"):
        try:
            result[name] = version(name)
        except PackageNotFoundError:
            result[name] = None
    return result


def _run(args, config, llm_cfg, functions):
    out = Path(args.output)
    prompts_dir = Path(config.get("prompts_dir", "prompts"))
    plan = {
        "functions": functions,
        "conditions": list(CONDITIONS),
        "source_sha256": prompting.sha256_file(examples.__file__),
        "prompts": {name: prompting.sha256_file(prompts_dir / name) for name in PROMPT_FILES},
        "rules": RULES,
        "ar_scope": AR_SCOPE,
        "criteria_sha256": {
            module.__name__: prompting.sha256_file(module.__file__) for module in (detector, policies, runner)
        },
        "llm": {key: getattr(llm_cfg, key) for key in EXPERIMENTAL_LLM_FIELDS},
        "mutations_enabled": not args.no_mutations,
        "include_v0_mutations": args.include_v0_mutations,
    }
    codex = llm_cfg.provider == "codex"
    if codex:
        plan["llm"]["reasoning_effort"] = llm_cfg.reasoning_effort
    expected = len(functions) * (len(CONDITIONS) + int(args.include_v0_mutations))
    audit = out / ("codex_attempts.jsonl" if codex else "http_attempts.jsonl")
    with lock_output(out):
        checkpoint = Checkpoint(out, plan, args.resume)
        state = checkpoint.data
        if args.resume:
            for fid, pair in state["pairs"].items():
                stages = pair["stages"]
                v0 = stages.get("v0", {}).get("generation", {}).get("extracted_code", "")
                for condition, stage in stages.items():
                    previous = stage.get("generation", {}).get("prompt")
                    if previous is not None and previous != stage_prompt(fid, condition, v0, prompts_dir):
                        raise ValueError(f"Rendered prompt changed for {fid}/{condition}")
        if _instant(state["retry_at"]) > time.time():
            print(f"Gemini requests deferred until {state['retry_at']}", file=sys.stderr)
            return 1
        state["retry_at"] = None
        checkpoint.save()

        def defer(retry_at):
            state["retry_at"] = retry_at

        def audit_attempt(event):
            if event.get("retry_at"):
                defer(event["retry_at"])
                checkpoint.save()
            records.append_jsonl(audit, event)

        if codex:
            client = CodexProvider(llm_cfg, output=out, on_attempt=audit_attempt)
        else:
            last, not_before = _audit_timing(audit)
            client = LLMClient(llm_cfg, on_attempt=audit_attempt, last_request_finished=last,
                               retry_not_before=not_before)
        complete = 0
        try:
            for fid in functions:
                if fid not in state["pairs"]:
                    state["pairs"][fid] = {"pair_id": f"pair_{fid}_{uuid.uuid4().hex[:8]}", "stages": {}}
                    checkpoint.save()
                run_function_pair(
                    fid, out, client, llm_cfg, prompts_dir,
                    run_mutations=not args.no_mutations, stage_v0_mutations=args.include_v0_mutations,
                    pair=state["pairs"][fid], save=checkpoint.save, defer=defer,
                )
                if state["retry_at"]:
                    break
        finally:
            rows = checkpoint.export()
            required = [r for r in rows if r.condition != "v0" or args.include_v0_mutations]
            complete = sum(
                r.pytest_status == "passed" and (args.no_mutations or r.ms_panel is not None)
                for r in required
            )
            records.write_json(out / "manifest.json", {
                "real_or_synthetic": "real", "mode": "run", "model": llm_cfg.model,
                "provider": llm_cfg.provider, "functions": functions, "conditions": CONDITIONS,
                "llm": client.config_dict(), "python": sys.version.split()[0], "tools": _tool_versions(),
                "mutations_enabled": not args.no_mutations, "include_v0_mutations": args.include_v0_mutations,
                "completed_conditions": complete, "expected_conditions": expected, "pairs": len(functions),
                "generated_at_utc": records.now_utc(), "retry_at": state["retry_at"],
            })
            reporting.generate(out)
        print(f"{complete}/{expected} condition evaluations completed across {len(functions)} functions -> {out}")
        if state["retry_at"]:
            print(f"Gemini requests deferred until {state['retry_at']}")
        return 0 if complete == expected else 1


def _check_provider(config, output=None):
    if config.provider == "codex":
        out = Path(output) if output else None
        if out and (out.exists() and any(out.iterdir())):
            raise ValueError("Use a new directory for the Codex smoke check")
        def audit(event):
            if out:
                records.append_jsonl(out / "codex_attempts.jsonl", event)

        response = CodexProvider(config, output=out, on_attempt=audit).complete("Reply with exactly OK.")
        ok = response.error is None and response.text.strip() == "OK"
        summary = {
            "provider": "codex", "model_requested": config.model, "model_reported": response.raw.get("model"),
            "reasoning_effort": config.reasoning_effort, "passed": ok, "elapsed_seconds": response.elapsed_seconds,
            "input_tokens": response.prompt_tokens, "output_tokens": response.completion_tokens,
            "error": response.error, "failure_kind": response.failure_kind, **response.metadata,
        }
        if out:
            records.write_json(out / "smoke.json", summary)
        print(json.dumps(summary, indent=2))
        return 0 if ok else 1
    if output:
        raise ValueError("--output for check-provider is supported for Codex only")
    details = {}
    client = LLMClient(replace(config, retries=0), on_attempt=details.update)
    response = client.complete("Reply with OK.")
    print(json.dumps({
        "model_requested": config.model,
        "model_reported": response.raw.get("modelVersion") or response.raw.get("model"),
        "http_status": response.http_status, "failure_kind": response.failure_kind,
        "response_has_content": bool(response.text.strip()),
        "quota_ids": details.get("quota_ids", []), "quota_limits": details.get("quota_limits", {}),
        "server_wait_seconds": details.get("server_wait_seconds"),
        "retry_at": response.retry_at,
    }, indent=2))
    return 0 if response.http_status == 200 and response.text.strip() else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ar_pilot")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-functions")

    p = sub.add_parser("detect")
    p.add_argument("paths", nargs="+")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("run")
    p.add_argument("--config", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--functions", nargs="*")
    p.add_argument("--no-mutations", action="store_true")
    p.add_argument("--include-v0-mutations", action="store_true")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--resume", action="store_true")

    p = sub.add_parser("check-provider")
    p.add_argument("--config", required=True)
    p.add_argument("--output", help="Optional new directory for the Codex smoke artifacts")

    p = sub.add_parser("replay")
    p.add_argument("--fixture", required=True)
    p.add_argument("--output", required=True)

    p = sub.add_parser("report")
    p.add_argument("--output", required=True)

    args = parser.parse_args(argv)

    if args.cmd == "list-functions":
        for f in examples.list_functions():
            print(f)
        return 0

    if args.cmd == "detect":
        reports = analyze_files(args.paths)
        if args.json:
            print(json.dumps([r.__dict__ for r in reports], indent=2, default=str))
        else:
            for r in reports:
                print(f"{r.path}: status={r.status} flagged={r.ar_flagged_tests} unlabeled={r.ar_unlabeled_asserts} total={r.ar_total_asserts}")
                for t in r.tests:
                    print(f"  {t.name} line {t.lineno}: total={t.total_asserts} unlabeled={t.unlabeled_asserts} candidate={t.ar_candidate}")
        return 0

    if args.cmd in ("run", "check-provider"):
        try:
            cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
            llm_cfg = LLMConfig.from_dict(cfg.get("llm", {}))
            if llm_cfg.provider != "codex" and not llm_cfg.api_key:
                raise ValueError("LLM_API_KEY not set. Configure .env or use replay mode")
            if args.cmd == "check-provider":
                return _check_provider(llm_cfg, args.output)
            funcs = args.functions or cfg.get("functions") or examples.list_functions()
            if args.limit is not None:
                if args.limit < 1:
                    raise ValueError("--limit must be positive")
                funcs = funcs[:args.limit]
            invalid = sorted(set(funcs) - set(examples.list_functions()))
            if invalid:
                raise ValueError(f"Unknown functions: {', '.join(invalid)}")
            if not funcs or len(set(funcs)) != len(funcs):
                raise ValueError("Select at least one function and list each function only once")
            return _run(args, cfg, llm_cfg, funcs)
        except ValueError as exc:
            parser.error(str(exc))

    if args.cmd == "replay":
        fixture = Path(args.fixture)
        out = Path(args.output)
        out.mkdir(parents=True, exist_ok=True)
        # Copy fixture generations and build synthetic manifest; validate locally
        # We do not fabricate LLM calls; just copy and run detector + pytest/mutmut on provided tests if present.
        print("Replay mode: expects fixture with generations.jsonl and tests_generated/.")
        # Try to locate tests_generated in fixture dir
        fixture_dir = fixture.parent
        tests_dir = fixture_dir / "tests_generated"
        if tests_dir.exists():
            # copy
            import shutil
            dst = out / "tests_generated"
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(tests_dir, dst)
        # copy generations.jsonl
        if fixture.exists():
            import shutil
            shutil.copyfile(fixture, out / "generations.jsonl")
        manifest = {
            "real_or_synthetic": "synthetic_or_replay",
            "mode": "replay",
            "source_fixture": str(fixture),
            "generated_at_utc": records.now_utc(),
            "note": "Replay mode uses previously saved LLM outputs; no new LLM calls.",
        }
        records.write_json(out / "manifest.json", manifest)
        print(f"Replay prepared -> {out}")
        return 0

    if args.cmd == "report":
        created = reporting.generate(args.output)
        for p in created:
            print(f"generated: {p}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
