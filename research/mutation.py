"""Frozen mutmut first-order panel and separate survivor campaigns."""
import ast
from collections import Counter
import difflib
from itertools import product
from math import fsum
from pathlib import Path
import re

from .corpus import CONDITIONS, FUNCTIONS
from .isolated import sha


def panel(ctx):
    import libcst as cst
    from libcst.metadata import MetadataWrapper, PositionProvider
    from mutmut import file_mutation as engine

    class AttributedVisitor(engine.MutationVisitor):
        def __init__(self, *args):
            super().__init__(*args)
            self.attributions = []

        def _create_mutations(self, node):
            size = len(self.mutations)
            operators = self._operators
            try:
                for operator in operators:
                    self._operators = [operator]
                    super()._create_mutations(node)
                    self.attributions.extend([operator[1].__name__] * (len(self.mutations) - size))
                    size = len(self.mutations)
            finally:
                self._operators = operators

    source = ctx.source(FUNCTIONS[0])
    assert all(ctx.source(fun, condition) == source for fun in FUNCTIONS for condition in CONDITIONS)
    wrapper = MetadataWrapper(cst.parse_module(source))
    positions = wrapper.resolve(PositionProvider)
    visitor = AttributedVisitor(engine.mutation_operators, engine.pragma_no_mutate_lines(source))
    wrapper.visit(visitor)
    proposals = [(m, operator) for m, operator in zip(visitor.mutations, visitor.attributions, strict=True)
                 if m.contained_by_top_level_function
                 and m.contained_by_top_level_function.name.value in FUNCTIONS]
    _, plain = engine.create_mutations(source)
    expected = [(m.contained_by_top_level_function.name.value,
                 cst.Module([]).code_for_node(m.original_node),
                 cst.Module([]).code_for_node(m.mutated_node)) for m in plain
                if m.contained_by_top_level_function
                and m.contained_by_top_level_function.name.value in FUNCTIONS]
    actual = [(m.contained_by_top_level_function.name.value,
               cst.Module([]).code_for_node(m.original_node),
               cst.Module([]).code_for_node(m.mutated_node)) for m, _ in proposals]
    if actual != expected:
        raise RuntimeError("attributed visitor diverges from the original mutmut engine")
    hashes = {}
    rows = []
    counts = Counter()
    ctx.save("raw/e2/original.py", source)
    ctx.json("raw/e2/engine.json", {
        "implementation": "mutmut.file_mutation.MutationVisitor + deep_replace",
        "engine_source_sha256": sha(Path(engine.__file__).read_bytes()),
        "positions": "LibCST inclusive start, exclusive end",
        "operators": [(node.__name__, operator.__name__) for node, operator in engine.mutation_operators],
        "output_verified_against": "mutmut.file_mutation.create_mutations ordered proposal nodes",
    })
    for mutation, operator in proposals:
        fun = mutation.contained_by_top_level_function.name.value
        counts[fun] += 1
        mutated = engine.deep_replace(wrapper.module, mutation.original_node, mutation.mutated_node).code
        diff = "".join(difflib.unified_diff(source.splitlines(keepends=True), mutated.splitlines(keepends=True),
                                            fromfile="baseline/examples.py", tofile="mutant/examples.py"))
        pos = positions[mutation.original_node]
        location = f"{pos.start.line}:{pos.start.column}-{pos.end.line}:{pos.end.column}"
        key = sha(f"{sha(source)}|{fun}|{operator}|{location}|{diff}")
        mutant_id = f"{fun}-{key[:16]}"
        source_sha = sha(mutated)
        reason = ""
        if not diff:
            reason = "no_op"
        else:
            try:
                compile(mutated, "examples.py", "exec")
            except SyntaxError:
                reason = "invalid"
            else:
                if source_sha in hashes:
                    reason = "duplicate"
        path = f"raw/e2/mutants/{mutant_id}.py"
        diff_path = f"raw/e2/mutants/{mutant_id}.diff"
        ctx.save(path, mutated)
        ctx.save(diff_path, diff)
        rows.append(dict(function=fun, proposal_id=f"{fun}:{counts[fun]:03}", mutant_id=mutant_id,
                         operator=operator, position=location, baseline_sha256=sha(source),
                         mutant_sha256=source_sha, diff_sha256=sha(diff), source_path=path,
                         diff_path=diff_path, exclusion=reason, duplicate_of=hashes.get(source_sha)
                         if reason == "duplicate" else None))
        if not reason:
            hashes[source_sha] = mutant_id
    ctx.json("raw/e2/panel_frozen.json", rows)
    return rows


def classify(run, baseline, function, filename="test_gen.py"):
    if baseline["status"] != "passed" or run["nodeids"] != baseline["nodeids"]:
        return "indeterminate", "baseline invalid or case identities changed"
    if any(phases.get("call", {}).get("outcome") != "passed" for phases in baseline["cases"].values()):
        return "indeterminate", "baseline includes nonpassing cases"
    if run["status"] == "passed" and all(p["call"]["outcome"] == "passed" for p in run["cases"].values()):
        return "survived", ""
    if run["status"] == "failed":
        failures = [p["call"] for p in run["cases"].values() if p.get("call", {}).get("outcome") == "failed"]
        attributable = all(
            any(path == f"/work/{filename}" for path, *_ in case.get("frames", [])) and
            (case["exception"] in {"AssertionError", "Failed"}
             or any(path == "/work/examples.py" and name == function
                    for path, _, name in case.get("frames", [])))
            for case in failures)
        if failures and attributable:
            return "killed", "failed while running a baseline-passing test"
    return "indeterminate", run["cause"] or run["status"]


def run_mutation(ctx):
    proposals = panel(ctx)
    verdicts = []
    for row in proposals:
        ctx.row("mutation_panel", "E2", row["diff_path"], classification="new_replication", **row)
        if row["exclusion"]:
            ctx.row("mutation_exclusions", "E2", row["diff_path"], **row)
            continue
        fun, mid = row["function"], row["mutant_id"]
        for condition in CONDITIONS:
            baseline = ctx.baseline(fun, condition)
            data = dict(function=fun, condition=condition, mutant_id=mid, proposal_id=row["proposal_id"])
            if baseline["status"] != "passed":
                result = ctx.row("mutation_verdicts", "E2", baseline["evidence_path"], **data,
                                 status="not_run", verdict="indeterminate", reason="invalid baseline")
            else:
                run = ctx.run("E2", f"{mid}-{condition}", {
                    "examples.py": ctx.text(row["source_path"]), "test_gen.py": ctx.suite(fun, condition),
                }, ["test_gen.py"], metadata=data)
                verdict, reason = classify(run, baseline, fun)
                result = ctx.row("mutation_verdicts", "E2", run, **data, verdict=verdict, reason=reason,
                                 source_path=row["source_path"], imported_sha256=run["imports"].get("/work/examples.py"))
            verdicts.append(result)
    for condition in CONDITIONS:
        group = [v for v in verdicts if v["condition"] == condition]
        per_function = []
        for fun in FUNCTIONS:
            selected = [x for x in group if x["function"] == fun]
            offered = [x for x in proposals if x["function"] == fun]
            per_function.append(mutation_summary(ctx, condition, fun, selected, offered))
        macro = [r["ms_panel_percent"] for r in per_function if r["ms_panel_percent"] is not None]
        mutation_summary(ctx, condition, "all", group, proposals, macro)
    for row in proposals:
        if row["exclusion"]:
            continue
        selected = {v["condition"]: v["verdict"] for v in verdicts if v["mutant_id"] == row["mutant_id"]}
        for condition in CONDITIONS[1:]:
            ctx.row("mutation_transitions", "E2", row["diff_path"], function=row["function"],
                    mutant_id=row["mutant_id"], condition=condition, v0_verdict=selected["v0"],
                    revised_verdict=selected[condition], different=selected["v0"] != selected[condition])


def mutation_summary(ctx, condition, fun, results, offered, macro=()):
    counts = Counter(v["verdict"] for v in results)
    exclusions = Counter(p["exclusion"] for p in offered)
    k, s, u = (counts[key] for key in ("killed", "survived", "indeterminate"))
    brute = k + s + u + exclusions["no_op"]
    return ctx.row("mutation_summary", "E2", "raw/e2/panel_frozen.json",
                   condition=condition, function=fun, offered=len(offered), panel=len(results),
                   killed=k, survived=s, indeterminate=u, no_op=exclusions["no_op"],
                   duplicate=exclusions["duplicate"], invalid=exclusions["invalid"],
                   timeout=sum(v["status"] == "timeout" for v in results),
                   errors=sum(v["status"] in ("collection_error", "infra_error") for v in results),
                   denominator=k+s, numerator=k, unit="mutant", method="micro K/(K+S)",
                   ms_panel_percent=100*k/(k+s) if k+s and not u else None,
                   observed_percent=100*k/(k+s) if k+s else None, raw_denominator=brute,
                   raw_percent=100*k/brute if brute and not u else None,
                   macro_percent=fsum(macro)/len(macro) if macro else None,
                   valid_macro_functions=len(macro) if fun == "all" else None)


DENOMINATOR = """
def test_contract_denominator_one():
    result = safe_divide(10, 1)
    assert isinstance(result, float)
    assert result == 10.0
"""
TEXT = """
def test_noncontractual_error_text():
    with pytest.raises(ZeroDivisionError, match=r"^division by zero$"):
        safe_divide(1, 0)
"""
ALPHABET = "aAzX0-é中 !"
MAX_LENGTH = 4


def coverage(ctx, record, source, stage):
    fn = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "safe_divide")
    guard, returned = fn.body[1:]
    universe = [guard.lineno, guard.body[0].lineno, returned.lineno]
    edges = {(universe[0], line) for line in universe[1:]}
    seen, seen_edges = set(), set()
    for phases in record["cases"].values():
        lines = [line for path, name, line in phases["trace"]
                 if path == "/work/examples.py" and name == "safe_divide"]
        seen.update(lines)
        seen_edges.update(zip(lines, lines[1:]))
    ctx.row("coverage", "E3", record, function="safe_divide", condition=stage,
            line_numerator=len(seen.intersection(universe)), line_denominator=len(universe),
            edge_numerator=len(seen_edges.intersection(edges)), edge_denominator=len(edges),
            lines=universe, seen_lines=sorted(seen.intersection(universe)), edges=sorted(edges),
            seen_edges=sorted(seen_edges.intersection(edges)), method="sys.settrace line events")


def slugify_strip_x_only(code):
    fn = next(n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef) and n.name == "slugify")
    returned = fn.body[-1]
    if not isinstance(returned, ast.Return) or not isinstance(returned.value, ast.Call):
        return False
    call = returned.value
    return (isinstance(call.func, ast.Attribute) and call.func.attr == "strip"
            and len(call.args) == 1 and isinstance(call.args[0], ast.Constant)
            and isinstance(call.args[0].value, str) and set(call.args[0].value) == {"-", "X"})


def run_survivors(ctx):
    proposals = ctx.read("raw/e2/panel_frozen.json")
    results = ctx.rows["mutation_verdicts"]
    survivor_ids = {r["mutant_id"] for r in results if r["verdict"] == "survived"}
    safe = [p for p in proposals if p["function"] == "safe_divide" and not p["exclusion"]]
    source = ctx.source("safe_divide")
    suite = ctx.suite("safe_divide", "v0")
    stages = {"baseline": suite, "denominator_one": suite + DENOMINATOR,
              "exact_error_text": suite + DENOMINATOR + TEXT}
    extensions = {}
    for stage, code in stages.items():
        path = f"raw/e3/safe_divide_{stage}.py"
        ctx.save(path, code)
        baseline = ctx.run("E3", f"safe_divide-{stage}-original",
                           {"examples.py": source, "test_gen.py": code},
                           ["test_gen.py"], trace=("examples.py",))
        coverage(ctx, baseline, source, stage)
        verdicts = []
        for p in safe:
            mid = p["mutant_id"]
            if stage == "baseline":
                row = next(r for r in results if r["mutant_id"] == mid and r["condition"] == "v0")
                verdict = row["verdict"]
            else:
                run = ctx.run("E3", f"{mid}-{stage}",
                              {"examples.py": ctx.text(p["source_path"]), "test_gen.py": code},
                              ["test_gen.py"])
                verdict, reason = classify(run, baseline, "safe_divide")
                nodeid = ("test_gen.py::test_contract_denominator_one" if stage == "denominator_one"
                          else "test_gen.py::test_noncontractual_error_text")
                ctx.row("contract_cases", "E3", run, function="safe_divide", mutant_id=mid,
                        condition=stage, contractual=stage == "denominator_one",
                        nodeid=nodeid, input="(10, 1)" if stage == "denominator_one" else "(1, 0)",
                        oracle="float 10.0" if stage == "denominator_one" else "ZeroDivisionError exact division by zero",
                        case_outcome=run["cases"].get(nodeid, {}).get("call", {}).get("outcome"),
                        case_exception=run["cases"].get(nodeid, {}).get("call", {}).get("exception"),
                        verdict=verdict, reason=reason)
            verdicts.append(verdict)
            extensions[mid, stage] = verdict
        ctx.row("survivor_extension_summary", "E3", baseline, function="safe_divide", condition=stage,
                killed=verdicts.count("killed"), survived=verdicts.count("survived"),
                indeterminate=verdicts.count("indeterminate"), denominator=len(safe))
    for p in proposals:
        mid, fun = p["mutant_id"], p["function"]
        if mid not in survivor_ids or p["exclusion"]:
            continue
        diff = ctx.text(p["diff_path"])
        status, explanation = "unresolved", "survival established in at least one condition"
        if fun == "safe_divide" and extensions[mid, "denominator_one"] == "killed":
            status, explanation = "distinguished_by_contract_case", "added denominator 1 distinguishes the candidate"
        elif fun == "safe_divide" and extensions[mid, "exact_error_text"] == "killed":
            status, explanation = "contract_unspecified", "exception type specified; arguments and text unspecified"
        elif fun == "slugify" and slugify_strip_x_only(ctx.text(p["source_path"])):
            status, explanation = "proven_equivalent_under_assumptions", (
                "re.sub output contains only ASCII lowercase letters, digits and hyphens "
                "for str inputs with the original re dependency; uppercase X cannot reach strip"
            )
            differential(ctx, p)
        relevant = [r for r in results if r["mutant_id"] == mid and r["verdict"] == "survived"]
        documentation = ast.get_docstring(next(node for node in ast.parse(ctx.source(fun)).body
                                               if isinstance(node, ast.FunctionDef) and node.name == fun))
        ctx.row("survivors", "E3", p["diff_path"], function=fun, mutant_id=mid,
                status=status, reason=explanation, contract=documentation,
                surviving_conditions=[r["condition"] for r in relevant],
                observed_cases=ctx.baseline(fun, "v0")["nodeids"],
                process_paths=[r["evidence_path"] for r in relevant])


def differential(ctx, row):
    source = ctx.source("slugify")
    mutant = ctx.text(row["source_path"])
    # Stable data and test run together under the executor. The log includes every counterexample.
    suite = f'''
import itertools
import json
from original import slugify as baseline
from examples import slugify as mutant

def test_finite_differential():
    differences = []
    count = 0
    for length in range({MAX_LENGTH + 1}):
        for item in itertools.product({ALPHABET!r}, repeat=length):
            text = ''.join(item)
            a, b = baseline(text), mutant(text)
            count += 1
            if a != b:
                differences.append([text, a, b])
    print("DIFFERENTIAL " + json.dumps([count, differences]))
    assert not differences
'''
    ctx.save("raw/e3/test_slugify_differential.py", suite)
    run = ctx.run("E3", row["mutant_id"] + "-differential",
                  {"original.py": source, "examples.py": mutant, "test_diff.py": suite},
                  ["test_diff.py", "-rP"])
    import json

    report = ctx.text(run["stdout_path"])
    match = re.search(r"(?m)^DIFFERENTIAL (\[.*\])$", report)
    observed, differences = json.loads(match[1]) if match else (None, None)
    ctx.row("slugify_differential", "E3", run, function="slugify", mutant_id=row["mutant_id"],
            alphabet=ALPHABET, max_length=MAX_LENGTH, denominator=observed,
            expected_panel_size=sum(len(ALPHABET)**n for n in range(MAX_LENGTH + 1)),
            differences=len(differences) if differences is not None else None,
            counterexamples=differences)
