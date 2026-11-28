import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from ar_pilot import codex_provider
from ar_pilot.cli import main
from ar_pilot.codex_provider import CodexProvider
from ar_pilot.llm import LLMConfig

TOKEN = "mock-access-token-for-test"
REFRESH = "mock-refresh-token-for-test"


def events(*items):
    return "".join(json.dumps(item) + "\n" for item in items)


@pytest.fixture
def provider(tmp_path, monkeypatch):
    codex_home = tmp_path / "logged-in"
    codex_home.mkdir()
    auth = codex_home / "auth.json"
    auth.write_text(json.dumps({
        "auth_mode": "chatgpt", "OPENAI_API_KEY": None,
        "tokens": {"access_token": TOKEN, "id_token": "mock-id-token", "refresh_token": REFRESH},
    }))
    original = auth.read_bytes()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-be-forwarded")
    monkeypatch.setenv("LLM_API_KEY", "gemini-should-not-be-forwarded")
    monkeypatch.setattr(codex_provider.shutil, "which", lambda executable: f"/mock/bin/{executable}")
    config = LLMConfig.from_dict({
        "provider": "codex", "model": "fixed-codex-model", "reasoning_effort": "medium", "timeout": 12,
    })
    result = CodexProvider(config, output=tmp_path / "results")
    yield result
    assert auth.read_bytes() == original


def test_codex_uses_stdin_isolation_chatgpt_and_independent_sessions(provider, monkeypatch):
    workdirs = []
    sessions = iter(("thread-first", "thread-second"))

    def mock_run(command, **kw):
        work, session = kw["cwd"], next(sessions)
        workdirs.append(work)
        private = work.parent / "private"
        assert not list(work.iterdir())
        assert kw["input"] == "original prompt\n"
        assert kw["timeout"] == 12
        assert kw["env"] == {}
        assert command[-1] == "-"
        assert "fixed-codex-model" in command
        assert 'model_reasoning_effort="medium"' in command
        assert command[command.index("--sandbox") + 1] == "read-only"
        assert command[command.index("--ask-for-approval") + 1] == "never"
        assert "--ephemeral" in command and "--ignore-user-config" in command
        assert "--unshare-pid" in command and "--clearenv" in command and "resume" not in command
        assert TOKEN not in " ".join(command) and REFRESH not in " ".join(command)
        auth = private / "codex" / "auth.json"
        assert auth.stat().st_mode & 0o777 == 0o600
        snapshot = json.loads(auth.read_text())
        assert snapshot["tokens"]["refresh_token"] == ""
        assert snapshot["tokens"]["access_token"] == TOKEN
        (private / "final.txt").write_text("def test_ok(): pass\n")
        stdout = events(
            {"type": "thread.started", "thread_id": session},
            {"type": "item.completed", "item": {"type": "reasoning", "text": TOKEN}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "fallback only"}},
            {"type": "turn.completed", "model": "fixed-codex-model",
             "usage": {"input_tokens": 100, "cached_input_tokens": 20, "output_tokens": 30}},
        )
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=f"warning {TOKEN} {REFRESH}")

    monkeypatch.setattr(codex_provider.subprocess, "run", mock_run)
    responses = [provider.complete("original prompt\n") for _ in range(2)]
    assert responses[0].request_id != responses[1].request_id
    assert workdirs[0] != workdirs[1] and all(not path.exists() for path in workdirs)
    assert [r.metadata["thread_id"] for r in responses] == ["thread-first", "thread-second"]
    for r in responses:
        assert r.text == "def test_ok(): pass"
        assert r.raw["model"] == "fixed-codex-model"
        assert (r.prompt_tokens, r.completion_tokens) == (100, 30)
        assert r.metadata["cached_input_tokens"] == 20
        for field in ("events_path", "stderr_path"):
            log = (provider.output / r.metadata[field]).read_text()
            assert TOKEN not in log and REFRESH not in log and "[REDACTED]" in log


def test_codex_timeout_captures_partial_jsonl_and_cleans_up(provider, monkeypatch):
    work = []

    def mock_run(command, **kw):
        work.append(kw["cwd"])
        raise subprocess.TimeoutExpired(
            command, 12, output=events({"type": "thread.started", "thread_id": "partial"}).encode(),
            stderr=TOKEN.encode(),
        )

    monkeypatch.setattr(codex_provider.subprocess, "run", mock_run)
    response = provider.complete("original")
    assert response.failure_kind == "codex_timeout"
    assert response.error == "codex exec timed out after 12s"
    assert response.text == "" and response.prompt_tokens is None and response.http_status is None
    assert response.metadata["thread_id"] == "partial"
    assert not work[0].exists()
    assert (provider.output / response.metadata["events_path"]).is_file()


def test_rejects_unexpected_tool_event(provider, monkeypatch):
    stdout = events(
        {"type": "item.started", "item": {"type": "command_execution", "command": "untrusted"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "def test_ok(): pass"}},
        {"type": "turn.completed"},
    )
    monkeypatch.setattr(codex_provider.subprocess, "run", Mock(return_value=subprocess.CompletedProcess(
        [], 0, stdout=stdout, stderr="",
    )))
    response = provider.complete("original")
    assert not response.text
    assert response.failure_kind == "codex_context_violation"


def test_rejects_api_key_auth_and_inapplicable_settings(provider, monkeypatch):
    fake = provider.auth_file.with_name("api-key-auth.json")
    fake.write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "fake"}))
    with pytest.raises(ValueError, match="ChatGPT file login"):
        CodexProvider(provider.config, auth_file=fake)
    for name, value in (("temperature", 0.2), ("api_key", "fake"), ("max_tokens", 2000)):
        with pytest.raises(ValueError):
            LLMConfig.from_dict({"provider": "codex", "model": "example", name: value})


def test_codex_smoke_cli_persists_events_with_subprocess_mock(provider, tmp_path, monkeypatch):
    stdout = events(
        {"type": "thread.started", "thread_id": "mocked"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}},
        {"type": "turn.completed", "usage": {"input_tokens": 20, "output_tokens": 4}},
    )
    mocked = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=stdout, stderr=""))
    monkeypatch.setattr(codex_provider.subprocess, "run", mocked)
    config = tmp_path / "codex.json"
    config.write_text(json.dumps({"llm": {"provider": "codex", "model": "fixed"}}))
    out = tmp_path / "smoke"
    assert main(["check-provider", "--config", str(config), "--output", str(out)]) == 0
    assert mocked.call_args.kwargs["input"] == "Reply with exactly OK."
    assert json.loads((out / "smoke.json").read_text())["passed"]
    assert len((out / "codex_attempts.jsonl").read_text().splitlines()) == 2


def test_codex_resume_reuses_initial_prompt_and_keeps_providers_separate(provider, tmp_path, monkeypatch):
    from ar_pilot import experiment
    from ar_pilot.runner import PytestResult

    prompts = Path(__file__).resolve().parents[1] / "prompts"
    config = tmp_path / "codex.json"
    config.write_text(json.dumps({
        "llm": {"provider": "codex", "model": "alt", "reasoning_effort": "medium"},
        "functions": ["clamp"], "prompts_dir": str(prompts),
    }))
    out = tmp_path / "codex-run"
    args = ["run", "--config", str(config), "--output", str(out), "--no-mutations"]

    def baseline(path, filename):
        (path / "pytest.log").write_text("mocked baseline")
        return PytestResult("passed", 0, 1, 0, 0, 0, "", 0.0)

    monkeypatch.setattr(experiment, "run_pytest", baseline)
    original = "from examples import clamp\ndef test_clamp():\n    assert clamp(-1, 0, 10) == 0"
    answer = events(
        {"type": "item.completed", "item": {"type": "agent_message", "text": original}},
        {"type": "turn.completed"},
    )
    seen = []
    completed = subprocess.CompletedProcess([], 0, stdout=answer, stderr="")

    def run(command, **kw):
        seen.append(kw["input"])
        if len(seen) == 2:
            raise subprocess.TimeoutExpired(command, 180)
        return completed

    monkeypatch.setattr(codex_provider.subprocess, "run", run)
    assert main(args) == 1
    first = json.loads((out / "checkpoint.json").read_text())
    assert first["pairs"]["clamp"]["stages"]["control"]["record"]["ms_panel"] is None
    assert main([*args, "--resume"]) == 0
    assert len(seen) == 5 and seen[-1] == seen[1]
    final = json.loads((out / "checkpoint.json").read_text())
    for stage in ("v0", "D", "DS"):
        assert first["pairs"]["clamp"]["stages"][stage] == final["pairs"]["clamp"]["stages"][stage]
    assert json.loads((out / "manifest.json").read_text())["provider"] == "codex"

    config.write_text(json.dumps({
        "llm": {"provider": "openai_compatible", "model": "gemini-mock"},
        "functions": ["clamp"], "prompts_dir": str(prompts),
    }))
    with pytest.raises(SystemExit, match="2"):
        main([*args, "--resume"])
    assert json.loads((out / "checkpoint.json").read_text()) == final
