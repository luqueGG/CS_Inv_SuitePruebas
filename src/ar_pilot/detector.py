"""Static heuristic detector for Assertion Roulette (AST only, no execution)."""

from __future__ import annotations

import ast
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable


@dataclass
class AssertInfo:
    line: int
    has_msg: bool


@dataclass
class TestFunctionReport:
    name: str
    lineno: int
    total_asserts: int
    unlabeled_asserts: int
    labeled_asserts: int
    ar_candidate: bool
    asserts: list[AssertInfo]


@dataclass
class FileReport:
    path: str
    status: str  # ok | parse_error
    error: str | None
    tests: list[TestFunctionReport]
    ar_flagged_tests: int
    ar_unlabeled_asserts: int
    ar_total_asserts: int


def _is_test_func(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return node.name.startswith("test_")


def _collect_test_functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Collect test functions including methods inside Test* classes, excluding nested defs attribution."""
    result: list[ast.FunctionDef | ast.AsyncFunctionDef] = []

    if isinstance(tree, ast.Module):
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_test_func(node):
                result.append(node)
            elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_test_func(item):
                        result.append(item)
    return result


def _test_asserts(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.Assert]:
    """Collect assertions in a test body without entering nested functions."""
    assertions: list[ast.Assert] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return
        if isinstance(node, ast.Assert):
            assertions.append(node)
            return
        for child in ast.iter_child_nodes(node):
            walk(child)

    for statement in func.body:
        walk(statement)
    return assertions


def analyze_source(source: str, path: str = "<string>") -> FileReport:
    try:
        tree = ast.parse(source)
    except SyntaxError as e:
        return FileReport(
            path=path,
            status="parse_error",
            error=f"SyntaxError: {e.msg} at line {e.lineno}",
            tests=[],
            ar_flagged_tests=0,
            ar_unlabeled_asserts=0,
            ar_total_asserts=0,
        )
    tests: list[TestFunctionReport] = []
    for func in _collect_test_functions(tree):
        infos = [AssertInfo(line=node.lineno, has_msg=node.msg is not None) for node in _test_asserts(func)]
        total = len(infos)
        unlabeled = sum(not info.has_msg for info in infos)
        tests.append(TestFunctionReport(
            name=func.name,
            lineno=func.lineno,
            total_asserts=total,
            unlabeled_asserts=unlabeled,
            labeled_asserts=total - unlabeled,
            ar_candidate=unlabeled >= 2,
            asserts=[asdict(a) for a in infos],
        ))
    flagged = sum(1 for t in tests if t.ar_candidate)
    unl_total = sum(t.unlabeled_asserts for t in tests)
    tot_total = sum(t.total_asserts for t in tests)
    return FileReport(
        path=path,
        status="ok",
        error=None,
        tests=tests,
        ar_flagged_tests=flagged,
        ar_unlabeled_asserts=unl_total,
        ar_total_asserts=tot_total,
    )


def analyze_file(path: str | Path) -> FileReport:
    p = Path(path)
    source = p.read_text(encoding="utf-8")
    return analyze_source(source, str(p))


def analyze_files(paths: Iterable[str | Path]) -> list[FileReport]:
    return [analyze_file(p) for p in paths]


def summary(reports: list[FileReport]) -> dict:
    return {
        "files": len(reports),
        "parse_errors": sum(1 for r in reports if r.status == "parse_error"),
        "ar_flagged_tests": sum(r.ar_flagged_tests for r in reports),
        "ar_unlabeled_asserts": sum(r.ar_unlabeled_asserts for r in reports),
        "ar_total_asserts": sum(r.ar_total_asserts for r in reports),
    }
