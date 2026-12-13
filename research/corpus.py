"""Recovery, structural verification and conservative case matching."""
import ast
from collections import Counter, defaultdict
from copy import deepcopy
import csv
import json
import re

from ar_pilot.detector import _collect_test_functions, _test_asserts, analyze_source
from .isolated import case_status, sha

CONDITIONS = ("v0", "control", "D", "DS")
FUNCTIONS = ("normalize_whitespace", "is_palindrome", "clamp", "discount", "median",
             "slugify", "parse_int_list", "safe_divide")
EVIDENCE = "artifacts/pilot_codex_run"


def jsonlines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_defs(code):
    return _collect_test_functions(ast.parse(code))


def verify_messages(original, revised, condition):
    old = ast.parse(original)
    new = ast.parse(revised)
    inserted, reasons = [], []
    before = _collect_test_functions(old)
    after = _collect_test_functions(new)
    for f, g in zip(before, after):
        a, b = _test_asserts(f), _test_asserts(g)
        unlabeled = sum(node.msg is None for node in a)
        target = (unlabeled - (condition == "D")) if unlabeled >= 2 else 0
        observed = 0
        for x, y in zip(a, b):
            if (unlabeled >= 2 and x.msg is None and isinstance(y.msg, ast.Constant)
                    and isinstance(y.msg.value, str) and y.msg.value.strip()):
                inserted.append(dict(test_id=f.name, line=y.lineno, ordinal=a.index(x) + 1,
                                     predicate=ast.unparse(x.test), text=y.msg.value))
                y.msg = None
                observed += 1
        if observed != target:
            reasons.append(f"{f.name}: {observed} additions, expected {target}")
    if ast.dump(old) != ast.dump(new):
        reasons.append("module AST differs after reverting authorized additions")
    return reasons, inserted


def expanded(function):
    """Freeze literal parameter rows, preserving AST and Python types."""
    if not function.decorator_list:
        return [{}]
    dec, = function.decorator_list
    if not isinstance(dec, ast.Call) or ast.unparse(dec.func) != "pytest.mark.parametrize":
        raise ValueError("unsupported decorator")
    names = ast.literal_eval(dec.args[0])
    if isinstance(names, str):
        names = [name.strip() for name in names.split(",")]
    rows = []
    for row in dec.args[1].elts:
        if isinstance(row, ast.Call) and ast.unparse(row.func) == "pytest.param":
            values = row.args
            if any(k.arg != "id" for k in row.keywords):
                raise ValueError("non-display pytest.param option")
        else:
            values = [row] if len(names) == 1 else row.elts
        rows.append(dict(zip(names, values, strict=True)))
    return rows


def signatures(code, record):
    groups = defaultdict(list)
    for nodeid in record["nodeids"]:
        groups[nodeid.split("::")[-1].split("[")[0]].append(nodeid)
    signatures_by_node = {}

    class Substitute(ast.NodeTransformer):
        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Load):
                return deepcopy(names.get(node.id, node))
            return node

    for test in test_defs(code):
        for params, nodeid in zip(expanded(test), groups[test.name], strict=True):
            names = dict(params)
            normalized = []
            for stmt in deepcopy(test.body):
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    value = Substitute().visit(stmt.value)
                    try:
                        ast.literal_eval(value)
                    except (ValueError, TypeError):
                        slot = f"result_{len(normalized)}"
                        names[stmt.targets[0].id] = ast.Name(id=slot, ctx=ast.Load())
                        normalized.append(ast.Assign(targets=[ast.Name(id=slot, ctx=ast.Store())],
                                                     value=value))
                    else:
                        names[stmt.targets[0].id] = value
                else:
                    normalized.append(Substitute().visit(stmt))
            signatures_by_node[nodeid] = [ast.dump(node) for node in normalized]
    return signatures_by_node


def baseline(ctx):
    history = ctx.history
    provenance = []
    mapping = []
    historical = list(csv.DictReader((history / "runs.csv").open()))
    historic_panels = {p.stem: json.loads(p.read_text()) for p in (history / "panels").glob("*.json")}
    generations = {(r["function_id"], r["condition"]): r for r in jsonlines(history / "generations.jsonl")}
    attempts = jsonlines(history / "codex_attempts.jsonl")
    historical_baseline = {}
    for fun in FUNCTIONS:
        for condition in CONDITIONS:
            item = generations[fun, condition]
            exec_path = history / "exec" / item["id"]
            gen = item["extracted_code"]
            source = (exec_path / "examples.py").read_bytes()
            suite = (exec_path / "test_gen.py").read_bytes()
            prompt = item["prompt"]
            previous = generations[fun, "v0"]
            block = re.search(r"Original (?:suite|tests) \(v0\):\n```python\n(.*?)\n```", prompt, re.S)
            parent_match = (block is not None and block[1] == previous["extracted_code"]
                            and item["parent_id"] == previous["id"]) if condition != "v0" else None
            event_path = history / "codex_events" / f'{item["request_id"]}.jsonl'
            events = jsonlines(event_path) if event_path.exists() else []
            types = Counter(e.get("item", {}).get("type", e["type"]) for e in events)
            observed_tools = sum(types[k] for k in ("command_execution", "mcp_tool_call", "file_change",
                                                    "web_search", "tool_call"))
            message_match = any(e.get("item", {}).get("type") == "agent_message"
                                and e["item"].get("text") == item["raw_response"] for e in events)
            historical_row = next(t for t in historical if t["run_id"] == item["id"])
            stem = f"{fun}/{condition}"
            for name, contents in (("examples.py", source), ("test_gen.py", suite), ("prompt.txt", prompt)):
                ctx.save(f"raw/corpus/{stem}/{name}", contents)
            source_match = sha(source) == historical_row["source_sha256"]
            suite_match = sha(suite) == sha(gen) == item["test_sha256"]
            if not source_match or not suite_match:
                raise ValueError(f"source or suite mismatch: {stem}")
            provenance.append(dict(function=fun, condition=condition, classification="recovered",
                original_id=item["id"], parent_id=item["parent_id"], v0_prompt_exact=parent_match,
                prompt_hash_match=sha(prompt) == item["prompt_sha256"],
                prompt_sha256=sha(prompt), suite_sha256=sha(suite), source_sha256=sha(source),
                raw_response_matches_event=message_match, requested_model=item["model"],
                reported_model=item["reported_model"], historical_cli_version=None,
                requested_effort=item["provider_metadata"].get("reasoning_effort"),
                requested_timeout_s=ctx.history_manifest["llm"]["timeout"],
                attempts_started=sum(t["request_id"] == item["request_id"] and t["event"] == "started"
                                     for t in attempts),
                observed_tool_events=observed_tools, event_types=dict(types),
                original_paths=[f"{EVIDENCE}/exec/{item['id']}/{name}" for name in ("test_gen.py", "examples.py")],
                events_path=f"{EVIDENCE}/codex_events/{event_path.name}",
                events_sha256=sha(event_path.read_bytes()) if events else None,
                sanitized_copy=f"raw/corpus/{stem}"))
            record = ctx.run("E0", f"{fun}-{condition}", {"examples.py": source, "test_gen.py": suite},
                             ["test_gen.py"], metadata=dict(function=fun, condition=condition))
            historical_baseline[fun, condition] = record
            report = analyze_source(gen)
            counts = Counter(case_status(case) for case in record["cases"].values())
            ctx.row("baseline", "E0", record, function=fun, condition=condition,
                    definitions=len(report.tests), asserts=report.ar_total_asserts,
                    unlabeled=report.ar_unlabeled_asserts, alerts=report.ar_flagged_tests,
                    no_ast_assert=sum(t.total_asserts == 0 for t in report.tests),
                    collected=len(record["nodeids"]), passed=counts["passed"], failed=counts["failed"],
                    skipped=counts["skipped"], xfail=counts["xfail"], xpass=counts["xpass"])
            for node, test in zip(test_defs(gen), report.tests):
                raises = any(isinstance(n, ast.Call) and ast.unparse(n.func) == "pytest.raises"
                             for n in ast.walk(node))
                ctx.row("ar_by_test", "E0", f"raw/corpus/{stem}/test_gen.py",
                        function=fun, condition=condition, test_id=test.name, line=test.lineno,
                        asserts=test.total_asserts, unlabeled=test.unlabeled_asserts,
                        alert=test.ar_candidate, assert_lines=test.asserts, uses_pytest_raises=raises,
                        parse_status=report.status)
            if condition in ("D", "DS"):
                reasons, insertions = verify_messages(previous["extracted_code"], gen, condition)
                ctx.row("ast_adherence", "E0", f"raw/corpus/{stem}/test_gen.py", function=fun,
                        condition=condition, status="different" if reasons else "adherent",
                        additions=len(insertions), effective=bool(insertions), reasons=reasons)
                for insertion in insertions:
                    definition = next(t for t in test_defs(gen) if t.name == insertion["test_id"])
                    insertion["parameters"] = [
                        {k: ast.unparse(v) for k, v in row.items()} for row in expanded(definition)]
                    ctx.row("message_inventory", "E1", f"raw/corpus/{stem}/test_gen.py",
                            function=fun, condition=condition, classification="historical",
                            **insertion)
            if condition != "v0" and historical_row["mutation_status"] == "ok":
                panel = historic_panels[historical_row["pair_id"]]
                log = exec_path / "mutmut-results.log"
                ctx.row("historical_mutation", "E0", f"{EVIDENCE}/exec/{item['id']}/{log.name}",
                        function=fun, condition=condition, classification="historical",
                        killed=int(historical_row["mutants_killed"]), survived=int(historical_row["mutants_survived"]),
                        panel_size=int(historical_row["panel_size"]), ids=panel["identities"][condition],
                        panel_sha256=historical_row["panel_sha256"])
        old = signatures(ctx.suite(fun, "v0"), historical_baseline[fun, "v0"])
        new = signatures(ctx.suite(fun, "control"), historical_baseline[fun, "control"])
        old_groups, new_groups = defaultdict(list), defaultdict(list)
        for signatures_, groups in ((old, old_groups), (new, new_groups)):
            for nodeid, signed in signatures_.items():
                groups[tuple(signed)].append(nodeid)
        for nodeid, signed in old.items():
            candidates = new_groups[tuple(signed)]
            paired = len(old_groups[tuple(signed)]) == len(candidates) == 1
            row = dict(function=fun, nodeid=nodeid, normalized_oracle=signed,
                       control_nodeid=candidates[0] if paired else None, candidates=candidates,
                       status="matched" if paired else "ambiguous" if candidates else "unmatched")
            mapping.append(row)
            ctx.row("case_mapping", "E0", f"raw/corpus/{fun}/control/test_gen.py", **row)
        for nodeid, signed in new.items():
            if tuple(signed) not in old_groups:
                ctx.row("case_mapping", "E0", f"raw/corpus/{fun}/control/test_gen.py",
                        function=fun, control_nodeid=nodeid, normalized_oracle=signed,
                        status="control_only")
    ctx.json("provenance.json", dict(corpus_id=ctx.corpus_id, historical_manifest=ctx.history_manifest,
                                   generations=provenance))
