"""Unit tests for the shared stack record's domain model and pure decisions.

Three commands read and write one record, so the decisions have to be decided
once and stay pure. These tests pin the typed record results, the
reconciliation of decoded fields against the anchor ref, and the decision that
says whether a branch created from a base is stacked at all. Everything here is
pure — no repository, no Git, no filesystem, and no configuration-key strings.
The Git adapter that decodes a stored section into these fields is covered by
``tests/unit/test_stack_record_git.py``; the store that puts the decisions on
disk is covered by the ``stack_store`` suites; the lifecycle they compose into
is in ``tests/integration/test_stack_record_lifecycle.py``.
"""

from __future__ import annotations

import dataclasses

import pytest

from git_donkey import stack_records

_SEED = "0" * 40
_OTHER = "1" * 40
_PARENT = stack_records.StackParent(branch="parent", pull_request=None)
_COMPLETE_FIELDS = stack_records.RecordFields(
    is_present=True,
    parent=_PARENT,
    base=_SEED,
    recorded_from=_OTHER,
    evidence="stack-record-birth",
)


def _fields(**overrides: object) -> stack_records.RecordFields:
    """Return complete typed fields with the named fields overridden."""
    return dataclasses.replace(_COMPLETE_FIELDS, **overrides)


def test_a_branch_with_neither_artefact_has_no_record() -> None:
    """Most branches are not stacked, so absence is ordinary rather than an error."""
    result = stack_records.reconcile(
        "plain", stack_records.RecordFields(), None, branch_exists=True
    )

    assert result == stack_records.RecordAbsent(), (
        "neither configuration nor anchor is the absent state"
    )


def test_configuration_without_an_anchor_is_still_a_record() -> None:
    """Config is authoritative for values, so a lost anchor loses reachability only."""
    result = stack_records.reconcile("child", _fields(), None, branch_exists=True)

    assert isinstance(result, stack_records.StackRecord), (
        "an absent anchor is a boundary at risk, not a malformed record"
    )
    assert result.base == _SEED, "the fields still name the boundary"


def test_an_anchor_agreeing_with_the_fields_is_a_record() -> None:
    """The ordinary live record: both artefacts present and consistent."""
    result = stack_records.reconcile("child", _fields(), _SEED, branch_exists=True)

    assert isinstance(result, stack_records.StackRecord), (
        "agreeing artefacts reconcile to a usable record"
    )
    assert result.branch == "child", "the record names the branch it was read for"
    assert result.parent == _PARENT, (
        "a terminal parent names a branch and no pull request"
    )
    assert result.recorded_from == _OTHER, "the observed child tip is preserved"
    assert result.evidence == "stack-record-birth", "the evidence kind is preserved"


def test_an_anchor_disagreeing_with_the_fields_is_malformed() -> None:
    """Two artefacts that disagree are reported, never resolved by preferring one."""
    result = stack_records.reconcile("child", _fields(), _OTHER, branch_exists=True)

    assert isinstance(result, stack_records.RecordMalformed), (
        "a disagreement is malformed rather than a coin toss"
    )
    assert _SEED in result.reason or _OTHER in result.reason, (
        "the reason names the values that disagreed"
    )


def test_an_anchor_disagreeing_only_in_letter_case_is_the_same_object() -> None:
    """An uppercase full ID names the object Git reports in lower case.

    The record parser accepts an uppercase object ID, and the stored form
    keeps the spelling it was given, so a boundary written that way is read
    back against an anchor Git reports in lower case. Two spellings of one
    object are not a disagreement, so they reconcile to the record.
    """
    lower = "abcdef0123456789" * 2 + "abcdef01"

    result = stack_records.reconcile(
        "child", _fields(base=lower.upper()), lower, branch_exists=True
    )

    assert isinstance(result, stack_records.StackRecord), (
        "an ID differing only by letter case names the same object"
    )
    assert result.base == lower.upper(), "the configuration's spelling is kept"


def test_an_anchor_without_fields_is_malformed() -> None:
    """`git branch -m` carries configuration and leaves the anchor behind (AXIOM-11)."""
    result = stack_records.reconcile(
        "child", stack_records.RecordFields(), _SEED, branch_exists=True
    )

    assert isinstance(result, stack_records.RecordMalformed), (
        "an anchor alone is a half-record, not a record"
    )


@pytest.mark.parametrize(
    "fields",
    [
        _fields(parent=None),
        _fields(parent=None, unreadable_parent="v2:branch:parent"),
        _fields(base="abc1234"),
        _fields(base=""),
        _fields(recorded_from="not-an-object-id"),
        _fields(evidence=""),
        _fields(
            is_present=True,
            parent=None,
            base=None,
            recorded_from=None,
            evidence=None,
        ),
    ],
    ids=[
        "missing-parent",
        "unreadable-parent",
        "short-id",
        "empty-base",
        "bad-tip",
        "empty-kind",
        "no-values",
    ],
)
def test_an_incomplete_or_unparsable_record_is_malformed(
    fields: stack_records.RecordFields,
) -> None:
    """A half-written record must be reported rather than read as no record."""
    result = stack_records.reconcile("child", fields, _SEED, branch_exists=True)

    assert isinstance(result, stack_records.RecordMalformed), (
        "a field that does not parse is malformed"
    )


def test_unreadable_parent_is_named_in_the_malformed_reason() -> None:
    """The reason names the value that failed, so a person can correct it."""
    result = stack_records.reconcile(
        "child",
        _fields(parent=None, unreadable_parent="v2:branch:parent"),
        _SEED,
        branch_exists=True,
    )

    assert isinstance(result, stack_records.RecordMalformed), (
        "an unreadable parent is malformed"
    )
    assert "v2:branch:parent" in result.reason, (
        "the reason names the unreadable parent text"
    )


def test_a_record_whose_branch_is_gone_is_orphaned() -> None:
    """A record outliving its branch is reported and never used as evidence."""
    result = stack_records.reconcile("deleted", _fields(), _SEED, branch_exists=False)

    assert isinstance(result, stack_records.RecordOrphaned), (
        "no branch means no record to use, whatever the artefacts say"
    )
    assert result.branch == "deleted", "the orphan names the branch that is gone"


def test_an_empty_section_without_an_anchor_is_absent_even_when_branch_is_gone() -> (
    None
):
    """A gone branch with no artefacts is ordinary absence, not an orphan."""
    result = stack_records.reconcile(
        "deleted", stack_records.RecordFields(), None, branch_exists=False
    )

    assert result == stack_records.RecordAbsent(), (
        "nothing was ever recorded for the branch, so there is nothing to orphan"
    )


@pytest.mark.parametrize(
    ("base_ref", "base_commit", "expected"),
    [
        ("main", "a", False),
        ("refs/heads/main", "a", False),
        ("origin/main", "a", False),
        ("refs/remotes/origin/main", "a", False),
        ("feature/parent", "a", False),
        ("feature/parent", "b", True),
        ("origin/feature-parent", "b", True),
        (_OTHER, "b", True),
        ("main", "c", False),
    ],
    ids=[
        "trunk-by-name",
        "trunk-by-full-name",
        "remote-tracking-at-trunk",
        "remote-tracking-full-at-trunk",
        "branch-at-trunk-commit",
        "branch-ahead-of-trunk",
        "remote-branch-ahead-of-trunk",
        "explicit-commit-ahead-of-trunk",
        "trunk-by-name-that-moved",
    ],
)
def test_a_branch_is_stacked_unless_its_base_resolves_to_the_trunk(
    base_ref: str, base_commit: str, *, expected: bool
) -> None:
    """INV-11's whole decision, as a table rather than a repository fixture."""
    result = stack_records.should_record(base_ref, base_commit, "main", "a")

    assert result is expected, (
        "a branch created at the trunk commit is not stacked, whatever it is called"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "owner/repository#123",
            stack_records.PullRequestIdentity(
                repository="owner/repository", number=123
            ),
        ),
        (
            "owner/repository#001",
            stack_records.PullRequestIdentity(repository="owner/repository", number=1),
        ),
    ],
    ids=["number", "leading-zero"],
)
def test_a_pull_request_identity_parses_and_renders(
    text: str, expected: stack_records.PullRequestIdentity
) -> None:
    """A name and a number round-trip through the one spelling every report uses."""
    parsed = stack_records.parse_pull_request_identity(text)
    assert parsed == expected, "the identity parses to the repository and number"
    assert (
        stack_records.identity_text(parsed) == f"owner/repository#{expected.number}"
    ), "the rendered identity is owner/repository#number"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "owner/repository",
        "owner#123",
        "owner/repository#abc",
        "owner/repository#123#456",
        "owner/repository#0",
        "owner/repository#²",
        "owner/repository#٣",
        "owner/repository#" + "9" * 4301,
    ],
    ids=[
        "empty",
        "no-number",
        "no-owner",
        "non-numeric-number",
        "two-numbers",
        "zero-number",
        "superscript-number",
        "arabic-indic-number",
        "number-beyond-the-int-conversion-limit",
    ],
)
def test_an_unparsable_pull_request_identity_is_rejected(text: str) -> None:
    """An unrecognized identity must not be read as some nearby valid one."""
    assert stack_records.parse_pull_request_identity(text) is None, (
        "an identity outside the grammar is rejected rather than guessed"
    )


def test_an_object_id_is_a_full_hexadecimal_id() -> None:
    """A full ID is 40 or 64 hex characters; an abbreviation is not one."""
    assert stack_records.is_object_id(_SEED), "a 40-character hex ID is an object ID"
    assert stack_records.is_object_id("a" * 64), "a 64-character hex ID is an object ID"
    assert not stack_records.is_object_id("abc1234"), "an abbreviation is not an ID"
    assert not stack_records.is_object_id("g" * 40), "a non-hex value is not an ID"


def test_an_abbreviated_refresh_target_is_malformed() -> None:
    """A stored target cannot depend on the current object database."""
    fields = _fields(evidence=f"{stack_records.EVIDENCE_REFRESHED}@abcd")
    result = stack_records.reconcile("child", fields, _SEED, branch_exists=True)
    assert isinstance(result, stack_records.RecordMalformed), result


@pytest.mark.parametrize(
    ("kind", "target"),
    [(stack_records.EVIDENCE_REFRESHED, _OTHER), ("legacy-evidence", None)],
)
def test_refresh_evidence_codec_round_trips(kind: str, target: str | None) -> None:
    """Storage encoding and the shared parser retain the complete evidence."""
    fields = _fields(evidence=stack_records.encode_refresh_evidence(kind, target))
    record = stack_records.reconcile("child", fields, _SEED, branch_exists=True)
    assert isinstance(record, stack_records.StackRecord), record
    assert (record.evidence, record.recorded_target) == (kind, target), record


@pytest.mark.parametrize(
    "observed", ["", "broken", "2026-09-01T10:00:00", "2026-09-01T10:00:00+01:00"]
)
def test_refresh_time_requires_aware_utc(observed: str) -> None:
    """Malformed and local clock values cannot become chronology evidence."""
    encoded = stack_records.encode_refresh_evidence(
        stack_records.EVIDENCE_REFRESHED, _OTHER, observed
    )
    result = stack_records.reconcile(
        "child", _fields(evidence=encoded), _SEED, branch_exists=True
    )
    assert isinstance(result, stack_records.RecordMalformed), result


def test_refresh_observation_codec_round_trip() -> None:
    """The observation clock survives persistence together with the target."""
    observed = "2026-09-01T09:30:00+00:00"
    encoded = stack_records.encode_refresh_evidence(
        stack_records.EVIDENCE_REFRESHED, _OTHER, observed
    )
    record = stack_records.reconcile(
        "child", _fields(evidence=encoded), _SEED, branch_exists=True
    )
    assert isinstance(record, stack_records.StackRecord), record
    assert record.recorded_at == observed, record
