"""Compare the same per-function mutant identifiers across pilot conditions."""

from collections.abc import Mapping

from .prompting import sha256_text
from .records import RunRecord
from .runner import MutationResult


def score_panel(
    evaluations: list[tuple[RunRecord, MutationResult]],
) -> Mapping[str, list[str]]:
    """Set MS_panel only when the function's entire panel has definite outcomes."""
    completed = [(record, result.verdicts) for record, result in evaluations if result.status == "ok"]
    if not completed:
        return {}
    identities = {record.condition: sorted(verdicts) for record, verdicts in completed}
    measured = [(record, verdicts) for record, verdicts in completed if record.ms_panel is not None]
    panel = identities[measured[0][0].condition] if measured else next(iter(identities.values()))
    if measured:
        for record, _ in completed:
            if record.ms_panel is None and identities[record.condition] != panel:
                record.mutation_status = "panel_mismatch"
        completed = [(record, verdicts) for record, verdicts in completed if identities[record.condition] == panel]
    elif any(names != panel for names in identities.values()):
        for record, _ in completed:
            record.mutation_status = "panel_mismatch"
        return identities

    panel_hash = sha256_text("\n".join(panel))
    for record, verdicts in completed:
        if record.ms_panel is not None:
            continue
        record.panel_size = len(panel)
        record.panel_sha256 = panel_hash
        record.mutants_killed = sum(verdict == "killed" for verdict in verdicts.values())
        record.mutants_survived = sum(verdict in {"survived", "no tests"} for verdict in verdicts.values())
        record.mutants_other = len(panel) - record.mutants_killed - record.mutants_survived
        if record.mutants_other:
            record.mutation_status = "panel_incomplete"
        elif panel:
            record.ms_panel = round(100 * record.mutants_killed / len(panel), 2)
            record.mutation_score = record.ms_panel
    return identities
