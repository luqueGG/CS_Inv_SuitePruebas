import json
from pathlib import Path

import pytest

from ar_pilot.examples import get_function, list_functions


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("normalize_whitespace", ("  a\tb\nc ",), "a b c"),
        ("normalize_whitespace", ("\t \n",), ""),
        ("is_palindrome", ("A man, a plan, a canal: Panama",), True),
        ("is_palindrome", ("race a car",), False),
        ("clamp", (-1, 0, 10), 0),
        ("clamp", (5, 0, 10), 5),
        ("clamp", (11, 0, 10), 10),
        ("discount", (19.99, 15), 16.99),
        ("discount", (50, 0), 50),
        ("discount", (50, 100), 0),
        ("median", ([9, 1, 3],), 3),
        ("median", ([4, 1, 3, 2],), 2.5),
        ("slugify", ("  Hello, WORLD! 42 ",), "hello-world-42"),
        ("slugify", ("!!",), ""),
        ("parse_int_list", ("1, , -2, +3,,",), [1, -2, 3]),
        ("parse_int_list", (" , ",), []),
        ("safe_divide", (5, 2), 2.5),
        ("safe_divide", (-9, 3), -3),
    ],
)
def test_examples(name, args, expected):
    assert get_function(name)(*args) == expected


@pytest.mark.parametrize(
    ("name", "args", "error"),
    [
        ("clamp", (5, 10, 0), ValueError),
        ("discount", (-1, 10), ValueError),
        ("discount", (10, -1), ValueError),
        ("discount", (10, 101), ValueError),
        ("median", ([],), ValueError),
        ("parse_int_list", ("1,two",), ValueError),
        ("safe_divide", (1, 0), ZeroDivisionError),
    ],
)
def test_examples_invalid_input(name, args, error):
    with pytest.raises(error):
        get_function(name)(*args)


def test_list_functions_matches_pilot_config():
    config = Path(__file__).resolve().parents[1] / "configs" / "pilot.json"
    assert list_functions() == json.loads(config.read_text())["functions"]
