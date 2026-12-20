# Squash-restack boundary recovery

A developer works on a stack of two branches. The lower branch, the **parent**,
is opened as a pull request, reviewed, and then **squash-merged** into the
trunk. Squash merging replaces the parent's commits with a single new commit
that has no ancestry relationship to them. The upper branch, the **child**, is
now stranded: its history still contains the parent's original commits, so
rebasing it naively onto the trunk replays work that has already landed, and
produces conflicts against the squashed version of the same change.

The repair is a three-argument rebase:

```shell
git rebase --onto "$TARGET" "$OLD_BASE" "$CHILD"
```

Running that command is easy. Establishing `OLD_BASE` is not. It is the
exclusive replay boundary: the last commit that belonged to the parent rather
than to the child. Getting it wrong silently duplicates work or silently
discards it, and the user finds out later.

`git wheresat` derives the boundary from the strongest evidence available,
validates it against a fixed set of gates, and prints the rebase command with
full object IDs, a backup ref, and the child tip the answer was computed
against. The backup ref is `refs/wheresat-backup/<encoded-branch>`, where the
branch name is one percent-encoded path component (`%` as `%25`, then `/` as
`%2F`), so a hierarchical branch's backup is a ref rather than a directory
another branch's backup could need. When the evidence cannot establish a
boundary, it says so, prints the surviving candidates and the gate that stopped
it, and exits without proposing a command. It never guesses.

The command is a **discovery** tool. By default it never rebases, pushes,
deletes a branch, checks anything out, prompts for credentials, or touches the
working tree or the index. Its only writes are objects fetched into a private,
namespaced evidence ref, plus — behind an explicit opt-in flag — a local stack
record naming the boundary so the next incident needs no forensics at all.

## Decision

The boundary is established from evidence ranked in three tiers, validated
against eight named gates, and reported as one of three outcomes. Inferred
evidence can never establish a boundary, a lone derived candidate cannot
either, and an error from Git or from GitHub is reported as indeterminate
rather than as a negative answer.

The alternative — one merged pool of evidence with a confidence heuristic — was
rejected because the failure that matters is a **confidently wrong** boundary.
A boundary that clears a heuristic threshold looks exactly like a boundary that
is correct, and the user runs the rebase. Tiering makes weak evidence
structurally incapable of establishing anything: the rule that inferred
evidence cannot establish is enforced by the result type, not by a threshold
that a later change can lower.

## The graph and the three identities

For screen readers: The following diagram shows one commit graph. Trunk runs
`M`, then `S` and `T`; the parent's own commits `A` and `B` branch from `M`,
and the child continues `C` and `D` after `B`. `S` is the squash commit that
carries the parent's changes onto the trunk, so it is a sibling of `A` rather
than an ancestor of `B`.

```mermaid
flowchart LR
    M["M"] --> A["A"]
    M --> S["S"]
    A --> B["B"]
    B --> C["C"]
    C --> D["D"]
    S --> T["T"]
```

_Figure 1: a child stacked on a squash-merged parent._

`S` incorporates the parent's `A+B` changes. The intended child series is
`C,D`, so the repair is `git rebase --onto T B child`.

Five names in that picture are easy to conflate, and the command keeps each one
distinct in code and in its report. They resolve to four objects here, because
`OLD_BASE` and `PARENT_HEAD` are both `B` in this graph:

- **`child_tip`** — the child branch's current tip, `D`. The boundary is
  excluded from the replay range, so this is the tip of the range being
  replanted. The recovery procedure calls it `OLD_HEAD`; the code does not,
  because `OLD_HEAD` and `OLD_BASE` share a prefix and mean unrelated things.
- **`PARENT_HEAD`** — the parent's historical head, `B`. This is the commit the
  child actually inherited, and the one a squash merge destroyed the ancestry
  of.
- **`LANDED`** — the parent's integration commit on the trunk: the squash
  commit `S`, not `B`.
- **`OLD_BASE`** — the exclusive replay boundary. For this graph it is `B`. It
  is not `C`, not `S`, and not `M`.
- **`TARGET`** — the commit the child is replayed onto, captured immediately as
  an immutable object ID so the answer cannot drift between computation and
  printing.

## Evidence model

Evidence answers one of two questions, and the two are kept apart:

- **Parent identity** — _which_ pull request or branch the parent is. A native
  GitHub stack, an explicit `--parent`, or a recorded `stackParent` value
  answers this. It says nothing about which commit the child forked from.
- **Boundary evidence** — _which commit_ is the exclusive replay boundary.

Every boundary candidate carries a tier:

| Tier       | Kinds                                                               | May establish?                           |
| ---------- | ------------------------------------------------------------------- | ---------------------------------------- |
| `ATTESTED` | stack record (birth or refreshed), shared record, pull request head | alone                                    |
| `DERIVED`  | `merge-base --all`, `merge-base --fork-point`                       | with two agreeing independent candidates |
| `INFERRED` | tree identity, cumulative patch identity                            | never                                    |

_Table 1: the three evidence tiers and what each may establish._

An `Established` result cannot hold an inferred candidate at all: `support` is
typed as a tuple of attested or derived candidates, so constructing one from
inferred evidence is a type error rather than a test failure. The property
tests are the second line of defence, not the only one.

Derived evidence requires a **second, independently obtained** candidate naming
the same commit. Two results from the same source are one piece of evidence
counted twice, not corroboration. The requirement exists because
`git merge-base --fork-point` consults a reflog: it can return nothing, or a
different commit, once that reflog expires, and `git plonk --hard` deletes
reflogs.

Precedence is by tier rather than by position in the list above. A candidate at
a stronger tier makes every candidate at a weaker tier stop being an answer, so
a lone derived candidate is not overruled by four inferred ones below it; two
candidates left at the same tier are an **ambiguity**, which the run refuses
rather than resolving by an arbitrary source order. A live parent branch,
tombstone, or remote-tracking ref is not a source at all: it supplies
`PARENT_HEAD` to the gates and to the merge-base and fork-point sources, rather
than proposing a boundary of its own.

## Gates

A gate is a named question with a specified decision procedure and three
possible outcomes: `PASSED`, `FAILED`, or `INDETERMINATE`. A gate returns
`INDETERMINATE` rather than `FAILED` when its inputs are unavailable, because
"cannot tell" and "no" are different answers. `C` denotes the candidate
boundary under evaluation.

1. **`parent-identity-matches`** — the pull request used is the one requested
   or derived, and its head ref was fetched from the repository the pull
   request itself names. `FAILED` when either differs; `INDETERMINATE` when no
   parent identity is known.
2. **`parent-merged`** — the pull request reports `merged` true and a non-null
   `merged_at`. `FAILED` when it is open or closed without merging.
3. **`landed-reachable-from-target`** — `LANDED` is an ancestor of `TARGET`.
   `FAILED` when it is not, which means the trunk does not carry the parent's
   work yet.
4. **`boundary-is-ancestor-of-child`** — the candidate is an ancestor of
   `child_tip`. `FAILED` when it is not.
5. **`replay-range-non-empty`** — the commit count of `C..child_tip` is greater
   than zero. `FAILED` at zero, which means the child has no work to replay and
   there is nothing to repair.
6. **`parent-history-intact`** — `PARENT_HEAD` is known, its object is present,
   and the candidate is an ancestor of it, so the candidate lies on the
   parent's own history rather than on the trunk. `FAILED` when `PARENT_HEAD`
   is known and present but the candidate is not an ancestor of it, which
   places the candidate off the parent's history rather than on it.
   `INDETERMINATE` when `PARENT_HEAD` cannot be recovered, and when the
   repository is shallow, where Git's negative answer is an artefact of the
   graft rather than an answer. The gate confirms a candidate rather than
   refuting one: a best common ancestor is an ancestor of both commits it was
   computed from, so a candidate derived from a merge base passes here however
   the parent was rewritten. What it refuses is the historical parent tip,
   which no surviving ref reaches and which only a `--deep` run proposes — by
   content — so a default run refuses a rewritten parent through
   `boundary-is-ancestor-of-child` and `replay-range-excludes-landed-work`
   instead. `PARENT_HEAD` is sought in order: the fetched pull request head,
   then, for a local-branch parent, the live local branch, the parent's
   remote-tracking ref, and every preserved tombstone (the primary ref first,
   then retained generations). When more than one local candidate exists, the
   compatible tips whose history contains the child record's recorded boundary
   are kept; a single compatible tip, or tips on one ancestry line, selects the
   deepest tip, so a reused parent name resolves to the incarnation the child
   inherits. Divergent compatible tips, or an unanswered comparison, report
   ambiguity and select no head; if none is compatible the first candidate is
   kept so this gate refutes a rewritten parent. A single candidate is used
   without an ancestry question.
7. **`replay-range-excludes-landed-work`** — four checks, of which the gate
   reports the worst answer. No commit in `C..child_tip` is reachable from
   `PARENT_HEAD`; the cumulative patch identifier of the range differs from the
   patch identifier of `LANDED`; the tree check looks for changes reaching the
   landed tree, and each _prefix_ of the range is compared with the landing.
   Empty commits apply nothing. A changed commit reaching the landed tree is
   evidence of reapplication even after a parent rewrite, unless the boundary
   already held that tree. In that case the collector compares the commit's
   first-parent path changes with the landing. Repeating an exact
   before-and-after change on any landed path still fails. A temporary edit
   followed by restoration alone does not. The collector also reuses the
   bounded prefix path states independently of whole-tree matches. Each landed
   path is checked whenever it returns to its landed state, so unrelated child
   files cannot hide a split reapplication. The pure comparison in
   `wheresat_patches` consumes the existing scan from `wheresat_facts` and
   retains ambiguous matches. A simple restoration visits at most one distinct
   changed state per landed path. Returning to the path's pre-integration
   state, or visiting several intermediate states on that path, can rebuild
   landed work and remains conservatively refused. Separate simple
   edit-and-restore intervals remain permitted. Unrelated paths do not count
   toward this comparison. Missing prefix evidence leaves that restoration
   comparison unanswered. A missing tree or diff leaves the comparison
   unanswered. The collector reads at most one additional diff per distinct
   matching change, shared across ranges. The prefix check answers a range that
   inherits the old parent's work beside its own — say an inherited `a` beside
   a child `c` — which matches none of the whole-range signatures even while
   the replay would re-apply `a`: the rewritten parent head reaches none of the
   range, the range's patch is `a` plus `c` rather than `a`, and no commit
   carries the landed tree `a` plus `b`. A prefix whose cumulative patch
   identifier equals the landing's fails the gate. A patch identifier alone
   does not catch a single prefix commit that combines landed work `a` with
   child work `c`, because the combined patch identifier differs from `a`; each
   prefix's per-path before-and-after states (mode and blob, from Git's raw
   diff) are therefore compared with the landing's changes. A prefix that makes
   the landing's exact change to a path fails the clause; a prefix that
   overlaps a landed path in any other way makes the clause `INDETERMINATE`
   unless it starts from the state the landing produced, because the evidence
   cannot establish that the range is safe; a prefix touching only disjoint
   paths passes. The prefix check is bounded by the run's `--heuristic-window`,
   because it costs a diff, a patch identifier and a raw diff per position: a
   range longer than the window is not scanned, and the prefix clause answers
   `INDETERMINATE` with the unavailable-prefix diagnostic, without naming the
   window or claiming whether the window or a scan fault left the range
   unscanned, rather than treating an unscanned range as clear. Missing path
   evidence is likewise `INDETERMINATE` in that clause. The gate combines its
   clauses by the worse answer: `FAILED` when any clause finds landed work
   inside the proposed replay range, and otherwise `INDETERMINATE` when
   `PARENT_HEAD` or `LANDED` is unknown, when a comparison — including an
   unscanned prefix comparison — was never made, or when a prefix overlaps a
   landed path in a way the evidence cannot show safe. The reported outcome and
   detail are the deciding clause's, so another failing or indeterminate clause
   can decide them and supply the detail. The gate still cannot prove the
   suffix contains only child work, its patch comparison is still not
   injective, and a content match still names a commit without deciding that
   the commit is the boundary. Those are why it is one gate among eight rather
   than the whole answer.
8. **`record-not-superseded`** — applies only to a stack-record candidate. The
   recorded child tip must remain in the child's history. If the parent's
   integration excludes the boundary, the gate checks the replay target
   observed at refresh. A target containing the integration preserves the claim
   after a squash. An integration descending from that target does not prove
   whether refresh preceded integration. A valid UTC observation and forge
   merge time may establish ordering under the synchronized-clock assumption
   described below. Otherwise the clause stays indeterminate. A discarded child
   tip or proven supersession demotes the record to derived evidence, which
   needs independent corroboration. Missing or divergent ordering evidence
   makes the clause indeterminate. An unanswered record cannot establish a
   boundary or serve as demoted corroboration. A sole pending claim yields an
   indeterminate verdict. An independent pull request head can still establish
   the boundary without citing that pending record when it names the same
   boundary. A pending rival that could establish a different boundary at the
   same or stronger rank prevents establishment until its gates answer.

An `Established` result requires every **applicable** gate to return `PASSED`.
A gate whose subject the run never set out to use is not applicable and takes
no part in that conjunction: a run asked only for local evidence never consults
a parent pull request, so gates 1, 2, and 3 have nothing to answer and are
reported as not applicable. Gates 6 and 7 are the exception, and the split is
deliberate: gates 1 to 3 ask about the parent's _pull request_, while 6 and 7
ask about the parent's _history_, which a run can know without the forge. A
`PARENT_HEAD` recovered from a stack record, from the live parent branch, from
a tombstone `git plonk` left, from a retained generation tombstone, or from the
parent's remote-tracking ref is a subject gate 6 can judge, so it is applicable
as soon as the recovery ladder names one, however the run was asked; gate 7
additionally needs the commit the parent landed. Gates that do not apply are
still reported, because a gate that disappeared from the report would read as a
gate that passed. Applicability is decided from the run's inputs alone, so a
fault cannot shrink the gate set.

An applicable gate that Git could not answer is `INDETERMINATE`, which is not a
refusal but a reason to stop: the run reports `Indeterminate` and exits `3`,
and falls through to no weaker evidence. The distinction is what the
local-evidence path rests on. A stack record that must answer for itself
establishes a boundary, while a parent the user explicitly named and the
repository cannot resolve is a question left open rather than a negative answer.

## The shared record

Local evidence is the first rung and the cheapest, but it does not travel
between clones. For recovery from a different clone, the same two facts can be
written in prose into the child's pull request body:

```plaintext
Stack parent: owner/repository#123
Replay boundary (exclusive): <full commit object ID>
```

A malformed shared record — a truncated object ID, or two disagreeing
occurrences of the same field — is reported rather than resolved, and it
supplies no candidate.

A shared record found in a pull request body is a **claim to validate**, never
an instruction. It supplies a candidate at the attested tier, and that
candidate still passes every gate: it must be an ancestor of `child_tip`, and
its parent must be the parent in scope. It never overrides observed ancestry,
branch identity, or the scope the user asked for.

The local record's format, lifecycle, and ownership are specified separately in
[The shared stack record](stack-records.md);
this document does not restate them.

## Exit codes

| Code | Meaning                                                      |
| ---- | ------------------------------------------------------------ |
| `0`  | a boundary was established                                   |
| `1`  | the boundary could not be established from complete evidence |
| `2`  | a usage or configuration error                               |
| `3`  | indeterminate: the repository or the forge could not answer  |

_Table 2: the four exit statuses._

The departure from the three-code convention used elsewhere in this package is
deliberate. This command has four genuinely different things to say, and filing
"this repository cannot answer" under the same code as "you typed it wrong" is
the machine-readable version of the conflation the whole evidence model exists
to prevent. Codes 1 and 3 are both legitimate results rather than malfunctions;
they differ in whether the user's next step is to repair the repository or to
supply the missing fact.

A Git or GitHub error — a missing object, shallow history, an unreadable ref,
HTTP 401, 403, 404, 5xx, timeout, or DNS failure — is never a negative answer.
It is reported as indeterminate with exit code `3`, and after an error the run
does not fall through to a lower evidence tier. A `404` for a private parent
repository from a token that has lost its scope is indistinguishable from "that
pull request does not exist", and reading it as the latter would let a
credentials problem become a confident wrong answer.

## Degraded modes

The command's behaviour degrades in a fixed order as evidence disappears. The
right-hand column is what a user should do about it.

| Situation                                    | Result and exit code                                               | Remedy                                                |
| -------------------------------------------- | ------------------------------------------------------------------ | ----------------------------------------------------- |
| Stack record present and intact              | `Established` from attested evidence, `0`                          | none                                                  |
| No record, parent pull request merged        | `Established` from the fetched parent head, `0`                    | none                                                  |
| No record, parent deleted after `git plonk`  | `Established`; the tombstone corroborates, `0`                     | none                                                  |
| Parent rewritten, no surviving ref or reflog | `Unresolved`; `parent-history-intact` names it under `--deep`, `1` | restore the parent ref, or supply `--parent`          |
| Only content matches survive                 | `Unresolved`; candidates listed with tiers, `1`                    | decide them by hand and rebase onto the confirmed one |
| History shallow or an object missing         | `Indeterminate` with exit code `3`                                 | deepen the clone, or fetch the missing object         |
| No usable GitHub credential                  | `Indeterminate`; never a browser prompt, `3`                       | export `GITHUB_TOKEN`, or pass `--offline`            |

_Table 3: what each degradation produces, and what fixes it._

Neither `Unresolved` row records anything, however the boundary is settled:
`--record` refreshes the record `git donkey` wrote at birth and never creates
one, and a run that did not establish its boundary writes nothing even when a
record exists.

`--offline` performs no network access at all: it disables every Git transport
and refuses Git's lazy fetch from a promisor remote in a partial clone, so an
object the local repository lacks is reported unavailable rather than fetched.
The stack record plus local ancestry must suffice, and otherwise the command
exits `3` naming the gates it could not evaluate. A missing or unusable
credential is an environment error, never `1`, and the command never initiates
an OAuth device flow or blocks waiting for a browser.

## Limits

Four limits are stated rather than hidden, because each qualifies what the
command can establish.

Fork-point recovery is fragile by nature. `git merge-base --fork-point`
consults the reflog of the named ref, so its answer changes as that reflog
expires and disappears entirely when the ref is deleted. A tombstone written by
`git plonk` preserves the deleted branch's tip but not its reflog. That tip
still rescues fork-point recovery when it equals the child's fork point: it
supplies the same commit the reflog lookup would have named, so the candidate
is recoverable without the reflog. Deleting the branch remains lossy, because
the original branch reflog history is gone; a fork point that can only be
established from an earlier reflog entry, rather than from the preserved tip,
is not recovered. This is why fork-point output is a derived candidate
requiring corroboration, never an answer, and why the preserved tip supplies
one such candidate when it is the fork point the child actually used.

Fork-point and merge-base evidence can describe different target states. The
collector resolves the target commit for merge-base evidence when the request
is resolved, while fork-point evidence reads a live ref and its reflog. A reset
between the two reads can make those inputs refer to different target states.
Whether that can produce an incorrect full assessment has not been established:
it is an unverified assessment risk, not a proven incorrect verdict, tracked in
[#214](https://github.com/leynos/git-donkey/issues/214).

Gate 8 checks whether the selected target already contains the integration. A
deliberately old `--onto` or stale target can precede integration in the graph
even when refresh ran afterwards. Such ancestry cannot establish refresh-time
ordering without a synchronized UTC observation. Commit dates cannot resolve
it. The target has no retention ref of its own, so an unreachable target may
eventually become unreadable.

Content comparison is not an oracle. Tree identity and cumulative patch
identity can both match a commit that is not the boundary: an added change
followed by its revert produces a later prefix with the same tree and the same
net patch, and `git patch-id` ignores all whitespace within a patch. These are
inferred candidates: they are reported, with their tier, and they can never
establish a boundary. For the same reason gate 7's prefix check compares path
states rather than treating a non-matching patch identifier as proof of safety:
a prefix that re-applies landed work beside child work has a different patch
identifier and is refused by path comparison, and a prefix that touches a
landed path in a way the evidence cannot relate to the landing's change is left
indeterminate rather than cleared.

## Verification contract

The evidence model and the gates are pinned by
`tests/unit/test_wheresat_policy.py` and
`tests/unit/test_wheresat_properties.py`: a truth table for the eight gates
that includes one all-passed row and one row in which each gate alone fails, a
property that an all-inferred candidate set never establishes a boundary, a
property that a lone derived candidate never establishes one but two agreeing
independent candidates can, a property that the verdict is invariant under
permutation of the candidate sequence, and a property that the reported ranges
partition the child history.

Every gate also has a case against a real repository or a recorded cassette in
which that gate alone returns `FAILED`, so a gate implemented as an
unconditional pass is caught. `tests/unit/test_wheresat_github_faults.py`
covers each GitHub error class — 401, 403 rate-limited, 403 forbidden, 404,
500, a connection timeout, and a DNS failure — and asserts that each is
indeterminate with exit code `3` and that no lower-tier evidence was collected
afterwards.

The safety properties are pinned separately.
`tests/integration/test_wheresat_read_only.py` runs an explicit matrix of
argument vectors against a real repository and compares refs, `HEAD`, the
index, the working tree, `FETCH_HEAD`, the stash, and local configuration
before and after, with a deliberately mutating writer as a negative control.
`tests/integration/test_wheresat_durability.py` deletes every per-run evidence
namespace, runs `git gc --prune=now`, and asserts the reported boundary still
resolves. `tests/integration/test_wheresat_ranges.py` checks the reported
ranges against `git rev-list` for six repository shapes.

The behavioural scenarios in `tests/integration/features/git_wheresat.feature`
cover the user journeys: established by a birth record, established by a pull
request head, refusal after a rewritten parent, two inferred candidates
remaining unresolved, a fork-based parent, a shallow clone, and a run that
leaves the repository unchanged. The interoperability journey — a child still
finding its parent after `git plonk --hard` deleted that parent's branch — is in
`tests/integration/features/git_plonk_stack.feature`.

### Refresh observation time

New refresh records store typed UTC observations in the reserved value
`stack-record-refreshed@v1:<JSON>`. The tuple binds boundary, recorded child
tip and parent to the target and both observations. The start is captured
before lock admission, including waiting. After the other identity fields are
written, a start-only evidence write commits the successful primary record.
Completion is sampled after that publication and annotated as optional metadata
under the same lock. Released older records have no observations and need no
migration. A bound tuple without completion cannot prove a later integration.

When target ancestry cannot establish inclusion, Gate 8 compares the interval
with the validated forge `merge_instant` derived from `merged_at`. This assumes
the host and forge clocks are synchronized and rounds observations down to
whole seconds. A strictly later integration demotes the record. An integration
strictly before the start preserves the claim and makes the additional target
query unnecessary. An integration during the write, a same-second comparison,
or a missing or malformed observation leaves ordering indeterminate. Commit
author and committer dates supply no ordering evidence. Clock skew can
invalidate the chronological inference, so hosts recording boundaries must keep
their clocks synchronized. Target inclusion remains independent evidence of
prior landing. Read failures concerning only the known recorded boundary stay
scoped to that boundary. Independent evidence may still establish it, while a
pending rival at an equal or stronger rank blocks a different answer.

The precedence rules preserve the attested claim when the target includes the
integration. Integration strictly after completion demotes the claim. An
overlapping or unorderable integration leaves its tier unchanged and Gate 8
indeterminate, so timing ambiguity supplies no ordering observation.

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

The Git storage adapter decodes the evidence wire field through
`git_donkey.stack_record_evidence` before constructing `RecordFields`. The
domain receives the evidence kind, target, typed observations and explicit
`evidence_error` separately. The domain model imports neither that codec nor
the timestamp parser. See [refresh interval bounds](#refresh-observation-time)
for the storage and rollback contract.

The invalid marker remains published until the primary evidence write succeeds.
That write is the successful commit point. Completion is sampled afterwards. An
optional annotation or clock failure preserves primary success and warns that
completion metadata could not be confirmed, without changing the success status
or rolling back. The annotation may already have applied before Git reported
failure. A missing bound leaves start-only evidence. Such a record cannot prove
that integration followed refresh. Target inclusion remains independent
evidence that integration already existed. Known incomplete primary publication
attempts rollback. Cancellation after commit preserves the successful record;
cancellation of the recovery probe leaves possible publication untouched. See
the [publication contract](stack-records.md#concurrent-refresh-publication) for
writer restrictions and reader identity validation.
