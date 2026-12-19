"""CrossHair models for gate 7's per-prefix patch and path comparisons.

Run with::

    uv run crosshair check scripts.verify_wheresat_prefix --report_all

Gate 7 decides whether a replay range re-applies work the parent already
landed. Its three whole-range checks miss a range that inherits that work
beside its own, so a fourth clause compares every *prefix* of the range with
the landing. Two comparisons carry that clause: the exact cumulative patch
identifier of each prefix, and each prefix's per-path changes against the
changes the landing makes. The properties stated here are the contracts the
symbolic engine can refute:

1. A prefix whose cumulative patch identifier equals the landing's makes the
   gate answer against the candidate. This is the only reason the clause
   exists.
2. A range the run never scanned is *indeterminate*, never passing: a question
   not put to Git is not a negative answer (INV-5).
3. A prefix whose cumulative diff is empty — Git's ``None``, or a blank string
   after normalisation — is a genuine non-match, because the run did compare
   it and found no change. Reading it as unknown would make every range
   containing an empty commit indeterminate.
4. A prefix that makes the landing's exact before-and-after change to a path
   the landing changed fails the clause even when its patch identifier differs
   because it also carries child work. This is the mixed-work case.
5. A prefix that overlaps a landed path in any other way is *indeterminate*:
   unless it starts from the state the landing produced, the evidence cannot
   establish that the range is safe.
6. A prefix that builds on the state the landing produced, or touches only
   disjoint paths, passes once path evidence is present.
7. Missing landed or prefix path evidence is *indeterminate*, never passing.

The models call the production clause rather than restating it, so a change to
``_prefix_clause`` is exercised rather than modelled twice. Each function's
leading assertions are the domain; the final ordered postconditions are the
claim.

What these models do not establish: the patch identifiers and path states
themselves come from Git, and the scan that produces them is exercised by
``tests/unit/test_wheresat_facts.py`` against a real repository. This module
covers the clause's *decision* over the values that scan can hand it.
"""

from __future__ import annotations

import typing as typ

from git_donkey import wheresat_gates, wheresat_records

if typ.TYPE_CHECKING:
    import collections.abc as cabc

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

_PATH: typ.Final = "landed.txt"
"""The path the modelled landing changes."""

_CHILD_PATH: typ.Final = "child.txt"
"""A path the modelled landing does not change."""

_S0: typ.Final[tuple[str, str]] = ("100644", "0" * 40)
"""One possible ``(mode, blob)`` state for a path."""

_S1: typ.Final[tuple[str, str]] = ("100644", "1" * 40)
"""A second possible state, differing from ``_S0``."""

_S2: typ.Final[tuple[str, str]] = ("100644", "2" * 40)
"""A third possible state, differing from the first two."""

_S3: typ.Final[tuple[str, str]] = ("100644", "3" * 40)
"""A fourth possible state, differing from the other three."""

_STATES: typ.Final[tuple[tuple[str, str], ...]] = (_S0, _S1, _S2, _S3)
"""The bounded state domain the symbolic paths range over."""

_CHILD_CHANGE: typ.Final = wheresat_records.PathChange(before=None, after=_S0)
"""A child path addition disjoint from every modelled landed path."""

_LANDED_CHANGE: typ.Final = wheresat_records.PathChange(before=_S0, after=_S1)
"""The landing's default path change used by the path-comparison models."""


_OMIT: typ.Final = object()
"""Sentinel distinguishing ``None`` facts from a model's defaults."""


def _default_prefix_changes(
    prefixes: tuple[str | None, ...],
) -> tuple[cabc.Mapping[str, wheresat_records.PathChange], ...]:
    """Return a child-path change for each prefix that changed something."""
    return tuple(
        {} if not (identifier or "").strip() else {_CHILD_PATH: _CHILD_CHANGE}
        for identifier in prefixes
    )


def _recorded_prefix_changes(
    prefixes: tuple[str | None, ...] | None,
    prefix_changes: object,
) -> dict[str, tuple[cabc.Mapping[str, wheresat_records.PathChange], ...]]:
    """Return the per-prefix path changes recorded for the modelled range."""
    if prefixes is None or prefix_changes is None:
        return {}
    if prefix_changes is _OMIT:
        return {_RANGE: _default_prefix_changes(prefixes)}
    return {
        _RANGE: typ.cast(
            "tuple[cabc.Mapping[str, wheresat_records.PathChange], ...]",
            prefix_changes,
        )
    }


def _landing_changes(
    landed_changes: object,
) -> cabc.Mapping[str, wheresat_records.PathChange] | None:
    """Return the landing's path changes, or the modelled default."""
    if landed_changes is _OMIT:
        return {_PATH: _LANDED_CHANGE}
    return typ.cast(
        "cabc.Mapping[str, wheresat_records.PathChange] | None", landed_changes
    )


def _facts(
    prefixes: tuple[str | None, ...] | None,
    landed: str | None,
    *,
    prefix_changes: object = _OMIT,
    landed_changes: object = _OMIT,
) -> wheresat_records.GraphFacts:
    """Return facts carrying ``prefixes`` for the one modelled range.

    ``prefixes`` of ``None`` leaves the range out of the mapping entirely,
    which is how the scan records a range it did not scan: the key is absent,
    not empty. When path evidence is not supplied, each prefix is given a
    child-path change disjoint from the default landing, and an empty
    identifier is given an empty change mapping — an empty diff changes no
    path. An explicit ``None`` for either path argument records that the read
    was not made.

    Returns
    -------
    wheresat_records.GraphFacts
        Facts whose only populated fields are the prefix and path answers.
    """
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
        prefix_patches={} if prefixes is None else {_RANGE: prefixes},
        landed_changes=_landing_changes(landed_changes),
        prefix_changes=_recorded_prefix_changes(prefixes, prefix_changes),
    )


def outcome_for(
    prefixes: tuple[str | None, ...] | None,
    landed: str | None,
    *,
    prefix_changes: object = _OMIT,
    landed_changes: object = _OMIT,
) -> wheresat_gates.GateOutcome:
    """Return gate 7's prefix clause outcome for one recorded prefix list.

    Parameters
    ----------
    prefixes : tuple[str | None, ...] | None
        One cumulative patch identifier per prefix, or ``None`` when the range
        was never scanned. An explicit ``None`` inside the tuple models a
        scanned prefix with no identifier.
    landed : str | None
        The landing's cumulative patch identifier, or ``None`` when the run
        resolved no landing.
    prefix_changes : object, optional
        Per-prefix path changes. The default ``_OMIT`` uses a disjoint
        child-path change for every non-empty prefix; explicit ``None`` models
        path evidence that was not read, which is indeterminate rather than a
        default. A tuple must align with ``prefixes``.
    landed_changes : object, optional
        The landing's path changes. The default ``_OMIT`` uses the modelled
        landing change; explicit ``None`` models path evidence that was not
        read and is indeterminate.

    Returns
    -------
    wheresat_gates.GateOutcome
        The clause's decision, which is the value the gate reports when the
        other three clauses pass.
    """
    facts = _facts(
        prefixes,
        landed,
        prefix_changes=prefix_changes,
        landed_changes=landed_changes,
    )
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
        The empty-diff identifier a prefix carries: ``None`` or whitespace.
    fill : str
        Identifier every other prefix carries, which must not equal ``_LANDED``.

    """
    # Tuples rather than set literals: a membership test against a literal set
    # sends the symbolic engine down a path it cannot close within any budget
    # that leaves the other models tractable, and the domain is this small.
    assert empty is None or empty in ("", " "), (  # ruff: ignore[literal-membership]
        "the empty-diff identifier is None or whitespace"
    )
    assert not (empty or "").strip(), "the empty-diff identifier carries no text"
    assert fill in (_OTHER, ""), "the fill is a modelled identifier"  # ruff: ignore[literal-membership]
    assert fill.strip() != _LANDED, "the fill does not normalise to the landed patch"
    actual = outcome_for((empty, fill), _LANDED)
    assert actual is wheresat_gates.GateOutcome.PASSED, (
        f"an empty-diff prefix is a non-match, got {actual}"
    )


def _state(index: int) -> tuple[str, str]:
    """Return the modelled state at ``index``, bounded to the finite domain."""
    assert 0 <= index < len(_STATES), "index is one of the modelled states"
    return _STATES[index]


def a_reapplied_path_change_fails(
    before_index: int,
    after_index: int,
    prefix_other: str,
) -> None:
    """Fail a prefix that makes the landing's exact change to a path.

    The prefix's patch identifier is deliberately not the landing's, which is
    the mixed-work shape: the identifier misses the landing while the path
    change does not.

    Parameters
    ----------
    before_index : int
        Index of the path's state before the landing.
    after_index : int
        Index of its state after the landing, differing from before.
    prefix_other : str
        The prefix's patch identifier, which must not equal ``_LANDED``.

    """
    assert 0 <= before_index < len(_STATES), "before is a modelled state"
    assert 0 <= after_index < len(_STATES), "after is a modelled state"
    assert before_index != after_index, "the landing changes the path"
    assert prefix_other in (_OTHER, ""), "the prefix identifier is modelled"  # ruff: ignore[literal-membership]
    assert prefix_other.strip() != _LANDED, "the prefix identifier differs"
    landing = {
        _PATH: wheresat_records.PathChange(
            before=_STATES[before_index], after=_STATES[after_index]
        )
    }
    prefix = {_PATH: landing[_PATH], _CHILD_PATH: _CHILD_CHANGE}
    actual = outcome_for(
        (prefix_other,), _LANDED, prefix_changes=(prefix,), landed_changes=landing
    )
    assert actual is wheresat_gates.GateOutcome.FAILED, (
        f"a re-applied path change must fail, got {actual}"
    )


def a_prefix_building_on_the_landed_state_passes(
    after_index: int,
) -> None:
    """Pass a prefix whose path change starts from the landed after-state.

    Parameters
    ----------
    after_index : int
        Index of the path's state after the prefix, differing from the landed
        after-state.

    """
    assert 0 <= after_index < len(_STATES), "after is a modelled state"
    assert _STATES[after_index] != _LANDED_CHANGE.after, (
        "a reported path change has different before and after states"
    )
    landing = {_PATH: _LANDED_CHANGE}
    prefix = {
        _PATH: wheresat_records.PathChange(
            before=_LANDED_CHANGE.after, after=_STATES[after_index]
        ),
        _CHILD_PATH: _CHILD_CHANGE,
    }
    actual = outcome_for(
        (_OTHER,), _LANDED, prefix_changes=(prefix,), landed_changes=landing
    )
    assert actual is wheresat_gates.GateOutcome.PASSED, (
        f"a prefix building on the landed state must pass, got {actual}"
    )


def a_prefix_overlap_that_is_not_the_same_change_is_indeterminate(
    before_index: int,
    after_index: int,
) -> None:
    """Leave an overlap that neither re-applies nor builds on the landing open.

    Parameters
    ----------
    before_index : int
        Index of the path's state before the prefix's change.
    after_index : int
        Index of its state after the prefix's change. It must differ from
        ``before_index`` and must not make the modelled landing's exact change
        or start from its after-state.
    """
    assert 0 <= before_index < len(_STATES), "before is a modelled state"
    assert 0 <= after_index < len(_STATES), "after is a modelled state"
    assert before_index != after_index, "a reported path change changes the state"
    assert not (before_index == 0 and after_index == 1), (
        "the prefix does not make the landing's exact change"
    )
    assert before_index != 1, "the prefix does not build on the landing"
    before = _STATES[before_index]
    after = _STATES[after_index]
    landing = {_PATH: _LANDED_CHANGE}
    prefix = {
        _PATH: wheresat_records.PathChange(before=before, after=after),
        _CHILD_PATH: _CHILD_CHANGE,
    }
    actual = outcome_for(
        (_OTHER,), _LANDED, prefix_changes=(prefix,), landed_changes=landing
    )
    assert actual is wheresat_gates.GateOutcome.INDETERMINATE, (
        f"an ambiguous overlap must be indeterminate, got {actual}"
    )


def a_disjoint_prefix_passes(fill: str) -> None:
    """Pass a prefix touching only paths the landing did not change.

    Parameters
    ----------
    fill : str
        Identifier the prefix carries. It is one of the modelled identifiers
        and must not normalise to ``_LANDED``.
    """
    assert fill in (_OTHER, ""), "the prefix identifier is modelled"  # ruff: ignore[literal-membership]
    assert fill.strip() != _LANDED, "the prefix identifier differs"
    actual = outcome_for((fill,), _LANDED)
    assert actual is wheresat_gates.GateOutcome.PASSED, (
        f"a disjoint prefix must pass, got {actual}"
    )


def missing_path_evidence_is_indeterminate(missing: int) -> None:
    """Report any missing path evidence as indeterminate, never passing.

    Parameters
    ----------
    missing : int
        ``0`` when the landing's path changes were not read, or ``1`` when the
        prefix's path changes were not read.
    """
    assert missing in (0, 1), "the missing read is one of the two path reads"  # ruff: ignore[literal-membership]
    if missing == 0:
        actual = outcome_for((_OTHER,), _LANDED, landed_changes=None)
        assert actual is wheresat_gates.GateOutcome.INDETERMINATE, (
            f"missing landed path evidence must be indeterminate, got {actual}"
        )
    else:
        actual = outcome_for((_OTHER,), _LANDED, prefix_changes=None)
        assert actual is wheresat_gates.GateOutcome.INDETERMINATE, (
            f"missing prefix path evidence must be indeterminate, got {actual}"
        )
