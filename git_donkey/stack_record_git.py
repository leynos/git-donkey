"""Git storage vocabulary for the shared stack record.

The record's decisions live in :mod:`git_donkey.stack_records`; this module
holds the vocabulary that ties those decisions to Git: the ref namespaces and
paths that keep a boundary reachable, the encoding that stops two branch names
colliding as ref paths, the per-branch configuration keys, and the stored
spelling of a parent. ``stack_store`` and ``stack_writes`` are the only callers
that touch a repository; everything here is text in and text out, so pure
callers such as :mod:`git_donkey.wheresat_records` can build a backup ref path
without importing GitPython or a filesystem module.

See ``docs/stack-records.md`` for the contract and
``docs/adrs/adr-0005-shared-stack-records.md`` for why the format is shared.
"""

from __future__ import annotations

import collections.abc as cabc
import enum
import re
import typing as typ

from git_donkey import stack_records
from git_donkey.stack_record_evidence import (
    decode_refresh_evidence,
    encode_refresh_evidence,
)

RECORD_VERSION: typ.Final = "v1"
"""Version prefix on every value, so a later revision can extend the grammar."""

BASE_NAMESPACE: typ.Final = "refs/stack-bases"
"""Ref namespace that keeps each record's boundary commit reachable."""

TOMBSTONE_NAMESPACE: typ.Final = "refs/stack-tombstones"
"""Ref namespace that preserves the tip of a deleted branch."""

TOMBSTONE_GENERATIONS_NAMESPACE: typ.Final = "refs/stack-tombstone-generations"
"""Ref namespace that preserves earlier tombstone incarnations.

A branch name can be reused after its previous incarnation was deleted, and a
child of that earlier incarnation may still need its parent's tip. The primary
tombstone ref is kept for the incumbent interpretation, while a disputed
earlier tip is moved here under a ref keyed by the branch and the tip, so the
evidence of both incarnations survives until its own retention window ends.
"""

LOCAL_BRANCH_PREFIX: typ.Final = "refs/heads/"
"""Prefix under which a local branch's own ref is kept."""

REMOTE_TRACKING_PREFIX: typ.Final = "refs/remotes/"
"""Prefix under which a remote-tracking ref is kept.

A record may store a fully qualified remote-tracking ref as its parent, and a
branch is resolved against the remote-tracking refs its configured remotes
name.
"""

BACKUP_REF_PREFIX: typ.Final = "refs/wheresat-backup/"
"""Namespace the ``git wheresat`` replay plan proposes keeping the child tip in.

Deliberately outside ``refs/wheresat/``, which is the evidence namespace a run
writes fetched objects into: a plan that kept the child tip inside it would be
naming a ref the next run could delete as its own, and the point of the backup
is that nothing but the user's own recovery touches it. The branch name below
the prefix is one encoded path component, so no two backups can collide.
"""


class RecordKey(enum.StrEnum):
    """The per-branch configuration keys, without the ``branch.<name>.`` prefix.

    Git returns configuration variable names in lower case, so every lookup is
    case-insensitive and these are the canonical lower-case spellings.
    """

    PARENT = "stackparent"
    BASE = "stackbase"
    RECORDED_FROM = "stackbaserecordedfrom"
    EVIDENCE = "stackbaseevidence"


# Each rule is a pattern and the reason it rejects a name. A table rather than
# a chain of conditions keeps the reasons next to the rules and the function
# that applies them free of branching. The value may be hierarchical — a branch
# may be named ``feature/child`` — so the rules are Git's own rules for a ref
# name below the namespace this module prefixes, not the stricter rules for a
# single path component.
_COMPONENT_RULES: typ.Final = (
    (re.compile(r"^-"), "it begins with '-', which is argument injection"),
    (re.compile(r"^/|/$"), "it begins or ends with '/'"),
    (re.compile(r"//"), "it holds an empty path component"),
    (re.compile(r"\.\."), "it holds '..'"),
    (re.compile(r"@\{"), "it holds '@{'"),
    (re.compile(r"(?:^|/)[.]"), "a path component may not begin with '.'"),
    (re.compile(r"[.]lock(?:/|$)"), "a path component ends with '.lock'"),
    # Git accepts ``release./child`` but refuses a ref ending in '.'.
    (re.compile(r"[.]$"), "it ends with '.'"),
    (re.compile(r"[\x00-\x20\x7f]"), "it holds a control character or a space"),
    (re.compile(r"[~^:?*\[\\]"), "it holds a character git refuses in a ref"),
)


def ref_component_rejection(value: str) -> str | None:
    """Return why ``value`` cannot be a ref path component, or ``None``.

    The reason is returned rather than raised, and the rules are applied
    without knowing what the value is for, so a caller whose own vocabulary is
    narrower than Git's — an operation id, which may not hold ``/`` at all —
    can state both its rule and Git's in one message.

    Parameters
    ----------
    value : str
        Candidate name, typically a branch.

    Returns
    -------
    str | None
        The reason the value is not a ref path component, phrased as the
        remainder of a sentence, or ``None`` when it is one.

    """
    if not value:
        return "it is empty"
    for pattern, reason in _COMPONENT_RULES:
        if pattern.search(value) is not None:
            return reason
    return None


def validate_ref_component(value: str) -> str:
    """Return ``value`` when it is safe under a ref namespace, else raise.

    Rejects a leading ``-``, an embedded ``:``, ``..``, control characters, and
    anything ``git check-ref-format`` would refuse. A hierarchical name such as
    ``feature/child`` is accepted, because a branch may be named that and the
    record's refs mirror the branch's own name; an empty path component, a
    component beginning with ``.``, and a component ending in ``.`` or
    ``.lock`` are refused, as Git refuses them. ``git wheresat`` reuses this
    for ``--op-id``, because that value reaches a fetch refspec destination
    where ``:`` is the separator and a leading ``-`` is argument injection.
    That last rule is the one deliberate divergence from Git, which accepts a
    leading ``-`` in a ref name; the danger is in the argv, not the ref store.

    Parameters
    ----------
    value : str
        Candidate name, typically a branch.

    Returns
    -------
    str
        The value, unchanged.

    Raises
    ------
    ValueError
        If the value would be unsafe in a ref path.

    """
    reason = ref_component_rejection(value)
    if reason is not None:
        msg = f"invalid ref path component {value!r}: {reason}"
        raise ValueError(msg)
    return value


def encode_ref_component(branch: str) -> str:
    """Return ``branch`` as one ref path component, validating it first.

    Git cannot hold both ``refs/stack-bases/release`` and
    ``refs/stack-bases/release/fix``: a ref and a ref directory cannot share a
    path, so the nested write is refused once the parent's ref exists. A
    branch name that mirrors its slashes into the namespace therefore makes a
    hierarchical branch unremovable whenever a same-named parent has left a
    record behind. Encoding the name into a single component removes the
    possibility: no encoded name is a path prefix of another, whatever the
    branch names are.

    ``%`` is encoded first so the two substitutions cannot overlap, and ``/``
    is encoded second; every other character is left as it was. The result is
    a string this module alone turns back into a branch name, which is what
    lets :func:`decode_ref_component` be a plain reverse substitution.

    Parameters
    ----------
    branch : str
        Branch whose ref path component is wanted.

    Returns
    -------
    str
        The branch name with ``%`` and ``/`` percent-encoded, and no ``/``.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path.

    Examples
    --------
    >>> encode_ref_component("feature/child")
    'feature%2Fchild'

    """
    return validate_ref_component(branch).replace("%", "%25").replace("/", "%2F")


def decode_ref_component(component: str) -> str:
    """Return the branch name ``encode_ref_component`` encoded.

    This is only ever applied to a string :func:`encode_ref_component` made:
    the ref listing it is handed comes from a namespace this module writes
    alone, and a ref a user made by hand under the same namespace is not a
    record. It is a substitution rather than a general percent-decoder, so a
    component holding a ``%`` that is not part of this encoding keeps it.

    Parameters
    ----------
    component : str
        Ref path component an encoded branch name was written as.

    Returns
    -------
    str
        The branch name that was encoded.

    Examples
    --------
    >>> decode_ref_component("feature%2Fchild")
    'feature/child'

    """
    return component.replace("%2F", "/").replace("%25", "%")


def _ref_path(namespace: str, branch: str) -> str:
    """Return ``namespace``'s ref for ``branch``, as one path component."""
    return f"{namespace}/{encode_ref_component(branch)}"


def local_branch_ref(branch: str) -> str:
    """Return ``refs/heads/<branch>`` after validating ``branch``.

    Parameters
    ----------
    branch : str
        Local branch name.

    Returns
    -------
    str
        The branch's full local ref path.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path.

    """
    return f"{LOCAL_BRANCH_PREFIX}{validate_ref_component(branch)}"


def remote_head_ref(remote: str) -> str:
    """Return ``refs/remotes/<remote>/HEAD`` after validating ``remote``.

    Parameters
    ----------
    remote : str
        Remote name.

    Returns
    -------
    str
        The remote-tracking symbolic HEAD alias.

    Raises
    ------
    ValueError
        If the remote name would be unsafe in a ref path.

    """
    return f"{REMOTE_TRACKING_PREFIX}{validate_ref_component(remote)}/HEAD"


def backup_ref(branch: str) -> str:
    """Return the ref the replay plan proposes for ``branch``'s child tip.

    Nothing here creates it. A run writes no ref outside the evidence namespace,
    so the ref belongs to the user, who is told to create it before the rebase
    the plan prints — which is what makes that rebase reversible.

    The branch name is encoded to one path component, because a hierarchical
    name would otherwise make the ref a directory: ``issue-123-fix`` names one
    ref, but a name such as ``release/fix`` would sit below a directory a
    backup for ``release`` also needs. The encoding is the stack record's own,
    so a branch's backup and its record refs share one rule.

    Parameters
    ----------
    branch : str
        Child branch the run is about.

    Returns
    -------
    str
        The fully qualified ref name, which the text report prints and the
        envelope carries.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path.

    Examples
    --------
    >>> backup_ref("issue-123-fix")
    'refs/wheresat-backup/issue-123-fix'
    >>> backup_ref("feature/child")
    'refs/wheresat-backup/feature%2Fchild'

    """
    return f"{BACKUP_REF_PREFIX}{encode_ref_component(branch)}"


def base_ref_path(branch: str) -> str:
    """Return ``refs/stack-bases/<encoded-branch>`` for ``branch``.

    Parameters
    ----------
    branch : str
        Branch whose anchor ref is wanted.

    Returns
    -------
    str
        The anchor ref path.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path.

    Examples
    --------
    >>> base_ref_path("feature/child")
    'refs/stack-bases/feature%2Fchild'

    """
    return _ref_path(BASE_NAMESPACE, branch)


def tombstone_ref_path(branch: str) -> str:
    """Return ``refs/stack-tombstones/<encoded-branch>`` for ``branch``.

    A tombstone is what a branch leaves behind when it is deleted: the anchor
    it was born at, still resolvable under a ref that outlives it. It is a
    separate namespace from the anchor rather than a second value inside it,
    so that a sweep can find every branch that has gone by listing one
    namespace, and so that the tip a deleted branch stood on stays reachable
    for ``git wheresat`` long after the branch itself is gone. The branch name
    is encoded to one path component, so a tombstone for ``release`` can never
    block one for ``release/fix``.

    Parameters
    ----------
    branch : str
        Branch whose tombstone ref is wanted.

    Returns
    -------
    str
        The tombstone ref path.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path.

    """
    return _ref_path(TOMBSTONE_NAMESPACE, branch)


def tombstone_generation_ref_path(branch: str, tip: str) -> str:
    """Return the generation-qualified tombstone ref for ``branch`` at ``tip``.

    The branch name is encoded into one path component and the full object ID
    is the leaf below it, so one branch's earlier incarnation cannot collide
    with another branch's. A tombstone generation is immutable: the same tip
    always names the same ref, and a different tip always names a different
    one.

    Parameters
    ----------
    branch : str
        Branch whose earlier tombstone is retained.
    tip : str
        Full object ID the earlier tombstone preserved.

    Returns
    -------
    str
        The generation-qualified tombstone ref path.

    Raises
    ------
    ValueError
        If the branch name would be unsafe in a ref path, or ``tip`` is not a
        full object ID.

    Examples
    --------
    >>> tombstone_generation_ref_path("feature/child", "a" * 40)
    'refs/stack-tombstone-generations/feature%2Fchild/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'

    """
    encoded_branch = encode_ref_component(branch)
    if not stack_records.is_object_id(tip):
        msg = f"a tombstone generation needs a full object ID, got {tip!r}"
        raise ValueError(msg)
    return f"{TOMBSTONE_GENERATIONS_NAMESPACE}/{encoded_branch}/{tip}"


def parse_parent(value: str) -> stack_records.StackParent | None:
    """Parse ``v1:branch:<name>`` or ``v1:pr:<owner>/<repo>#<n>``.

    The version prefix is what lets a later revision add a field without a
    reader from this revision misinterpreting it.

    Parameters
    ----------
    value : str
        The stored value of ``branch.<name>.stackParent``.

    Returns
    -------
    stack_records.StackParent | None
        The parsed parent, or ``None`` when the value does not match the
        grammar.

    """
    version, _, remainder = value.partition(":")
    if version != RECORD_VERSION:
        return None
    kind, _, body = remainder.partition(":")
    if kind == "branch" and ref_component_rejection(body) is None:
        return stack_records.StackParent(
            branch=body, pull_request=None, branch_ref=classify_parent_ref(body)
        )
    if kind != "pr":
        return None
    identity = stack_records.parse_pull_request_identity(body)
    if identity is None:
        return None
    return stack_records.StackParent(branch=None, pull_request=identity)


def classify_parent_ref(branch: str) -> stack_records.ParentRef:
    """Classify a stored parent branch spelling as local or remote-tracking.

    Parameters
    ----------
    branch : str
        Parent branch spelling as stored in the record.

    Returns
    -------
    stack_records.ParentRef
        The branch's own name for a local branch, or the full ref path for a
        remote-tracking ref.

    """
    if branch.startswith(REMOTE_TRACKING_PREFIX):
        return stack_records.ParentRef(
            name=branch, kind=stack_records.ParentRefKind.REMOTE_TRACKING
        )
    return stack_records.ParentRef(
        name=branch.removeprefix(LOCAL_BRANCH_PREFIX),
        kind=stack_records.ParentRefKind.LOCAL_BRANCH,
    )


def render_parent(parent: stack_records.StackParent) -> str:
    """Render a ``StackParent`` in the versioned form ``parse_parent`` accepts.

    Parameters
    ----------
    parent : stack_records.StackParent
        Parent to render.

    Returns
    -------
    str
        The versioned value to store.

    Raises
    ------
    ValueError
        If the parent names neither a branch nor a pull request.

    """
    if parent.branch is not None:
        return f"{RECORD_VERSION}:branch:{parent.branch}"
    if parent.pull_request is not None:
        return f"{RECORD_VERSION}:pr:{stack_records.identity_text(parent.pull_request)}"
    msg = "a stack parent names a branch or a pull request"
    raise ValueError(msg)


def record_fields(
    config: cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]],
) -> stack_records.RecordFields:
    """Decode a branch configuration section into typed record fields.

    The lookup is case-insensitive because Git lower-cases variable names on
    read. Keys the record does not name are ignored, so an unrelated setting in
    the same section is not mistaken for a record. Repeated keys are preserved
    in ``repeated_values`` so reconciliation can reject a field whose values
    disagree instead of silently resolving it by keeping the last value.

    Parameters
    ----------
    config : cabc.Mapping[str, str] | cabc.Sequence[tuple[str, str]]
        Keys and values read from the branch's configuration section. A
        mapping supplies one value per key; a sequence may repeat a key.

    Returns
    -------
    stack_records.RecordFields
        The record's fields, with the parent already decoded and every repeated
        value kept for the decision layer.

    """
    items = config.items() if isinstance(config, cabc.Mapping) else config
    folded: dict[str, tuple[str, ...]] = {}
    for key, value in items:
        folded[key.lower()] = (*folded.get(key.lower(), ()), value)
    present = any(key.value in folded for key in RecordKey)
    parent_value = _last_value(folded, RecordKey.PARENT)
    parent: stack_records.StackParent | None = None
    unreadable_parent: str | None = None
    if parent_value:
        parent = parse_parent(parent_value)
        if parent is None:
            unreadable_parent = parent_value
    repeated = tuple(
        (key.value, folded[key.value])
        for key in RecordKey
        if len(folded.get(key.value, ())) > 1
    )
    evidence = decode_refresh_evidence(
        _last_value(folded, RecordKey.EVIDENCE),
        (
            _last_value(folded, RecordKey.BASE),
            _last_value(folded, RecordKey.RECORDED_FROM),
            parent_value,
        ),
    )
    return stack_records.RecordFields(
        is_present=present,
        parent=parent,
        unreadable_parent=unreadable_parent,
        base=_last_value(folded, RecordKey.BASE),
        recorded_from=_last_value(folded, RecordKey.RECORDED_FROM),
        evidence=evidence.kind,
        recorded_target=evidence.target,
        recorded_at=evidence.observed,
        recorded_until=evidence.completed,
        evidence_error=evidence.error,
        repeated_values=repeated,
    )


def _last_value(
    folded: cabc.Mapping[str, tuple[str, ...]], key: RecordKey
) -> str | None:
    """Return the last configured value for ``key``, when one is present."""
    values = folded.get(key.value)
    return values[-1] if values else None


def record_values(record: stack_records.StackRecord) -> dict[RecordKey, str]:
    """Render ``record`` as the configuration values that reproduce it.

    The values are parsed back before they are returned, so a record this
    module would not read back unchanged is refused here rather than written
    and reported malformed by every later read. That check is what makes the
    stored form trustworthy: the store cannot write a value the reader
    disagrees with, including one that names an abbreviated object ID or an
    empty evidence kind.

    Parameters
    ----------
    record : stack_records.StackRecord
        The record to render.

    Returns
    -------
    dict[RecordKey, str]
        One value per record key, keyed by the canonical spelling.

    Raises
    ------
    ValueError
        If the record is not one this module's parser reads back unchanged.

    """
    parent_value = render_parent(record.parent)
    values = {
        RecordKey.PARENT: parent_value,
        RecordKey.BASE: record.base,
        RecordKey.RECORDED_FROM: record.recorded_from,
        RecordKey.EVIDENCE: encode_refresh_evidence(record, parent_value),
    }
    rendered = {key.value: value for key, value in values.items()}
    round_tripped = stack_records.reconcile(
        record.branch,
        record_fields(rendered),
        record.base,
        branch_exists=True,
    )
    if round_tripped != record:
        msg = (
            f"the record for {record.branch!r} does not survive a round trip "
            "through its stored form"
        )
        raise ValueError(msg)
    return values
