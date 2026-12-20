"""The shared stack record's domain model and its pure decisions.

Three commands agree about one artefact. ``git donkey`` writes a record when it
creates a branch from a base that is not the trunk, ``git wheresat`` reads it as
its strongest boundary evidence and refreshes it, and ``git plonk`` converts it
into a tombstone before deleting the branch and sweeps the records whose branch
has gone. This module owns the record's types and pure decisions; it contains
no GitPython, filesystem, network, or process access. Ref paths and
configuration keys belong to the Git adapter in
:mod:`git_donkey.stack_record_git`, which decodes a stored section
into :class:`RecordFields` before :func:`reconcile` is asked to decide.
The shared reserved-evidence codec lives here so record writers and readers
share one target encoding and one validated UTC timestamp translation.

A record is split across two artefacts with different lifetimes. The four
configuration keys in the branch's own section hold the *values*, and the
anchor ref holds the same boundary commit so ``git gc`` cannot collect the
object a surviving child depends on. Which artefact is authoritative is forced
by measurement rather than chosen for symmetry: renaming a branch carries the
configuration section to the new name and leaves the anchor behind, while
deleting a branch destroys the section entirely. So configuration is
authoritative for values, the anchor only for reachability, and the one case
where they disagree is reported rather than resolved.

See ``docs/stack-records.md`` for the contract these functions implement, and
``docs/adrs/adr-0005-shared-stack-records.md`` for why it is one shared record rather
than a private format per command.
"""

from __future__ import annotations

import dataclasses
import enum
import re
import typing as typ

from git_donkey.utc_observations import parse_utc_observation

if typ.TYPE_CHECKING:
    import datetime as dt

EVIDENCE_BIRTH: typ.Final = "stack-record-birth"
"""Evidence kind written when the record is created at branch birth."""

EVIDENCE_REFRESHED: typ.Final = "stack-record-refreshed"
"""Evidence kind written when a record is refreshed in place.

The value is what distinguishes a record that still says what was true at
branch birth from one a later run deliberately re-stated, and it is read back
as attested evidence either way: both are statements someone made on purpose.
"""

DEFAULT_TOMBSTONE_EXPIRE: typ.Final = "90.days.ago"
"""Retention window used when ``stack.tombstoneExpire`` is unset.

The same horizon as Git's own ``gc.reflogExpire``, so a tombstone lasts exactly
as long as the reflog it stands in for would have.
"""


@dataclasses.dataclass(frozen=True, slots=True)
class PullRequestIdentity:
    """A pull request named by repository and number.

    Defined here rather than in ``wheresat_records`` because ``StackParent``
    needs it and this module must not depend on anything above it.

    Parameters
    ----------
    repository : str
        Fully qualified ``owner/repository`` slug, not a bare name.
    number : int
        Pull request number within that repository.

    """

    repository: str
    number: int


def identity_text(identity: PullRequestIdentity) -> str:
    """Return one pull request as an operator writes it.

    Parameters
    ----------
    identity : PullRequestIdentity
        The pull request to spell.

    Returns
    -------
    str
        ``owner/repository#number``, the spelling every report and every
        refusal of one uses. ``parse_pull_request_identity`` reads it back.

    """
    return f"{identity.repository}#{identity.number}"


class ParentRefKind(enum.StrEnum):
    """Which namespace a stack parent's branch spelling names."""

    LOCAL_BRANCH = "local-branch"
    REMOTE_TRACKING = "remote-tracking"


@dataclasses.dataclass(frozen=True, slots=True)
class ParentRef:
    """A parent branch spelling with the ref kind the Git adapter classified.

    Parameters
    ----------
    name : str
        For a local branch, the branch's own name; for a remote-tracking ref,
        the full ref path.
    kind : ParentRefKind
        Whether the spelling names a local branch or a remote-tracking ref.

    """

    name: str
    kind: ParentRefKind


@dataclasses.dataclass(frozen=True, slots=True)
class StackParent:
    """Who a branch is stacked on: a branch at birth, a pull request later.

    Exactly one of ``branch`` and ``pull_request`` is populated for any parent
    the parser produces.

    Parameters
    ----------
    branch : str | None
        Parent branch name, for a record written at birth.
    pull_request : PullRequestIdentity | None
        Parent pull request, for a record written after the parent was opened.
    branch_ref : ParentRef | None
        The classified ref ``branch`` names, set by the Git adapter when it
        parses the stored parent. ``None`` when the parent is a pull request or
        the record was built in memory without parsing.

    """

    branch: str | None
    pull_request: PullRequestIdentity | None
    branch_ref: ParentRef | None = dataclasses.field(
        default=None, compare=False, repr=False
    )


@dataclasses.dataclass(frozen=True, slots=True)
class StackRecord:
    """One branch's stack record, as stored.

    Parameters
    ----------
    branch : str
        Branch the record was read for.
    parent : StackParent
        Who the branch is stacked on.
    base : str
        The exclusive replay boundary, a full object ID.
    recorded_from : str
        The child tip observed when the record was written.
    evidence : str
        The evidence kind that established the boundary.
    recorded_target : str | None, optional
        Resolved replay target at refresh, absent on birth and legacy records.
    recorded_at : datetime.datetime | None, optional
        Aware UTC observation captured at refresh, absent on legacy records.

    """

    branch: str
    parent: StackParent
    base: str
    recorded_from: str
    evidence: str
    recorded_target: str | None = None
    recorded_at: dt.datetime | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class RecordAbsent:
    """The branch has no record. A first-class state, never an error."""


@dataclasses.dataclass(frozen=True, slots=True)
class RecordMalformed:
    """A half-record, a disagreeing anchor, or an unknown version.

    Parameters
    ----------
    reason : str
        Why the artefacts could not be reconciled, for the report.

    """

    reason: str


@dataclasses.dataclass(frozen=True, slots=True)
class RecordOrphaned:
    """A record whose branch no longer exists; never used as evidence.

    Parameters
    ----------
    branch : str
        The branch that has gone, leaving its record behind.

    """

    branch: str


type RecordResult = StackRecord | RecordAbsent | RecordMalformed | RecordOrphaned

# Spelled with an explicit ASCII range rather than with re.IGNORECASE, because
# a case-insensitive character class also accepts the four non-ASCII letters
# Unicode case folding adds to it, and an object ID is hexadecimal in ASCII.
_OBJECT_ID_PATTERN = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")

_POSITIVE_INTEGER = re.compile(r"0*[1-9][0-9]*")
"""A count of at least one: ASCII decimal, with any number of leading zeros."""


def _is_positive_integer(text: str) -> bool:
    """Return whether ``text`` is an ASCII decimal count of at least one.

    The question is put to a full match rather than to :meth:`str.isdigit`,
    which answers ``True`` for a superscript two and for an Arabic-Indic digit
    alike: :func:`int` raised ``ValueError`` on the first, out of a parser
    that answers ``None`` for unrecognized text, and read the second as the
    count three. Leading zeros are part of the form, so ``001`` is the count
    one — which is the count :func:`int` reads it as.

    Returns
    -------
    bool
        Whether the whole of ``text`` is one ASCII decimal count, and that
        count is at least one.

    """
    return _POSITIVE_INTEGER.fullmatch(text) is not None


def is_repository_slug(owner: str, separator: str, name: str) -> bool:
    """Return whether the three parts of ``owner/name`` form a slug.

    Parameters
    ----------
    owner : str
        Text before the separator, from ``str.partition("/")``.
    separator : str
        The separator ``str.partition`` returned, empty when it found none.
    name : str
        Text after the separator.

    Returns
    -------
    bool
        Whether the three are one owner, one separator, and one repository
        name, with no further separator in the name. Public because the
        command that builds a URL out of a slug must refuse a value this
        rejects, and a second copy of the rule would be a second opinion about
        what a slug is.

    """
    if not separator or not owner:
        return False
    return bool(name) and "/" not in name


def parse_pull_request_identity(text: str) -> PullRequestIdentity | None:
    """Parse ``owner/repository#123``, returning ``None`` when unrecognized.

    Parameters
    ----------
    text : str
        Candidate identity, without a version prefix.

    Returns
    -------
    PullRequestIdentity | None
        The parsed identity, or ``None`` when the text is not one.

    """
    repository, separator, number = text.partition("#")
    if not separator or not _is_positive_integer(number):
        return None
    owner, slash, name = repository.partition("/")
    if not is_repository_slug(owner, slash, name):
        return None
    try:
        return PullRequestIdentity(repository=repository, number=int(number))
    except ValueError:
        # CPython refuses to convert a decimal string past its int-conversion
        # limit: a number that passes the grammar can still be one this cannot
        # read, which is an unreadable value like any other, not a crash.
        return None


def should_record(
    base_ref: str, base_commit: str, trunk_ref: str, trunk_commit: str
) -> bool:
    """Return whether a branch created from this base is stacked.

    False when the base resolves to the trunk, by ref name or by commit. This
    is the whole of INV-11's decision, kept pure so both directions are a table
    test rather than a repository fixture. Both commits must be resolved object
    IDs; the caller resolves each ref once and passes the frozen result.

    Parameters
    ----------
    base_ref : str
        Ref the new branch's base was selected by.
    base_commit : str
        Commit that ref resolved to.
    trunk_ref : str
        Ref naming the trunk, typically the advertised default branch.
    trunk_commit : str
        Commit the trunk resolved to.

    Returns
    -------
    bool
        Whether a record should be written for the new branch.

    """
    return base_ref != trunk_ref and base_commit != trunk_commit


def is_object_id(value: str) -> bool:
    """Return whether ``value`` is a full hexadecimal object ID.

    A full ID is 40 or 64 hexadecimal characters: an abbreviation is not one,
    however unambiguous it looks, because a value that has to be resolved
    before it can be compared is a value two readers can resolve differently.
    The shared-record form reaches for this through the package rather than
    restating the rule, so both forms of a boundary are held to one grammar.

    Parameters
    ----------
    value : str
        The text to read as an object ID.

    Returns
    -------
    bool
        Whether the text is a full object ID.

    """
    return _OBJECT_ID_PATTERN.fullmatch(value) is not None


@dataclasses.dataclass(frozen=True, slots=True)
class RecordFields:
    """The stored record's fields, decoded and typed for the decision layer.

    The Git adapter :mod:`git_donkey.stack_record_git` decodes a branch
    configuration section into this value, so :func:`reconcile` decides from
    typed fields rather than from configuration-key strings.

    Parameters
    ----------
    is_present : bool
        Whether any record key was present in the configuration section. True
        with no other field set is a half-written section, reported as malformed
        rather than mistaken for an absent record.
    parent : StackParent | None
        The decoded parent, or ``None`` when absent or unreadable.
    unreadable_parent : str | None
        The raw parent text when it did not parse, kept only so the malformed
        reason can name the value that failed; ``None`` when it parsed.
    base : str | None
        The stored boundary commit, as written.
    recorded_from : str | None
        The stored child tip, as written.
    evidence : str | None
        The stored evidence kind, as written.
    repeated_values : tuple[tuple[str, tuple[str, ...]], ...]
        Every value seen for a record key that appeared more than once, keyed
        by the canonical lower-case key name. Reconciliation rejects a field
        whose repeated values disagree instead of silently keeping the last.

    """

    is_present: bool = False
    parent: StackParent | None = None
    unreadable_parent: str | None = None
    base: str | None = None
    recorded_from: str | None = None
    evidence: str | None = None
    repeated_values: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _missing_fields(fields: RecordFields) -> list[str]:
    """Return the configuration-key names whose stored value is absent or empty."""
    present = {
        "stackparent": fields.parent is not None
        or fields.unreadable_parent is not None,
        "stackbase": bool(fields.base),
        "stackbaserecordedfrom": bool(fields.recorded_from),
        "stackbaseevidence": bool(fields.evidence),
    }
    return [name for name, has_value in present.items() if not has_value]


def encode_refresh_evidence(
    kind: str, target: str | None, recorded_at: dt.datetime | None = None
) -> str:
    """Encode a record evidence kind and optional refresh target.

    Parameters
    ----------
    kind : str
        Evidence kind, including unclassified legacy values.
    target : str | None
        Full object ID captured at refresh, or no refresh target.
    recorded_at : datetime.datetime | None, optional
        Aware UTC refresh observation to encode in ISO 8601 format.

    Returns
    -------
    str
        The stored evidence value, decoded by the record parser.

    Examples
    --------
    >>> encode_refresh_evidence("stack-record-birth", None)
    'stack-record-birth'

    """
    value = kind if target is None else f"{kind}@{target}"
    return value if recorded_at is None else f"{value}@{recorded_at.isoformat()}"


def _refresh_evidence(
    branch: str, value: str | None
) -> tuple[str, str | None, dt.datetime | None] | RecordMalformed:
    """Separate and validate the target only for the reserved refreshed kind."""
    if value and value.startswith(f"{EVIDENCE_REFRESHED}@"):
        kind, _, remainder = value.partition("@")
        target, separator, recorded_at = remainder.partition("@")
        if not is_object_id(target):
            return RecordMalformed(f"invalid refresh target for {branch!r}")
        observed = parse_utc_observation(recorded_at) if separator else None
        if separator and observed is None:
            return RecordMalformed(f"invalid UTC refresh time for {branch!r}")
        return kind, target, observed
    return value or "", None, None


def _parse_record(branch: str, fields: RecordFields) -> StackRecord | RecordMalformed:
    """Build a record from decoded fields, or report why it cannot."""
    missing = _missing_fields(fields)
    if missing:
        return RecordMalformed(
            f"the record for {branch!r} is missing {', '.join(missing)}"
        )
    if fields.parent is None:
        return RecordMalformed(
            f"the record for {branch!r} has an unreadable parent value "
            f"{fields.unreadable_parent!r}"
        )
    base = fields.base or ""
    recorded_from = fields.recorded_from or ""
    if not is_object_id(base):
        return RecordMalformed(
            f"the record for {branch!r} names a boundary that is not a full "
            f"object ID: {base!r}"
        )
    if not is_object_id(recorded_from):
        return RecordMalformed(
            f"the record for {branch!r} names a child tip that is not a full "
            f"object ID: {recorded_from!r}"
        )
    decoded = _refresh_evidence(branch, fields.evidence)
    if isinstance(decoded, RecordMalformed):
        return decoded
    evidence, target, recorded_at = decoded
    return StackRecord(
        branch=branch,
        parent=fields.parent,
        base=base,
        recorded_from=recorded_from,
        evidence=evidence,
        recorded_target=target,
        recorded_at=recorded_at,
    )


def reconcile(
    branch: str,
    fields: RecordFields,
    anchor: str | None,
    *,
    branch_exists: bool,
) -> RecordResult:
    """Combine the decoded fields and the anchor ref into one record result.

    The fields are already decoded by the Git adapter, so this decision never
    sees a configuration-key string or a stored parent spelling. Configuration
    is authoritative for values; the anchor is authoritative only for
    reachability. Configuration present with a disagreeing anchor is
    ``RecordMalformed``, never a choice between the two. Configuration present
    with a missing anchor is a valid record whose boundary is at risk, which
    the caller reports. An anchor with no configuration is ``RecordMalformed``,
    because renaming a branch carries configuration and leaves the anchor
    behind.

    Parameters
    ----------
    branch : str
        Branch the artefacts were read for.
    fields : RecordFields
        The record's typed fields, decoded from the branch's configuration
        section.
    anchor : str | None
        Commit the anchor ref names, or ``None`` when it does not exist.
    branch_exists : bool
        Whether the branch itself still exists.

    Returns
    -------
    RecordResult
        One of ``StackRecord``, ``RecordAbsent``, ``RecordMalformed``, or
        ``RecordOrphaned``.

    """
    has_artefacts = fields.is_present or anchor is not None
    if not branch_exists and has_artefacts:
        return RecordOrphaned(branch)
    for key, values in fields.repeated_values:
        if len(set(values)) > 1:
            return RecordMalformed(
                f"the record for {branch!r} has conflicting values for {key}: "
                f"{', '.join(repr(value) for value in values)}"
            )
    return _reconcile_artefacts(branch, fields, anchor)


def _reconcile_artefacts(
    branch: str,
    fields: RecordFields,
    anchor: str | None,
) -> RecordResult:
    """Resolve a record from its decoded configuration and anchor."""
    if not fields.is_present:
        if anchor is None:
            return RecordAbsent()
        return RecordMalformed(
            f"an anchor for {branch!r} exists without configuration, which is "
            "what a branch rename leaves behind"
        )
    record = _parse_record(branch, fields)
    if isinstance(record, RecordMalformed):
        return record
    # The parser accepts an uppercase ID and the writer keeps it, while Git
    # reports a ref's ID in lower case: two spellings of one object are equal.
    if anchor is not None and anchor.lower() != record.base.lower():
        return RecordMalformed(
            f"the anchor for {branch!r} names {anchor} but the configuration "
            f"names {record.base}"
        )
    return record
