"""A generation-only Codex CLI session, isolated from experimental files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from . import records
from .llm import LLMConfig, LLMResponse

DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "shell_snapshot", "shell_snapshot_v2",
    "apps", "plugins", "memories", "multi_agent", "multi_agent_v2",
    "browser_use", "computer_use", "image_generation", "view_image", "fast_mode",
    "unbounded_connection_retries",
)
GENERATION_ITEMS = {"agent_message", "reasoning", "todo_list", "error"}
SYSTEM_READS = (
    "/lib", "/lib64", "/usr/lib", "/usr/lib64", "/etc/ssl", "/etc/pki",
    "/usr/share/ca-certificates", "/etc/ca-certificates", "/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf",
)


def _chatgpt_snapshot(path: Path) -> tuple[dict, list[str]]:
    try:
        auth = json.loads(path.read_text(encoding="utf-8"))
        tokens = auth["tokens"]
        if auth.get("auth_mode") not in {"chatgpt", "chatgptAuthTokens"} or auth.get("OPENAI_API_KEY"):
            raise ValueError
        if not all(isinstance(tokens.get(field), str) and tokens[field] for field in ("access_token", "id_token")):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Codex requires an existing ChatGPT file login. Run codex login status.") from None

    snapshot = {
        "auth_mode": auth["auth_mode"],
        "OPENAI_API_KEY": None,
        "tokens": {key: tokens[key] for key in (
            "access_token", "id_token", "account_id", "login_owner_id", "oauth_provenance",
        ) if key in tokens},
    }
    if isinstance(auth.get("last_refresh"), str):
        snapshot["last_refresh"] = auth["last_refresh"]
    snapshot["tokens"]["refresh_token"] = ""
    secrets = [tokens[key] for key in ("access_token", "id_token", "refresh_token") if tokens.get(key)]
    return snapshot, secrets


def _clean_text(value, secrets: list[str]) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    value = value or ""
    for secret in secrets:
        value = value.replace(secret, "[REDACTED]")
    return value


def _parse_events(stdout: str) -> list[dict]:
    events = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


class CodexProvider:
    def __init__(
        self, config: LLMConfig, *, output: Path | None = None, on_attempt=None,
        auth_file: Path | None = None,
    ):
        config.validate()
        self.config = config
        self.output = output
        self.on_attempt = on_attempt or (lambda event: None)
        codex = shutil.which("codex")
        bwrap = shutil.which("bwrap")
        if not codex or not bwrap:
            raise ValueError("Codex provider requires the Codex CLI and Linux bubblewrap")
        self.codex = Path(codex).resolve()
        self.bwrap = Path(bwrap).resolve()
        auth_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.auth_file = auth_file if auth_file is not None else auth_home / "auth.json"
        _chatgpt_snapshot(self.auth_file)

    def config_dict(self) -> dict:
        return {
            "provider": "codex", "model": self.config.model, "reasoning_effort": self.config.reasoning_effort,
            "timeout": self.config.timeout, "auth_mode": "chatgpt", "sandbox": "read-only",
        }

    def _command(self, scratch: Path, work: Path) -> list[str]:
        command = [
            str(self.bwrap), "--die-with-parent", "--new-session", "--unshare-user",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--hostname", "ar-pilot", "--cap-drop", "ALL",
            "--clearenv", "--setenv", "HOME", "/pilot/home", "--setenv", "CODEX_HOME", "/pilot/codex",
            "--setenv", "PATH", "/bin", "--setenv", "LANG", "C.UTF-8",
            "--tmpfs", "/tmp", "--dev", "/dev", "--proc", "/proc",
            "--ro-bind-try", "/etc/ssl/certs/ca-certificates.crt", "/system-ca.pem",
            "--setenv", "SSL_CERT_FILE", "/system-ca.pem",
        ]
        for path in SYSTEM_READS:
            command.extend(("--ro-bind-try", path, path))
        command.extend((
            "--ro-bind", str(self.codex), "/codex", "--ro-bind", str(work), "/work",
            "--bind", str(scratch), "/pilot", "--chdir", "/work",
            "/codex", "--no-daemon", "--ask-for-approval", "never",
            "exec", "--sandbox", "read-only", "--cd", "/work", "--skip-git-repo-check",
            "--ephemeral", "--ignore-user-config", "--ignore-rules", "--json", "--color", "never",
            "--output-last-message", "/pilot/final.txt", "--model", self.config.model,
            "-c", f"model_reasoning_effort={json.dumps(self.config.reasoning_effort)}",
            "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0",
            "-c", 'cli_auth_credentials_store="file"', "-c", 'shell_environment_policy.inherit="none"',
            "-c", 'forced_login_method="chatgpt"',
        ))
        for name in DISABLED_FEATURES:
            command.extend(("--disable", name))
        command.append("-")
        return command

    def complete(self, prompt: str) -> LLMResponse:
        request_id = uuid.uuid4().hex
        snapshot, secrets = _chatgpt_snapshot(self.auth_file)
        event = {
            "request_id": request_id, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "model": self.config.model, "reasoning_effort": self.config.reasoning_effort,
        }
        self.on_attempt({**event, "event": "started", "timestamp_utc": records.now_utc()})
        started = time.monotonic()
        failure_kind, error, returncode = None, None, None
        stdout, stderr, final = "", "", ""
        with TemporaryDirectory(prefix="ar-pilot-codex-") as directory:
            root = Path(directory)
            scratch, work = root / "private", root / "work"
            work.mkdir()
            (scratch / "home").mkdir(parents=True)
            (scratch / "codex").mkdir()
            auth_path = scratch / "codex" / "auth.json"
            fd = os.open(auth_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f)
            try:
                proc = subprocess.run(
                    self._command(scratch, work), input=prompt, cwd=work, env={},
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=self.config.timeout, check=False,
                )
                stdout, stderr = _clean_text(proc.stdout, secrets), _clean_text(proc.stderr, secrets)
                returncode = proc.returncode
                if returncode:
                    failure_kind, error = "codex_process_error", f"codex exec exited with code {returncode}"
            except subprocess.TimeoutExpired as exc:
                stdout, stderr = _clean_text(exc.stdout, secrets), _clean_text(exc.stderr, secrets)
                failure_kind, error = "codex_timeout", f"codex exec timed out after {self.config.timeout}s"
            except OSError as exc:
                failure_kind, error = "codex_process_error", f"Could not start codex exec ({type(exc).__name__})"
            final_file = scratch / "final.txt"
            if final_file.is_file() and not final_file.is_symlink():
                final = _clean_text(final_file.read_text(encoding="utf-8", errors="replace"), secrets)

        elapsed = time.monotonic() - started
        events = _parse_events(stdout)
        usage, reported_model, thread_id = {}, None, None
        fallback, unexpected_tool, completed = "", False, False
        for item in events:
            kind = item.get("type")
            reported_model = item.get("model") or reported_model
            if kind == "thread.started":
                thread_id = item.get("thread_id")
            elif kind == "turn.completed":
                completed = True
                if isinstance(item.get("usage"), dict):
                    usage = item["usage"]
            elif kind == "turn.failed":
                detail = item.get("error")
                if isinstance(detail, dict) and detail.get("message") == "workspace routing discovery failed":
                    failure_kind, error = "codex_process_error", "Codex could not discover workspace routing"
                elif not error:
                    failure_kind, error = "codex_process_error", "Codex reported a failed turn"
            elif kind in {"item.started", "item.updated", "item.completed"}:
                payload = item.get("item")
                if not isinstance(payload, dict):
                    unexpected_tool = True
                    continue
                if payload.get("type") not in GENERATION_ITEMS:
                    unexpected_tool = True
                if kind == "item.completed" and payload.get("type") == "agent_message":
                    message = payload.get("text")
                    if isinstance(message, str) and message.strip():
                        fallback = message
        if unexpected_tool:
            failure_kind, error = "codex_context_violation", "Codex emitted a tool event outside the generation-only protocol"
        elif not completed and not error:
            failure_kind, error = "codex_process_error", "Codex did not report a completed turn"
        metadata = {
            "thread_id": thread_id, "returncode": returncode, "cached_input_tokens": usage.get("cached_input_tokens"),
            "reasoning_effort": self.config.reasoning_effort, "stdout_events": len(events),
        }
        if self.output is not None:
            relative = Path("codex_events") / f"{request_id}.jsonl"
            records.write_jsonl(self.output / relative, events)
            metadata["events_path"] = relative.as_posix()
            if stderr:
                log = (self.output / relative).with_suffix(".stderr.log")
                log.write_text(stderr, encoding="utf-8")
                metadata["stderr_path"] = log.relative_to(self.output).as_posix()
        self.on_attempt({
            **event, "event": "finished", "timestamp_utc": records.now_utc(),
            "elapsed_seconds": elapsed, "error": error, "failure_kind": failure_kind,
            "returncode": returncode, "reported_model": reported_model,
            "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"), **metadata,
        })
        return LLMResponse(
            "" if error else (final.strip() or fallback.strip()), {"model": reported_model},
            usage.get("input_tokens"), usage.get("output_tokens"), elapsed, error,
            failure_kind, request_id=request_id, metadata=metadata,
        )
