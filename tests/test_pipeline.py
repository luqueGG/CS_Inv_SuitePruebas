import json
from dataclasses import replace
from pathlib import Path

from ar_pilot.experiment import extract_code, run_function_pair
from ar_pilot.llm import LLMConfig, LLMResponse
from ar_pilot.mutations import score_panel
from ar_pilot.policies import revision_error
from ar_pilot.records import RunRecord
from ar_pilot.runner import MutationResult

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def test_extract_code_fence():
    text = "here\n```python\ndef test_x():\n    assert 1 == 1\n```\n"
    assert "def test_x" in extract_code(text)

def test_extract_code_no_fence():
    assert extract_code("def test_x(): pass") == "def test_x(): pass\n"

def test_policy_limits_changes_to_assertion_messages():
    original = """def test_flagged():
    assert f(0) == 1
    assert f(1) == 2

def test_single():
    assert f(2) == 3
"""
    d = original.replace("== 1", '== 1, "Expected one at zero"')
    ds = d.replace("== 2", '== 2, "Expected two at one"')

    assert revision_error(original, d, "D") is None
    assert revision_error(original, ds, "DS") is None
    assert revision_error(original, ds, "D")
    assert revision_error(original, d, "DS")
    assert revision_error(original, d.replace("f(1)", "f(7)"), "D")
    assert revision_error(original, d.replace('"Expected one at zero"', "f(4)"), "D")
    assert revision_error(original, d.replace("== 3", '== 3, "out of scope"'), "D")


def test_pair_uses_one_initial_suite_and_mutant_panel(tmp_path):
    original = """from examples import clamp
def test_clamp():
    assert clamp(-1, 0, 10) == 0
    assert clamp(11, 0, 10) == 10
"""
    d = original.replace("== 0", '== 0, "below lower bound"')
    ds = d.replace("== 10", '== 10, "above upper bound"')

    class Stub:
        def __init__(self):
            self.prompts = []
            self.responses = iter((original, original, d, ds))

        def complete(self, prompt):
            self.prompts.append(prompt)
            return LLMResponse(next(self.responses), {}, None, None, 0.0)

    (tmp_path / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "-q"\n')
    stub = Stub()
    rows = run_function_pair("clamp", tmp_path, stub, LLMConfig(), PROMPTS)
    generations = [json.loads(line) for line in (tmp_path / "generations.jsonl").read_text().splitlines()]

    assert [r.condition for r in rows] == ["v0", "control", "D", "DS"]
    assert [r.ar_flagged_tests for r in rows] == [1, 1, 0, 0]
    assert [r.ar_unlabeled_asserts for r in rows] == [2, 2, 1, 0]
    assert {r.pytest_status for r in rows} == {"passed"}
    assert len(generations) == len(stub.prompts) == 4
    assert {version["parent_id"] for version in generations[1:]} == {generations[0]["id"]}
    assert all(original in prompt for prompt in stub.prompts[1:])
    assert "Assertion Roulette" not in stub.prompts[1]
    assert rows[0].ms_panel is None

    revisions = rows[1:]
    assert {r.mutation_status for r in revisions} == {"ok"}
    assert len({r.panel_sha256 for r in revisions}) == 1
    assert len({r.ms_panel for r in revisions}) == 1
    for row in revisions:
        assert row.panel_size == row.mutants_killed + row.mutants_survived
        assert row.ms_panel == round(100 * row.mutants_killed / row.panel_size, 2)
    panel = json.loads(next((tmp_path / "panels").glob("*.json")).read_text())
    assert all(name.startswith("examples.x_clamp__mutmut_") for name in panel["identities"]["control"])


def test_panel_requires_definite_outcomes_and_matching_mutant_ids():
    control = RunRecord(
        run_id="sample_control", pair_id="sample", function_id="clamp", condition="control",
        stage="v1_control", model="fixture", temperature=0.2, max_tokens=2000,
        prompt_sha256=None, source_sha256="", test_sha256="", mutation_status="ok",
    )
    d = replace(control, run_id="sample_D", condition="D", stage="v1_D")
    result = MutationResult("ok", {"mutant1": "killed", "mutant2": "no tests"})
    score_panel([(control, result), (d, MutationResult("ok", {"mutant1": "killed", "mutant2": "timeout"}))])

    assert control.ms_panel == 50
    assert control.mutants_survived == 1
    assert d.ms_panel is None
    assert d.mutation_status == "panel_incomplete"

    left, right = (replace(control, ms_panel=None, mutation_score=None), replace(d))
    score_panel([(left, result), (right, MutationResult("ok", {"mutant1": "killed", "mutant3": "survived"}))])
    assert left.mutation_status == right.mutation_status == "panel_mismatch"
    assert left.ms_panel is right.ms_panel is None


def test_provider_failure_blocks_revisions(tmp_path):
    class Unavailable:
        def __init__(self):
            self.calls = 0

        def complete(self, prompt):
            self.calls += 1
            return LLMResponse("", {}, None, None, 0, "provider unavailable")

    client = Unavailable()
    rows = run_function_pair("median", tmp_path, client, LLMConfig(), PROMPTS)
    assert client.calls == 1
    assert [row.generation_status for row in rows] == ["provider_error", *["blocked_by_v0"] * 3]
    assert all(row.ar_flagged_tests is None and row.ms_panel is None for row in rows)
    assert not (tmp_path / "exec").exists()
