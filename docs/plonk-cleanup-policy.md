# Plonk cleanup policy

For screen readers: The following flowchart shows what a `git plonk` run does
before it looks at any worktree — check the configured tombstone window, sweep
the records of branches that no longer exist, and prune the tombstones the
window has reached. It then shows how the run resolves a candidate's completion
from offline history, the GitHub fallback, or the opt-in upstream check, and
how it decides whether the completed worktree is removed, and when it is left
in place with a reason instead. A branch no tier resolves is reported as
unverified and kept. It then shows how a hard-mode branch's tip is preserved
before the branch is deleted and its record cleared, and how a deletion Git
refuses is reported separately under `Failed branch deletions:`; a branch whose
tip could not be preserved is kept, the worktree stays removed, the sweep
continues, and the run exits 1.

```mermaid
flowchart TD
    Start["completed run"] --> Window{"stack.tombstoneExpire usable?"}
    Window -->|no| SkipWindow["exit 2: retention window unusable"]
    Window -->|yes| Sweep["sweep orphans: a record that still parses becomes a tombstone"]
    Sweep --> Prune["prune tombstones written before the window"]
    Prune --> Candidate["branched worktree in scope"]
    Candidate --> Offline{"offline marker or issue signal on trunk?"}
    Offline -->|yes| Present{"directory present?"}
    Offline -->|no| GitHub{"GitHub remote, gh available, and matching merged PR?"}
    GitHub -->|yes| Present
    GitHub -->|no or unknown| Upstream{"--upstream-gone and upstream gone?"}
    Upstream -->|yes| Present
    Upstream -->|no| Unverified["report as unverified, keep worktree"]
    Present -->|no| SkipMissing["skip: directory is missing"]
    Present -->|yes| Dirty{"modified, staged, or untracked files?"}
    Dirty -->|yes| SkipDirty["skip: uncommitted changes"]
    Dirty -->|no| Remove["git worktree remove, no --force"]
    Remove -->|refused| SkipFailed["skip: worktree removal failed"]
    Remove -->|removed| Mode{"hard mode?"}
    Mode -->|no| Done["worktree removed, signal reported"]
    Mode -->|yes| Entomb["preserve the tip: write its tombstone ref"]
    Entomb -->|refused| SkipEntomb["tip not preserved: branch kept"]
    Entomb -->|written| Delete["delete local branch"]
    Delete -->|refused| ReportFailed["branch deletion failed: record kept"]
    Delete -->|deleted| Clear["clear the branch's live record"]
    Clear --> Entombed["branch entombed"]
```

_Figure 1: git-plonk completion and completed-worktree decision flow._

## Decision

`git plonk` removes a completed worktree only when Git would discard it
unprompted. A completed worktree holding modified, staged, or untracked files
is skipped and reported, and the sweep continues with the remaining worktrees.
Nothing in the command forces a removal.

Removing a worktree is irreversible for uncommitted work, while skipping one
costs a later run. A sweep that stopped at the first dirty candidate would
leave every clean worktree behind it untouched, so the sweep steps around the
candidate it cannot remove and reports it. The report is the contract: the user
learns which worktrees were left alone and why, then decides what to do about
each one.

A candidate that no completion tier resolves is unverified. It is reported and
left in place, because removing work on the strength of a branch name alone is
not safe. Unverified is a decision, not a failure: it leaves the exit status at
0.

Hard mode does not change this. `--hard` means "delete the matching local
branch", and that branch is deleted only after its worktree has been removed,
so a skipped worktree keeps its branch. There is no `--force`-style option in
0.2.0: discarding uncommitted work remains a deliberate, separate action, such
as `git worktree remove --force` followed by `git branch -D`.

The branch deletion is a force-delete. A merged pull request matched by name
does not prove that every local commit on the branch was merged, so commits
made after the completion evidence lose their branch reference. Inspect each
branch tip before running hard mode.

In hard mode, a local branch that Git refuses to delete does not stop the
sweep. The worktree still counts as removed, and the branch is listed under its
own `Failed branch deletions:` heading between the removal sections and the
skip section. The sweep continues with the remaining candidates, and the run
exits with status 1.

## Scope

A sweep considers only the linked worktrees Git lists under the worktrees root
that `git donkey` uses. Scope is decided by path, not by provenance: a worktree
created by hand under the root qualifies, and a worktree outside it is never
touched, even when its branch carries a completed marker. `git_donkey.layout`
resolves the root for both commands, as the
[worktree layout design](worktree-layouts.md) records. By default, the root in
a bare repository collection is separate from any directory a session manager
fills, so session worktrees stay out of every mode's reach.

That guarantee follows the default root, not the configuration. Pointing
`donkey.worktreesRoot` at a directory that holds session worktrees brings them
into scope, including removal of their generated directories in soft mode. A
root that contains worktrees created by other tools likewise brings those
worktrees into a sweep.

## Completion tiers

Completion is resolved in three tiers, in this order. The first tier that
produces evidence settles the candidate; the later tiers are not queried for it.

### Offline branch and history signals

Three branch-name shapes are recognized without any network access:

- an issue branch such as `issue-123-short-title` maps to `(#123)`;
- a df12-build roadmap branch such as `roadmap-2-2-1` or
  `roadmap-2-2-1-addendum` maps to its un-namespaced dotted id `(2.2.1)`, with
  two to four numeric components; and
- a legacy roadmap branch such as `road-1-2-3a-4-short-title` maps to
  `(road.1.2.3a.4)`, and a task id may end the name.

An issue branch additionally enables three history matchers. A closing keyword
matches `close`, `fix`, or `resolve` and their inflections, case-insensitively,
with a required separator (whitespace, or a colon with optional surrounding
whitespace), an exact `#N` not followed by a digit, and no owner/repository
prefix. Without the separator, prose such as `fix#62` would not count. A
classic merge commit matches
`Merge pull request #M from <owner>/<exact-branch>` in the commit subject, so
the pull-request number is irrelevant. The commit must have more than one
parent: a one-parent commit whose subject or body copies the merge syntax is
not merge evidence. The branch name itself matches only in a bounded context,
never as a substring of a longer token.

Within one commit message, the completion marker wins over the weaker issue
signals. The history scan stops as soon as every candidate with an offline
matcher has resolved, and candidates without one never keep it running.

### GitHub merged-pull-request fallback

A branch no offline signal resolves may still have landed through a pull
request whose head branch is purely descriptive. The fallback asks the
authenticated `gh` CLI for one read-only
`gh pr list --head <branch> --state merged` result. It parses the raw
configured principal-remote URL without applying Git's `insteadOf` rewrites,
because a repository whose transport is rewritten to a local mirror is still a
GitHub repository.

The fallback is enabled by default only when the principal remote is GitHub and
`gh` is installed. The query is scoped to the head branch and the advertised
base branch, and a result is accepted only when its head branch, base branch,
head owner, and head commit all match. The head commit must equal the commit
the local worktree has checked out, because a branch name can be reused for new
work after its earlier pull request merged; the old merge must not complete the
new branch. A failed, timed-out, malformed, or mismatched response is
`unknown`, never `merged`, and an empty result is a definitive "no merged pull
request" rather than a failure. A missing `gh` is reported once per run as a
notice, and the sweep fails closed. `--no-github` disables the tier explicitly;
it is not valid with `--soft`, which does not judge completion.

Hard mode still force-deletes the branch, so a squash merge leaves the branch
commits reachable only through that branch. The deletion is conditional: it
succeeds only while the branch still points at the commit the sweep recorded
and no other worktree still checks it out. A commit made to the branch during
the sweep therefore keeps both the branch and its later commit, and is reported
as a failed deletion. A branch another worktree still uses is kept for the same
reason, and so is a branch while any other worktree has a detached HEAD,
because a rebase or bisect there can still own the branch without naming it in
the worktree listing. The conditional deletion also removes the branch's
tracking configuration, so a later branch of the same name does not inherit a
stale upstream. Inspect each branch tip before running hard mode.

### Opt-in upstream-gone check

`--upstream-gone` treats a branch whose configured upstream no longer exists as
completed. The check reads `branch.<name>.remote` and `branch.<name>.merge` and
runs `git ls-remote --exit-code --heads <remote> refs/heads/<branch>`. A zero
exit means the upstream is present only when the output names the exact
configured ref; a longer ref that merely shares the tail is gone. Exit status 2
means gone, and any other outcome is unknown. A branch with no configured
upstream is `unset`.

Only `gone` is completion evidence. `unset`, `present`, and `unknown` leave the
candidate unverified, and the summary preserves the distinction. The tier is
opt-in because a deleted branch cannot distinguish a merged change from an
abandoned one; it is a heuristic, not proof. A remote that hides refs with
`uploadpack.hideRefs` does not advertise an existing branch, so exit status 2
cannot prove absence there either. The tier reads the shared repository
configuration. When `extensions.worktreeConfig` is enabled, a linked worktree
can override its branch's remote and merge settings, so the check cannot see
the effective upstream and reports `unknown` rather than guessing. The flag is
not valid with `--soft`.

### Unverified reasons

A candidate no tier resolves is reported with one fixed reason:

- `no completion signal found`: no offline matcher resolved it, the GitHub
  fallback was unavailable, was disabled, or found no merged pull request, and
  no stronger reason applies.
- `GitHub completion lookup failed`: the fallback was attempted and could not
  produce a trustworthy answer. This reason outranks an upstream result.
- `no upstream branch configured`: the branch configures no upstream. It may
  still have been pushed without one.
- `upstream branch still exists`: the configured upstream still exists.
- `upstream state unknown`: the remote could not be queried.

## Cleanliness rule

The preflight mirrors the check `git worktree remove` performs itself: a
worktree with modified, staged, or untracked files is refused, while files
matched by `.gitignore` are not counted, so ignored build output never protects
a worktree. Sharing the rule with Git matters in both directions. Refusing
exactly what Git refuses means a candidate is never planned for removal only to
fail, and never left in place when Git would have removed it.

A completed worktree whose directory is gone gets its own reason, because
`uncommitted changes` would be inaccurate for it. The reasons are a fixed
vocabulary:

- `uncommitted changes`: the worktree exists and Git refuses to remove it.
- `worktree directory is missing`: the recorded path is not a worktree.
- `worktree state could not be read`: the preflight could not query Git, or
  the process was not allowed to read the path, so the worktree is left alone
  and the sweep continues.
- `worktree changed during the sweep`: the worktree no longer has the branch
  or commit the sweep recorded when it selected the candidate. Completion
  evidence describes the candidate as it was selected, so a commit made during
  the sweep invalidates it. The check runs immediately before removal. It
  cannot be atomic with Git's removal, which checks the working tree rather
  than the branch or commit, so a change made in the instant between the check
  and the removal is outside the sweep's control.
- `worktree is locked`: the registration is locked, which Git records in
  `git worktree list --porcelain`. The planning phase reads that state, so a
  dry run previews the same skip a real run reports instead of promising a
  removal Git would refuse.
- `worktree removal failed`: Git refused for another reason; the refusal is
  also reported on stderr and logged.

A worktree with a populated submodule is treated like a removal failure: the
preflight does not classify it as dirty, and the unforced removal refuses it.

A dry run plans what the sweep intends; the real run still performs Git's own
final checks. A populated submodule, or a branch another worktree outside the
sweep root still checks out, can therefore refuse a removal or branch deletion
that the preview listed. The preview does not model those refusals, and the
real run reports them as skips or failed deletions.

Skips keep the run's exit code at 0. A skip is a reported decision, not a
failure of the command. A branch Git refuses to delete is reported as a failed
deletion and the run exits 1, unlike a skip.

## Trunk discovery

Completion is judged against the principal remote's advertised default branch,
resolved through `git_donkey.remote_default`, which is the same machinery
`git donkey` uses to select an implicit base. The advertised symbolic `HEAD` is
read with `git ls-remote --symref` and the named branch is fetched explicitly
into `refs/remotes/<remote>/<branch>`; reading the advertisement and fetching
the ref are separate steps, so a query never fetches.

The local `refs/remotes/<remote>/HEAD` alias is never consulted, because a
fetch can leave it naming a branch the remote no longer advertises. Neither is
local `main`, which is not trunk in repositories that default elsewhere.
Sharing the module means the two commands cannot disagree about which branch is
the repository's trunk, which is what makes "completed" mean the same thing to
both. The GitHub fallback also uses the advertised branch as the base branch it
requires a merged pull request to target.

## Record lifecycle

`git donkey` writes a stack record when it creates a branch from another
branch, and `git plonk` owns the end of that record's life: it is the command
that deletes branches, so it is the command that can preserve what the deletion
would otherwise take with it. A hard-mode branch's tip is written to the
tombstone ref `refs/stack-tombstones/<encoded-branch>` while the branch still
names it, the branch is then deleted, and the live record — the four
`branch.<name>.stack*` keys and the `refs/stack-bases/<encoded-branch>` anchor
— is cleared last, once the branch has gone. `<encoded-branch>` is the branch
name as one ref path component, with `%` written as `%25` and then `/` written
as `%2F`, so `release` and `release/fix` have distinct refs rather than one
blocking the other. The tombstone is written before the deletion because the
reverse order loses the tip outright: the branch's reflog and its whole
`branch.<name>` configuration section go with the ref. A crash between the
steps therefore leaves a tombstone beside a live record, with the branch itself
still there.

If the primary tombstone holds a tip the new tip does not descend from, the
earlier tip is retained first at
`refs/stack-tombstone-generations/<encoded-branch>/<tip>` and the primary ref
is then replaced. A reused branch name can have a surviving child of the
earlier incarnation whose boundary descends only through that old tip, so
replacing the primary directly would discard the evidence that child still
needs. A create that finds a tombstone performs the same retention before it
retires the primary ref when the new record's base does not reach the old tip.

That state is benign rather than something to repair. The branch keeps the
record that attests its own boundary, and the tombstone beside it is evidence
that a deletion started, not that it finished. It is reached deliberately as
well as by a crash: when Git refuses the deletion — the branch is held by
another worktree, or a reference-transaction hook says no — the run stops
before the record is cleared. The sweep leaves it alone, because the sweep
resolves only records whose branch is gone: clearing a live branch's record in
the name of tidying up would destroy the only attestation of that branch's
boundary, and leave the branch in place. The state resolves itself in whichever
direction the branch's fate takes — a later completed run that deletes the
branch rewrites the tombstone with the tip that deletion observed, and a branch
that is kept leaves a tombstone that expires on the usual horizon like any
other.

For the same reason, a branch whose entombment fails is not deleted at all. The
tip is the one thing the deletion was about to make unrecoverable.

A tombstone preserves the tip, not the reflog, and that limit is real: a
tombstone rescues the parent's identity and its boundary commit while the
original reflog history is lost. The preserved tip can still supply a fork
point when it equals the commit the child forked from; it need not equal the
birth boundary after the parent moved.

The sweep maintains the record-to-branch subset: the record namespace must
never outlive the branch namespace, so every surviving record is one the sweep
has not yet resolved. A record ref can no longer block another branch's ref —
the encoded component makes `release` and `release/fix` distinct paths — so the
subset is maintained for reachability and for the sweep's own contract, not to
prevent a collision. It runs once per completed run, before the first worktree
is removed, and never in soft mode, whose contract is to leave Git state
untouched. Two kinds of orphan are found and they are not the same thing. A
branch whose ref alone was removed — `git update-ref -d refs/heads/<name>` —
still has a record that parses, so the sweep converts it into a tombstone
naming the tip it recorded. A branch deleted with plain `git branch -D` takes
its configuration with it, leaving an anchor that names a base and no tip; the
sweep clears that orphan without inventing a tombstone from the anchor, which
would record the base as the tip and be confidently wrong about the very fact
the tombstone exists to carry. An orphan whose tombstone already stands keeps
the tombstone it has, because a tip observed before the deletion is never
replaced by one recorded earlier.

Tombstones do not accumulate. The window is `stack.tombstoneExpire`, a Git date
expression defaulting to `90.days.ago`, the same horizon as Git's own
`gc.reflogExpire`. It is resolved and validated before the run touches
anything, because Git reads a date expression it cannot parse as _now_, and a
window of no length would prune every tombstone in the repository: an unusable
value exits 2 with the offending value named. The age of a primary tombstone or
a retained generation is the time in its own reflog, which is why every
tombstone write creates one, and a tombstone whose age cannot be read is kept,
so an unreadable timestamp never shortens a parent's life. Pruning deletes each
expired ref by its exact ref and classified tip, so a fresher rewrite of the
same name survives.

## Reporting

The summary lists removed worktrees, deleted branches, and removed generated
paths under their own headings, then lists every skipped worktree with its
reason, then every unverified worktree with its fixed reason. Each removed or
planned worktree line names the signal that justified it, such as
`completed by marker (#123)`, `completed by merged pull request #61`, or
`completed by gone upstream branch`. A branch Git refused to delete is listed
under its own `Failed branch deletions:` heading, between the removal headings
and the skip list. It is deliberately absent from both the removed-branches and
skipped-worktrees lists. Skips and unverified worktrees are reported in
`--dry-run` runs as well, because a preview that hid them would misrepresent
the run it previews. A run in which every candidate was skipped or left
unverified reports those decisions rather than claiming that no matching
worktrees were found.

The record sections follow the failure section: entombed branches, then swept
records split by whether a tip survived, then pruned tombstones. The split is
not cosmetic. Reporting a rescued orphan and a cleared one under one heading
would claim a recovery that never happened, so which of the two sections an
orphan lands in is part of the contract rather than a detail of the rendering.
An entombment that fails is reported beside the branch it kept, and a prune
names the window it applied, so a mistyped `stack.tombstoneExpire` is visible
in the summary rather than silently effective. A section with no entries is
omitted, and a dry run states what a sweep or a prune would do in the same
planned wording the removal sections use.

## Verification contract

Unit tests drive the workflow with recording fakes and assert that removal is
issued without `--force`, that a dirty candidate is skipped while its clean
sibling is still removed, and that a skipped candidate keeps its branch in hard
mode. Tests also assert that a refused branch deletion keeps the later
candidates running, keeps the worktree in the removed list, keeps the branch
out of both the removed-branches and skipped-worktrees lists, exits 1, and
records a bounded failure observation. A parameterized test compares the
preflight against a real `git worktree remove` for clean, modified, staged,
untracked, and ignored files, asserting both the classification and the actual
Git outcome. Behavioural tests run the command against real temporary
repositories for a tracked modification, a staged change, an untracked file,
ignored build output, and mixed clean and dirty batches.

Recognition is covered by unit tests over the df12, legacy, and issue grammars,
the closing-keyword, merge-commit, and verbatim-branch matchers, their
negatives and bounds, evidence ordering, shared markers, and early termination.
The GitHub fallback is covered by URL-parsing and process-outcome tests that
assert the argument list, timeout, disabled prompts, closed stdin, head/base/
owner validation, and fail-closed mapping. The upstream check is covered
against real temporary repositories for all four states. Behavioural scenarios
cover df12 and legacy roadmap branches, squash-issue closing keywords, classic
merge commits, cross-repository negatives, a rewritten GitHub remote with
merged and failing `gh` stubs, and gone, present, and never-pushed upstreams
with and without `--upstream-gone`. Every local-remote plonk scenario asserts
that the recording `gh` stub was never invoked.

The record lifecycle is covered at both levels. Unit tests pin the ordering —
the tombstone is written while the branch still names the tip, and the record
is cleared only once the branch has gone — that a branch whose tip could not be
preserved is not deleted and exits 1, that a refused deletion keeps the record
beside the branch, that a record Git will not clear after its branch has gone
is reported and the run carries on, that a sweep reports the orphan whose tip
it preserved apart from the one it cleared, that a prune reports the window it
applied, and that an unusable window stops the run before any write. The store
itself is exercised against real repositories, including the read half
`git wheresat` shares, the refusal of an empty expiry, and the rule that a
tombstone whose age cannot be read is kept. Behavioural tests in
`tests/integration/test_git_plonk_stack_bdd.py` run the command over real
repositories and assert the artefacts a sweep leaves behind — the tombstone
naming the tip the branch held, the anchor and record cleared with it, the
record a dry run leaves untouched, both sweep outcomes, and the pruned
tombstone — rather than only the wording of the report.

Trunk discovery is covered by a regression test that points
`refs/remotes/origin/HEAD` at a stale branch and asserts that completion is
still judged against the advertised default, alongside tests for a non-`main`
advertised default, a missing remote, and an unavailable advertisement.
