"""CrossHair models for gate 7's per-prefix patch comparison.

Run with::

    uv run crosshair check scripts.verify_wheresat_prefix --report_all

Gate 7 decides whether a replay range re-applies work the parent already
landed. Its three whole-range checks miss a range that inherits that work
beside its own, so a fourth clause compares each *prefix* of the range with the
landed patch. Three properties of that clause carry the safety of the answer,
and each is stated here as a contract the symbolic engine can refute:

1. A prefix that applies the landed patch makes the gate answer against the
   candidate. This is the only reason the clause exists.
2. A range the run never scanned is *indeterminate*, never passing: a question
   not put to Git is not a negative answer (INV-5).
3. A prefix whose diff holds no hunks — Git's ``None``, or a blank string after
   normalisation — is a genuine non-match, because the run did compare it and
   found no patch. Reading it as unknown would make every range containing an
   empty commit indeterminate.

The models call the production clause rather than restating it, so a change to
``_prefix_clause`` is exercised rather than modelled twice. Each function's
leading assertions are the domain; the final ordered postconditions are the
claim.

What these models do not establish: the patch identifiers themselves come from
Git, and the scan that produces them is exercised by
``tests/unit/test_wheresat_facts.py`` against a real repository. This module
covers the clause's *decision* over the values that scan can hand it.
"""

from __future__ import annotations

import typing as typ

from git_donkey import wheresat_gates, wheresat_records

_LANDED: typ.Final = "landed-patch"
"""The landed patch identifier every model compares against."""

_OTHER: typ.Final = "other-patch"
"""A patch identifier that is not the landed one."""

_RANGE: typ.Final = "base..tip"
"""The one range key these models record prefixes under."""

_MAX_PREFIXES: typ.Final = 4
"""The longest prefix tuple the models explore.

Gate 7's prefix list is one entry per commit in the range, and a range is only
scanned while it is no longer than the run's ``--heuristic-window``. Four keeps
the symbolic search inside its budget while still distinguishing "the match is
first", "the match is last" and "there is no match", which are the orderings
the clause's ``next()`` can get wrong.
"""


def _facts(
    prefixes: tuple[str | None, ...] | None,
    landed: str | None,
) -> wheresat_records.GraphFacts:
    """Return facts carrying ``prefixes`` for the one modelled range.

    ``None`` leaves the range out of the mapping entirely, which is how the
    scan records a range it did not scan: the key is absent, not empty.

    Returns
    -------
    wheresat_records.GraphFacts
        Facts whose only populated field is the range's prefix list.
    """
    recorded = {} if prefixes is None else {_RANGE: prefixes}
    return wheresat_records.GraphFacts(
        parent_head=None,
        landed=None,
        ancestry={},
        range_contents={},
        range_minus_parent={},
        landed_twins={},
        child_history=wheresat_records.CommitRange(()),
        cumulative_patch={},
        landed_patch=landed,
        record_recorded_from=None,
        prefix_patches=recorded,
    )


def outcome_for(
    prefixes: tuple[str | None, ...] | None,
    landed: str | None,
) -> wheresat_gates.GateOutcome:
    """Return gate 7's prefix clause outcome for one recorded prefix list.

    Returns
    -------
    wheresat_gates.GateOutcome
        The clause's decision, which is the value the gate reports when the
        other three clauses pass.
    """
    facts = _facts(prefixes, landed)
    return wheresat_gates._prefix_clause("base", "tip", facts).outcome


def a_matching_prefix_fails(
    distance: int,
    fill: str,
) -> None:
    """Refuse the boundary when a prefix applies the landed patch.

    Parameters
    ----------
    distance : int
        Zero-based index of the prefix that applies the landed patch.
    fill : str
        Identifier every other prefix carries, which must not equal ``_LANDED``.

    """
    assert 0 <= distance <= _MAX_PREFIXES - 1, "the match index is in range"
    # The domain: the fill is one of the modelled identifiers, and does not
    # normalise to the landed one — the clause compares after stripping, so a
    # fill differing only by whitespace would match.
    assert fill in {_OTHER, ""}, "the fill is one of the modelled identifiers"
    assert fill.strip() != _LANDED, "the fill does not normalise to the landed patch"
    prefixes: list[str | None] = [fill] * distance + [_LANDED]
    actual = outcome_for(tuple(prefixes), _LANDED)
    assert actual is wheresat_gates.GateOutcome.FAILED, (
        f"a match at index {distance} must fail, got {actual}"
    )


def an_unscanned_range_is_indeterminate(landed: str | None) -> None:
    """Report an unscanned range as indeterminate, never as passing.

    Parameters
    ----------
    landed : str | None
        The landed identifier, or ``None`` when the run resolved no landing.

    """
    # The domain: the landed identifier is one of the modelled values, or
    # absent. Anything else is a string the model would have to reason about
    # symbolically for no gain, because the clause only compares equality.
    assert landed is None or landed in {_LANDED, _OTHER}, (
        "the landed identifier is one of the modelled values, or absent"
    )
    actual = outcome_for(None, landed)
    assert actual is wheresat_gates.GateOutcome.INDETERMINATE, (
        f"an unscanned range must be indeterminate, got {actual}"
    )


def an_empty_identifier_is_a_non_match(
    empty: str | None,
    fill: str,
) -> None:
    """Treat ``None`` and blank identifiers as compared and not matching.

    Parameters
    ----------
    empty : str | None
        The no-hunk identifier a prefix carries: ``None`` or whitespace.
    fill : str
        Identifier every other prefix carries, which must not equal ``_LANDED``.

    """
    # Tuples rather than set literals: a membership test against a literal set
    # sends the symbolic engine down a path it cannot close within any budget
    # that leaves the other models tractable, and the domain is this small.
    assert empty is None or empty in ("", " "), (  # ruff: ignore[literal-membership]
        "the no-hunk identifier is None or whitespace"
    )
    assert not (empty or "").strip(), "the no-hunk identifier carries no text"
    assert fill in (_OTHER, ""), "the fill is a modelled identifier"  # ruff: ignore[literal-membership]
    assert fill.strip() != _LANDED, "the fill does not normalise to the landed patch"
    actual = outcome_for((empty, fill), _LANDED)
    assert actual is wheresat_gates.GateOutcome.PASSED, (
        f"a no-hunk prefix is a non-match, got {actual}"
    )
