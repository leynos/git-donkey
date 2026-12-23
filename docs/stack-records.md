# The shared stack record

Three commands in this package now agree about one artefact. `git donkey`
writes a **stack record** when it creates a branch from a base that is not the
trunk; `git wheresat` reads that record as its strongest evidence and refreshes
it under `--record`; `git plonk` converts it into a **tombstone** before it
deletes the branch and sweeps records whose branch has gone.

The record exists because the two commands either side of it used to undo each
other. `git donkey` resolved the base commit at branch birth and then discarded
it, so the only way to recover the fact later was forensics. `git plonk --hard`
deletes a completed branch with `git branch -D`, which removes the branch ref,
its reflog, and the whole `branch.<name>` configuration section with it, so the
forensics had nothing left to read. One observation made at the instant it was
true is worth more than any amount of reconstruction, and one preserved tip is
worth more than a reflog that no longer exists.

For screen readers: The following diagram traces one stack record from the
branch birth that creates it, through the reads and refreshes `git wheresat`
performs, to the tombstone `git plonk` writes when it deletes the branch, and
finally to the prune that removes the tombstone after the retention window. A
second entry point, the sweep, reaches the same prune for a record whose branch
has already gone.

```mermaid
flowchart TD
    Birth["git donkey creates a<br/>stacked branch: write the<br/>record and the anchor ref"]
    Read["git wheresat reads<br/>the record as attested<br/>boundary evidence"]
    Refresh["git wheresat --record<br/>refreshes the record<br/>after a restack"]
    Delete["git plonk deletes the<br/>branch: write a tombstone,<br/>then remove the record"]
    Sweep["git plonk sweeps records<br/>whose branch is already gone<br/>into tombstones"]
    Prune["git plonk prunes tombstones<br/>older than the retention window"]
    Gone["no trace remains"]

    Birth --> Read
    Read --> Refresh
    Refresh --> Read
    Read --> Delete
    Delete --> Prune
    Sweep --> Prune
    Prune --> Gone
```

_Figure 1: the stack-record lifecycle across three commands._

## Decision

There is exactly one record format, one pair of owning modules, and one
lifecycle. No command parses a record key, builds a record ref path, or decides
the lifecycle for itself; each command reaches the artefact through
`git_donkey.stack_records` for the typed record values and pure decisions,
`git_donkey.stack_record_git` for the Git storage vocabulary (namespaces, ref
paths, component encoding, configuration keys, and the stored parent spelling),
`git_donkey.stack_record_ports` for the reader protocol and bounded errors,
`git_donkey.stack_store` for every read, and `git_donkey.stack_writes` for
every write.

The alternative — a private format per command — was rejected because three
private parsers of one artefact diverge, and the divergence is silent: the
writer and the reader disagree about a key name, and the reader reports a
missing record rather than a bug. One format module and one store module cannot
diverge from themselves.

The commands stay ignorant of each other. Neither `git donkey` nor `git plonk`
learns anything about pull requests, squash merges, or evidence tiers; they
read and write one small versioned record through the same interface
`git wheresat` reads it through. That is the whole interoperability contract,
and it is a hard constraint rather than a follow-up.

## Record format

A record is split across two artefacts with different lifetimes, and each is
authoritative for the thing it is actually good at.

Configuration holds the **values**, under four keys in the branch's own
configuration section:

| Key                                     | Holds                                              |
| --------------------------------------- | -------------------------------------------------- |
| `branch.<branch>.stackParent`           | the parent's identity, versioned                   |
| `branch.<branch>.stackBase`             | the boundary commit, a full object ID              |
| `branch.<branch>.stackBaseRecordedFrom` | the child tip observed when written                |
| `branch.<branch>.stackBaseEvidence`     | evidence kind and optional refresh target and time |

_Table 1: the four configuration keys that carry a record's values._

A refresh writes `stack-record-refreshed@v1:<JSON>` into the evidence field.
The compact JSON array stores the boundary, recorded child tip, stored parent
spelling, target, UTC start and UTC completion in that order. The first three
bind the observations to independently stored identity fields. Readers reject a
mismatch before exposing a target or interval to the domain. The tuple is
reversible and independent of delimiter characters inside parent names.

The start is captured before lock admission. After writing the identity fields,
the writer publishes one evidence value with a null completion bound.
Successful publication of that value is the primary commit point. The record is
complete, readable and authoritative from then on, and is never rolled back
afterwards. Caller-supplied completion bounds are discarded before primary
publication.

The writer samples completion only after this commit point, then attempts to
annotate the bound while retaining the lock. The annotation is optional
ordering metadata. A normal clock or annotation failure preserves primary
success and warns that completion metadata could not be confirmed through the
command's existing warnings path. The annotation may already have applied
before Git reported failure, so this warning does not assert its absence.
Missing completion cannot prove that integration followed the refresh. Keyboard
interruption after commit propagates without rollback. Malformed metadata,
invalid UTC timestamps and mismatched identities make a record malformed.

Released bare birth, refreshed and unclassified kinds remain readable without
migration and supply no target or interval. Delimiter-only extended spellings
from development versions were never released and are rejected. Stop older
record writers before using the new writer. Concurrent use of older and new
writers is unsupported. The binding detects an older writer changing identity
under new evidence, but it does not coordinate writers that omit this protocol.

The anchor ref `refs/stack-bases/<encoded-branch>` holds the same boundary
commit as `stackBase`. It exists to keep that commit reachable, so `git gc`
cannot collect the object a surviving child depends on. It is the reachability
anchor and nothing more.

The primary tombstone is the ref `refs/stack-tombstones/<encoded-branch>`,
alone. It names the tip the branch had when it was deleted, and it carries no
configuration of its own: `git plonk` writes the tombstone _before_ it deletes
the branch, while the branch still names that tip, so the tombstone
deliberately holds nothing but the commit and leaves the live record and its
section to be cleared once the deletion has happened.

When a reused branch name produces a tip that does not descend from the tip
already held, the earlier tip is retained at
`refs/stack-tombstone-generations/<encoded-branch>/<tip>` before the primary
ref is replaced or retired. Successful record creation retires the primary
tombstone, so a completed lifecycle does not leave live and primary-tombstone
states for one branch together; an interrupted or refused cleanup may leave the
primary tombstone beside the branch's live record for recovery. The generation
ref keeps the earlier incarnation as evidence for a child stacked on it.
Generations are archived history rather than live state: they may coexist with
a live record or a newer primary tombstone, and each expires under the
retention window from its own reflog.

`<encoded-branch>` is the branch name percent-encoded into a single ref path
component: `%` becomes `%25`, then `/` becomes `%2F`, so a branch named
`feature/child` is stored at `refs/stack-bases/feature%2Fchild`. Every other
character is left as it is. The encoding is what keeps a hierarchical branch
recordable: a ref path component cannot itself hold a slash, so no encoded name
is a path prefix of another, and the writer never has to refuse the nested name
because a same-named parent already holds a ref.

`stackParent` values are versioned so that a later revision can add a field
without a reader from this revision misinterpreting it:

```plaintext
v1:branch:<branch-name>
v1:pr:<owner>/<repository>#<number>
```

Git returns configuration variable names in lower case, so every lookup is
case-insensitive and the canonical spellings above are the lower-case ones. The
object IDs are full, never abbreviated; a record that named an abbreviation
would stop resolving as soon as an unrelated object shared the prefix.

The `v1:branch:` value is a ref-safe branch spelling. `git donkey` stores the
base it selected when that base names a branch the record can name and is not
the trunk: a local branch name such as `main`, `release/fix`, or a literal local
`origin/main`, a fully qualified `refs/heads/<branch>` value, or a bare name
that exists only on the principal remote. A bare name that exists only on the
principal remote is localized into a local tracking branch before creation, and
its record stores that bare branch name; it is recorded only when the non-trunk
and record checks pass.

`_normalize_explicit_base` preserves a `refs/` value or literal local branch
name as written. When no such local branch exists and a configured
`<remote>/<branch>` remote-tracking ref does, it canonicalizes the base to
`refs/remotes/<remote>/<branch>`. Because `_resolve_base` classifies a
remote-tracking ref as not a local branch, a base normalized that way produces
no birth record and the branch is created unrecorded. This differs from a bare
remote-only `main`, which is localized and recorded when the non-trunk and
record checks pass. Tags, object IDs, and revision expressions are likewise
ineligible and create the branch unrecorded.

Readers classify a stored value by its spelling: a `refs/remotes/` value names
a remote-tracking ref and is read directly, while any other value names a local
branch, with a leading `refs/heads/` removed for the branch name. The birth
writer does not itself write a remote-tracking parent.

### Refresh observation time

The versioned evidence tuple carries the resolved target and aware UTC start
and completion observations. The adapter rejects malformed timestamps and
non-zero offsets. Released legacy kinds remain readable without observations.
The
[recovery design](squash-restack-boundary-recovery.md#refresh-observation-time)
defines how the interval affects evidence strength.

## Who writes what

- **Birth — `git donkey`.** When it creates a branch from a base that is not
  the trunk — neither the base ref nor the commit it resolved to is the
  trunk's, so a branch cut from a feature branch that still points at the trunk
  tip is not stacked — it writes a record naming the parent branch and the
  frozen base commit. This is the strongest possible evidence, because it is an
  exact observation made at the instant the fact was true. A branch created
  from the trunk is not stacked and gets no record: writing one would make
  every branch look stacked, and a boundary would be offered for branches that
  never had a parent.
- **Life — `git wheresat`.** It reads the record as its highest-precedence
  evidence, validates it against everything else it can observe, and under
  `--record` refreshes it after a restack, with an expected-old check so a
  concurrent writer loses rather than silently overwriting. The command keeps
  its first record observation through assessment. Under the shared mutation
  lock the writer compares the complete decoded record before the anchor
  compare-and-swap and holds the lock through any rollback. Equivalent repeated
  values compare equal. A changed tip, parent or evidence conflicts even if the
  anchor has stayed still.
- **Death — `git plonk`.** Before deleting a branch it preserves that branch's
  tip by writing `refs/stack-tombstones/<encoded-branch>`, deletes the branch,
  and clears the live record once the branch has gone. An earlier primary tip
  the new one does not reach is first retained at
  `refs/stack-tombstone-generations/<encoded-branch>/<tip>`, so reusing a
  branch name does not discard the parent head an older child still needs. On
  every completed run — every mode but `--soft`, which leaves Git state
  untouched — it sweeps records orphaned by a plain `git branch -d`, and prunes
  tombstones older than the retention window. Cleanup is already plonk's job;
  this makes it the garbage collector for the stack namespace too.

A branch with no record of its own is still entombed. That is the common case,
not an edge case: a parent created from the trunk is not itself stacked, so it
has no record, yet its tip is exactly what a surviving child needs. Preserving
the tip is required rather than optional, because `git branch -D` bypasses the
merged-status check, so it is the deletion that loses the tip when no tombstone
precedes it. A refusal is still possible: Git refuses a branch that another
worktree holds checked out, and a reference-transaction hook can refuse any
deletion at all. The three writes are therefore ordered around the deletion —
the tombstone while the branch still names its tip, then the deletion, then the
clear — so a refused deletion leaves the branch with the record that attests
its own boundary, and a run reports that refusal rather than treating it as a
fatal error.

## Reconciliation

The reader combines the two artefacts into one result, and the result is a
first-class state rather than an error:

- `StackRecord` — the configuration holds a complete, parseable record, and the
  anchor either agrees with `stackBase` or is absent. An absent anchor leaves
  the record usable, because configuration is authoritative for values; the
  caller reports it, because the boundary's object is then reachable only
  through the branch itself.
- `RecordAbsent` — no configuration and no anchor, for a branch that exists or
  does not. This is the ordinary state of most branches.
- `RecordMalformed` — an anchor without configuration, a value that does not
  parse, or an anchor that disagrees with `stackBase`. A disagreement is
  reported, never resolved by preferring one artefact.
- `RecordOrphaned` — a record whose branch no longer exists. It is reported and
  swept, and it is never used as evidence.

Configuration being authoritative for values is forced by measurement rather
than chosen for symmetry. `git branch -m <old> <new>` carries the whole
`branch.<old>` section to `branch.<new>` and leaves
`refs/stack-bases/<encoded-old>` exactly where it was, so a ref-authoritative
design would silently lose the record on every rename. Conversely
`git branch -D` destroys the configuration section entirely, which is why the
tombstone has to be a ref. Splitting the roles makes each artefact
authoritative for what it is good at, and turns the one case where they
disagree into a reportable malformed record rather than a coin toss.

## Namespace invariant

The record namespace is a subset of the branch namespace: after any
`git donkey` or `git plonk` run, every `refs/stack-bases/<encoded-branch>` has
a corresponding `refs/heads/<branch>`.

Historical note: before the branch name was encoded, a Git reference and a
reference directory could share a path. With `refs/stack-bases/alpha` present,
creating `refs/stack-bases/alpha/beta` failed with "cannot lock ref … 'alpha'
exists", so an orphaned record for `alpha` made the branch `alpha/beta`
unrecordable and, once a tombstone had to precede its deletion, unremovable.
Encoding the branch name to one path component removed that collision at its
source: no encoded ref path is a prefix of another, whatever the branches are
named, so the write the parent's record used to block now succeeds.

The subset is still the invariant, and it is maintained by three mechanisms.
The reader reports a record with no branch as orphaned and never uses it as
evidence. `git plonk` sweeps orphans into tombstones on every completed run —
not `--soft`, which leaves Git state untouched. And the writer still treats a
Git refusal while creating an anchor as a conflict it reports rather than a
crash, as a defensive check against a layout fault no encoding can cause.

## Retention

Tombstones expire. `git plonk` prunes those older than `stack.tombstoneExpire`,
which defaults to 90 days: the same horizon as Git's own `gc.reflogExpire`, so
a tombstone lasts exactly as long as the reflog it stands in for would have.
The reader's expiry check obtains the current instant and the cutoff an
expression names through an injected `StackRecordClock` port; the default
adapter reads the host clock and parses the expression with Git's date grammar,
so tests can supply a fixed instant without backdating reflogs.

Tombstones preserve the tip only, not the reflog. The consequence is stated
plainly because it is a real limitation: a tombstone rescues the parent's
identity and the `parent-history-intact` gate for a surviving child, while the
original reflog history is lost. The preserved tip can still supply a fork
point when it equals the commit the child forked from, because
`git merge-base --fork-point` can use that recorded tip as a derived candidate;
it need not equal the birth boundary after the parent moved.

Preserving every incarnation a branch's reflog held would need one ref per
incarnation and an expiry policy per ref, for a case — recovering a superseded
force-push of a deleted parent — that a pull request's head ref covers better.
An incompatible earlier tombstone is retained as a generation instead, because
a reused branch name can leave a surviving child whose boundary descends only
through the earlier incarnation.

## Operational notes

A record is local to one clone. Neither the configuration keys nor the anchor
ref travels to another clone, so recovery from elsewhere still depends on the
forensic ladder in
[Squash-restack boundary recovery](squash-restack-boundary-recovery.md), or on
a shared record written into a pull request body.

A record is removed with:

```shell
# ENCODED is BRANCH with % written as %25 and / written as %2F;
# for a name with neither, ENCODED is BRANCH unchanged.
git update-ref -d "refs/stack-bases/$ENCODED"
git config --local --unset "branch.$BRANCH.stackParent"
git config --local --unset "branch.$BRANCH.stackBase"
git config --local --unset "branch.$BRANCH.stackBaseRecordedFrom"
git config --local --unset "branch.$BRANCH.stackBaseEvidence"
```

That is the removal the record's own writer performs, and it leaves the rest of
the branch section alone: a tracking branch keeps its `remote` and `merge`, and
any other setting of the branch survives. The shortcut for a section that holds
nothing but the record is
`git config --local --remove-section "branch.$BRANCH"` (adding
`2>/dev/null || true` where the section may already be gone), and it takes
every other setting with it. Removing the record for a branch that still exists
leaves nothing to clean up; the sweep only concerns records whose branch is
already gone.

A deletion through plain Git is the one case the record cannot answer for.
`git branch -D` removes the whole `branch.<name>` section along with the
branch, so the only artefact left is the anchor, which holds the base and not
the tip. The sweep reports such an orphan and clears it, but there is no
recorded tip left for it to preserve, and `git plonk` cannot tombstone a branch
nobody asked it to delete. A branch recreated between the orphan listing and
its sweep turn keeps its record and is reported as skipped, apart from the
records genuinely cleared with no tip to preserve. A deletion that removes only
the ref — `git update-ref -d refs/heads/<name>`, as some scripts and other
tools do — leaves the configuration behind, and there the sweep does salvage
the tip it recorded.

## Verification contract

The domain model and its decisions are pinned by
`tests/unit/test_stack_records.py`: returning `RecordAbsent` for a branch with
neither artefact, reconciling typed `RecordFields` against the anchor, returning
`RecordMalformed` for each disagreement or unreadable value, and the pure
stacking decision. The Git storage vocabulary is pinned by
`tests/unit/test_stack_record_git.py`: round-tripping a record through render
and parse, rejecting a truncated or unversioned `stackParent`, the
configuration-key spellings, and the component encoding — an encode/decode
round trip for a flat name, a hierarchical one, a name holding `%`, and a name
holding the literal text `2F`, and that a parent's encoded ref path is not a
prefix of its child's. `tests/unit/test_stack_store.py` pins the namespace
invariant by comparing `git for-each-ref refs/stack-bases/` against
`refs/heads/` after each lifecycle operation, and writes a `release` anchor and
then a `release/fix` anchor in a real repository to prove both refs exist
afterwards.

The lifecycle is pinned by `tests/integration/test_stack_record_lifecycle.py`,
a Hypothesis `RuleBasedStateMachine` over the operations create, refresh,
rename, entomb, delete-via-plonk, delete-via-git, delete-by-ref-surgery, sweep,
and prune, run against a real temporary repository. After every step it reads
`refs/heads/`, `refs/stack-bases/`, and `refs/stack-tombstones/` in one
`for-each-ref` (decoding each record ref's component) and the `branch.*`
sections in one `config --list`, reconciles them, and asserts that for any
branch exactly one of the three primary states holds — no record, a live
record, or a primary tombstone — that the records whose branch has gone are
exactly the orphans the store reports, and that the subset invariant still
holds. Retained generation tombstones are archived evidence outside that
exclusivity check and may coexist with either state; the generation retention
tests in `test_stack_store.py`, `test_stack_store_clearing.py`, and
`test_stack_store_tombstones.py` cover their creation and expiry. Its `start`
rule reaches a tombstone, a refresh, and an orphan before the first step is
generated, because the generator does not reach them reliably: a generated step
draws one of a subset of the enabled rules, and over twenty runs a refresh was
reached in fifteen of them. The negative control is a record written beside a
tombstone by hand, which the exclusivity check must reject.

The four ways a record write is refused — the store's conflict class, its base
error, the ``ValueError`` its ref-path validation raises, and an unwrapped
``GitCommandError`` — are pinned apart in
`tests/integration/test_stack_record_refusal.py`, which runs the whole
`git donkey` command against a store that refuses the write and asserts the
refusal is reported as a missing record rather than a failed worktree.

The three commands' use of the record is pinned behaviourally:
`tests/integration/features/git_donkey_stack.feature` covers birth in both
directions, `tests/integration/features/git_plonk_stack.feature` covers
tombstoning, sweeping, pruning, and the dry run, and
`tests/integration/features/git_wheresat.feature` covers a child still finding
its parent after `git plonk --hard` has deleted that parent's branch.

### Typed UTC observations

The shared timestamp codec in `git_donkey.utc_observations` belongs to the
record and GitHub translation boundaries. `StackRecord.recorded_at` and
`GraphFacts.recorded_at` carry aware UTC `datetime.datetime` values.
`ParentPullRequest.merge_instant` carries the validated forge instant.
`merged_at` keeps the original provider spelling for existing reports. The real
and fake adapters populate both representations consistently. Malformed, naive
and non-UTC provider timestamps produce an unknown merge instant. Malformed
stored timestamps make the record malformed.

Gate 8 compares typed instants and rounds down to whole seconds. It parses no
stored timestamp spelling. Chronological outcomes state their synchronized
clock assumption explicitly and remain an inference under that assumption.

When a squash excludes the recorded boundary, a birth record alone cannot
establish the order of integration. The report omits that record from its
supporting evidence. A pull request head that independently establishes the
same boundary still supports replay. This also applies to forked parents.

The Git storage adapter decodes the evidence wire field through
`git_donkey.stack_record_evidence` before constructing `RecordFields`. The
domain receives the evidence kind, target, typed observations and explicit
`evidence_error` separately. The domain model imports neither that codec nor
the timestamp parser. Known incomplete publication attempts rollback before
releasing the mutation lock. Post-commit clock and annotation failures preserve
the successful primary and return a safe warning. An unrepaired partial
publication remains malformed.

### Concurrent refresh publication

After the anchor compare-and-swap succeeds, the writer publishes the reserved
malformed evidence marker `stack-record-refreshed@` before changing any
configuration fields. The primary evidence value is written after the parent,
boundary and recorded child tip. This successful write is the point of no
return. Readers see the previous record, a malformed in-flight record, or the
successful start-only record. A subsequent optional annotation may add the
completion bound. Both readable versions bind observations to the same
identity, so a reader cannot apply an old interval to changed fields. Reader
queries create no files and acquire no record mutation lock.

If primary evidence cannot be written while configuration is locked, the marker
stays malformed even when the boundary is unchanged. Before commit, rollback
restores the anchor by compare-and-swap, then publishes the marker before
restoring configuration. Previous evidence is restored last only after every
earlier restoration step succeeds. If the marker cannot be published,
configuration edits stop while preserving the attempted anchor restoration. An
unrepaired pre-commit publication remains malformed.

After commit, there is no rollback. Ordinary completion-clock or annotation
failures preserve the successful primary and return an unconfirmed-metadata
warning without changing the success status. A failed clock leaves start-only
evidence; an annotation may have applied before its acknowledgement failed.
Keyboard interruption propagates while preserving that record. Operators should
inspect the stored record before retrying an interrupted refresh. Creation
retains its existing publication order and recovery behaviour.

### Uncertain publication acknowledgement

A final evidence call can apply its Git write and then report an error or
interruption. The writer probes the current record under its existing lock. An
exact primary-record match confirms commit. A successfully read pending marker
proves publication incomplete and allows rollback. An unreadable probe or
another observed state leaves publication unknown, so no rollback occurs.

A confirmed commit after a reported Git error returns success with a static
warning and retains the start-only record. An unknown error outcome raises
`StackRecordPublicationUncertainError` and requires inspection before retrying.
A `KeyboardInterrupt` raised by the original write propagates with a static
note naming confirmed or unknown publication when the probe completes.
Cancellation during the probe propagates directly and leaves its unknown
outcome untouched. Probe and annotation diagnostics are never interpolated into
warnings or those notes.

The recovery probe uses the writer's bound `read` method, which discards cached
configuration listings on entry and exit. Substituted readers retain this
freshness obligation. A `KeyboardInterrupt` during the probe propagates and
leaves possible publication untouched. Recovery outcomes use the bounded
`stack_record_recovery` operation, with `success` for a confirmed primary,
`rejected` for a pending marker and `unverified` for an unreadable or cancelled
probe. Its span times the lock-held read without exposing branch names, object
identities, paths or diagnostics.

### Restoration outcomes

`restore_configuration()` and the Git writer's `_undo_write()` return a boolean
restoration outcome. It is true only when the anchor and every required
configuration step complete. An anchor refusal, an unwritable invalid marker,
or any failed unset or add makes the result false. Evidence stays unpublished
when an earlier restoration step failed. An unavailable marker stops further
configuration edits after the anchor repair was attempted.

Tombstone repair counts an unchanged prior tip as restored. It recreates a
missing tombstone using an absence-only compare-and-swap, while a different tip
is preserved and reported as incomplete restoration.

Create and refresh consume that result without replacing the original write
failure. `StackRecordError.restoration_complete` is `None` when no rollback ran,
`True` after complete restoration and `False` after incomplete restoration.
The original exception object, arguments and cause remain intact. Incomplete
restoration remains typed state in the domain error. Its original `str()`,
arguments and cause are preserved. The adapter's `error_text()` renderer adds
static inspection guidance to create and refresh command output; the result
boundary uses `restoration_note()` for exception notes. `KeyboardInterrupt`
retains its identity and gets the same static note. A new interruption during
repair still propagates. These outcomes describe completion of the repair
steps, not an independent verification against writers that ignore the lock.

The `stack_record_restore` observation reports `success` or `failure`, with
`stack_record_rollback_incomplete` for incomplete repair. No repair diagnostic,
branch, path or object identity enters the observation. The primary operation
still fails; rollback never converts a failed write to success or changes a
successfully committed write. Operators must inspect an incomplete repair
before retrying, including when its unchanged fields happen to remain readable.

### Explicit refresh inputs and typed outcomes

The refresh port requires `completion_clock` alongside `expected_record`.
Command composition chooses the production UTC callable once and passes it
through `RefreshWriter`; lower write helpers have no default clock. Direct
Python callers supply their own UTC callable on each refresh. Birth, cleanup
and read-only writer operations need no refresh clock.

Primary publication and recovery return four typed outcomes:
`CommittedPublication`, `IncompletePublication`, `UnknownPublication` and
`InterruptedPublication`. Each retains the relevant original failure and any
explicit restoration state without mutating an exception.
`stack_record_refresh_result` chooses the caller's error or warning and owns
the single re-raise boundary that attaches restoration status and static notes.
`stack_record_refresh_messages` only renders text. The write port returns
`RefreshWarning` for committed-but-unconfirmed states; the command renders it
only after observing the write. Querying the observed record, observing write
outcomes and formatting operator guidance are separate adapters. The first
readable primary publication remains the commit point, and no presentation
change allows rollback after successful publication.

Primary publication receives only bound anchor, marker and value-write
operations. Recovery receives only capture, fresh-read and restore operations.
The completion unit is invoked separately after an ordinary commit and receives
only a required clock and an evidence writer, so optional completion failure
cannot invoke primary rollback. A recovered commit returns its existing warning
without attempting completion. An interrupted probe or repair yields an
`InterruptedPublication` with no invented completed probe state; the caller
raises that interruption unchanged. `report_restoration` returns typed state
and emits bounded observations without attaching status or notes itself.
