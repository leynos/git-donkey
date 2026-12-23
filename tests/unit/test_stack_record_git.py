"""Unit tests for the Git storage vocabulary of the shared stack record.

Three commands read and write one record, so the stored form has to survive
being written today and read by a later revision. These tests pin the parts
that would otherwise diverge silently: the versioned parent values, the four
configuration keys Git hands back in lower case, the ref namespaces, the
branch-name encoding that keeps a hierarchical branch from colliding with a
same-named parent, and the rendering of a record back to configuration values.
Everything here is text in and text out — no repository, no filesystem. The
decisions the decoded values feed are covered by ``test_stack_records.py``;
the store that puts them on disk is covered by the ``stack_store`` suites.
"""

from __future__ import annotations

import dataclasses
import shutil

# Git's own ref checker is the only oracle for what Git accepts.
import subprocess  # ruff: ignore[suspicious-subprocess-import]

import pytest

from git_donkey import stack_record_git, stack_records

_SEED = "0" * 40
_OTHER = "1" * 40


def _config(**values: str) -> dict[str, str]:
    """Build a branch configuration section holding the named record keys.

    A key that names a ``RecordKey`` member is written under that key's
    configuration name, so a test asks for ``parent`` and gets the key Git
    hands back for it; any other key is written as it was given, which is how
    a section picks up a setting of its own.

    Parameters
    ----------
    **values : str
        Values to write, keyed by record key name or configuration name.

    Returns
    -------
    dict[str, str]
        The configuration section.

    """
    members = stack_record_git.RecordKey.__members__
    return {
        members[name.upper()].value if name.upper() in members else name: value
        for name, value in values.items()
    }


def _complete_config(**overrides: str) -> dict[str, str]:
    """Return a configuration section holding every record key."""
    values = {
        "parent": "v1:branch:parent",
        "base": _SEED,
        "recorded_from": _OTHER,
        "evidence": "stack-record-birth",
    }
    values.update(overrides)
    return _config(**values)


@pytest.mark.parametrize(
    ("parent", "expected"),
    [
        (
            "v1:branch:parent",
            stack_records.StackParent(branch="parent", pull_request=None),
        ),
        (
            "v1:pr:owner/repository#123",
            stack_records.StackParent(
                branch=None,
                pull_request=stack_records.PullRequestIdentity(
                    repository="owner/repository", number=123
                ),
            ),
        ),
    ],
    ids=["branch", "pull-request"],
)
def test_parent_values_round_trip_through_render_and_parse(
    parent: str, expected: stack_records.StackParent
) -> None:
    """A rendered parent must parse back to itself, or a record cannot persist."""
    assert stack_record_git.parse_parent(parent) == expected, (
        "the versioned form parses to the parent it names"
    )
    assert stack_record_git.render_parent(expected) == parent, (
        "rendering is the exact inverse of parsing"
    )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "branch:parent",
        "v2:branch:parent",
        "v1:tag:parent",
        "v1:branch:",
        "v1:pr:owner/repository",
        "v1:pr:owner#123",
        "v1:pr:owner/repository#abc",
        "v1:pr:owner/repository#123#456",
        "v1:pr:owner/repository#0",
        "v1:pr:owner/repository#²",
        "v1:pr:owner/repository#٣",
        "v1:pr:owner/repository#" + "9" * 4301,
    ],
    ids=[
        "empty",
        "unversioned",
        "unknown-version",
        "unknown-kind",
        "empty-branch",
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
def test_unparsable_parent_values_are_rejected_rather_than_guessed(value: str) -> None:
    """An unrecognized value must not be read as some nearby valid one."""
    assert stack_record_git.parse_parent(value) is None, (
        "a value outside the versioned grammar yields no parent"
    )


def test_a_number_with_a_leading_zero_is_still_a_number() -> None:
    """A leading zero is part of the decimal form, so ``001`` is the count one.

    ``int`` reads the form that way, and rendering is what writes a number
    back, so a handwritten ``#001`` is a number this grammar accepts and one
    a later render normalizes to ``#1``.
    """
    assert stack_record_git.parse_parent("v1:pr:owner/repository#001") == (
        stack_records.StackParent(
            branch=None,
            pull_request=stack_records.PullRequestIdentity(
                repository="owner/repository", number=1
            ),
        )
    ), "a leading zero is part of the count, not a different number"


def test_record_keys_are_the_lower_case_spellings_git_returns() -> None:
    """Git lower-cases variable names, so the canonical keys must be lower case."""
    assert {key.value for key in stack_record_git.RecordKey} == {
        "stackparent",
        "stackbase",
        "stackbaserecordedfrom",
        "stackbaseevidence",
    }, "the canonical spellings are the ones a config read returns"


def test_record_fields_are_decoded_whatever_case_the_configuration_uses() -> None:
    """A configuration read that preserved case must still decode into fields."""
    shouted = {key.upper(): value for key, value in _complete_config().items()}

    fields = stack_record_git.record_fields(shouted)

    assert fields == _complete_fields(), (
        "lookups are case-insensitive, so a shouted section decodes the same way"
    )


def test_an_empty_or_unrelated_section_decodes_to_absent_fields() -> None:
    """A branch section holds other settings; they must not be read as a record."""
    for config in ({}, _config(**{"description": "settings of its own"})):
        fields = stack_record_git.record_fields(config)

        assert not fields.is_present, "keys the record does not name are ignored"
        assert fields == stack_records.RecordFields(), (
            "an unrelated section decodes to the absent value"
        )


def test_an_unreadable_parent_is_kept_for_the_decision_to_report() -> None:
    """The decoder says a parent was present but unreadable, not that it was absent."""
    fields = stack_record_git.record_fields(_complete_config(parent="v2:branch:parent"))

    assert fields.is_present, "the section holds record keys"
    assert fields.parent is None, "the unreadable parent decodes to no parent"
    assert fields.unreadable_parent == "v2:branch:parent", (
        "the raw text is kept so the malformed reason names it"
    )


def test_complete_configuration_decodes_to_every_typed_field() -> None:
    """The adapter is the one place a stored value turns into a typed field."""
    assert stack_record_git.record_fields(_complete_config()) == _complete_fields(), (
        "every stored value decodes to its typed field"
    )


def test_repeated_configuration_values_are_preserved_for_reconciliation() -> None:
    """Repeated keys reach the decision layer instead of being silently collapsed."""
    config = (*_complete_config().items(), ("stackbase", _OTHER))

    fields = stack_record_git.record_fields(config)

    assert ("stackbase", (_SEED, _OTHER)) in fields.repeated_values, (
        "every repeated value must be retained"
    )


def test_identical_repeated_values_decode_to_the_same_record() -> None:
    """Repeating one value is not a disagreement and still reads as a record."""
    config = (*_complete_config().items(), ("stackbase", _SEED))

    fields = stack_record_git.record_fields(config)
    result = stack_records.reconcile("child", fields, _SEED, branch_exists=True)

    assert result == _COMPLETE_RECORD, (
        "identical repeats name the same value and reconcile as a record"
    )


def test_conflicting_repeated_values_are_reported_as_malformed() -> None:
    """A field with disagreeing values is reported rather than resolved by order."""
    config = (*_complete_config().items(), ("stackbase", _OTHER))

    fields = stack_record_git.record_fields(config)
    result = stack_records.reconcile("child", fields, _SEED, branch_exists=True)

    match result:
        case stack_records.RecordMalformed(reason=reason):
            assert "stackbase" in reason, "the reason names the conflicting field"
        case _:
            pytest.fail(
                f"disagreeing repeated values must not resolve silently: {result!r}"
            )


def _complete_fields() -> stack_records.RecordFields:
    """Return the typed fields a complete birth record decodes to."""
    return stack_records.RecordFields(
        is_present=True,
        parent=stack_records.StackParent(branch="parent", pull_request=None),
        base=_SEED,
        recorded_from=_OTHER,
        evidence="stack-record-birth",
    )


_COMPLETE_RECORD = stack_records.StackRecord(
    branch="child",
    parent=stack_records.StackParent(branch="parent", pull_request=None),
    base=_SEED,
    recorded_from=_OTHER,
    evidence="stack-record-birth",
)


def test_record_values_render_a_record_and_round_trip() -> None:
    """Rendering a record produces the four values and parses back unchanged."""
    values = stack_record_git.record_values(_COMPLETE_RECORD)

    assert set(values) == set(stack_record_git.RecordKey), (
        "the values are keyed by the canonical lower-case spellings"
    )
    assert values[stack_record_git.RecordKey.PARENT] == "v1:branch:parent", (
        "the parent is rendered in the versioned form"
    )
    assert values[stack_record_git.RecordKey.BASE] == _SEED, (
        "the base is kept as written"
    )
    assert values[stack_record_git.RecordKey.RECORDED_FROM] == _OTHER, (
        "the recorded-from tip is kept as written"
    )
    assert values[stack_record_git.RecordKey.EVIDENCE] == "stack-record-birth", (
        "the evidence kind is kept as written"
    )
    decoded = stack_record_git.record_fields({
        key.value: value for key, value in values.items()
    })
    assert (
        stack_records.reconcile("child", decoded, _SEED, branch_exists=True)
        == _COMPLETE_RECORD
    ), "the rendered values reconcile back to the same record"


@pytest.mark.parametrize(
    ("record", "match"),
    [
        pytest.param(
            dataclasses.replace(
                _COMPLETE_RECORD,
                parent=stack_records.StackParent(branch=None, pull_request=None),
            ),
            "a stack parent names",
            id="parent-names-nothing",
        ),
        pytest.param(
            dataclasses.replace(
                _COMPLETE_RECORD,
                parent=stack_records.StackParent(
                    branch="bad..branch", pull_request=None
                ),
            ),
            "round trip",
            id="parent-branch-not-a-ref-component",
        ),
        pytest.param(
            dataclasses.replace(_COMPLETE_RECORD, evidence=""),
            "round trip",
            id="empty-evidence-kind",
        ),
    ],
)
def test_record_values_refuses_a_record_that_would_not_round_trip(
    record: stack_records.StackRecord, match: str
) -> None:
    """A record whose stored form would not read back the same way is refused."""
    with pytest.raises(ValueError, match=match):
        stack_record_git.record_values(record)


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


def test_both_ref_paths_are_built_from_the_same_validated_component() -> None:
    """The two namespaces differ only in their prefix, so they cannot drift."""
    assert stack_record_git.base_ref_path("feature/child") == (
        "refs/stack-bases/feature%2Fchild"
    ), "the anchor ref encodes the branch's slash to one component"
    assert stack_record_git.tombstone_ref_path("feature/child") == (
        "refs/stack-tombstones/feature%2Fchild"
    ), "the tombstone ref mirrors the anchor's layout"


def test_encoded_ref_paths_cannot_collide_across_a_hierarchy() -> None:
    """A ref and a ref directory cannot share a path, so no two may overlap.

    Git refuses ``refs/stack-bases/release/fix`` once
    ``refs/stack-bases/release`` exists, which is the failure that made a
    hierarchical branch unremovable while a same-named parent had a record.
    Encoding the branch to one component means neither path is a prefix of the
    other, whatever the branches are named.
    """
    for build in (stack_record_git.base_ref_path, stack_record_git.tombstone_ref_path):
        parent = build("release")
        child = build("release/fix")
        assert not child.startswith(f"{parent}/"), (
            "the child's ref is not below the parent's, so Git cannot refuse it"
        )
        assert not parent.startswith(f"{child}/"), (
            "nor is the parent's ref below the child's"
        )


@pytest.mark.parametrize(
    "branch",
    ["feature/child", "release", "a/b/c", "contains%percent", "literal2Fpair"],
    ids=repr,
)
def test_the_component_encoding_round_trips_every_shape(branch: str) -> None:
    """Decode is the exact inverse of encode, which is what the listing needs."""
    encoded = stack_record_git.encode_ref_component(branch)

    assert "/" not in encoded, "the result is one path component"
    assert stack_record_git.decode_ref_component(encoded) == branch, (
        "the branch name survives the round trip, percent signs included"
    )


def test_a_percent_sign_is_encoded_before_the_slash() -> None:
    """Encoding is unambiguous: a literal ``%2F`` must not decode to a slash.

    The order matters. If ``/`` were replaced first, a branch already holding
    ``%2F`` would encode to the same string as a branch holding ``/``, and the
    listing could not tell the two branch names apart.
    """
    assert stack_record_git.encode_ref_component("a%2Fb") == "a%252Fb", (
        "the percent sign is encoded, so the literal 2F is left as text"
    )
    assert stack_record_git.decode_ref_component("a%252Fb") == "a%2Fb", (
        "the literal percent-2F is restored as text, not as a slash"
    )


_GIT_REFUSES = [
    "",
    "a:b",
    "a b",
    "a..b",
    "a.lock",
    "a.lock/x",
    "a.",
    ".a",
    "a?",
    "a*",
    "a[",
    "a\\b",
    "a^",
    "a~",
    "a@{0}",
    "a/b:c",
    "/a",
    "a/",
    "a//b",
    "a/.b",
    "a/b.",
    "a\x7f",
    "a\n",
]

_GIT_ACCEPTS = [
    "main",
    "feature/child",
    "a/b/c",
    "issue-123-fix",
    "release-1.2.3",
    "a_b",
    "A",
    "@",
    "a.LOCK",
    "release./child",
]


def _git_accepts_ref(ref: str) -> bool:
    """Return whether Git's own ref name checker accepts ``ref``."""
    git = shutil.which("git")
    if git is None:
        pytest.fail("this test requires Git on PATH to be an oracle")
    # Resolved executable, no shell.
    completed = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [git, "check-ref-format", ref],
        capture_output=True,
        check=False,
    )
    return completed.returncode == 0


@pytest.mark.parametrize("value", _GIT_REFUSES, ids=repr)
def test_every_name_git_refuses_is_refused_here_too(value: str) -> None:
    """Git decides what Git accepts; the validator may not be the looser one."""
    assert not _git_accepts_ref(f"{stack_record_git.BASE_NAMESPACE}/{value}"), (
        "the corpus entry is one Git really refuses, so the assertion is not vacuous"
    )

    with pytest.raises(ValueError, match="ref"):
        stack_record_git.validate_ref_component(value)


@pytest.mark.parametrize("value", _GIT_ACCEPTS, ids=repr)
def test_every_name_git_accepts_is_returned_unchanged(value: str) -> None:
    """A branch Git would create must be recordable, so we are not stricter."""
    assert _git_accepts_ref(f"{stack_record_git.BASE_NAMESPACE}/{value}"), (
        "the corpus entry is one Git really accepts, so the assertion is not vacuous"
    )

    assert stack_record_git.validate_ref_component(value) == value, (
        "an acceptable name passes through unchanged, so callers can use it inline"
    )


def test_only_a_leading_dash_diverges_from_git_and_only_in_the_stricter_direction() -> (
    None
):
    """The one deliberate divergence is documented rather than accidental."""
    assert _git_accepts_ref(f"{stack_record_git.BASE_NAMESPACE}/-force"), (
        "Git stores a ref whose name begins with '-'; the danger is in the argv"
    )

    with pytest.raises(ValueError, match="argument injection"):
        stack_record_git.validate_ref_component("-force")


def test_the_namespace_constants_are_the_ones_the_documentation_promises() -> None:
    """The namespaces are a persisted interface, so they are pinned literally."""
    assert stack_record_git.BASE_NAMESPACE == "refs/stack-bases", "the anchor namespace"
    assert stack_record_git.TOMBSTONE_NAMESPACE == "refs/stack-tombstones", (
        "the tombstone namespace"
    )
    assert stack_record_git.RECORD_VERSION == "v1", "the first version of the format"


def test_refresh_wire_value_is_translated_before_domain_reconciliation() -> None:
    """The Git adapter hands only classified evidence and typed values to policy."""
    target = "a" * 40
    record = stack_records.StackRecord(
        "child",
        stack_records.StackParent("parent", None),
        "0" * 40,
        "1" * 40,
        stack_records.EVIDENCE_REFRESHED,
        recorded_target=target,
    )
    values = stack_record_git.record_values(record)
    fields = stack_record_git.record_fields({
        key.value: value for key, value in values.items()
    })
    assert fields.evidence == stack_records.EVIDENCE_REFRESHED, (
        "domain fields contain the kind only"
    )
    assert fields.recorded_target == target, "the adapter decodes the captured target"
