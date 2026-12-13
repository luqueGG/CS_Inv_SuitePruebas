"""Record pytest phases, identities and optional line traces."""
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

DATA = {"cases": {}, "collection": [], "imports": {}}
TRACE = set(filter(None, os.environ.get("AR_TRACE", "").split(":")))


def pytest_collection_finish(session):
    DATA["collection"] = [item.nodeid for item in session.items]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    events = []

    def trace(frame, event, arg):
        path = frame.f_code.co_filename
        if event == "call":
            return trace if path in TRACE else None
        if event == "line":
            events.append([path, frame.f_code.co_name, frame.f_lineno])
        return trace

    previous = sys.gettrace()
    if TRACE:
        sys.settrace(trace)
    try:
        yield
    finally:
        if TRACE:
            sys.settrace(previous)
        DATA["cases"].setdefault(item.nodeid, {})["trace"] = events


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    phases = DATA["cases"].setdefault(item.nodeid, {})
    result = {"outcome": report.outcome, "wasxfail": hasattr(report, "wasxfail")}
    if call.excinfo:
        result["exception"] = call.excinfo.typename
        result["frames"] = [
            [str(entry.path), entry.lineno + 1, entry.name]
            for entry in call.excinfo.traceback
        ]
        result["reason"] = str(call.excinfo.value)
    phases[report.when] = result


def pytest_sessionfinish(session, exitstatus):
    for name in ("examples", "boltons.iterutils"):
        module = sys.modules.get(name)
        if module and module.__file__:
            path = Path(module.__file__)
            DATA["imports"][str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    Path("/out/pytest.json").write_text(json.dumps(DATA, ensure_ascii=False, indent=2))
