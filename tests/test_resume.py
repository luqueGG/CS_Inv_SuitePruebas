import csv
import json
from pathlib import Path

import httpx
import pytest

from ar_pilot import experiment
from ar_pilot.cli import main
from ar_pilot.llm import LLMClient, LLMResponse
from ar_pilot.runner import MutationResult, PytestResult

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
V0 = """from examples import clamp
def test_clamp():
    assert clamp(-1, 0, 10) == 0
    assert clamp(11, 0, 10) == 10
"""
D = V0.replace("== 0", '== 0, "below the lower bound"')
DS = D.replace("== 10", '== 10, "above the upper bound"')


def ok(code):
    return LLMResponse(code, {"model": "gemini-4-hydrogen"}, 1, 2, 0.0, http_status=200)


def unavailable():
    req = httpx.Request("POST", "https://mock.invalid")
    res = httpx.Response(503, request=req)
    return httpx.HTTPStatusError("HTTP unavailable", request=req, response=res)


@pytest.fixture
def run(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "functions": ["clamp"], "prompts_dir": str(PROMPTS),
        "llm": {"model": "gemini-4-hydrogen", "retries": 0, "request_interval": 0},
    }))
    monkeypatch.setenv("LLM_API_KEY", "test-only-key")
    out = tmp_path / "run"
    args = ["run", "--config", str(config), "--output", str(out)]
    pytest_calls, mutation_calls = [], []

    def baseline(wd, filename):
        pytest_calls.append(wd.name)
        (wd / "pytest.log").write_text("mocked baseline\n")
        return PytestResult("passed", 0, 2, 0, 0, 0, "", 0.0)

    def mutate(wd, function_id):
        mutation_calls.append(wd.name)
        (wd / "mutmut.log").write_text("mocked mutation\n")
        return MutationResult("ok", {"mutant-1": "killed", "mutant-2": "survived"})

    monkeypatch.setattr(experiment, "run_pytest", baseline)
    monkeypatch.setattr(experiment, "run_mutmut", mutate)
    return args, out, pytest_calls, mutation_calls


def install_responses(monkeypatch, responses):
    stream = iter(responses)
    calls = []

    def request(self, prompt, system):
        calls.append(prompt)
        result = next(stream)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(LLMClient, "_call", request)
    return calls


def read_rows(out):
    with (out / "runs.csv").open(newline="") as file:
        return {row["condition"]: row for row in csv.DictReader(file)}


@pytest.mark.parametrize("legacy", [False, True])
def test_resume_retries_only_503_and_preserves_other_suites(run, monkeypatch, legacy):
    args, out, pytest_calls, mutation_calls = run
    initial = install_responses(monkeypatch, [ok(V0), ok(V0), unavailable(), ok(DS)])
    assert main(args) == 1
    first_rows = read_rows(out)
    assert len(initial) == 4
    assert first_rows["D"]["ms_panel"] == ""
    assert first_rows["D"]["http_status"] == "503"
    assert first_rows["DS"]["ms_panel"] == "50.0"
    v0 = next((out / "tests_generated").glob("*/v0/test_v0.py"))
    v0_time = v0.stat().st_mtime_ns

    if legacy:
        (out / "checkpoint.json").unlink()
        path = out / "generations.jsonl"
        entries = [json.loads(line) for line in path.read_text().splitlines()]
        for entry in entries:
            entry.pop("http_status", None)
            entry.pop("failure_kind", None)
            if entry["condition"] == "D":
                entry["error"] = "Server error '503 Service Unavailable' for url 'https://mock.invalid'"
        path.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        manifest_path = out / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["llm"]["retries"] = 2
        manifest_path.write_text(json.dumps(manifest))

    resumed = install_responses(monkeypatch, [ok(D)])
    assert main([*args, "--resume"]) == 0
    assert resumed == [initial[2]]
    final_rows = read_rows(out)
    assert first_rows["v0"] == final_rows["v0"]
    assert first_rows["control"] == final_rows["control"]
    assert first_rows["DS"] == final_rows["DS"]
    assert v0.stat().st_mtime_ns == v0_time
    assert final_rows["D"]["ms_panel"] == "50.0"
    assert len(pytest_calls) == 4
    assert len(mutation_calls) == 3
    audit = (out / "http_attempts.jsonl").read_text()
    assert "test-only-key" not in audit
    entries = [json.loads(line) for line in audit.splitlines()]
    assert len([e for e in entries if e["event"] == "finished"]) == 5
    assert (out / "generation_history.jsonl").is_file()


def test_resume_after_interruption_reuses_generation_and_keeps_empty_terminal(run, monkeypatch):
    args, out, pytest_calls, mutation_calls = run
    baseline = experiment.run_pytest

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(experiment, "run_pytest", interrupted)
    first = install_responses(monkeypatch, [ok(V0)])
    with pytest.raises(KeyboardInterrupt):
        main(args)
    assert len(first) == 1
    assert read_rows(out)["v0"]["pytest_status"] == ""

    monkeypatch.setattr(experiment, "run_pytest", baseline)
    resumed = install_responses(monkeypatch, [ok(""), ok(D), ok(DS)])
    assert main([*args, "--resume"]) == 1
    assert len(resumed) == 3
    assert read_rows(out)["control"]["generation_status"] == "empty_response"

    no_more = install_responses(monkeypatch, [])
    assert main([*args, "--resume"]) == 1
    assert no_more == []
    assert len(pytest_calls) == 3
    assert len(mutation_calls) == 2


def test_resume_retries_mutmut_without_requesting_gemini(run, monkeypatch):
    args, out, pytest_calls, mutation_calls = run
    mutate = experiment.run_mutmut

    def timeout(wd, fid):
        if wd.name.endswith("_D"):
            (wd / "mutmut.log").write_text("mocked timeout\n")
            return MutationResult("timeout", {})
        return mutate(wd, fid)

    monkeypatch.setattr(experiment, "run_mutmut", timeout)
    install_responses(monkeypatch, [ok(V0), ok(V0), ok(D), ok(DS)])
    assert main(args) == 1
    assert read_rows(out)["D"]["ms_panel"] == ""

    monkeypatch.setattr(experiment, "run_mutmut", mutate)
    requests = install_responses(monkeypatch, [])
    assert main([*args, "--resume"]) == 0
    assert requests == []
    assert read_rows(out)["D"]["ms_panel"] == "50.0"
    assert len(pytest_calls) == 4
    assert len(mutation_calls) == 3


def test_daily_quota_checkpoint_blocks_new_requests_until_resume_is_due(run, monkeypatch):
    args, out, _, _ = run
    req = httpx.Request("POST", "https://mock.invalid")
    res = httpx.Response(429, request=req, json=[{"error": {"details": [
        {"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}
    ]}}])
    first = install_responses(monkeypatch, [ok(V0), httpx.HTTPStatusError("daily", request=req, response=res)])
    assert main(args) == 1
    assert len(first) == 2
    state = json.loads((out / "checkpoint.json").read_text())
    assert state["retry_at"]
    assert set(read_rows(out)) == {"v0", "control"}
    assert read_rows(out)["control"]["failure_kind"] == "daily_quota"

    untouched = install_responses(monkeypatch, [])
    assert main([*args, "--resume"]) == 1
    assert untouched == []
    assert json.loads((out / "checkpoint.json").read_text()) == state
