"""Validate AR-only revisions against the shared initial suite."""

import ast

from .detector import _collect_test_functions, _test_asserts


def revision_error(original: str, revised: str, condition: str) -> str | None:
    if condition not in {"D", "DS"}:
        raise ValueError(f"Unknown AR policy: {condition}")
    try:
        before, after = ast.parse(original), ast.parse(revised)
    except SyntaxError as exc:
        return f"Invalid Python at line {exc.lineno}: {exc.msg}"

    before_tests = _collect_test_functions(before)
    after_tests = _collect_test_functions(after)
    for old_test, new_test in zip(before_tests, after_tests):
        old_asserts = _test_asserts(old_test)
        new_asserts = _test_asserts(new_test)
        unlabeled = sum(node.msg is None for node in old_asserts)
        expected = unlabeled - (condition == "D") if unlabeled >= 2 else 0
        added = 0
        for old, new in zip(old_asserts, new_asserts):
            if old.msg is not None or new.msg is None:
                continue
            if not isinstance(new.msg, ast.Constant) or not isinstance(new.msg.value, str) or not new.msg.value.strip():
                return f"{old_test.name}: each new message must be a nonempty string literal"
            added += 1
            new.msg = None
        if added != expected:
            return f"{old_test.name}: expected {expected} new messages, received {added}"

    if ast.dump(before) != ast.dump(after):
        return "Revision changed the AST beyond the authorized assertion messages"
    return None
