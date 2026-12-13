"""Line reachability controls and the fixed external extension."""
import ast
from collections import Counter
from pathlib import Path

from ar_pilot.detector import _test_asserts, analyze_source
from .corpus import test_defs
from .isolated import case_status

DETECTOR = '''
import pytest

def helper(value):
    assert value > 0
    assert value < 10

def test_branches():
    if True:
        assert True
    else:
        assert True

@pytest.mark.parametrize("choice", [True, False])
def test_parameter_routes(choice):
    if choice:
        assert choice
    else:
        assert not choice

def test_early():
    assert False
    assert True

def test_helper():
    helper(4)

def test_raises():
    with pytest.raises(ValueError):
        int("bad")

def test_empty_messages():
    assert True, ""
    assert True, ""

def test_multiple():
    assert 1 < 2
    assert 2 < 3

def test_mixed_labels():
    assert True
    assert True, "explicit"

def test_repeat():
    for i in range(3):
        assert i < 4

def test_none():
    return

def test_nested_helper():
    def local():
        assert True
        assert True
    local()

def test_both_labeled():
    assert True, "alpha"
    assert True, "beta"
'''

EXTERNAL = {
    "boltons": ["test_iterutils", "test_dictutils", "test_strutils", "test_listutils", "test_typeutils"],
    "fastapi": ["test_query", "test_path", "test_body"],
    "cookiecutter": ["test_generate_files", "test_find", "test_generate_context"],
}
BOLTONS_TASKS = (
    ("TestFirst::test_empty_iterables", "empty list without default", 1,
     "An empty list without an explicit default should return None.",
     (("wrong_false", 'if type(iterable) is list and not iterable and default is None: return False'),)),
    ("TestFirst::test_default_value", "empty list with explicit default", 1,
     "An empty list with default 3.14 should return 3.14.",
     (("drop_default", 'if type(iterable) is list and not iterable and default == 3.14: return None'),
      ("wrong_default", 'if type(iterable) is list and not iterable and default == 3.14: return 0'))),
)


def detector(ctx):
    path = "raw/e4/test_detector_cases.py"
    ctx.save(path, DETECTOR)
    files = {"test_detector_cases.py": DETECTOR}
    plain = ctx.run("E4", "plain", files, ["test_detector_cases.py"])
    traced = ctx.run("E4", "traced", files, ["test_detector_cases.py"], trace=tuple(files))
    compare = {n: case_status(p) for n, p in plain["cases"].items()}
    actual = {n: case_status(p) for n, p in traced["cases"].items()}
    assert actual == compare and actual and plain["nodeids"] == traced["nodeids"]
    tests = {t.name: t for t in analyze_source(DETECTOR).tests}
    all_lines = {n.lineno for n in ast.walk(ast.parse(DETECTOR)) if isinstance(n, ast.Assert)}
    cross = Counter()
    for nodeid, phases in traced["cases"].items():
        name = nodeid.split("::")[-1].split("[")[0]
        test = tests[name]
        lines = [line for _, _, line in phases["trace"] if line in all_lines]
        own = {a["line"] for a in test.asserts}
        for index, (filename, owner, line) in enumerate(phases["trace"]):
            if line in all_lines:
                ctx.row("assertion_trace", "E4", traced, nodeid=nodeid, test_id=name,
                        step=index, file=filename, line=line, owner=owner, own=line in own)
        many = len(set(lines)) >= 2
        cross[test.ar_candidate, many] += 1
        disagreement = ("alert_but_under_two_lines" if test.ar_candidate and not many
                        else "no_alert_but_multiple_lines" if many and not test.ar_candidate
                        else "")
        data = dict(nodeid=nodeid, test_id=name, alert=test.ar_candidate,
                    unlabeled=test.unlabeled_asserts, own_static=test.total_asserts,
                    reached_lines=len(set(lines)), own_reached_lines=len(set(lines) & own),
                    assert_executions=len(lines), disagreement=disagreement, status=actual[nodeid],
                    plain_status=compare[nodeid], plain_evidence_path=plain["evidence_path"])
        ctx.row("detector_cases", "E4", traced, **data)
        if disagreement:
            ctx.row("detector_disagreements", "E4", traced, **data)
    for alert in (False, True):
        for reachable in (False, True):
            ctx.row("detector_cross", "E4", traced, alert=alert, multiple_lines=reachable,
                    numerator=cross[alert, reachable], denominator=len(actual), unit="case")


def static_flow(function, asserts):
    """Recognize an explicit terminating top-level statement, otherwise retain conditions."""
    seen = set()
    blocked = []
    for statement in function.body:
        if isinstance(statement, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            blocked.extend(node.lineno for node in asserts if node not in seen)
            break
        seen.update(ast.walk(statement))
    if blocked:
        return "explicit_terminator", blocked
    return "conditional_on_test_flow", []


def run_external(ctx):
    for project, modules in EXTERNAL.items():
        root = ctx.external / project
        if not (root / "origin.json").exists():
            ctx.row("external_summary", "E5", None, project=project, status="blocked",
                    reason="external snapshot missing")
            continue
        origin = ctx.external_manifest[project]
        for relative in ["origin.json", *origin["files"]]:
            path = root / relative
            ctx.save(f"raw/e5/{project}/{relative}", path.read_bytes())
        count, definitions, files = 0, 0, 0
        for name in modules:
            relative = f"tests/{name}.py"
            if relative not in origin["files"]:
                continue
            files += 1
            code = (root / relative).read_text()
            path = f"raw/e5/{project}/{relative}"
            definitions_in_module = test_defs(code)
            definitions += len(definitions_in_module)
            flagged = 0
            for node in definitions_in_module:
                own = _test_asserts(node)
                unlabeled = [a for a in own if a.msg is None]
                if len(unlabeled) < 2:
                    continue
                flagged += 1
                flow, blocked = static_flow(node, unlabeled)
                ctx.row("external_candidates", "E5", path, project=project, external_commit=origin["commit"],
                        file=relative, test_id=node.name, definition_line=node.lineno, unlabeled=len(unlabeled),
                        assertion_lines=[a.lineno for a in unlabeled], static_flow=flow, unreachable_lines=blocked,
                        decorator_expressions=[ast.unparse(d) for d in node.decorator_list],
                        branch_and_exception_lines=[(type(n).__name__, n.lineno) for n in ast.walk(node)
                                                   if isinstance(n, (ast.If, ast.Try, ast.With, ast.For, ast.Return))],
                        evidence_kind="static")
            count += flagged
            ctx.row("external_corpus", "E5", path, project=project, external_commit=origin["commit"],
                    license={"boltons": "BSD-3-Clause", "fastapi": "MIT", "cookiecutter": "BSD-3-Clause"}[project],
                    origin_url=origin["files"][relative], file=relative, definitions=len(definitions_in_module),
                    candidates=flagged, classification="new_extension")
        if project == "boltons":
            boltons(ctx, root, files, definitions, count)
        else:
            ctx.row("external_summary", "E5", f"raw/e5/{project}/origin.json", project=project,
                    files=files, definitions=definitions, candidates=count, status="partial",
                    reason="static only; project installation and hook/fixture closure not reviewed")
            ctx.row("external_runs", "E5", f"raw/e5/{project}/origin.json", project=project,
                    status="not_run", reason="outside the fixed static sample; runtime prerequisites not installed")


def boltons(ctx, root, modules, definitions, candidates):
    testfile = "tests/test_iterutils.py"
    files = {testfile: (root / testfile).read_text()}
    closure = ("__init__", "iterutils", "typeutils", "dictutils", "namedutils")
    for name in closure:
        path = f"boltons/{name}.py"
        files[path] = (root / path).read_text()
    # Include the upstream version-filtering hook, which does not filter test_iterutils.
    files["tests/conftest.py"] = (root / "tests/conftest.py").read_text()
    full = ctx.run("E5", "boltons-full", files, [testfile])
    passed = sum(case_status(c) == "passed" for c in full["cases"].values())
    ctx.row("external_runs", "E5", full, project="boltons", role="full_original", passed=passed,
            collected=len(full["nodeids"]))
    source = files["boltons/iterutils.py"]
    suite = files[testfile]
    eligible = [n.name for n in test_defs(suite) if sum(a.msg is None for a in _test_asserts(n)) >= 2
                and any(isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "first"
                        for a in ast.walk(n))]
    selected = [task[0].split("::")[-1] for task in BOLTONS_TASKS]
    assert eligible[:len(selected)] == selected
    expected_failures, baseline_passes = 0, 0
    for task, prop, ordinal, message, defects in BOLTONS_TASKS:
        test = next(n for n in test_defs(suite) if n.name == task.split("::")[-1])
        target = _test_asserts(test)[ordinal].lineno
        lines = suite.splitlines(keepends=True)
        lines[target - 1] = lines[target - 1].rstrip("\n") + ", " + repr(message) + "\n"
        revised = "".join(lines)
        new_test = next(n for n in test_defs(revised) if n.name == test.name)
        assert _test_asserts(new_test)[ordinal].msg.value == message
        validation = ast.parse(revised)
        next(n for n in ast.walk(validation) if isinstance(n, ast.Assert) and n.lineno == target).msg = None
        assert ast.dump(validation) == ast.dump(ast.parse(suite))
        ctx.save(f"raw/e5/boltons/interventions/{test.name}.py", revised)
        for condition, code in (("original", suite), ("reference", revised)):
            nodeid = f"{testfile}::{task}"
            inputs = files | {testfile: code}
            metadata = dict(project="boltons", nodeid=nodeid, condition=condition, property=prop)
            baseline = ctx.run("E5", f"boltons-{test.name}-{condition}-baseline", inputs, [nodeid])
            baseline_passes += baseline["status"] == "passed"
            ctx.row("external_runs", "E5", baseline, **metadata, role="task_baseline")
            for name, guard in defects:
                original_line = "    return next(filter(key, iterable), default)"
                assert source.count(original_line) == 1
                defective = source.replace(original_line, "    " + guard + "\n" + original_line)
                ctx.save(f"raw/e5/boltons/interventions/{name}.py", defective)
                inputs = inputs | {"boltons/iterutils.py": defective}
                trial = ctx.run("E5", f"boltons-{test.name}-{condition}-{name}", inputs, [nodeid],
                                trace=(testfile,))
                phases = trial["cases"].get(nodeid, {})
                call = phases.get("call", {})
                reached = [line for path, owner, line in phases.get("trace", [])
                           if path == f"/work/{testfile}" and owner == test.name]
                target_failure = (call.get("exception") == "AssertionError" and
                    any(path == f"/work/{testfile}" and lineno == target and owner == test.name
                        for path, lineno, owner in call.get("frames", [])))
                prior = all(a.lineno in reached[:reached.index(target)] for a in _test_asserts(test)[:ordinal]
                            ) if target in reached else False
                expected_failures += target_failure and prior
                excerpt = [l for l in ctx.text(trial["stdout_path"]).splitlines() if l.startswith("E ")]
                ctx.row("external_runs", "E5", trial, **metadata, role="controlled_fault", defect=name,
                        line=target, predicate=ast.unparse(_test_asserts(test)[ordinal].test),
                        earlier_asserts_reached=prior, target_failed=target_failure,
                        message_emitted=any(f"AssertionError: {message}" in l for l in excerpt),
                        excerpt=excerpt, stdout_path=trial["stdout_path"])
    ctx.row("external_summary", "E5", full, project="boltons", files=modules, definitions=definitions,
            candidates=candidates, collected=len(full["nodeids"]), passed=passed,
            eligible_first=len(eligible), selected_first=len(selected), intervened_first=len(selected),
            task_baseline_passed=baseline_passes, task_baseline_total=2*len(selected),
            target_failures=expected_failures, fault_total=2*sum(len(d) for _, _, _, _, d in BOLTONS_TASKS))
