# Default bases and explicit pull modes

For screen readers: The following flowchart shows how `git donkey` validates
its options, selects a base branch, optionally updates that base, and creates
the new worktree.

```mermaid
flowchart TD
    Start["git donkey invocation"] --> Validate["_pull_mode"]
    Validate -->|conflicting options| OptionError["exit 2 before repository access"]
    Validate -->|valid options| Context["load context and optional remote"]
    Context --> PullCheck{"pull requested without remote?"}
    PullCheck -->|yes| RemoteError["exit 2: pull mode requires a remote"]
    PullCheck -->|no| Source["_choose_base -> _BaseSource"]
    Source -->|REMOTE| Default["discover and fetch remote default"]
    Default --> RemoteBase["remote-tracking ref"]
    Source -->|ANCHOR| Anchor["resolve anchor HEAD locally"]
    Source -->|EXPLICIT| Explicit["normalize explicit base locally"]
    RemoteBase --> StartPoint["resolved trunk and base"]
    Anchor --> StartPoint
    Explicit --> StartPoint
    StartPoint --> Update["optional confirmed base update"]
    Update --> Commit["resolve base to a commit"]
    Commit --> Create["worktree add(--no-track)"]
    Create --> Done["new feature worktree"]
```

_Figure 1: git-donkey base selection and worktree creation flow._

## Decision

Base selection is split into a pure source choice and an adapter resolution.
`_choose_base(origin_branch, remote)` returns `_BaseSource.EXPLICIT`,
`_BaseSource.REMOTE` or `_BaseSource.ANCHOR` from the request and remote
availability. It reads no refs and performs no fetch. The `_prepare_start()`
command calls `_fetch_remote_default_ref()` for the remote source or
`_resolve_local_start()` for local reads. Both return `(trunk, base)`. The
workflow maps the source to the observability `base_kind` after resolution. A
bare repository without a remote has no known trunk, so its trunk value is
empty and stack birth recording is disabled.

With a remote configured, an omitted `git donkey` base means the fetched
default branch on the principal remote. The principal remote remains the first
configured remote, preserving the existing discovery rule.

The workflow queries the remote's advertised symbolic `HEAD` and explicitly
fetches that branch into its fully qualified remote-tracking reference. This
avoids relying on a stale local `remote/HEAD` alias and supports repositories
whose normal fetch configuration excludes the default branch. Failure to
identify or fetch the default branch is an error, not permission to guess
`main` or use local work. An explicit base bypasses default-branch discovery.

A remote-less bare repository skips principal-remote lookup, fetch-refspec
validation and fetching. Its implicit base is the anchor's local `HEAD` ref or
commit. An explicit base is resolved locally. Since there is no remote trunk,
the workflow rejects enabled pull modes before source selection.

Before creating a new branch, the selected base is resolved to a commit object
ID. Worktree creation uses that ID with `--no-track`, so a new feature branch
does not accidentally track the remote's default branch. Existing local and
remote feature branches retain their separate reuse and tracking behaviour.

## Explicit base resolution

An explicit base is resolved in a fixed order, so every input that worked
before keeps its meaning:

1. A fully qualified `refs/` value is used as written. A canonical ref that
   does not exist is rejected, rather than letting Git's revision resolver find
   a ref of the same name in another namespace. The ref component of a revision
   expression, such as `refs/remotes/origin/main` in
   `refs/remotes/origin/main~1`, must exist exactly for the same reason.
2. A literal local branch name is used as that branch, even when the name also
   spells a remote-tracking ref.
3. A configured `<remote>/<branch>` whose `refs/remotes/<remote>/<branch>`
   exists is normalized to that canonical remote-tracking ref.
4. Anything else is resolved in two stages:
   `git rev-parse --verify --quiet --end-of-options <base>` resolves the
   unchanged value to an object ID, and
   `git rev-parse --verify --quiet --end-of-options <object-id>^{commit}` peels
   that object to a commit. Resolving first keeps `^{commit}` out of a
   message-search pattern such as `:/^release$`; `--end-of-options` in both
   calls keeps an option-shaped input such as `--all` from being read as a Git
   option, and `^{commit}` rejects an object that is not a commit, such as a
   tree. Resolution runs in the calling checkout, so a revision expression such
   as `HEAD~2` names the caller's history even from a linked worktree.

Only the principal remote is fetched. A base naming another configured remote
resolves against the remote-tracking ref the principal fetch left in place.

A bare branch name that exists only on the principal remote still gains a local
tracking branch, preserving the reuse behaviour. A remote-qualified base and
any other commit-ish resolve without creating a local branch of that name. The
resolved commit ID is passed to `git worktree add --no-track -b`, so a newly
created branch never inherits tracking.

A base that names neither a branch nor a commit exits with code 1. The message
names a bare branch together with the `<remote>/<branch>` ref also checked, and
names a remote-qualified or `refs/` value once, without a doubled remote prefix.

## The base and the stack record

`git donkey` writes a stack record when it creates a branch from a base that is
not the trunk, and the record stores that base as a branch. A resolved base is
not always a branch: an explicit base may be a tag, an object ID, or a revision
expression such as `HEAD~2`, none of which is a valid ref component and so none
of which the record's parent grammar — the branch grammar — can name.

Such a base still creates the branch, from the commit it resolved to. It simply
does not describe a stack parent, so no record is written: the branch is
created unrecorded rather than refused, which is the same outcome as a branch
created from the trunk. This keeps the base contract and the record contract
each whole. The record would otherwise fail its own round-trip check — a parent
`HEAD~2` does not parse back as a branch — and turn a working creation into a
reported refusal.

A record is written only when the base names a branch the record can name and
is not the trunk: a bare local branch name (including a literal local branch
such as `origin/feature`), a `refs/heads/<branch>` value, or a bare name that
exists only on the principal remote. The last form is localized into a local
tracking branch before the worktree is created, and its record names the bare
branch. The base's ref must also be a valid record component, and a branch cut
from the trunk's ref or commit is not recorded.

`_normalize_explicit_base` preserves a `refs/` value or a literal local branch
name as written. When no such local branch exists and a configured
`<remote>/<branch>` remote-tracking ref does, it canonicalizes the base to
`refs/remotes/<remote>/<branch>`. `_resolve_base` classifies that
remote-tracking spelling as not a local branch, so no birth record is written
and the branch is created unrecorded. This is distinct from a bare `feature`
that only the principal remote has: that base is localized into a local branch
and recorded when the non-trunk and record checks pass. A tag, an object ID, or
a revision expression is likewise created unrecorded.

## Local checkout updates

Fetching remote references is distinct from integrating changes into a local
checkout. No local base pull or update prompt occurs by default. Existing
`--no-pull` callers remain supported; that option now explicitly selects the
default behaviour.

`--pull-rebase` enables the previous behind-base confirmation workflow with
`git pull --rebase`. `--pull-ff` enables the same workflow with
`git pull --no-rebase --ff-only`, overriding configured rebase or merge
preferences. These flags and `--no-pull` are mutually exclusive, and conflicts
are rejected before repository access. A declined or non-interactive prompt
continues to skip the update.

An update may run only in the worktree recorded as holding that local base.
When an update is needed but no worktree holds the base, the operation fails
rather than pulling into an unrelated branch in the primary checkout. Local
bases without a remote counterpart retain the existing skip behaviour.

A base that names a tag or commit has no local branch to update; the preflight
accepts it once Git resolves it and skips both the update and the prompt. A
base qualified by the principal remote behaves like an omitted base: the local
branch of the same name may be updated, while the new branch still starts at
the remote-tracking commit. A base qualified by another configured remote names
no local branch this command updates, because only the principal remote is
fetched. A fully qualified local branch, `refs/heads/<branch>`, is treated as
that local branch for the same comparison. Only one outer ref namespace is
removed, so a principal-remote branch whose own name contains `refs/heads/`
keeps it. The behind comparison uses fully qualified refs, so a tag named like
the base branch cannot shadow it in Git's ambiguous short-name resolution.

An omitted base continues to select the remote commit even when an opt-in
update also synchronizes its local counterpart. An explicit local branch base,
including `.` for the calling worktree's branch, selects the local branch after
any confirmed update and therefore can include local commits. A base qualified
by the principal remote selects its remote-tracking commit after any confirmed
update of the local branch of the same name.

## Verification contract

Real-repository tests cover non-`main` defaults, non-`origin` remotes, a stale
remote `HEAD`, narrow fetch configuration, and an unavailable advertised
default. They also verify preservation of local commits, the index, tracked
modifications, and untracked files during default worktree creation.

Explicit-base tests cover a remote-qualified branch, its canonical
remote-tracking ref, a non-principal configured remote, lightweight and
annotated tags, full and abbreviated commit IDs, a literal local branch whose
name spells a remote ref, and an unresolvable base that must leave neither a
branch nor a worktree behind. Unit tests cover the resolution order,
remote-name matching, and the commit resolution that rejects a tree and an
option-shaped input.

Pull-mode tests cover accepted and declined prompts, actual rebase and
fast-forward operations, divergent histories, hostile pull configuration, and
base branches held in another worktree. They also cover a base qualified by the
principal remote, a fully qualified local base, a tag that shadows the base
branch name, and tag or commit bases that neither prompt nor update. CLI tests
exercise the Cyclopts parser, including conflicting options. Unit tests cover
advertisement parsing and explicit mode selection. Local-only bare tests cover
anchor-based and explicit bases without remote discovery or fetch, along with
rejection of pull modes when no remote is configured.

The integration tests assert complete command output streams with the shared
`tests/output_assertions.py` helpers, following the repository's exact-output
policy. A run's progress lines and its final diagnostic are therefore specified
exactly rather than matched as substrings, and a doubled remote name cannot
pass unnoticed.

The change does not alter remote selection, template overlays, `git track`,
branch cleanup, or the confirmation policy for existing updates. `git plonk`
shares this discovery for its completion trunk, so a `git plonk` run fetches
the advertised default branch exactly as base selection does; see the
[plonk cleanup policy](plonk-cleanup-policy.md) for what it then removes.
