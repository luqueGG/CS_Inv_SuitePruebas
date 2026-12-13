"""Frozen controlled faults and deterministic message comparisons."""
import ast
from collections import Counter
from dataclasses import asdict, dataclass
import re

from .corpus import test_defs
from .isolated import sha


@dataclass(frozen=True)
class Scenario:
    function: str
    index: int
    inputs: tuple
    expected: float
    defect: str
    result: object
    target: str
    classification: str = "new_replication"

    @property
    def test(self):
        return "test_median" if self.function == "median" else "test_safe_divide_returns_float_quotient"


SCENARIOS = (
    Scenario("median", 0, ([9, 1, 4],), 4.0, "return", 4, "type"),
    Scenario("median", 1, ([10, 2, 1, 4],), 3.0, "return", 4.0, "value"),
    Scenario("safe_divide", 0, (10, 2), 5.0, "return", 5, "type"),
    Scenario("safe_divide", 0, (10, 2), 5.0, "return", 6.0, "value"),
    Scenario("median", 2, ([7],), 7.0, "delta", 1e-7, "pass"),
    Scenario("median", 3, ([3, 2],), 2.5, "delta", 1e-3, "value"),
    Scenario("median", 4, ([5, 2, 2, 9],), 3.5, "return", float("inf"), "value"),
    Scenario("median", 5, ([0, 0, 0, 0],), 0.0, "delta", 1e-7, "value"),
    Scenario("median", 6, ([-1.5, -6.25, -2.25, -3.5],), -2.875, "return", -2.0, "value"),
    Scenario("median", 2, ([7],), 7.0, "raise", "replica: premature ValueError", "exception"),
    Scenario("safe_divide", 0, (10, 2), 5.0, "delta", 1e-7, "value"),
    Scenario("safe_divide", 1, (1, 2), 0.5, "return", 0.0, "value"),
    Scenario("safe_divide", 2, (7.5, 2.5), 3.0, "return", None, "type"),
    Scenario("safe_divide", 3, (-9, 2), -4.5, "return", 4.5, "value"),
    Scenario("safe_divide", 4, (9, -2), -4.5, "raise", "replica: premature ValueError", "exception"),
    Scenario("safe_divide", 5, (-9, -2), 4.5, "return", -4.5, "value"),
    Scenario("safe_divide", 2, (7.5, 2.5), 3.0, "return", float("nan"), "value"),
)
STYLES = ("property", "expected", "input_expected", "input_expected_obtained")
CONTROLS = (
    (0, "median should return an int"),
    (1, "median should be greater than 3.0"),
    (2, "safe_divide should return a string"),
    (3, "safe_divide should return the expected quotient 42.0"),
    (3, "safe_divide(100, 1) should return 5.0"),
)


def plan():
    return {"scenarios": [asdict(x) | {"result": repr(x.result)} for x in SCENARIOS],
            "reference_styles": STYLES, "incorrect_controls": CONTROLS,
            "modes": ["auto", "short"], "conditions": ["v0", "D", "DS"]}


def defect(source, scenario):
    code = scenario.function
    alias = f"_original_{code}"
    signature = "values" if code == "median" else "a, b"
    comparison = "values == " + repr(scenario.inputs[0]) if code == "median" else (
        "(a, b) == " + repr(scenario.inputs))
    if scenario.defect == "raise":
        action = f"raise ValueError({scenario.result!r})"
    elif scenario.defect == "delta":
        action = f"return {alias}({signature}) + {scenario.result!r}"
    else:
        value = repr(scenario.result)
        if value in ("nan", "inf"):
            value = f"float({value!r})"
        action = f"return {value}"
    return (source + f"\n\n{alias} = {code}\n\ndef {code}({signature}):\n"
            f"    if {comparison}:\n        {action}\n    return {alias}({signature})\n")


def target_nodes(suite, test):
    from ar_pilot.detector import _test_asserts

    return _test_asserts(next(t for t in test_defs(suite) if t.name == test))


def emitted(lines, message):
    if message:
        if any(re.match(r"^E\s+AssertionError: " + re.escape(message) + r"$", line) for line in lines):
            return "emitted"
        if any(re.search(r"\bassert\b", line) and message in line
               for line in lines if not line.startswith("E")):
            return "source_only"
    return "not_shown"


def report_fields(stdout, scenario, message, suite_messages=()):
    main = stdout.split("= FAILURES =", 1)[-1]
    main = re.split(r"(?m)^=+ short test summary info =+", main)[0]
    lines = main.splitlines() if "= FAILURES =" in stdout else []
    error_lines = [line for line in lines if line.startswith("E ")]
    code_lines = [line for line in lines if re.search(r"\bassert\b", line)
                  and not line.startswith("E ") and "PASSED" not in line]
    assertion_lines = [line for line in error_lines if re.search(r"\bassert\b", line)]
    parameter_header = next((line for line in lines if re.match(r"values = |a = ", line)), "")
    expected_value = repr(scenario.expected)
    input_named = bool(parameter_header)
    input_literal = f"input = {scenario.inputs!r}"
    expected_explicit = bool(re.search(r"(?:expected = |[Ee]xpected: )" + re.escape(expected_value) +
                                       r"(?:\b|$)", main))
    comparison = " ".join(error_lines)
    messages = list(dict.fromkeys([*suite_messages, message]))
    visibility_states = {text: emitted(lines, text) for text in messages if text}
    visibility = next((v for v in ("emitted", "source_only") if v in visibility_states.values()), "not_shown")
    return dict(visibility=visibility, target_message_visibility=emitted(lines, message),
                suite_message_visibility=visibility_states,
                expression_visible=bool(code_lines or assertion_lines),
                pytest_input_header=input_named,
                input_visible=input_named or input_literal in main,
                expected_value_visible=expected_explicit or
                    bool(re.search(r"(?:== |approx\()" + re.escape(expected_value) + r"(?:\s|$|\))", comparison)),
                actual_visible=bool(re.search(r"(?:assert |isinstance\()" +
                    r"(?:-?[\d.]+|None|nan|inf)", comparison)) or bool(re.search(r"[Oo]btained: ", main)),
                property_type_visible="isinstance(" in main,
                exception_context_visible=any("ValueError:" in line for line in error_lines),
                parameter_header=parameter_header, excerpt=[*code_lines, *error_lines])


def observation(record, scenario, suite):
    nodes = target_nodes(suite, scenario.test)
    phases = next(iter(record["cases"].values()), {})
    call = phases.get("call", {})
    reached = [line for path, _, line in phases.get("trace", []) if path == "/work/test_gen.py"]
    frames = call.get("frames", [])
    failed_lines = [line for path, line, name in frames
                    if path.endswith("test_gen.py") and name == scenario.test]
    actual = "pass" if record["status"] == "passed" else "unresolved"
    if record["status"] == "failed":
        actual = "exception"
        for index, assertion in enumerate(nodes):
            if assertion.lineno in failed_lines and call.get("exception") == "AssertionError":
                actual = ("type", "value")[index]
    focus = 0 if scenario.target == "type" else 1
    message_node = nodes[focus].msg
    return dict(first_failure=actual, expected_target=scenario.target,
                expected_observed=actual == scenario.target,
                target_reached=nodes[focus].lineno in reached,
                target_failed=actual == ("type", "value")[focus],
                target_line=nodes[focus].lineno, exception=call.get("exception"),
                active_cases=len(record["cases"]),
                suite_messages=[a.msg.value for a in nodes if isinstance(a.msg, ast.Constant)],
                message=message_node.value if isinstance(message_node, ast.Constant) else None)


def with_message(suite, scenario, text):
    tree = ast.parse(suite)
    index = 0 if scenario.target == "type" else 1
    line = target_nodes(suite, scenario.test)[index].lineno
    assertion = next(n for n in ast.walk(tree) if isinstance(n, ast.Assert) and n.lineno == line)
    assert assertion.msg is None and assertion.lineno == assertion.end_lineno
    lines = suite.splitlines(keepends=True)
    old = lines[line - 1]
    lines[line - 1] = old.rstrip("\n") + ", " + repr(text) + "\n"
    changed = "".join(lines)
    validation = ast.parse(changed)
    node = next(n for n in ast.walk(validation) if isinstance(n, ast.Assert) and n.lineno == line)
    assert node.msg.value == text
    node.msg = None
    assert ast.dump(tree) == ast.dump(validation)
    return changed


def reference(scenario, style):
    if scenario.target == "type":
        sentence = f"{scenario.function} should return a float"
        expected = "float"
        actual = type(scenario.result).__name__
    else:
        relation = "approximately equal" if scenario.function == "median" else "equal"
        sentence = f"{scenario.function} result should {relation} the expected value"
        expected = repr(scenario.expected)
        actual = repr(scenario.result)
    if style != "property":
        sentence += f"; expected: {expected}"
    if style in ("input_expected", "input_expected_obtained"):
        sentence += f"; input = {scenario.inputs!r}"
    if style == "input_expected_obtained":
        sentence += f"; obtained: {actual}"
    return sentence


def run_failures(ctx):
    rows = []
    fields = {}
    inventory = [r for r in ctx.rows["message_inventory"] if r["classification"] == "historical"]
    for index, scenario in enumerate(SCENARIOS):
        scenario_id = f"F{index + 1:02}"
        common = dict(function=scenario.function, scenario_id=scenario_id, classification="new_replication")
        source = defect(ctx.source(scenario.function), scenario)
        path = f"raw/e1/faults/{scenario_id}.py"
        ctx.save(path, source)
        ctx.row("failure_scenarios", "E1", path, **common, inputs=scenario.inputs,
                defect=scenario.defect, expected=scenario.expected, imposed_result=repr(scenario.result),
                test_id=scenario.test, parameter_index=scenario.index, target=scenario.target)
        for condition in ("v0", "D", "DS"):
            suite = ctx.suite(scenario.function, condition)
            baseline = ctx.baseline(scenario.function, condition)
            candidates = [n for n in baseline["nodeids"] if f"::{scenario.test}[" in n]
            assert baseline["status"] == "passed"
            selected = candidates[scenario.index]
            for mode in ("auto", "short"):
                record = ctx.run("E1", f"{scenario_id}-{condition}-{mode}",
                                 {"examples.py": source, "test_gen.py": suite}, [selected],
                                 tb=mode, trace=("test_gen.py",), metadata=common | {"condition": condition})
                obs = observation(record, scenario, suite)
                observed = report_fields(ctx.text(record["stdout_path"]), scenario, obs["message"], obs["suite_messages"])
                keys = common | dict(condition=condition, mode=mode, nodeid=selected)
                row = ctx.row("failure_runs", "E1", record, **keys, **obs)
                rows.append(row | observed)
                fields[index, condition, mode] = observed
                ctx.row("report_fields", "E1", record["stdout_path"], **keys, **observed)
    for original in inventory:
        property_ = ("type", "value")[original["ordinal"] - 1]
        index = next(i for i, s in enumerate(SCENARIOS) if s.target == property_
                     and s.function == original["function"])
        baseline_fields = fields[index, "v0", "auto"]
        outcome = fields[index, original["condition"], "auto"]
        ctx.row("message_quality", "E1", original["evidence_path"],
                function=original["function"], condition=original["condition"],
                test_id=original["test_id"], ordinal=original["ordinal"], text=original["text"],
                classification="historical", fidelity="correct", property=property_, specific=True,
                input_explicit=False, expected_value_explicit=False, obtained_explicit=False,
                expected_type_explicit=property_ == "type",
                information_new_input=False, information_new_value=False,
                new_property_context=property_ == "value",
                redundancy="type already visible; function context names the operation" if property_ == "type"
                           else "comparison visible; message paraphrases property and supplies context",
                v0_excerpt=baseline_fields["excerpt"], observed_excerpt=outcome["excerpt"],
                report_path=f"raw/E1/F{index + 1:02}-{original['condition']}-auto/001/reports/stdout.txt")
    variants = [(index, style, reference(scenario, style), "correct")
                for index, scenario in enumerate(SCENARIOS[:4]) for style in STYLES]
    variants += [(i, f"incorrect_{j}", text, "incorrect")
                 for j, (i, text) in enumerate(CONTROLS, start=1)]
    ctx.json("raw/e1/variants.json", variants)
    for index, style, text, fidelity in variants:
        scenario = SCENARIOS[index]
        sid = f"F{index + 1:02}"
        variant_id = f"{sid}-{style}"
        source = ctx.text(f"raw/e1/faults/{sid}.py")
        suite = with_message(ctx.suite(scenario.function, "v0"), scenario, text)
        path = f"raw/e1/variants/{variant_id}.py"
        ctx.save(path, suite)
        baseline = ctx.baseline(scenario.function, "v0")
        nodeid = [n for n in baseline["nodeids"] if f"::{scenario.test}[" in n][scenario.index]
        record = ctx.run("E1b", variant_id, {"examples.py": source, "test_gen.py": suite},
                         [nodeid], trace=("test_gen.py",))
        obs = observation(record, scenario, suite)
        observed = report_fields(ctx.text(record["stdout_path"]), scenario, text)
        before = fields[index, "v0", "auto"]
        new_fields = [key for key in ("input_visible", "expected_value_visible", "actual_visible",
                                       "property_type_visible") if observed[key] and not before[key]]
        ctx.row("message_contrasts", "E1", record["stdout_path"], function=scenario.function,
                scenario_id=sid, variant_id=variant_id, classification="synthetic_control" if fidelity == "incorrect"
                else "new_replication", style=style, fidelity=fidelity, ast_msg_only=True,
                same_failed_predicate=obs["target_failed"], new_fields=new_fields, nodeid=nodeid,
                baseline_stdout=f"raw/E1/{sid}-v0-auto/001/reports/stdout.txt",
                baseline_excerpt=before["excerpt"], **observed)
        ctx.row("message_quality", "E1", path, function=scenario.function,
                scenario_id=sid, condition=style, text=text, fidelity=fidelity,
                classification="synthetic_control" if fidelity == "incorrect" else "new_replication",
                property=scenario.target, specific=True, input_explicit="input = " in text or style == "incorrect_5",
                expected_value_explicit=scenario.target == "value" and style != "property",
                obtained_explicit="obtained: " in text, information_new_input="input_visible" in new_fields,
                information_new_value="expected_value_visible" in new_fields or "actual_visible" in new_fields,
                redundancy="compared with auto v0 per field", report_path=record["stdout_path"],
                observed_excerpt=observed["excerpt"])
    for condition in ("v0", "D", "DS"):
        for mode in ("auto", "short"):
            for denominator in ("all", "failed"):
                selected = [r for r in rows if r["condition"] == condition and r["mode"] == mode
                            and (denominator == "all" or r["status"] == "failed")]
                visibility = Counter(r["visibility"] for r in selected if r["status"] in ("passed", "failed"))
                ctx.row("visibility_summary", "E1", None, condition=condition, mode=mode, scope=denominator,
                        denominator=len(selected), planned=len(SCENARIOS), executed=sum(
                            r["status"] in ("passed", "failed") for r in selected),
                        approved=sum(r["status"] == "passed" for r in selected),
                        expected_failures=sum(r["status"] == "failed" and r["expected_observed"] for r in selected),
                        unexpected=sum(not r["expected_observed"] for r in selected),
                        exceptions_before_assert=sum(r["first_failure"] == "exception" for r in selected),
                        emitted=visibility["emitted"], source_only=visibility["source_only"],
                        not_shown=visibility["not_shown"], unit="scenario", method="per-mode process")
    for i in range(len(SCENARIOS)):
        for condition in ("v0", "D", "DS"):
            auto, short = fields[i, condition, "auto"], fields[i, condition, "short"]
            ctx.row("report_pairs", "E1", None, scenario_id=f"F{i + 1:02}", condition=condition,
                    auto_visibility=auto["visibility"], short_visibility=short["visibility"],
                    auto_only_fields=[k for k in auto if auto[k] is True and short[k] is False],
                    short_only_fields=[k for k in short if short[k] is True and auto[k] is False])
