"""Doubles and builders shared by the ``git-plonk`` completed-cleanup suites.

The cleanup workflow is exercised three ways over: ``test_plonk_cleanup.py``
pins the contract with readable one- and two-candidate examples,
``test_plonk_record_lifecycle.py`` and ``test_plonk_record_sweep.py`` pin what
the writes and housekeeping around a finished branch owe each other, and
``test_plonk_cleanup_properties.py`` generalises the same rules over generated
batches. All three compose one Git double and, where
a record write is asserted, one stack record double, so the rules the doubles
enforce — hard mode deletes a branch only once its worktree is gone and only
after its tip has been preserved — hold for every example and every generated
batch alike. A change to how a candidate or a record is described therefore
cannot leave the suites asserting against differently shaped adapters.
"""

from __future__ import annotations

import dataclasses
import typing as typ
from pathlib import Path
from types import SimpleNamespace

import pytest

from git_donkey import (
    plonk,
    plonk_github,
    plonk_records,
    stack_record_git,
    stack_record_ports,
    stack_records,
    stack_store,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from git import Repo

    from git_donkey import stack_writes

# A full object ID is all the lifecycle asks of a tip, and the double reports
# the same one for every branch, because no unit test inspects the commit a
# tombstone names.
RECORDED_TIP = "0" * 40

# The record work the read-only double reports, so a dry run's plan is visible
# without either record existing.
PLANNED_ORPHAN = "issue-456-orphaned"
PLANNED_STALE_TOMBSTONE = "issue-789-stale"

# Trunk ref shape a real run resolves: the fetched remote-tracking ref of the
# default branch the principal remote advertises.
TRUNK_REF = "refs/remotes/origin/main"

# The branch and directory ``git donkey`` would have created for the candidate
# worktrees the examples exercise.
WORKTREE_BRANCH = "issue-123-fix"


class FailingGitAdapter:
    """Git adapter double that plans cleanup but refuses to mutate.

    Dry-run cleanup must reuse candidate discovery while skipping destructive
    Git APIs, so ``remove_worktree`` and ``delete_branch`` fail the test if the
    planner ever invokes them. History reports the candidate under test as
    complete, so the planner reaches the mutations it must not perform.
    """

    @staticmethod
    def history_messages(ref: str) -> typ.Iterator[str]:
        """Assert the resolved trunk ref, then yield the completion marker."""
        if ref != TRUNK_REF:
            msg = "expected configured trunk ref"
            raise AssertionError(msg)
        yield marker_for(candidate(WORKTREE_BRANCH, 123))

    @staticmethod
    def skip_reason(
        worktree_path: Path,
        *,
        expected_branch: str | None = None,
        expected_commit: str | None = None,
    ) -> plonk_records._SkipReason | None:
        """Report every candidate as clean, so planning reaches the mutations."""
        return None

    @staticmethod
    def upstream_state(branch_name: str) -> plonk_records.UpstreamState:
        """Fail the test unconditionally — dry runs must not query Git remotes."""
        pytest.fail(f"dry run should not query the upstream of {branch_name}")

    @staticmethod
    def remove_worktree(worktree_path: Path) -> bool:
        """Fail the test unconditionally — dry runs must not remove worktrees."""
        pytest.fail(f"dry run should not remove worktree {worktree_path}")

    @staticmethod
    def delete_branch(
        branch_name: str,
        *,
        expected_commit: str | None = None,
    ) -> bool:
        """Fail the test unconditionally — dry runs must not delete branches."""
        pytest.fail(f"dry run should not delete branch {branch_name}")


@dataclasses.dataclass(frozen=True, slots=True)
class AdapterBehaviour:
    """Optional Git behaviour configured on a ``RecordingGitAdapter``.

    Attributes
    ----------
    skip_reasons : dict[Path, plonk_records._SkipReason]
        Preflight refusal each worktree should report.
    upstream_states : dict[str, plonk_records.UpstreamState]
        Upstream state each branch should report; unset branches report
        ``unset``.
    removal_failures : frozenset[Path]
        Worktrees that pass the preflight but whose removal Git refuses.
    deletion_failures : frozenset[str]
        Branches Git refuses to delete.
    current_commits : dict[str, str]
        Current tip each branch has moved to since selection. A worktree on
        such a branch, or a deletion of it, is refused as changed.
    fail_on_upstream : bool
        Fail the test if the upstream query is reached, proving a stronger tier
        already resolved the candidate.

    """

    skip_reasons: dict[Path, plonk_records._SkipReason] = dataclasses.field(
        default_factory=dict
    )
    upstream_states: dict[str, plonk_records.UpstreamState] = dataclasses.field(
        default_factory=dict
    )
    removal_failures: frozenset[Path] = frozenset()
    deletion_failures: frozenset[str] = frozenset()
    current_commits: dict[str, str] = dataclasses.field(default_factory=dict)
    fail_on_upstream: bool = False


class RecordingGitAdapter:
    """Git adapter double that records removals instead of performing them.

    Trunk history is driven by the ``markers`` the double yields and each
    candidate's state by the configured :class:`AdapterBehaviour`, so one batch
    can mix worktrees Git would remove with worktrees it would refuse.
    """

    def __init__(
        self,
        markers: cabc.Iterable[str],
        *,
        behaviour: AdapterBehaviour | None = None,
    ) -> None:
        """Configure the trunk markers and the behaviour scenarios."""
        self._markers = tuple(markers)
        self.behaviour = behaviour or AdapterBehaviour()
        self.skip_reasons = dict(self.behaviour.skip_reasons)
        self.upstream_states = dict(self.behaviour.upstream_states)
        self.removal_failures = set(self.behaviour.removal_failures)
        self.deletion_failures = set(self.behaviour.deletion_failures)
        self.current_commits = dict(self.behaviour.current_commits)
        self.removed: list[Path] = []
        self.deleted: list[str] = []
        # The identity arguments the sweep passed, so a test can prove the
        # guards are wired rather than merely present in the adapter.
        self.preflight_identities: list[tuple[str | None, str | None]] = []
        self.deletion_commits: list[str | None] = []

    def history_messages(self, ref: str) -> cabc.Iterator[str]:
        """Assert the resolved trunk ref, then yield the configured history."""
        if ref != TRUNK_REF:
            msg = "expected configured trunk ref"
            raise AssertionError(msg)
        yield from self._markers

    def skip_reason(
        self,
        worktree_path: Path,
        *,
        expected_branch: str | None = None,
        expected_commit: str | None = None,
    ) -> plonk_records._SkipReason | None:
        """Return the configured reason for ``worktree_path``, if it has one."""
        self.preflight_identities.append((expected_branch, expected_commit))
        current = self.current_commits.get(worktree_path.name)
        if current is not None and current != expected_commit:
            return plonk_records._SkipReason.CHANGED
        if worktree_path in self.skip_reasons:
            return self.skip_reasons[worktree_path]
        return None

    def upstream_state(self, branch_name: str) -> plonk_records.UpstreamState:
        """Return the configured upstream state for ``branch_name``."""
        if self.behaviour.fail_on_upstream:
            pytest.fail(f"upstream of {branch_name} should not be queried")
        return self.upstream_states.get(branch_name, "unset")

    def remove_worktree(self, worktree_path: Path) -> bool:
        """Record a removal request, reporting success unless told to fail."""
        if worktree_path in self.removal_failures:
            return False
        self.removed.append(worktree_path)
        return True

    def delete_branch(
        self,
        branch_name: str,
        *,
        expected_commit: str | None = None,
    ) -> bool:
        """Record a branch deletion, which must follow its worktree's removal."""
        self.deletion_commits.append(expected_commit)
        removed_branches = [path.name for path in self.removed]
        if branch_name not in removed_branches:
            msg = "hard mode deletes a branch only once its worktree is gone"
            raise AssertionError(msg)
        current = self.current_commits.get(branch_name)
        if current is not None and current != expected_commit:
            return False
        if branch_name in self.deletion_failures:
            return False
        self.deleted.append(branch_name)
        return True


class FailingStackStore:
    """Stack record double that answers reads but refuses to write.

    A dry run must classify orphans and expired tombstones with reads alone, so
    the reads report work to plan — one orphan whose record still parses, and
    one tombstone past every window — while ``preserve_tip``, ``clear_record``,
    ``sweep``, and ``prune`` fail the test if the planner reaches them. A dry
    run that reports neither the sweep nor the prune has quietly skipped the
    classification.
    """

    @staticmethod
    def expiry() -> str:
        """Report the documented retention window, applied to the stale tombstone."""
        return stack_records.DEFAULT_TOMBSTONE_EXPIRE

    @staticmethod
    def orphans() -> tuple[str, ...]:
        """Report one orphaned record for the sweep to classify."""
        return (PLANNED_ORPHAN,)

    @staticmethod
    def rescuable(orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Report every orphan as rescuable, since the planner writes nothing."""
        return tuple(orphans)

    @staticmethod
    def branch_tip(branch: str) -> str | None:
        """Report the tip a candidate's branch would have."""
        return RECORDED_TIP

    @staticmethod
    def expired(expire: str) -> tuple[str, ...]:
        """Report one tombstone for the prune to classify."""
        return (PLANNED_STALE_TOMBSTONE,)

    @staticmethod
    def preserve_tip(branch: str, tip: str) -> None:
        """Fail the test unconditionally — a dry run writes no tombstone."""
        pytest.fail(f"dry run should not entomb {branch} at {tip}")

    @staticmethod
    def clear_record(branch: str) -> None:
        """Fail the test unconditionally — a dry run clears no record."""
        pytest.fail(f"dry run should not clear the record of {branch}")

    @staticmethod
    def clear_orphan_record(branch: str) -> bool:
        """Fail the test unconditionally — a dry run clears no record."""
        pytest.fail(f"dry run should not clear the orphan record of {branch}")

    @staticmethod
    def sweep(orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Fail the test unconditionally — a dry run clears no record."""
        pytest.fail(f"dry run should not sweep orphans {orphans}")

    @staticmethod
    def sweep_outcome(
        orphans: cabc.Sequence[str],
    ) -> stack_record_ports.SweepOutcome:
        """Fail the test unconditionally — a dry run clears no record."""
        pytest.fail(f"dry run should not sweep orphans {orphans}")

    @staticmethod
    def prune(expire: str) -> tuple[str, ...]:
        """Fail the test unconditionally — a dry run deletes no tombstone."""
        pytest.fail(f"dry run should not prune tombstones older than {expire!r}")


class EntombFirstAdapter(RecordingGitAdapter):
    """Adapter that refuses to delete a branch the store has not entombed.

    The order of the writes is the whole point of preserving a tip before
    deleting the branch that names it — the tip is only readable while the
    branch names it, and the record is only safe to clear once the branch has
    gone — and neither double can observe the order alone. This one carries the
    store, so both rules are checked at the moment Git is asked for the
    deletion.
    """

    def __init__(
        self,
        markers: cabc.Iterable[str],
        records: RecordingStackStore,
        *,
        deletion_failures: cabc.Iterable[str] = (),
        behaviour: AdapterBehaviour | None = None,
    ) -> None:
        """Configure the markers, the record store, and any refusals."""
        self.records = records
        # ``asdict`` already carries ``deletion_failures``, so passing the
        # keyword beside it would be the same keyword twice. A caller that
        # names branches to refuse and also supplies a behaviour means the
        # union of the two, which is the reading a test wants.
        configured = dataclasses.asdict(behaviour) if behaviour is not None else {}
        configured["deletion_failures"] = frozenset(deletion_failures) | frozenset(
            configured.get("deletion_failures", ())
        )
        super().__init__(markers, behaviour=AdapterBehaviour(**configured))

    def delete_branch(
        self,
        branch_name: str,
        *,
        expected_commit: str | None = None,
    ) -> bool:
        """Assert the tip is preserved and the record intact, then delete."""
        entombed = [branch for branch, _ in self.records.entombed]
        if branch_name not in entombed:
            msg = "hard mode preserves a branch's tip before deleting it"
            raise AssertionError(msg)
        if branch_name in self.records.cleared:
            msg = "a branch's live record outlives the deletion that clears it"
            raise AssertionError(msg)
        return super().delete_branch(branch_name, expected_commit=expected_commit)


@dataclasses.dataclass(slots=True)
class RecordingStackStore:
    """Stack record double that records the lifecycle calls it receives.

    ``branch_tips`` decides which branches ``branch_tip`` finds; a branch it
    does not name is reported present at ``RECORDED_TIP``, because a candidate
    that reaches the branch stage of a real run is one whose branch exists.
    ``preservable`` names the orphans whose record still parses, so one sweep
    can mix the orphan it rescues with the one it only clears. ``stale`` names
    the tombstones the retention window reaches, so a test configures the
    answer to that comparison rather than a clock. ``preserve_tip`` refuses the
    names the writer's own validator refuses, which is the other way a store
    refuses a tombstone: with ``ValueError`` rather than with a failed write.
    ``entomb_failures`` and ``clear_failures`` put a refusal on either half of
    the entombment, which the writer's two writes can fail independently.
    ``unusable_expiry`` makes ``expiry`` refuse the configured window, which is
    the one read a run cannot recover from.

    The fields are named for what the reader reports rather than for the
    methods that report them: ``orphaned`` and ``stale`` cannot both be a field
    and a protocol method, and the method is the half the production store
    declares.
    """

    branch_tips: dict[str, str | None] = dataclasses.field(default_factory=dict)
    orphaned: cabc.Sequence[str] = ()
    preservable: cabc.Sequence[str] = ()
    skipped: cabc.Sequence[str] = ()
    stale: cabc.Sequence[str] = ()
    expire: str = stack_records.DEFAULT_TOMBSTONE_EXPIRE
    entomb_failures: cabc.Sequence[str] = ()
    clear_failures: cabc.Sequence[str] = ()
    unusable_expiry: bool = False
    entombed: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    cleared: list[str] = dataclasses.field(default_factory=list)
    swept: list[tuple[str, ...]] = dataclasses.field(default_factory=list)
    pruned: list[str] = dataclasses.field(default_factory=list)

    def expiry(self) -> str:
        """Return the configured window, or refuse it as a reader would."""
        if self.unusable_expiry:
            msg = (
                f"the configured {stack_store.TOMBSTONE_EXPIRE_KEY} names no "
                "past instant"
            )
            raise ValueError(msg)
        return self.expire

    def orphans(self) -> tuple[str, ...]:
        """Return the configured orphans as the tuple the protocol answers with."""
        return tuple(self.orphaned)

    def rescuable(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Return the orphans of ``orphans`` whose record still parses."""
        return tuple(branch for branch in orphans if branch in self.preservable)

    def branch_tip(self, branch: str) -> str | None:
        """Return the tip configured for ``branch``, or the default one."""
        return self.branch_tips.get(branch, RECORDED_TIP)

    def expired(self, expire: str) -> tuple[str, ...]:
        """Return the stale tombstones as the tuple the protocol answers with."""
        return tuple(self.stale)

    def preserve_tip(self, branch: str, tip: str) -> None:
        """Record a tombstone, refusing what the writer refuses, in its order.

        The writer builds the tombstone's ref path before it writes anything, so
        a name unsafe in a ref path is refused ahead of any write failure, and
        the two refusals reach a caller as different exceptions.

        Raises
        ------
        ValueError
            If the branch name would be unsafe in a ref path.
        stack_record_ports.StackRecordError
            If the tombstone cannot be written, for the configured branches.

        """
        stack_record_git.validate_ref_component(branch)
        if branch in self.entomb_failures:
            msg = f"cannot write the tombstone for {branch!r}"
            raise stack_record_ports.StackRecordError(msg)
        self.entombed.append((branch, tip))

    def clear_record(self, branch: str) -> None:
        """Record a cleared live record, refusing the configured branches.

        Raises
        ------
        stack_record_ports.StackRecordError
            If the record cannot be cleared, for the configured branches. The
            writer reports a refused ref deletion this way, so a caller that
            has already deleted the branch sees the same exception it would
            have seen from the store.

        """
        if branch in self.clear_failures:
            ref = stack_record_git.base_ref_path(branch)
            msg = f"cannot delete {ref!r}: the ref is locked"
            raise stack_record_ports.StackRecordError(msg)
        self.cleared.append(branch)

    def clear_orphan_record(self, branch: str) -> bool:
        """Clear the record as the guarded call does, refusing the configured names.

        The branch the sweep deletes is gone by the time this is asked for, so
        the guard finds nothing to protect and the double's own refusal and
        recording behaviour is what the run sees.

        Returns
        -------
        bool
            Always ``True``: the double's branch is gone, so the clear happens.
        """
        self.clear_record(branch)
        return True

    def sweep(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Record a sweep, preserving the orphans whose record still parses."""
        return self.sweep_outcome(orphans).rescued

    def sweep_outcome(
        self, orphans: cabc.Sequence[str]
    ) -> stack_record_ports.SweepOutcome:
        """Record a sweep and report rescued, cleared, and skipped names apart."""
        self.swept.append(tuple(orphans))
        skipped = frozenset(self.skipped)
        rescued = tuple(
            branch for branch in self.rescuable(orphans) if branch not in skipped
        )
        rescued_set = frozenset(rescued)
        cleared = tuple(
            branch
            for branch in orphans
            if branch not in rescued_set and branch not in skipped
        )
        skipped_names = tuple(branch for branch in orphans if branch in skipped)
        return stack_record_ports.SweepOutcome(
            rescued=rescued, cleared=cleared, skipped=skipped_names
        )

    def prune(self, expire: str) -> tuple[str, ...]:
        """Record a prune, deleting the tombstones the window reaches."""
        self.pruned.append(expire)
        return tuple(self.stale)


class UnnameableStackStore(RecordingStackStore):
    """Store double that refuses a name Git will not accept in a ref path.

    A branch read out of the record namespace need not be one Git will accept
    back: ``refs/stack-bases/-x`` is a ref Git itself would write, and the
    anchor path built from it raises ``ValueError`` rather than reporting an
    orphan. Both the dry run and the writing run read every orphan's anchor
    through ``rescuable``, so both refuse here: a run that only reports what it
    would do must stop on exactly the names the writing run stops on.
    """

    @staticmethod
    def _refusal(orphans: cabc.Sequence[str]) -> str:
        """Return the refusal an anchor built from this name raises."""
        return f"invalid ref path component {next(iter(orphans))!r}: it begins with '-'"

    def rescuable(self, orphans: cabc.Sequence[str]) -> tuple[str, ...]:
        """Refuse the orphan list while classifying a sweep."""
        msg = self._refusal(orphans)
        raise ValueError(msg)


def candidate(branch_name: str, issue_number: int) -> plonk_records._PlonkCandidate:
    """Return the candidate git donkey creates for ``branch_name``.

    Parameters
    ----------
    branch_name : str
        Branch, and worktree directory name, of the candidate.
    issue_number : int
        Issue number the branch marker refers to.

    Returns
    -------
    plonk_records._PlonkCandidate
        The candidate, marked complete by the matching issue marker.

    """
    return plonk_records._PlonkCandidate(
        branch_name=branch_name,
        worktree_path=Path(f"/repo.worktrees/{branch_name}"),
        marker=f"(#{issue_number})",
        issue_number=issue_number,
    )


def marker_for(candidate: plonk_records._PlonkCandidate) -> str:
    """Return the trunk history line that marks ``candidate`` complete."""
    return f"Merge pull request {candidate.marker}"


def _stanza_for(candidate: plonk_records._PlonkCandidate) -> dict[str, object]:
    """Return the parsed worktree stanza ``candidate`` came from."""
    stanza: dict[str, object] = {
        "branch": f"refs/heads/{candidate.branch_name}",
        "worktree": candidate.worktree_path,
    }
    if candidate.commit_id is not None:
        stanza["HEAD"] = candidate.commit_id
    if candidate.is_locked:
        stanza["locked"] = True
    return stanza


def cleanup_context(
    candidates: cabc.Iterable[plonk_records._PlonkCandidate],
    *,
    remote_url: str = "",
    invoking_worktree: Path | None = None,
) -> plonk_records._PlonkContext:
    """Return the repository state a completed cleanup of ``candidates`` sees.

    Parameters
    ----------
    candidates : collections.abc.Iterable[plonk_records._PlonkCandidate]
        Candidates whose worktree stanzas the context reports.
    remote_url : str, optional
        Raw URL configured for the principal remote. Empty means no GitHub
        fallback can be derived from it.
    invoking_worktree : Path | None, optional
        Worktree the sweep was invoked from, which it never removes.

    Returns
    -------
    plonk_records._PlonkContext
        Context holding one stanza per candidate.

    """
    return plonk_records._PlonkContext(
        repo_home=typ.cast("Repo", SimpleNamespace()),
        stanzas=[_stanza_for(one) for one in candidates],
        worktrees_root=Path("/repo.worktrees"),
        anchor_dir=Path("/repo"),
        trunk_ref=TRUNK_REF,
        invoking_worktree=invoking_worktree,
        remote="origin",
        branch="main",
        github_repository=plonk_github.parse_github_remote_url(remote_url),
    )


@dataclasses.dataclass(frozen=True, slots=True)
class CleanupRunOptions:
    """Optional inputs to one ``run_cleanup`` invocation.

    Attributes
    ----------
    dry_run : bool
        Whether to plan the work without mutating the adapter.
    no_github : bool
        Whether to disable the GitHub merged-pull-request fallback.
    upstream_gone : bool
        Whether a gone upstream branch counts as completion evidence.
    github_lookup : plonk_github.MergedPullRequestLookup | None
        Injected merged-pull-request lookup, bypassing the real ``gh`` tool.
    context : plonk_records._PlonkContext | None
        Repository state to run against. Defaults to one derived from the
        candidates with no GitHub remote.
    records : object | None
        Record-store double the sweep reads and writes through. ``None`` uses
        :class:`RecordingStackStore`, which reports no orphans and no stale
        tombstones and holds a tip for every branch.

    """

    dry_run: bool = False
    no_github: bool = False
    upstream_gone: bool = False
    github_lookup: plonk_records.MergedPullRequestLookup | None = None
    context: plonk_records._PlonkContext | None = None
    records: object | None = None


_DEFAULT_RUN_OPTIONS = CleanupRunOptions()


def cleanup_surfaces(
    adapter: object,
    records: object | None = None,
) -> plonk._CleanupSurfaces:
    """Return the Git and record surfaces a cleanup run cleans through.

    Parameters
    ----------
    adapter : object
        Any double exposing the adapter's history, skip, and mutation surface.
    records : object | None, optional
        Any double exposing the stack record surface the lifecycle uses,
        defaulting to one holding no orphans, no tombstones, and a branch for
        every candidate.

    Returns
    -------
    plonk._CleanupSurfaces
        The adapter double beside the record double the run reads and writes.

    """
    return plonk._CleanupSurfaces(
        adapter=typ.cast("plonk_records._GitPort", adapter),
        records=typ.cast(
            "stack_writes.StackRecordWriter",
            RecordingStackStore() if records is None else records,
        ),
    )


def run_cleanup(
    candidates: cabc.Iterable[plonk_records._PlonkCandidate],
    target: object,
    mode: plonk._PlonkMode,
    *,
    options: CleanupRunOptions = _DEFAULT_RUN_OPTIONS,
) -> plonk._PlonkResult:
    """Run completed cleanup for ``candidates`` against doubles.

    ``target`` is either a bare Git adapter double, which is paired with the
    record double ``options`` names, or a pair of surfaces from
    :func:`cleanup_surfaces`. A suite asserting the record lifecycle names both
    doubles through the pair; a suite asserting the tier rules stays with the
    adapter alone. The dry-run flag is an option field rather than a keyword of
    its own, so the two suites set it the same way.

    Parameters
    ----------
    candidates : collections.abc.Iterable[plonk_records._PlonkCandidate]
        Candidates to clean up.
    target : object
        Any double exposing the adapter's history, skip, and mutation surface,
        or a :class:`plonk._CleanupSurfaces` pairing an adapter with a record
        store.
    mode : plonk._PlonkMode
        Cleanup mode to run.
    options : CleanupRunOptions, optional
        Tier, dry-run, and record-store options for the sweep.

    Returns
    -------
    plonk._PlonkResult
        What the run reports it removed, skipped, left unverified, and
        preserved.

    """
    surfaces = (
        target
        if isinstance(target, plonk._CleanupSurfaces)
        else cleanup_surfaces(target, options.records)
    )
    context = (
        options.context if options.context is not None else cleanup_context(candidates)
    )
    return plonk._run_completed_cleanup(
        context,
        mode,
        surfaces,
        options=plonk._CleanupOptions(
            dry_run=options.dry_run,
            no_github=options.no_github,
            upstream_gone=options.upstream_gone,
            github_lookup=options.github_lookup,
        ),
    )


def second_worktree(
    shared: plonk_records._PlonkCandidate,
) -> plonk_records._PlonkCandidate:
    """Return a second completed worktree checked out on ``shared``'s branch.

    Two worktrees can hold one branch, and the sweep treats each as a candidate
    while deleting the branch only once. The second candidate names itself by
    branch and takes a directory of its own, so the adapter and the store see
    two worktrees for one branch.

    Parameters
    ----------
    shared : plonk_records._PlonkCandidate
        The candidate whose branch both worktrees check out.

    Returns
    -------
    plonk_records._PlonkCandidate
        A second candidate on the same branch, with its own worktree path.

    """
    return dataclasses.replace(
        shared,
        worktree_path=Path(f"/repo.worktrees/{shared.branch_name}-second"),
    )


class SecondCheckoutAdapter(RecordingGitAdapter):
    """Adapter that refuses a branch's deletion while a second worktree holds it.

    Git refuses to delete a branch another worktree has checked out, so the
    first candidate on a shared branch writes its tombstone and is then refused.
    Removing the second worktree lifts the refusal, which is the sequence the
    duplicate-reporting finding is about.
    """

    def __init__(self, markers: cabc.Iterable[str], held_branch: str) -> None:
        """Configure the markers and the branch the second worktree holds."""
        super().__init__(markers)
        self.held_branch = held_branch
        self._refused = False

    def delete_branch(
        self,
        branch_name: str,
        *,
        expected_commit: str | None = None,
    ) -> bool:
        """Refuse the held branch once, then behave as the base adapter."""
        if branch_name == self.held_branch and not self._refused:
            self._refused = True
            self.deletion_commits.append(expected_commit)
            return False
        return super().delete_branch(branch_name, expected_commit=expected_commit)


@dataclasses.dataclass(slots=True, kw_only=True)
class TransientEntombStore(RecordingStackStore):
    """Store whose first preservation of one branch is refused.

    The refusal is the transient failure the finding is about: a store that
    cannot write a tombstone once and can the next time, which a later candidate
    on the same branch exercises.
    """

    refuse_once: str
    refused: bool = False

    def preserve_tip(self, branch: str, tip: str) -> None:
        """Refuse ``branch``'s first preservation, then behave as the base."""
        if branch == self.refuse_once and not self.refused:
            self.refused = True
            msg = f"cannot write the tombstone for {branch!r}: the ref is locked"
            raise stack_record_ports.StackRecordError(msg)
        # With ``slots=True`` the dataclass decorator recreates the class, so a
        # zero-argument ``super()`` bound at definition time refers to the
        # discarded class object; call the base explicitly instead.
        RecordingStackStore.preserve_tip(self, branch, tip)
