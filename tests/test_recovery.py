import json
from datetime import datetime, timezone
from email.utils import format_datetime

import httpx
import pytest

from ar_pilot import llm
from ar_pilot.llm import LLMClient, LLMConfig, LLMResponse


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = datetime(2026, 11, 28, 16, tzinfo=timezone.utc).timestamp()
        waits = []

        def time(self):
            return self.now

        def sleep(self, seconds):
            self.waits.append(seconds)
            self.now += seconds

    clock = Clock()
    monkeypatch.setattr(llm, "time", clock)
    return clock


def http_error(status, *, headers=None, payload=None):
    req = httpx.Request("POST", "https://host.invalid/secretless")
    response = httpx.Response(status, headers=headers, json=payload, request=req)
    return httpx.HTTPStatusError("provider detail is private", request=req, response=response)


def feed(monkeypatch, client, responses):
    stream = iter(responses)
    calls = []

    def call(prompt, system):
        calls.append(prompt)
        result = next(stream)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(client, "_call", call)
    return calls


def accepted(text="ok"):
    return LLMResponse(text, {"model": "gemini-4-hydrogen"}, 1, 1, 0, http_status=200)


def test_expands_nominal_delays_with_jitter_and_stops_after_five_retries(clock, monkeypatch):
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: b)
    events = []
    client = LLMClient(LLMConfig(request_interval=0), on_attempt=events.append)
    calls = feed(monkeypatch, client, [http_error(503)] * 6)
    result = client.complete("request")
    assert len(calls) == 6
    assert clock.waits == pytest.approx([18, 36, 72, 144, 288])
    finished = [event for event in events if event["event"] == "finished"]
    assert [event["attempt"] for event in finished] == list(range(1, 7))
    assert all(event["http_status"] == 503 and event["failure_kind"] == "service_unavailable" for event in finished)
    assert "provider detail" not in json.dumps(events)
    assert result.failure_kind == "service_unavailable"
    assert finished[-1]["next_wait_seconds"] == 0


def test_respects_retry_after_retryinfo_and_serial_spacing(clock, monkeypatch):
    date = datetime.fromtimestamp(clock.now + 42, timezone.utc)
    detail = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "55.5s"}
    client = LLMClient(LLMConfig(retry_jitter=0))
    calls = feed(monkeypatch, client, [
        http_error(429, headers={"Retry-After": format_datetime(date, usegmt=True)},
                   payload=[{"error": {"details": [detail]}}]),
        http_error(503, headers={"Retry-After": "62"}),
        accepted(),
        accepted(),
    ])
    assert client.complete("first").text == "ok"
    assert client.complete("second").text == "ok"
    assert calls == ["first", "first", "first", "second"]
    assert clock.waits == [55.5, 62, 30]


def test_daily_quota_defers_until_reset_without_retrying(clock, monkeypatch):
    quota = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
    daily = http_error(429, payload=[{"error": {"details": [
        {"violations": [{"quotaId": quota, "quotaValue": "20"}]},
        {"retryDelay": "30s"},
    ]}}])
    events = []
    client = LLMClient(LLMConfig(), on_attempt=events.append)
    calls = feed(monkeypatch, client, [daily])
    first = client.complete("request")
    second = client.complete("later")
    assert first.failure_kind == second.failure_kind == "daily_quota"
    assert first.retry_at == second.retry_at == "2026-11-29T08:00:00+00:00"
    assert calls == ["request"]
    assert clock.waits == []
    assert events[-1]["quota_limits"] == {quota: "20"}


@pytest.mark.parametrize("retries", [0, 1, 3])
def test_retry_count_is_configurable(clock, monkeypatch, retries):
    client = LLMClient(LLMConfig(retries=retries, retry_jitter=0))
    calls = feed(monkeypatch, client, [http_error(503)] * (retries + 1))
    client.complete("request")
    assert len(calls) == retries + 1


def test_config_bound_and_non_retryable_cases(clock, monkeypatch):
    with pytest.raises(ValueError, match="through 5"):
        LLMClient(LLMConfig(retries=6))
    client = LLMClient(LLMConfig(request_interval=0))
    calls = feed(monkeypatch, client, [http_error(403), accepted("")])
    assert client.complete("auth").failure_kind == "http_error"
    assert client.complete("empty").text == ""
    assert calls == ["auth", "empty"]
