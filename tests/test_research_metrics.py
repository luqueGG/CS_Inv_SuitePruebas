"""Regressions from the offline metric audit."""
from research.failures import SCENARIOS, report_fields
from research.isolated import case_status, process_status
from research.mutation import slugify_strip_x_only


def test_source_only_message_from_earlier_assertion():
    text = (
        "=========== FAILURES ===========\n"
        '        assert isinstance(result, float), "type detail"\n'
        ">       assert result == expected\n"
        "E       assert 6.0 == 5.0\n"
        "=========== short test summary info ===========\n"
        "FAILED ... AssertionError: type detail\n"
    )
    fields = report_fields(text, SCENARIOS[3], None, ["type detail"])
    assert fields["visibility"] == "source_only"
    assert fields["target_message_visibility"] == "not_shown"
    assert fields["actual_visible"] and fields["expected_value_visible"]


def test_type_introspection_obtained_value_comes_from_where():
    text = (
        "=========== FAILURES ===========\n"
        '    assert isinstance(result, float), "type detail"\n'
        "E   AssertionError: type detail\n"
        "E   assert False\n"
        "E    +  where False = isinstance(4, float)\n"
    )
    fields = report_fields(text, SCENARIOS[0], "type detail")
    assert fields["visibility"] == "emitted"
    assert fields["actual_visible"]
    assert not fields["input_visible"]


def test_success_requires_executed_cases_and_consistent_xml():
    assert process_status(0, {}, [], 0)[0] != "passed"
    cases = {"test.py::test_it": {"call": {"outcome": "passed"}}}
    assert process_status(0, cases, list(cases), 0)[0] == "infra_error"
    assert process_status(0, cases, list(cases), 1)[0] == "passed"


def test_result_categories():
    assert case_status({"setup": {"outcome": "skipped", "wasxfail": False}}) == "skipped"
    assert case_status({"call": {"outcome": "skipped", "wasxfail": True}}) == "xfail"
    assert case_status({"call": {"outcome": "passed", "wasxfail": True}}) == "xpass"
    assert process_status(2, {}, [], 1)[0] == "collection_error"
    assert process_status(None, {}, [], 0)[0] == "timeout"


def test_strip_mutant_matches_character_set_not_literal_spelling():
    assert slugify_strip_x_only("def slugify(text):\n    return text.strip('XX-XX')\n")
    assert not slugify_strip_x_only("def slugify(text):\n    return text.strip('x-')\n")
