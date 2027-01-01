# Repository layout

This document is the canonical description of the repository's shape and the
responsibilities of its major paths. `docs/developers-guide.md` links here
instead of duplicating the module maps.

## Top-level paths

```text
git_donkey/          production package and console-script entry points
tests/               unit, property, and behavioural suites plus fixtures
docs/                user, developer, operator, and design documentation
docs/man/            reStructuredText sources for the manpages
docs/execplans/      ExecPlans for multi-step repository work
docs/rfcs/           proposals awaiting a decision
skill/               agent-facing skill definitions and reference material
ansible/             host provisioning roles and playbooks
```

The tree is illustrative, not exhaustive: generated output such as `.venv/`,
`.uv-cache/`, and build artefacts is omitted. Production code lives in
`git_donkey/`; tests mirror its public behaviour in `tests/unit/` and exercise
real repositories in `tests/integration/`. Snapshots live beside the tests that
own them, and generated documentation artefacts under `docs/man/` are committed
only through their release process.

## git-donkey module boundaries

`git-donkey` creates a worktree for a new branch from a base, records the base
when the branch is stacked, and updates a local base only when a pull option
asks it to. A remote-less bare repository uses its local `HEAD` or an explicit
base without fetching:

- `git_donkey.cli` exposes the `git-donkey` console script and maps its options
  to `git_donkey.donkey.run_git_donkey()`.
- `git_donkey.donkey` is the workflow: it chooses the base, offers the
  pull-mode update, creates the worktree, applies the template overlay, and
  reports the run. `_create_worktree` and `_create_observed` are the creation
  step.
- `git_donkey.donkey_context` owns the values a run is described by and
  resolves to — the pull options, `_DonkeyContext`, `_Trunk`, and `_Base` —
  together with the recorder helper both workflow modules share. Nothing here
  opens a repository or runs a command. `_DonkeyContext.remote` is optional so
  a bare repository without remotes can select a local base.
- `git_donkey.donkey_pull` owns updating a local base from its remote: the
  pull-mode option and its label, the ahead/behind count that decides whether a
  prompt is owed, the local branch a selected base would update, the update
  itself, and the observations each step records. A base with no update target
  — a tag, another remote's ref, an object ID, or a revision expression — skips
  both the prompt and the pull.
- `git_donkey.donkey_birth` owns what a birth records: which local ref is the
  trunk, what branch the remote's `HEAD` alias names, what commit a base
  resolved to, and whether that base and trunk are the pair a stack record
  should describe. It answers and returns; it opens no worktree and writes no
  ref.
- `git_donkey.donkey_worktrees` performs the creation and writes the birth
  record, so a record is written only after the branch it describes exists.
- `git_donkey.bare_layout` adapts Git configuration and remotes for layout
  resolution. It reads the first fetch URL, extracts the repository name, and
  owns `BARE_ROOT` for the user state directory. When no usable remote name
  exists, the bare directory's parent name is used.
- `git_donkey.layout` owns the pure path rules shared by `git donkey` and
  `git plonk`. `default_worktrees_root()` takes the remote name and supplied
  bare root; `select_layout()` takes a supplied default-root path with the
  anchor, layout kind and configured root. `resolve_layout()` reads the
  configured root, uses the supplied worktree listing to select the anchor,
  invokes the bare-layout adapter, and resolves the selected path.
  Main-worktree defaults and explicit `donkey.worktreesRoot` settings remain
  unchanged. See [worktree layouts](worktree-layouts.md) for the full rule.

## git-fafo module boundaries

`git-fafo` is split across three modules, so infrastructure details stay out of
the orchestration path:

- `git_donkey.fafo` owns input validation, scaffold selection, local Git
  initialization, and push orchestration.
- `git_donkey.fafo_github` owns GitHub token discovery, OAuth device-flow
  fallback, repository creation, duplicate-repository detection, and adoption
  confirmation. The credentials file itself — where it lives and the shape of
  what it holds — belongs to `git_donkey.github_credentials`, which this module
  and `git wheresat` both read. Two readers of one file is the arrangement in
  which a second copy of the path becomes a second opinion, so neither command
  spells it for itself; the shared reader inverts the direction instead, since
  it is `git fafo` that writes the file and `git wheresat` that only reads it,
  and a `git wheresat` run never prompts for a token.
- `git_donkey.fafo_adoption` owns existing-remote classification. It accepts
  only remotes with no refs or one branch containing a single empty initial
  commit.

The command-line interface obtains the GitHub token before calling
`run_git_fafo()`. The workflow function therefore receives an explicit `token`
argument and can focus on validated workflow inputs rather than environment
variables, credential files, or OAuth prompts.

## git-plonk module boundaries

`git-plonk` is split across pure policy and selection, shared records, the
completion tiers, infrastructure adapters, cleanup execution, workflow
reporting, summary rendering, and CLI parsing:

- `git_donkey.cli` exposes the `git-plonk` console script and maps `--soft`,
  `--hard`, `--dry-run`, `--no-github`, and `--upstream-gone` to
  `git_donkey.plonk.run_git_plonk()` through `_PlonkRunOptions`.
- `git_donkey.plonk_policy` owns offline branch-name and commit-message policy.
  It recognizes issue branches (`(#123)`), df12-build roadmap branches
  (`(2.2.1)`), and legacy roadmap branches (`(road.1.2.3a.4)`), and scans
  history for markers, issue closing keywords, the exact branch named in a
  merge commit's subject, and bounded verbatim branch names. Merge evidence
  requires a commit with more than one parent. It also owns the pure
  pull-request acceptance rule, so the GitHub module only runs `gh` and parses
  its response. It returns completion evidence and stays free of GitPython,
  filesystem, and process mutation.
- `git_donkey.plonk_records` owns the values and vocabulary: modes, completion
  signals, upstream states, skip and unverified reasons, history messages,
  candidates, evidence, results, and contexts. It holds values only: no Git
  access and no filesystem access.
- `git_donkey.plonk_selection` turns parsed `git worktree list --porcelain`
  stanzas into every branched candidate strictly under the worktree root,
  carrying the marker, issue number, checked-out commit, and lock state the
  branch and registration imply. It is pure: it reads stanza values and path
  objects, never Git state or the filesystem.
- `git_donkey.plonk_completion` owns the fallback tiers. It fetches and caches
  one verdict per branch, applies the verdicts, and reports unresolved
  candidates as unverified. Fetch and reporting are separate steps. The GitHub
  lookup arrives already resolved in `_SweepState`, and this module times it as
  the `github_lookup` boundary.
- `git_donkey.plonk_github` owns raw GitHub remote URL parsing and the read-only
  `gh pr list` process call. It parses each row into a neutral pull-request
  record, pins the host, closes stdin, and maps every failure to unknown. The
  identity rule lives in `plonk_policy`, and the observation lives in the
  caller, so this module stays a parser and process boundary.
- `git_donkey.plonk_remote` owns the network-facing remote-advertisement probe
  behind the opt-in upstream check. It validates the configured ref, runs one
  bounded `git ls-remote` through an injected runner, times it, and reports
  present, gone, or unknown. It never mutates the repository.
- `git_donkey.plonk_adapters` owns the local Git and filesystem boundaries:
  history, the upstream configuration read, the cleanliness and identity
  preflight, unforced worktree removal, conditional branch deletion, and
  generated-directory cleanup. The preflight runs `git status` through an
  injected runner with a cleaned environment, so it never mutates process
  state. Remote queries are delegated to `plonk_remote`.
- `git_donkey.plonk_cleanup` performs the removals for completed candidates and
  tallies what was removed, skipped, or failed. Hard mode also owns the
  per-branch record lifecycle around a deletion: the branch's tip is preserved
  as a tombstone while the branch still names it (an incompatible earlier tip
  is retained under a generation ref first), the branch is deleted, and the
  live record is cleared once the branch has gone.
- `git_donkey.plonk_record_housekeeping` owns the repository-wide record
  housekeeping a hard sweep runs first: resolving the retention window,
  sweeping records orphaned by a plain `git branch -d`, and pruning stale
  tombstones. Running it before any worktree is touched means a window that
  cannot be read stops the run while the candidates are still whole.
- `git_donkey.plonk_workflow` owns the invocation options, structured logs, and
  bounded observations shared by the workflow.
- `git_donkey.plonk_summary` renders the finished result. `_render_summary()` is
  what `run_git_plonk()` prints.
- `git_donkey.plonk` keeps orchestration: repository state, candidate
  preparation, tier composition, soft cleanup, and `run_git_plonk()`. It is the
  composition root: it parses the GitHub remote once, resolves `gh`
  availability and the default lookup, and emits the missing-tool notice.
- `git_donkey.remote_default` owns the principal-remote and default-branch
  discovery both commands use, so completion history and base selection cannot
  diverge.

`git_donkey.plonk_policy.completed_candidates` is generic over its candidate
type: it accepts any iterable whose items expose read-only `branch_name`,
`marker`, and `issue_number` properties, plus an iterable of history entries
(`str`, or `_HistoryMessage` carrying the commit's parent information), and
returns `(candidate, evidence)` pairs in input order. It never mutates the
candidates it receives. `git_donkey.plonk` therefore passes its worktree
candidates directly, and `_GitWorktreeAdapter.history_messages()` supplies the
merge status the merge-commit matcher requires.

The plonk workflow deliberately reads completion history from the canonical
trunk ref resolved by `remote_default`. This allows `git plonk` to be invoked
from a linked topic worktree while still using the trunk history that contains
issue or roadmap merge markers.

Default and hard modes consider every linked worktree under the worktrees root
`git_donkey.layout` resolves. The [layout rules](worktree-layouts.md) select
the sibling `../{repo}.worktrees` for a main worktree or a repository-specific
directory under `~/.local/state/git-donkey/worktrees/` for a bare collection.
The `donkey.worktreesRoot` setting overrides either default. Both modes resolve
completion in three tiers, with offline history evidence first, the GitHub
merged-pull-request fallback second when the principal remote is GitHub and
`gh` is installed, and the opt-in gone-upstream check third. A candidate no
tier resolves is reported under `Unverified worktrees:` and kept. Before
removing a completed worktree, the sweep asks
`_GitWorktreeAdapter.skip_reason()` whether Git would discard it unprompted:
worktrees with modified, staged, or untracked files, worktrees whose directory
is gone, and worktrees whose state cannot be read are skipped and reported as
`_SkippedWorktree` entries while the sweep continues. Removal never passes
`--force`. Hard mode deletes local branches after a successful unforced
removal, so a skipped worktree keeps its branch; it does not delete remote
branches. Soft mode uses the same git-donkey worktree discovery but only
removes conventional generated directories such as `target`, `node_modules`,
`.venv`, and cache directories.

A local branch Git refuses to delete is reported rather than fatal. The
worktree counts as removed, the branch is neither reported as removed nor
reported as skipped, and the failure gets its own `Failed branch deletions:`
summary section. The sweep continues with later candidates, and
`run_git_plonk()` returns exit status 1 for a run whose branch deletion failed.
A branch whose tip could not be preserved as a tombstone is left in place and
reported the same way, so a hard run never deletes a branch it cannot first
record. A run that only skipped or left worktrees unverified still returns 0.

The decision table, the skip vocabulary, and the reasoning behind reporting
skips rather than forcing removal are recorded in the
[plonk cleanup policy](plonk-cleanup-policy.md).

`pytest-bdd` and `syrupy` are development dependencies for this command.
`pytest-bdd` covers user workflows against real temporary Git repositories, and
`syrupy` pins the exact summary rendering. Hypothesis checks marker-shape
invariants in the pure policy layer.

## git-scratch module boundaries

`git-scratch` organizes task data under a repository sidecar. The module map is
the canonical source for responsibilities and contract ownership:

- `git_donkey.scratch` defines the Cyclopts commands and binds a lazy checkout
  locator per invocation. Placement and provenance share the same checkout.
  Callers can inject an observation time, process table, owner, user ID and
  directory listing query. Flat inventory and help need no checkout.
- `git_donkey.scratch_render` shapes JSON reports and maps exceptions to
  diagnostics. It owns blocker wording and recovery authorization guidance.
- `git_donkey.scratch_observability` records bounded outcomes and transaction
  times. It wraps removal to record authorization outcomes without adding
  logging to the policy. It times the adapters supplied by the CLI.
- `git_donkey.scratch_cleanup` dispatches previews and confirmed removals.
  It preserves the reviewed location if confirmation fails.
- `git_donkey.scratch_token` binds a confirmation to one physical task
  location and the digest of the inspected contents.
- `git_donkey.scratch_manifest` maps TOML records to the typed `Manifest`
  schema, validates schema shape, and preserves unknown fields during edits.
- `git_donkey.scratch_policy` owns category and typed `Retention` values,
  metadata edits, expiry and promotion rules.
- `git_donkey.scratch_blockers` classifies Git dependencies and defines the
  typed reasons that prevent migration or withdrawal.
- `git_donkey.scratch_persistence` supplies exclusive creation, validated
  reads and atomic replacement of TOML manifests.
- `git_donkey.scratch_runtime` binds the clock, root lock, verifier and
  filesystem operations shared by writers and cleanup. `validated_root` refuses
  a redirected sidecar path and collapses `..`; `validated_source` applies the
  same to a migration source and also requires the path as written to exist.
- Every manifest read goes through one reader in
  `git_donkey.scratch_persistence`. It opens `scratch.toml` beneath the task
  directory, held by the caller or opened by the reader without following
  links, and judges the descriptor rather than the path.
- `git_donkey.scratch_store` exposes a read-only task handle for manifest
  and retention queries.
- `git_donkey.scratch_move` checks observed dependencies before a move.
- `git_donkey.scratch_transactions` creates and updates tasks under the
  shared lock. It handles installation, promotion and rollback.
- `git_donkey.scratch_inventory` scans sidecar paths and combines filesystem
  entries with classified task records. It also classifies immediate children
  for the flat inventory command.
- `git_donkey.scratch_inspect` classifies and fingerprints trees and records
  Git state. It returns typed observations for review and rendering.
- `git_donkey.scratch_process` checks Linux process directories, descriptors,
  file-backed mappings and inotify watches. A same-user process with an
  inspection gap (a denied probe, or an over-long path that device and inode
  cannot place in or outside the task, as when nothing was scanned) is a
  blocker unless its PID was manually reviewed. Reviewing a PID does not waive
  the refusal of a mount. A task holding over-long paths fails in
  `scratch_inspect`, before processes are inspected. A recognized user manager
  or PAM helper is exempt from the gap for a denied probe. It only reads:
  `survey` returns what each probe showed, and `scratch_inspect` states the
  blockers from it.
- `git_donkey.scratch_recognition` decides, from facts it is given, whether the
  account's user manager and its PAM helper are recognized, so that their
  denied probes need no review. It is pure, knows processes by PID and records
  nothing.
- `git_donkey.scratch_user_manager` holds the adapters for that decision.
  `query_user_manager` asks `systemctl` which process is the manager, `process`
  reads one identity, and `reread` looks at one process again and is the only
  reader of control group lines. `scratch` binds them, `scratch_inspect` runs
  recognition only when a denial awaits a review, and `scratch` records the
  outcome.
- `git_donkey.scratch_review` consumes typed task and observation values to
  build `Preview` and `Receipt` values. It enforces confirmation and recovery
  authorization, holds the lock for removal, and calls the withdrawal port.
  Adapters supply opaque location handles. Review keeps expiry instants and
  typed retention reasons until the CLI renders JSON and recovery guidance.
  Blockers carry reason codes and relative entry names or process IDs.
  Inventory keeps unclassified names relative to the sidecar. Rendering
  restores absolute paths for operators.
- `git_donkey.scratch_leases` manages permission changes and Linux read leases
  while retaining descriptors through withdrawal. It restores permissions on
  retained files when normal error handling runs.
- `git_donkey.scratch_remove` binds filesystem and lease operations per
  withdrawal. It quarantines a candidate, verifies its identity and inspection,
  then removes only inventoried entries through the review withdrawal port.

The command names and JSON reports remain stable. The
[scratch retention policy](scratch-retention-policy.md) records expiry,
authorization, process review, serialization and withdrawal decisions.

## git-incoming and git-outgoing module boundaries

`git-incoming` and `git-outgoing` answer the two questions a developer asks
before syncing with a shared branch: which commits would arrive on a pull, and
which would leave on a push. The implementation is split between pure
comparison policy, a Git-facing workflow, and CLI delegation, so comparison
rules stay testable without GitPython while the workflow owns Git work and
user-visible behaviour:

- `git_donkey.incoming_outgoing_policy` owns the pure comparison decisions.
  `remote_name_for_ref()` returns the configured remote that owns a comparison
  ref, handling both `origin/main` and canonical `refs/remotes/origin/main`
  forms, and `comparison_range()` returns the include/exclude ref pair for a
  direction. It contains no GitPython, filesystem, or process mutation and
  mirrors the `plonk_policy` precedent.
- `git_donkey.incoming_outgoing` owns Git work and user-visible behaviour.
  Ref resolution (`_resolve_comparison_ref`) and commit lookup
  (`_commits_unique_to`) are queries: they return data, a ref string or
  `git log` output, without printing, fetching, or otherwise changing state.
  `_run_comparison` is the command boundary: it owns repository discovery,
  comparison-ref resolution, rendering to stdout or stderr, and exit-code
  mapping. Its `_fetch_comparison_remote` helper owns the optional fetch: it
  honours `--no-fetch`, fetches the remote owning the comparison ref, and
  reports whether the comparison may proceed.

`_run_comparison` accepts a frozen `_ComparisonRequest` value object carrying
the prefix, direction, optional ref, and fetch flag, plus an optional injected
adapter. The `_ComparisonAdapter` protocol describes the Git surface the
queries need: `upstream_ref() -> str | None`, `remote_names()`,
`fetch_remote(remote)`, and the inherited `log(*args) -> str`.
`_GitPythonComparison` implements it over GitPython and delegates fetching to
the shared `helpers._fetch_remote`. Tests drive the workflow with fakes that
satisfy this protocol, so comparison behaviour is exercised without a real
repository.

`git_donkey.cli` is the console-script boundary. It defines Cyclopts `App`
instances for `git incoming` and `git outgoing`, and delegates through a
`_ComparisonRunner` protocol and the shared `_run_incoming_outgoing_cli` helper
to the public runners `run_git_incoming(ref=None, *, fetch=True)` and
`run_git_outgoing(ref=None, *, fetch=True)`. `pyproject.toml` registers four
console scripts pointing at `git_donkey.cli`: `git-incoming`, the `git-in`
alias, `git-outgoing`, and the `git-out` alias. Git discovers subcommands by
executable name, so the aliases need their own scripts rather than argument
aliases on the primary commands.

Both runners return standard process exit codes:

- `0` means matching commits were found and printed.
- `1` means the comparison succeeded but found no matching commits; both
  codes are the ones Mercurial documents.
- `2` is git-donkey's own code for a command that could not run: no upstream
  configured and no explicit ref, a configured upstream cannot be resolved, a
  failed fetch, or a failed comparison.

The shared `helpers._fetch_remote` exits `1` on failure, so the workflow
catches that `SystemExit` and remaps it to `2`; otherwise a fetch failure would
masquerade as "no changes" rather than as a failed command.

## git-wheresat module boundaries

`git-wheresat` answers one question — which commit is a branch's exclusive
replay boundary — and its implementation is split so that each part of the
answer lives where it can be read without doing anything else. The value
vocabulary, the failure vocabulary, the read-only Git port, the writing
surface, the evidence rungs, the parent-head ladder, the deep comparison, the
graph facts, the gates, the policy, and the two renderers are separate modules;
`git_donkey.wheresat` is the only one that decides when each is called.

- `git_donkey.wheresat_records` owns the value vocabulary every other
  `wheresat` module exchanges: the evidence kinds and their tiers, the
  candidate types a rung returns, `CommitRange` and `range_key()`, the eight
  `GateName` values with `GateOutcome` and `GateResult`, `GraphFacts`,
  `WorktreeState` and `GitOperation`, the three assessment arms, and the
  collection rung outcomes the orchestrator records. It also owns
  `validate_op_id()`, the pure alphabet rule for an operation id naming a
  per-run ref namespace. It holds values only — no Git, filesystem, network, or
  process — so a forensic path such as a superseded record, a gate that could
  not be answered, or a stored tip that no longer exists is a value a test
  builds without a repository. Its only intra-package import is
  `stack_records`, for the pull request identity the shared record carries; the
  Git adapter layers Git's ref-path rule on top of `validate_op_id()` and owns
  `backup_ref()`.
- `git_donkey.wheresat_ports` is the pure port vocabulary: the `WheresatGraph`,
  `WheresatCheckout`, `WheresatGitHub`, `WheresatRefReader`, and
  `WheresatRefWriter` protocols, the `AssociationPage` value the forge returns,
  and `PullRequestHeadFetch`, the domain-named result of fetching a pull
  request's head. Decision modules import these protocols rather than the
  adapters that implement them, so a domain module cannot reach GitPython or an
  HTTP session through the type it is handed. The concrete adapters stay in
  `wheresat_graph`, `wheresat_checkout`, `wheresat_github`, and `wheresat_refs`.
- `git_donkey.wheresat_errors` is the failure vocabulary, and holds nothing
  that reads anything: `WheresatGraphError` and its `ShallowHistoryError`
  subclass, `WheresatGitHubError`, `WheresatUsageError` and its
  `WheresatCredentialError` subclass, the `WheresatRequestError` subclasses the
  domain resolver raises (`DetachedHeadError`, `InvalidBranchNameError`,
  `NoRemoteError`, `DefaultBranchError`, `ParentSyntaxError`,
  `RevisionUnresolvedError`, and `RevisionUnnameableError`), and the bounded
  `FailureClass` labels the domain modules report (`graph_read_failed`,
  `forge_read_failed`, and the rest; the orchestrator maps them to the
  recorder's error kinds). The graph failures live below both halves of the
  read-only port rather than in the reader that history questions happen to be
  asked through, so the refusal a shallow clone produces is one class whichever
  half asked the question.
- `git_donkey.wheresat_git_failures` holds `failure_line()`, which turns one
  failed Git command into the single line a message can carry. It is a Git
  adapter leaf shared by the graph, diff, merge, ref, remote-tracking, and
  shallowness modules, so the pure error vocabulary names no Git command
  wording.
- `git_donkey.wheresat_graph` is the read-only Git adapter. It implements the
  `WheresatGraph` protocol from `wheresat_ports` over GitPython. Nothing here
  can write: it resolves revisions, asks ancestry questions, lists ranges,
  compares trees and patches, and reads what the worktree holding the child
  branch is in the middle of. It also exposes the adapter-owned ref helpers
  `local_branch_ref()` and `remote_head_ref()`, so request resolution names no
  ref prefix. The two diff reads it delegates — the cumulative patch identifier
  and the per-path before-and-after states — are in `wheresat_diffs`. The
  fork-point query is delegated to `wheresat_fork_points`. The remote-tracking
  candidate search lives in `wheresat_remote_tracking`, which is the only place
  that enumerates remote ref spellings. A worktree stopped mid-rebase is left
  behind by its branch rather than holding it, so the port reads both the
  worktree listing and the operation's own state directory before naming the
  worktree a branch belongs to.
- `git_donkey.wheresat_worktrees` is the other half of that port: it reads
  whether the worktree holding a branch is in a state a replay could be run in.
  It shares nothing with the history reader but the failure vocabulary, and is
  kept apart from it because its subject is the working tree rather than the
  commit graph — a branch read with `--branch` need not be checked out
  anywhere, and a worktree can be stopped in an operation that has detached
  from it. The worktree Git lists is read through its own `.git` entry and its
  own `status`, so the answer is about the worktree holding the branch rather
  than about the repository the run was started in.
- `git_donkey.wheresat_checkout` is the read-only checkout adapter. It
  implements the `WheresatCheckout` protocol from `wheresat_ports`: it reads
  which branch `HEAD` has checked out, when `--branch` names none, and which
  remotes the checkout configures, in configuration order, when `--onto` names
  none. Keeping the checkout facts in this adapter rather than in the history
  graph is what lets the pure request module depend on ports rather than on
  GitPython.
- `git_donkey.wheresat_refs` holds the Git adapters for the
  `WheresatRefReader` and `WheresatRefWriter` ports. `GitWheresatRefReader`
  answers cache queries without write capability; `GitWheresatRefWriter`
  extends it with fetching and retention, and a run constructs that writer only
  when it has to write. The module owns the three evidence namespaces —
  `refs/wheresat/op/<op-id>/` for a transported boundary's evidence,
  `refs/wheresat/parent-head/<owner>/<repo>/<n>` caching a fetched parent head,
  and `refs/wheresat/boundary/<branch>` for a boundary no other ref reaches. A
  console run writes the parent-head cache and boundary namespaces; no console
  run creates a per-run namespace today, and the namespace remains the surface
  a run that transported a boundary into it would use. The ref builder
  validates operation ids through `validate_operation_id()`, which combines
  `wheresat_records.validate_op_id()`'s pure alphabet with Git's ref-path rule;
  the command-line check calls the same function. `release()` deletes the
  per-run namespace and nothing else; the namespace is never swept wholesale,
  because refs live in the common ref store and every worktree of a checkout
  shares `refs/wheresat/`. Evidence fetches run with `GIT_TERMINAL_PROMPT=0`
  added to the inherited environment, so a scripted run never blocks on a
  terminal credential prompt while configured credential helpers remain
  available. They also pass an empty `--refmap=`, so configured fetch mappings
  cannot update a remote-tracking ref outside the evidence namespaces.
- `git_donkey.wheresat_writes` is the command's complete writing surface:
  `WheresatWrites(context, writer_factory, records_factory)` composes the
  record refresh and boundary retention over factories that build the injected
  `WheresatRefWriter` and the narrow `StackRecordRefresher` port instead of
  constructing Git objects itself. Each factory is invoked only when its write
  is actually needed: a `--record` refresh after the assessment and expectation
  checks allow a write, or an unreachable boundary's retention. The
  orchestrator receives reader and writer factories through
  `WheresatDependencies`, reads the parent-head cache through the read-only
  reader, and builds concrete writers only on the paths that write — a
  parent-head fetch after a cache miss, a `--record` refresh that writes, or an
  unreachable boundary's retention. A read-only run never builds a writer.
  Fetching builds no ref writer on a cache hit or a `--no-fetch` cache miss; an
  unresolved `--record` run builds no record writer, and an already durable
  boundary builds no ref writer for retention. A later accepted `--record`
  refresh, an unreachable boundary's retention, or a fetch after a cache miss
  can still construct its own writer, with the record refresher and ref writer
  remaining distinct. `tests/unit/test_wheresat_command_writes.py` observes
  these conditions through recording doubles injected at the command boundary.
- `git_donkey.wheresat_parent_head` owns the fetch of the identified parent's
  head into its durable cache ref. It accepts `ParentHeadRefs` — a read-only
  `WheresatRefReader` and a writer factory called only once a fetch is needed —
  and a resolved remote name rather than a bare repository, so the fetch unit
  is exercised through the ports and refspec spelling stays in the adapter. A
  fetched head is reported as a domain `ParentHeadFault` whose kind names the
  refusal; operator wording, including any command-line option that resolves
  it, is produced by `wheresat_output`. A cached head is answered before the
  run's fetch choice or any remote is consulted, and a fetched commit is held
  to the payload's `head_sha` rather than trusted.
- `git_donkey.wheresat_record_refresh` refreshes the branch's stack record when
  recording is asked, writing only an attested boundary and reporting a missing
  record, unreadable record, or expectation conflict through domain error
  classes. The write goes through the injected `StackRecordRefresher` port and
  emits the shared `stack_record_write` observation; `wheresat_output` maps the
  expectation errors to operator wording.
- `git_donkey.wheresat_boundary_retention` separates checking whether a reported
  boundary needs a durable retaining ref from writing that ref. The
  reachability check uses only the read-only graph; a writer is requested only
  when the boundary is unreachable and is injected from the orchestrator rather
  than constructed here.
- `git_donkey.wheresat_write_trace` holds the single bounded observation helper
  the write modules share for record and ref writes.
- `git_donkey.wheresat_environment` is the command-line environment edge: it
  opens the repository at the current directory and selects the forge opener
  for a run, returning no opener when `--offline` forbids consulting the forge.
- `git_donkey.wheresat_output` writes a rendered assessment or usage failure
  to the command's streams, keeping the report's pure rendering separate from
  stdout/stderr selection. It also maps domain request and usage errors,
  parent-head faults, and record expectation errors to the operator wording
  that names command-line options.
- `git_donkey.wheresat_remotes` reads the checkout's configuration to answer
  two questions: which GitHub repository its remotes name, and which remote
  holds a given repository. It also owns `repository_from_remote_url()`, the
  parser that turns one configured URL into its `OWNER/REPOSITORY` slug; the
  slug-shape rule it applies is `stack_records.is_repository_slug`, which the
  command that builds an API path from a slug calls too. A remote may carry
  more than one URL and a URL may name no GitHub repository at all — another
  host, a local path, a bundle, an `insteadOf` short form — and such a URL is
  answered with nothing rather than read as a near miss, because the callers
  are looking for the one remote that holds a particular repository and a guess
  would fetch a parent's head from a stranger. The configuration is read
  directly rather than through `git remote get-url --all`, which also applies
  `url.<base>.insteadOf` rewrites: a remapped remote therefore names no
  repository, and the run reports the head as unfetchable rather than turning
  the user's configuration into an assumption about where the evidence came
  from. A configuration that cannot be parsed or read is reported as a
  `WheresatConfigurationError` rather than as an absent remote, so a broken
  checkout cannot silently skip the parent-head fetch.
- `git_donkey.wheresat_payload` reads GitHub's decoded bodies. It is pure — no
  session, no URL, no request — and split out so that the module which speaks
  HTTP is about requests and their faults and this one is about the shape of
  what came back. Its strict and lenient readers are separate functions on
  purpose: a field that is absent is nothing, and a body that is not the shape
  its endpoint promises is a question that went unanswered, and one tolerant
  helper would read those two as the same thing.
- `git_donkey.wheresat_github` is the `github3.py` adapter implementing the
  `WheresatGitHub` port from `wheresat_ports`, and it asks the forge exactly
  four questions: what a pull request merged as, what its body says, whether
  GitHub records it in a stack, and which pull requests a bounded set of
  commits belongs to. Its explicit `PayloadCache` field holds the pull request
  payloads read during a run, so the cache is a replaceable value rather than
  hidden adapter state. `github3.py` 4.0.1 does not model the `stack` field, so
  it is read through `pull_request.as_dict()`, which returns the raw payload,
  and the `GET /repos/{owner}/{repo}/stacks` call is made through the library's
  own `requests.Session` so that `vcrpy` still intercepts it. The association
  search is passed the domain-computed commit bound: the domain clamps the
  requested limit and the adapter keeps only the transport page size, request
  timeout, and network budget. A search that stops short reports truncation
  rather than returning the part it saw as the whole answer.
- `git_donkey.wheresat_github_transport` owns the GitHub HTTP transport:
  credential loading, session construction, request timeouts, the network
  budget constant, API path encoding, and the single response primitive that
  turns a non-`200` answer into `WheresatGitHubError`. That is INV-5 at this
  boundary: a `404` from a credential that cannot see a private repository is a
  question GitHub could not answer, not a parent that is not there.
  `open_github_session()` takes an injectable `token_source`; the default reads
  `GITHUB_TOKEN`, then `GH_TOKEN`, then the credential cache, and unit tests
  supply a source directly so the transport can be exercised without changing
  the process environment.
- `git_donkey.wheresat_github_search` owns the commit-to-pull-request
  association search over an `AssociationSource` port, searching an
  already-bounded commit sequence within the deadline it is given and reporting
  truncation. Keeping the search separate from payload caching makes the
  domain's bound explicit at the call site and the transport's own page limit
  and network budget adapter details.
- `git_donkey.wheresat_shared_record` owns the prose form a pull request body
  may carry in place of a local record: a `Stack parent:` line and a
  `Replay boundary (exclusive):` line, which travel to a clone the record never
  reached. It parses that block and renders it back, and it is pure and
  resolves nothing — a value outside the grammar, half a record, and a body
  that supports several readings are each reported as they were found, because
  what it returns is a claim the run then validates rather than an instruction
  it obeys. Lines inside a fenced block are quoted material and are skipped,
  while leading Markdown decoration is removed, so a record a body bullets or
  quotes is a claim like any other.
- `git_donkey.wheresat_ladder` is the ladder's vocabulary rather than its
  policy: what a rung answers with, what it is handed to read through, and the
  two constructors that make an answer and a fault. An answer carries its
  outcome and a fault its bounded failure class, so the orchestrator records
  one observation per decision; nothing here emits one. Every rung answers the
  same way whichever question it put, and the module that asks them reads as
  the order and the refusals it is.
- `git_donkey.wheresat_parents` identifies the parent pull request the child is
  stacked on, by asking five rungs in order: an explicit `--parent`, the pull
  request the child's own stack record names, the stack GitHub records, the
  shared record the child's pull request body carries, and last the pull
  requests associated with the child's commits. Each rung is a weaker statement
  than the one before it, and a run that answered a stronger question has no
  business asking a weaker one. There is no forge client here — the ladder asks
  the port questions — so one walk serves the live API and a recorded one, and
  a run that was told not to touch the network has nothing to open. A question
  that goes unanswered is a fault and stops the ladder rather than letting the
  next rung's weaker answer be presented as the answer to the question that
  failed, which is the reading ADR-006 forbids. The body's claim is read here
  and handed on with the identification, because two phases read that record —
  this ladder, for a parent it may name, and the collection phase, for the
  boundary — and neither may read a different claim than the other. The
  association rung computes the domain search bound by clamping the requested
  limit to `SEARCH_CEILING` and passes it through the port's
  `associated_pull_requests(..., limit=...)`; the adapter keeps only the
  transport page size, timeout, and network budget.
- `git_donkey.wheresat_parent_claims` carries the body-claim rung of that
  ladder: it puts the parsed shared-record claim to the forge and reports an
  unreadable or ambiguous claim as a fault instead of walking on. It is pure
  apart from the forge port typed under `TYPE_CHECKING`.
- `git_donkey.wheresat_heads` answers the question that follows that ladder:
  which commit the parent's tip was, and which ref says so. A head the run
  already fetched wins; otherwise a local parent branch supplies candidates in
  precedence order — live branch, remote-tracking ref, then the primary
  tombstone and retained generations. Compatible tips whose history contains
  the child's recorded boundary are kept; a single tip, or one deepest tip on
  one ancestry line, is selected so a reused name's incarnations stay distinct.
  Divergent compatible tips, or an unanswered comparison, report ambiguity. A
  single candidate is returned without an ancestry question, and if none is
  compatible the first candidate is kept so the parent-history gate still
  refutes a rewritten parent. Every source is read before selection, and a read
  fault stops the ladder and returns the reason, because "no tombstone" and
  "the tombstone would not open" are different answers (INV-5). The parent head
  proposes no boundary of its own: where the head was is a different question
  from where the child was cut.
- `git_donkey.wheresat_collect` asks the evidence rungs in the procedure's
  order: the stack record, the shared record the child's own pull request body
  carries, the head the run fetched for the parent, the merge base, the fork
  point, and the two deep comparisons behind `--deep`. A rung returns the
  candidates it found, or a fault when it could not answer at all, because
  "there is no evidence here" and "this question went unanswered" are different
  answers and only one of them is a refusal. The shared record is read by the
  ladder rather than here, so this rung asks no forge, and it is silent for a
  claim the ladder already refused — one unusable claim is reported once, where
  it was found. The parent head the gates ask about is the one `wheresat_heads`
  recovered. Each rung's outcome is returned on the collected evidence for the
  orchestrator to record, not emitted here. Named-target fork-point queries are
  bracketed with resolve checks against the pinned target and comparisons with
  its pre-resolution opaque reflog observation; tombstone refs retain their own
  identity.
- `git_donkey.wheresat_deep` is the content-comparison scan behind `--deep`,
  and the one rung that answers a question of its own rather than reading
  something recorded: has the work a child commit carries already landed on the
  target, and as which commit? It runs two passes, cheapest first — a
  whole-tree comparison, then a cumulative-patch comparison for the child
  commits the first left unmatched — and the window it scans is bounded, so a
  scan the window cut short is a caveat rather than a complete answer.
- `git_donkey.wheresat_ancestry` plans initial and refresh-order ancestry
  questions from completed domain values. It deduplicates ordered pairs while
  preserving evidence order, strongest candidate tiers and shared fault scope.
  It performs no repository reads and leaves verdicts to the gates.
- `git_donkey.wheresat_facts` asks every graph question the eight gates will
  read, before any gate runs. The gates are then a pure function of a
  `GraphFacts` value, which is what lets a property test hand the policy an
  arbitrary graph. Nothing is asked speculatively: a run that recovered no
  parent head pays for no question about one. A merge-listing fault is tagged
  with the strongest evidence tier among the commits it breaks, so a failure
  that touches only inferred evidence cannot demote an attested boundary.
  `_ReplayEvidence` groups the existing range, ancestry, landing and prefix
  answers. `_TreeComparison` combines tree comparisons with path returns,
  importing the pure `_ambiguous_matches` comparison from `wheresat_patches`.
  Its `_landing_comparison` reads first-parent changes through the graph port.
- `git_donkey.wheresat_patches` collects the patch and path answers gate 7
  compares: the cumulative identifier of each candidate range, the one the
  integration commit introduces, the identifier and per-path before-and-after
  states of every *prefix* of a range, and the landing's own path changes.
  Patch identification is a diff piped to `git patch-id` and path states come
  from a raw diff, the most expensive questions a run puts, so they are asked
  only when gate 7 can apply. `--heuristic-window` limits only the prefix scan:
  whole-range and landing patch identifiers are still computed for an
  over-window range, while the prefix scan is omitted and the range records no
  prefix key, which is how the gate tells an unscanned range from a clear one.
  It also owns the pure restoration comparison. `_ambiguous_matches` closes
  each landed path's interval independently of whole-tree matches, and
  `_ambiguous_restoration` classifies resets or multiple intermediate states.
  It takes `range_key` from `wheresat_records`.
- `git_donkey.wheresat_faults` (called by `wheresat`, `wheresat_collect` and
  the parent-walk modules) is the typed fault values a collection rung reports
  instead of a negative answer, with `strongest_tier()` choosing the tier a
  fault spanning several commits must carry.
- `git_donkey.wheresat_github_refusals` (called by `wheresat_github`,
  `wheresat_parents_forge` and the request resolution) classifies GitHub
  refusal responses into the bounded error kinds observability records.
- `git_donkey.wheresat_merges` (called by `wheresat_graph`) lists the merge
  commits in a range, which a default rebase would drop.
- `git_donkey.wheresat_target_observation` is the collector's consistency
  orchestration. It compares opaque pre-resolution observations around the
  complete target check and fork-point query, through the graph port. It
  imports no Git adapter and leaves tombstone identities independent.
- `git_donkey.wheresat_fork_points` (called by `wheresat_graph`) reads the
  upstream reflog around the fork-point query and refuses changed reflogs or
  shallow history. Pure and domain-error modules must use the graph port and
  must not import this Git adapter.
- `git_donkey.wheresat_shallowness` (called by `wheresat_graph`) detects a
  shallow repository and builds the refusal that tells the user to deepen it.
- `git_donkey.wheresat_diffs` (called by `wheresat_graph`) turns Git's diff
  output into the values the gates compare: the cumulative patch identifier for
  a range and the per-path before-and-after state from a raw diff, which is
  what lets gate 7 compare a mixed commit with the landing.
- `git_donkey.wheresat_objects` (called by `wheresat_graph`) reads the two raw
  object questions the port delegates: a revision's tree object ID, and the
  parent object IDs recorded in a commit's own header, which tells a root from
  a commit whose parent tree could not be read.
- `git_donkey.wheresat_landed` (called by `wheresat_gates`) owns gate 7 and its
  four clauses, combined by the worse answer: the range's reach of the parent's
  history, its cumulative patch identifier against the landing's, the landed
  content (including ambiguous path returns), and the prefix scan by patch
  identifier and per-path state. It consumes the collected restoration
  decisions without issuing Git reads. The prefix clauses are model-checked by
  `scripts/verify_wheresat_prefix.py`.
- `git_donkey.wheresat_gates` owns the eight named gates, each with a
  specified decision procedure and three answers. `ancestry_outcome()` decides
  the "cannot tell is not no" rule once: an ancestry question Git could not
  answer never becomes `FAILED`, so no refusal can rest on a question that was
  never put. Gate 7 is evaluated through `wheresat_landed`.
- `git_donkey.wheresat_ordering` owns the pure `integration_time_outcome()`
  comparison between a refresh interval and a forge integration instant. Both
  `wheresat_gates` and the `wheresat_ancestry` question planner use this
  decision, which assumes synchronized UTC clocks and leaves overlapping or
  same-second observations indeterminate.
- `wheresat_record_refresh` coordinates admission and compare-and-swap writes.
  `wheresat_refresh_queries` owns the record and anchor reads;
  `wheresat_refresh_observation` owns bounded write outcomes and timing;
  `wheresat_refresh_messages` owns operator refusals. `RefreshWriter` binds the
  lazy write factory and required clock without constructing a writer before
  admission succeeds. `RefreshWarning` is the pure typed write-port result.
- `git_donkey.stack_records`, `git_donkey.stack_record_git`,
  `git_donkey.stack_record_ports`, `git_donkey.stack_store`,
  `git_donkey.stack_record_evidence`, `git_donkey.stack_record_refresh`,
  `git_donkey.stack_writes`, `git_donkey.stack_record_lock`,
  `git_donkey.stack_record_faults` and `git_donkey.stack_record_sweep` split
  the shared stack record into domain, vocabulary and storage adapters.
  `stack_records` holds the typed record values and pure decisions, including
  the typed `RecordFields` that `reconcile()` reads. `stack_record_git` is the
  Git storage vocabulary: ref namespaces and paths, the local-branch,
  remote-tracking, and wheresat backup ref prefixes, the component encoding,
  the configuration-key enum, and the stored parent spelling; it is the one
  module that names a ref path or a configuration key. `stack_record_ports` is
  the pure reader protocol, the `StackRecordClock` expiry port, the
  `SweepOutcome` value separating rescued, cleared, and skipped orphans, and
  the bounded `StackRecordError` and `StackRecordConflictError` classes, so
  domain modules can type a reader and catch a failed read without importing
  GitPython. Repair state stays typed in the error; operator wording belongs to
  the presentation adapter. `stack_store` is the read boundary: it lists
  anchors, primary tombstones, and retained tombstone generations, and parses
  the configuration section; it writes nothing, and its expiry check takes
  current time and cutoffs through an injected clock whose default adapter uses
  the host clock and Git date grammar. `stack_record_evidence` encodes and
  decodes the evidence field at the storage boundary, keeping timestamp and
  target spelling out of the domain model. `stack_writes` is the write
  boundary: create, refresh, preserve (archiving an incompatible earlier tip as
  a generation first), clear, and the tombstone retirement a create performs
  (retaining an incompatible tip as a generation before deleting the primary
  ref). `stack_record_refresh` owns only primary publication and rollback under
  the record lock, using separate `PrimaryPublication` and `RecoveryOperations`
  capabilities. `stack_record_publication` returns explicit committed,
  incomplete, unknown or interrupted result variants.
  `stack_record_refresh_result` owns the caller's raise-or-warning decision and
  the single diagnostic attachment boundary. `stack_record_refresh_messages`
  renders warning, rollback-note and error text for both create and refresh.
  `stack_record_completion` receives an explicit clock and evidence-only writer
  after an ordinary commit; it has no rollback capability. Annotation failures
  preserve success and return a warning. `stack_record_faults` separately
  observes probes and returns typed restoration outcomes without changing
  exceptions. Confirmed commits are preserved and unknown outcomes are left for
  inspection. The command composition root alone binds the named host UTC
  adapter in `utc_clock`. `WheresatWrites.clock` and the `refresh()` completion
  clock are required callable ports; the writer has no clock fallback. The
  shared `utc_observations` module parses typed UTC instants for the
  stack-record and GitHub adapters. `stack_record_lock` owns the advisory lock
  those writes hold, placed in the repository's common directory so every
  linked worktree of one repository contends for the same lock.
  `stack_record_faults` maps refused record operations to the observability
  failure vocabulary callers record, and holds the shared lock wrapper and
  Git-failure line extractor the store, writes, and sweep use without importing
  one another. `stack_record_sweep` is the two repository-wide operations,
  sweeping orphaned records and pruning expired tombstones, each revalidating
  at its mutation boundary because the list it classified is a claim about a
  moment another command can overtake. An orphan sweep preserves a tip only
  when the record's recorded tip still exists: after a plain `git branch -D`
  the branch configuration and recorded tip are already gone, so sweeping the
  orphaned anchor clears it without creating a tombstone. Not every orphan
  sweep preserves a tip, and a branch recreated before its turn is reported as
  skipped rather than cleared.
- `git_donkey.wheresat_policy` reads gate results into a verdict, and is pure:
  no Git, filesystem, network, or process. `may_establish()` owns the
  corroboration rule, and the module owns precedence — candidates at the
  strongest tier a run found are the only ones that can serve, so a lone
  derived candidate is not outranked by four inferred ones under it, and two
  candidates left at the same tier are an ambiguity the run refuses rather than
  a tie broken by source order. A record whose attested claim gate 8 refused is
  demoted to derived evidence rather than discarded, so it can still support
  the commit it names once another source agrees with it.
- `git_donkey.wheresat_run_policy` owns the command-level policy shared by the
  run adapter, recorder, and renderer: the `EXIT_CODES` map with `EXIT_USAGE`,
  the verdict word tables, and the worktree warning policy including the read
  that turns a graph failure into a warning. It renders no text or JSON and is
  covered by the pure-domain guard: the graph arrives through its port.
- `git_donkey.wheresat_report` is the presentation module: it renders an
  assessment as text or as the versioned JSON envelope and shell-quotes replay
  and undo commands, reading the exit-code and verdict tables from
  `wheresat_run_policy`. It is deliberately not in the pure-domain guard,
  because JSON serialization and shell quoting belong at the output edge; it
  still reads no Git and no forge. The backup-ref path it prints comes from the
  Git adapter's `backup_ref()`.
- `git_donkey.wheresat_observation` turns a run's completed assessment, parent
  identification, collection rungs, and early failure into bounded recorder
  observations. It owns the operation names and the mapping from domain failure
  classes to recorder error kinds, keeping that vocabulary out of the
  coordinator.
- `git_donkey.wheresat_request` is the neutral domain request and its
  resolution: `ResolutionRequest` carries the branch, target, parent, remote,
  depth, window, and offline choice without command-line spelling, and
  `resolve()` turns it into immutable object IDs. It is a pure domain module:
  it reaches Git only through the `WheresatGraph` and `WheresatCheckout` ports,
  and it raises domain-named `WheresatRequestError` subclasses with no option
  names. Resolution is where a run can fail before it has anything to report,
  so a name that does not resolve is a request failure rather than an
  indeterminate result.
- `git_donkey.wheresat` is the command adapter and coordinator: it owns
  `WheresatOptions` with the command-line option names and the option checks
  for an operation id and an unpaired expectation. `run_git_wheresat()`
  resolves what the run was asked to something immutable, fetches the
  identified parent head through `wheresat_parent_head`, evaluates the
  evidence, applies record and retention writes through `WheresatWrites` and
  its injected writer factories, writes the result through `wheresat_output`,
  and returns the exit code from `wheresat_run_policy`; observations are
  delegated to `wheresat_observation`. Reader and writer factories arrive
  through `WheresatDependencies`, which lives in `wheresat_dependencies` and is
  re-exported by `git_donkey.wheresat`; cache questions use the reader, and
  concrete writers are built only on write paths, so a read-only run with no
  fetch, retention, or record refresh constructs no writer. `git_donkey.cli`
  exposes it as the `git-wheresat` console script, from which Git discovers
  `git wheresat`.

The report is deliberately wider than the verdict. A boundary that no durable
ref reaches is retained under `refs/wheresat/boundary/<branch>` before it is
reported, so a later `git gc` cannot take away an answer the report has already
given, and the report warns when the worktree holding the branch would not
accept the replay it prints. A warning is not evidence: an unreadable worktree
is warned about rather than treated as a fault, because a run that warned about
nothing would be read as a run with nothing to warn about, and a warning
changes neither the verdict nor the exit status.

The JSON envelope is spelled out key by key rather than produced by
`dataclasses.asdict`. Renaming a field of the assessment is then a private
refactor, and the wire format changes only when a key is deliberately added or
retyped, which the schema string in the envelope records; `warnings` is always
present, including when it is empty, so a consumer never has to tell a missing
key from a run with nothing to say.

The read-only guarantee is measured rather than asserted.
`tests/integration/test_wheresat_read_only.py` runs an explicit matrix of
argument vectors — the default run, each flag that only reads, a named branch,
and the refusal and usage-error paths — against a real repository and compares
refs, `HEAD`, the index, the working tree, `FETCH_HEAD`, the stash, and local
configuration before and after. The fingerprint is exercised against a changed
value so that an equality assertion cannot pass by measuring nothing, and
evidence a run is entitled to write is classified as allowed rather than as a
difference. `--record` is the one flag that writes a record, so it is measured
by `tests/integration/test_wheresat_record.py` and
`tests/integration/test_wheresat_record_writes.py` instead, which also pin that
a run asked for no write builds no writer at all, and the run asked for one
builds exactly one. `tests/integration/test_wheresat_end_to_end.py` runs the
three commands in the order the feature exists for: `git donkey` cuts a child
and records the boundary, `git plonk --hard` sweeps the merged parent and
leaves a tombstone, and `git wheresat` has to answer for the child from what
survived.

`syrupy` pins the text report and the JSON envelope, and Hypothesis drives the
pure policy over arbitrary gate corpora: `tests/unit/test_wheresat_report.py`,
`tests/unit/test_wheresat_policy.py`, and
`tests/unit/test_wheresat_properties.py`. `docs/man/git-wheresat.rst` is the
man page source for the command, built and installed like the others and
covered by `tests/unit/test_manpage_sources.py`.
