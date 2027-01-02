# Developer guide

This guide records local tooling and test conventions for contributors working
on `git-donkey`.

## Scratch command boundaries

The `git scratch` entrypoint uses Cyclopts as its command adapter. Its public
commands create, migrate, update, inventory, audit and clean emit JSON. The
command adapter maps options to metadata edits and renders logical task
identifiers as absolute paths in reports.

See the [module map](repository-layout.md#git-scratch-module-boundaries) for
canonical module responsibilities and contract ownership.

`scratch_runtime.validated_source` checks a `migrate` source, and
`scratch_transactions.create` calls it before making the sidecar, so that a
refused source leaves nothing behind. It works in this order:

1. Refuse a symbolic link at any component of the path as written, so that
   `alias/..` cannot hide one.
2. Collapse each `..` lexically and refuse a redirected result.
3. Require the path as written to exist, because a lexical collapse alone would
   turn `missing/../name` or `file/../name` into `name`.

The first two steps are `validated_root`, which also guards `--root`, the
sidecar lock and the scan behind `audit`; a sidecar need not exist yet. The
`inventory` command uses neither function. It only reads, so
`scratch_inventory.list_entries` follows the directory as Linux resolves it,
links included, and names entries under the spelling given.

The CLI binds the inspection and lock adapters together for every writer,
including cleanup. Activity checks therefore use the supplied process table and
writers share one sidecar lock. Storage tests can supply alternative adapters
through `Runtime`. The observability adapter records authorization outcomes
from the typed errors and withdrawal call.

The command boundary records structured INFO observations with bounded
operation and result labels. They omit paths, confirmation tokens and file
content. Duration spans cover `scratch_create`, `scratch_migrate`,
`scratch_update`, `scratch_lock_wait`, `scratch_inspect` and
`scratch_withdraw`. Lock acquisition and storage transactions record success or
failure. Review decisions use `scratch_review`. Enable INFO logging and install
`LoggingRecorder` as shown in the
[scratch guide](users-guide.md#scratch-sidecars). The spans use the existing
`observability.get_recorder()` seam. The default recorder is `NullRecorder`;
`LoggingRecorder` emits the structured records.

Scratch creation defaults to a 48-hour expiry and reports the resulting
timestamp. Cleanup is an explicit preview-and-confirm operation. Expiry only
makes an item eligible for review, recovery data needs additional
authorization, and repository contents are retained for manual inspection.
Process inspection is best-effort and must never stop another task's process.
Only operations that move or remove contents inspect them: `update` calls
`check_move` when the category changes, and otherwise reads and replaces the
manifest alone. All manifest reads share the descriptor-based reader in
`scratch_persistence`: it opens `scratch.toml` relative to the task directory
with `O_NOFOLLOW` and `O_NONBLOCK` and requires a regular file from the
descriptor. `update` passes the directory it already holds; do not read a
manifest by path elsewhere.

An inspection gap for a same-user PID blocks migration, promotion and cleanup
unless that PID is manually reviewed for each invocation through
`--reviewed-pid`. This does not waive known activity.

Probing a process's descriptors and `cwd` treats each error as follows:

- The entry or process has gone (`FileNotFoundError`, `ProcessLookupError`):
  ignored.
- Permission is denied (`PermissionError`): an inspection gap.
- `readlink` fails with `ENAMETOOLONG` (a target of more than 4,095 bytes):
  device and inode decide. A match with something scanned in the task blocks as
  a user. The entry is ignored only if something was scanned and none of it is
  on the entry's device. Otherwise, including an empty scan, it is a gap.
- Any other `OSError`: not caught, so the command fails.

`scratch_user_manager` passes over the `PermissionError` gap, and no other, of
two processes. Every one of these must hold, afresh on each inspection:

- Manager: it is `MainPID` of `user@UID.service`, which is active, as told by
  `systemctl` from `/usr/bin` or `/bin`, run with only `LC_ALL` set; its parent
  is 1; its session ID is its own PID; its control group is
  `0::<ControlGroup>/init.scope`.
- Helper: exactly one listed process is named `(sd-pam)` with the recognized
  manager's PID as parent and session ID, counted before anything else is asked
  of it; that one is in the same control group; and every listed process that
  still exists could be identified.
- Each has the start time read before it was probed, so a reused PID fails. The
  manager is PID 1's child, so its PID is not reused before `MainPID` is
  dropped.

What a process of the same user can imitate: a name, a command line, being
non-dumpable, membership of `init.scope` (the control group is delegated to the
user) and a parent of 1. None is trusted alone. It cannot make itself
`MainPID`, which only root or the main process may change
(`NotifyAccess=main`). It cannot join the manager's session, which is only
inherited.

A false `(sd-pam)` therefore needs a program that the manager ran without
giving it a new session. In systemd 258 those are generators and environment
generators, and the `mount` command of a mount unit (`mount.c` sets `same_pgrp`;
`exec-invoke.c` calls `setsid` for every other unit). An account can make its
own manager run its own generators: `ManagerEnvironment=` is a user setting
(`main.c`), and the manager takes its generator directories from
`SYSTEMD_GENERATOR_PATH` and `SYSTEMD_ENVIRONMENT_GENERATOR_PATH`
(`path-lookup.c`). Doing so takes a deliberate change to the account's own
systemd configuration, such as `~/.config/systemd/user.conf`, or root.

Such a process is refused while the real helper lives, readable or not. It is
passed over once the real helper has gone, although whatever can be read of it
is still checked. This limit is accepted: whoever can set it up can already pass
`--reviewed-pid`, and the check guards against mistakes, not against the
account's owner. A named test in `tests/unit/test_scratch_user_manager.py` pins
it. The manager itself may hold task files for a unit, which no inspection here
can see.

The policy lives in `scratch_recognition`, which names no path, file or
subprocess and knows each process by PID. Recognition runs in three steps.
`choose` takes the candidates from the facts listed before the probes and the
answer given after them. `confirm` looks at the chosen processes again through
the `reread` port, given the unit's control group; its `Reading` states whether
each is in the unit. `assess` names what may be passed over and the outcome.
`recognize` puts the question through the `ask` port, runs the steps and
returns a `Recognized`; it records nothing.

The process scan is a query. `scratch_process.survey` only reads `/proc`, and
the `Survey` it returns states, without further effects, whether a denial
awaits a review and which blockers remain beside a set of exempt processes.

`scratch._runtime` binds `recognize` to the real ports at the command boundary,
with the `scratch_user_manager` span around the query alone. `inspect_source`
takes it as its `recognize` argument, calls it only when
`Survey.awaiting_review` is true, and returns the outcome as
`Inspection.recognition`, which is None when nothing was asked.
`scratch._runtime` then records that outcome through `scratch_observability`,
which logs it as `result` without any process detail. An inspection that raises
returns no outcome, so none is recorded.

Tests of the policy hold their facts in memory. Tests of the adapters bind
`recognize` to a prepared process tree from `tests/scratch_process_table.py`.
Without the argument nothing is recognized.

The scan does not enter mounts. It reports each as unsafe, which refuses the
task whatever the process rule concludes, and `--reviewed-pid` cannot waive
that refusal. A task or migration source that itself holds such a path fails in
the tree walk, before any process is inspected, and nothing is changed.

Stop writers throughout migration and cleanup. See
[scratch retention](scratch-retention-policy.md) for authorization, locking,
process inspection and quarantine decisions. Linux procfs, including readable
`mountinfo`, is required for process checks.

Cyclopts reports parsing failures with its own diagnostic and exit status 2.
The CLI emits JSON on standard error for operational failures. Each includes an
`error_kind` of `refusal`, `io`, `git` or `overflow`, allowing callers to
distinguish a safety refusal from an operational failure.

The runtime `tomli-w` dependency writes the task manifests. It is separate from
Docutils and `hatch-build-scripts`, which remain build-only dependencies.

## Spelling policy

Run `make spelling` to enforce en-GB-oxendict prose spelling. The gate
regenerates `typos.toml` from the live shared dictionary and the
`typos.local.toml` overlay on every run, so `typos.toml` is never drift checked
in CI. Put narrow repository-specific exceptions in `typos.local.toml`; never
edit the generated entries by hand.

`TYPOS_CONFIG_BUILDER_VERSION` in the `Makefile` pins the
`typos-config-builder` release the gate runs (currently `v0.1.3`). Raise it
together with the regenerated `typos.toml`, never on its own. The builder
requires Python 3.14 or newer, so the target passes `--python 3.14` and `uv`
fetches that interpreter when the host (and the CI Python 3.13 setup) lacks one.

## Coverage publication

Pull-request CI generates coverage with the ratchet (`with-ratchet: 'true'`)
against the baseline that `coverage-main.yml` writes on pushes to `main`, and
publishes no coverage artefact (`publish-artefact: 'false'`). Nothing a pull
request runs invokes CodeScene, runs `cs-coverage`, receives `CS_ACCESS_TOKEN`,
or names the CodeScene host.

Both `generate-coverage` steps set `UV_PYTHON: '3.13'`, the interpreter
`setup-python` installs. The action builds its coverage environment with
whatever interpreter uv finds first, and in the pull-request lane an earlier
step left a managed Python 3.14 for it to find, so the lane measured 86.47%
against a baseline of 91.91% taken on 3.13. The contract requires the
baseline's pin to match `setup-python`, and every lane step's `env` to equal
the baseline's.

`coverage-main.yml` is the single publisher. It runs on pushes to `main` and on
manual dispatch, reports whether `CS_ACCESS_TOKEN` is set from a
`codescene-token` check step that binds nothing, passes the secret to the
upload action as `access-token` (never in any `env`, which the composite action
hands to its nested steps), guards the upload on exactly
`steps.codescene-token.outputs.available == 'true' && github.ref == 'refs/heads/main'`
so a dispatch from another branch cannot upload, uploads with `mode: upload`,
and declares a concurrency group keyed on the ref alone that never cancels:
GitHub keeps one pending run per group, so triggered runs (push and dispatch)
never overlap and the newest one's coverage lands last. A manual re-run of an
older run is an operator action that republishes that commit's coverage and
baseline until the next push supersedes it. The uploader pins the CodeScene CLI
through its own manifest, so no checksum input or `CODESCENE_CLI_SHA256`
variable is used.

Dependabot automerge merges are made with `GITHUB_TOKEN`, which fires no push
workflow, so they are a known exception: their coverage is published by the
next push to `main` or a manual dispatch. A dispatch that replaces a pending
push leaves the ratchet baseline one commit behind until the next push, because
only a push saves it. Both are tracked as issue 518 in leynos/shared-actions.

The reason is the call, not the artefact: the CLI talks to CodeScene's API,
whose answers have changed shape and failed every pull request at once, and a
fork cannot read the token anyway. The ratchet applies the same gate from this
repository's own baseline.

### Workflow contracts

`make test-workflow-contracts`, which `ci.yml` runs as its own step, holds the
CodeScene coverage shape over this repository's workflows and local actions by
running `cv005-contracts check`, the shared contract library in
`leynos/shared-actions`, from the full commit named by `CV005_CONTRACTS_REF` in
the Makefile; a fix to the rules is a pin bump. The library reads workflows
with a loader that refuses duplicate keys, follows the pull-request surface
through local `./` and `$/` calls and composite actions, and drives every
clause against breaching fixtures in its own suite, so this repository keeps no
copy of the readers. The repository's parameters are in `.github/cv005.toml`:
`repository`, the `3.13` interpreter that both coverage steps pin through
`UV_PYTHON`, and the publisher's exact `[selection]`, so a change made to the
generators and the uploader together is still a reviewed change.
`tests/unit/test_publisher_builds_first.py` keeps the one repository fact the
shared rules do not know: the publisher runs `make build` before it measures.

## Publishing a release

`release.yml` runs on a pushed `v<version>` tag. The tag's version, with one
leading `v` removed, must equal the `version` in `[project]` in
`pyproject.toml` as an exact string: `v0.2.0-beta1` matches `0.2.0-beta1`, and
any other spelling fails before anything is attested or published. The workflow
reports whether the version is a pre-release and reuses that answer for the
GitHub Release.

[ADR-004](adrs/adr-0004-release-pipeline.md) records the reconciliation rules,
the rerun behaviour, and how `publish-release` assembles the attached
attestation bundle from the store so it covers carried bytes too.

The job graph is:

1. `check-version` compares the tag with the manifest and checks that the
   runner's GitHub CLI is 2.102.0 or newer.
2. `build` runs the same `.github/actions/pure-python-wheel` action as the
   `build-dist` pull-request job. The action installs its build environment
   from the hash-pinned `build-constraints.txt` with `--require-hashes` and runs
   `uv build --no-build-isolation`, so the backend and its dependencies are
   fixed before anything is attested and an unlisted dependency cannot resolve.
   It produces the sdist and then the wheel from it, and
   `scripts/check_dist.py` requires exactly one sdist and at least one wheel
   with the complete manual-page inventory.
3. `attest` collects every wheel and the one sdist, records build provenance,
   and hands them and a run-unique Sigstore bundle to later jobs.
4. `draft-release` creates or reuses the tag's draft release, returns an
   already published release to draft when it is no longer complete, and
   verifies any assets a previous run left behind.
5. `publish-pypi` runs in the `pypi` environment and uploads only the names
   PyPI lacks through Trusted Publishing.
6. `publish-release` gives the GitHub Release the names it lacks, takes PyPI's
   bytes for any name PyPI already holds, and, when the release needs a new
   bundle, verifies every distribution's provenance and assembles one from the
   attestation store that covers every published distribution. The assembled
   bundle is verified against each distribution before it is attached. On a
   complete rerun the assembly is skipped and the release's provenance is
   verified read-only through `gh attestation verify`, which reads the GitHub
   attestation store; such a rerun fails if that API is unavailable. It then
   re-fetches the PyPI index, verifies that both destinations hold the same
   digests, that the exact bundle it verified is still attached, and that the
   bundle covers the current digest of every distribution, and makes the
   release visible.

`make build-release` prepares the same hash-pinned environment and builds
without isolation locally, so a contributor can inspect both distributions.
Only the workflow publishes; never upload a hand-built artefact to PyPI or to a
release.

`build-constraints.txt` is generated with `uv pip compile --generate-hashes`
from the `[build-system] requires` in `pyproject.toml`. Regenerate and commit
it whenever those requirements change.

Keep the non-default `build` dependency group in sync with
`[build-system] requires`. The group gives Dependabot a `uv.lock` entry for
each build tool without installing those tools as runtime dependencies. Use
lower-case distribution names because the updater matches them by case. Run
`uv lock` after changing the group. The integration tests reject a lock that no
longer matches `pyproject.toml`.

The uv job excludes the generated `build-constraints.txt` to keep release pins
separate from project dependency resolution. When reviewing a build tool
update, regenerate the release constraints and check the new hashes before
merging.

### Safe re-runs

A re-pushed tag queues behind a running release instead of cancelling it.
Re-running the workflow for the same tag is safe: each filename's bytes are
taken from PyPI first, then from the GitHub Release, then from the new build,
and each destination receives only the names it lacks. When every name is
already published with matching digests, the release holds a verified combined
bundle covering every distribution, and its pre-release flag already matches
the tag, the run stages, uploads, and edits nothing.

A release stays a draft until both destinations hold identical digests. When
the release already holds a differing asset, or PyPI holds bytes that no run
attested for this tag and commit, the run fails and names the file. Delete the
offending GitHub Release asset and rerun; a PyPI file cannot be replaced or
re-uploaded under the same filename, so untraceable PyPI bytes require a new
version.

An upload that failed part-way can leave an asset in GitHub's `starter` state.
A rerun does not remove it, and reconciliation refuses the listing until it is
gone, even when the distribution digests agree. Delete the named asset and
rerun.

An already published release that a positive check finds incomplete is returned
to draft before reconciliation, so it is never visible while a repair fails. An
inconclusive check, such as an unavailable index, a failed download, or a
verifier that cannot reach a verdict after retries, fails the run without
editing the release or deleting an asset. A complete published release is left
visible and is not edited.

The release helpers in `scripts/` are checked by `interrogate` and both Pylint
passes along with the package and tests. They use only the standard library so
that no third-party package is resolved while the PyPI credential is live.

### Verifying published artefacts

Download the release's files and verify their provenance. Verification needs
GitHub CLI 2.102.0 or newer.

```shell
set -e
gh release download v1.2.3 --repo leynos/git-donkey --pattern 'git_donkey-*'
for file in git_donkey-*.whl git_donkey-*.tar.gz; do
  gh attestation verify "${file}" \
    --repo leynos/git-donkey \
    --signer-workflow leynos/git-donkey/.github/workflows/release.yml
done
```

The loop verifies the sdist as well as the wheel, and `set -e` stops it, and
fails the script, on the first failed download or verification. To reproduce
the workflow's tag-and-commit pin, add `--source-ref refs/tags/v1.2.3` and
`--source-digest <commit>`, where `<commit>` is the commit the tag names.

### Release settings

These settings are manual and must exist before the first automated release:

- **GitHub environment:** create an environment named `pypi` and restrict its
  deployment branches and tags to `v*.*.*`. `publish-pypi` runs in it.
- **PyPI Trusted Publisher:** on the existing `git-donkey` project, add a
  Trusted Publisher with owner `leynos`, repository `git-donkey`, workflow
  `release.yml`, and environment `pypi`. No PyPI API token is stored in GitHub.
- **Required check:** make the `build-dist` continuous-integration job a
  required status check for pull requests, so a build without a complete sdist
  cannot merge.
- **Tag ruleset:** add a repository ruleset that blocks updates and deletions
  of `v*.*.*` tags. The workflow checks each job's live tag commit, but only an
  immutable tag stops a move in the interval between that check and the PyPI
  upload, which PyPI cannot undo.
- **Version:** the PyPI project already holds 0.2.0, uploaded outside this
  workflow, and those files carry no provenance this repository attests. The
  first automated release must therefore be above 0.2.0; a `v0.2.0` tag leaves
  the GitHub Release a draft.
- **Provenance policy:** the release carries a PyPI file over only when an
  attestation binds its exact digest to this repository, `release.yml`, the
  tag, and the triggering commit. A digest-matching but unattested file is not
  carried; publish a new version instead of relaxing the gate.

## git-donkey workflow

`git_donkey.donkey.run_git_donkey()` is the workflow function behind the
`git donkey` console script. The [users' guide](users-guide.md) documents the
command from the outside, and the
[default-base and pull-mode design](default-base-and-pull-modes.md) records the
behavioural contract. This section describes the pipeline and the invariants a
contributor must preserve when editing the workflow.

The module split mirrors `git-fafo` and `git-plonk`: `git_donkey.cli` owns
Cyclopts parsing, `git_donkey.donkey` owns the workflow, and
`git_donkey.donkey_worktrees` and `git_donkey.templates` own the worktree and
overlay mechanics the workflow composes. `git_donkey.bare_layout` adapts Git
configuration and remote URLs into layout inputs. `git_donkey.layout` resolves
the anchor and selected root shared by `git donkey` and `git plonk`, using pure
path-selection rules. Neither workflow derives those paths itself. The
[worktree layout design](worktree-layouts.md) records the rules.

The CLI wrapper maps `branch_name`, an optional `origin_branch`, `--no-pull`,
and the fields of `_PullOptions` onto the workflow call, then raises
`SystemExit` with the returned code.

### Workflow pipeline

`run_git_donkey()` performs its steps in a fixed order:

1. `_pull_mode()` validates the pull flags.
2. `_load_donkey_context()` discovers the repository, resolves its layout
   with `layout.resolve_layout()`, and builds a `_DonkeyContext` holding the
   anchor repository (the main worktree, or the bare repository), an optional
   remote name, branch-to-worktree map, and worktrees root. With a configured
   remote, context loading selects the principal remote, requires its fetch
   refspec, and fetches it. A bare repository without a remote skips remote
   discovery, fetching and the fetch-refspec check.
3. `_choose_base(origin_branch, remote)` selects a `_BaseSource` value without
   reading refs or fetching. Pull modes are rejected before this selection when
   the bare repository has no remote. For a remote source, `_prepare_start()`
   calls `_fetch_remote_default_ref()` to discover and fetch the advertised
   default. Otherwise `_resolve_local_start()` reads the supplied base or the
   bare anchor's local `HEAD` ref or commit without fetching.
4. `_maybe_update_base_branch()` derives the local branch name, then prompts
   for and performs an opted-in update.
5. The target path is derived under the worktrees root, and
   `_create_worktree()` delegates to `git_donkey.donkey_worktrees`.
6. `_apply_template_overlay()` copies template files into the new worktree.
7. Success prints the worktree path and returns 0.

Validation runs before repository discovery, so conflicting options cannot
touch the repository. Base resolution and any opted-in update complete before
the worktree is created. Failures route through `helpers._die()`, which writes a
`git-donkey:`-prefixed message to stderr and raises `SystemExit`: conflicting
pull flags and precondition failures exit 2, while fetch, pull, worktree, and
filesystem failures exit 1. `_apply_template_overlay()` is the one step that
reports failure by returning `False`; `run_git_donkey()` then returns 1 after
the helper prints the reason. A missing overlay, or a repository whose template
directory cannot be selected, is not a failure.

### Pull options and modes

`_PullOptions` is a frozen, slotted dataclass with the mutually exclusive
`pull_rebase` and `pull_ff` booleans, both `False` by default.
`_DEFAULT_PULL_OPTIONS` is a module-level instance used as the default argument
of both `run_git_donkey()` and the CLI wrapper, so the two entry points share
one immutable default rather than declaring their own.

`_PullMode` is the `Literal["--rebase", "--ff-only"]` of the supported
strategies, with `None` meaning no update. `git_donkey.donkey_pull` owns the
pull workflow: `_pull_mode(options, *, no_pull)` maps the flags onto that type
and rejects conflicting combinations before any repository discovery or
mutation, exiting 2 with the `git-donkey:` prefix. `no_pull` participates in
the same mutual-exclusion check, so it stays valid on its own and conflicts
with either pull flag. On a bare repository without a remote, `--pull-ff` and
`--pull-rebase` each exit with status 2 and `cannot pull without a remote`. The
explicit `--no-pull` option remains valid.

### Pull invariants

- No update happens without an explicit mode: `donkey_pull._pull_mode()`
  returns `None` unless `--pull-rebase` or `--pull-ff` is enabled, and
  `donkey_pull._maybe_update_base_branch()` returns immediately for `None`.
- An update runs only inside the worktree that holds the selected local base.
  `donkey_pull._update_base_branch_in_worktree()` looks the branch up in the
  context's branch-to-worktree map and exits 1 rather than pulling into an
  unrelated checkout when no worktree holds it.
- The behind count is a query. `donkey_pull._base_branch_behind_count()` must
  not create a tracking branch to measure a base: that would leave a branch no
  worktree holds and that this command cannot pull into. A base with no local
  branch has nothing to update and counts as zero behind.
- In the workflow, the prompt is the only path to
  `donkey_pull._update_base_branch_in_worktree()`.
  `donkey_pull._maybe_update_base_branch()` prompts through
  `helpers._prompt_yes_no()` and skips the update when the answer is no or the
  terminal is non-interactive.

### Base resolution

Explicit bases are resolved by `choose_base_branch()`, which returns the
argument unchanged except for `.`, which selects the branch checked out in the
calling directory. That branch was captured during context loading by
`helpers._get_checked_out_branch_name()`, so a detached HEAD fails before
resolution.

Implicit discovery is deliberately a command rather than a query, and is shared
with `git plonk` through `git_donkey.remote_default`. That module owns
principal remote selection (`principal_remote()`), the pure
`advertised_default_branch()` parser for `ls_remote --symref` output,
`discover_default_branch()`, and `fetch_default_branch_ref()`, which fetches
the named branch into `refs/remotes/{remote}/{branch}`.
`git_donkey.donkey._fetch_remote_default_ref()` composes discovery with the
fetch for base selection. For completion history, `git_donkey.plonk` splits the
same resolution into a query and a command, because a query must not fetch:
`_advertised_trunk()` selects the principal remote and reads the default name
it advertises, while `_resolve_trunk()` composes that query with
`fetch_default_branch_ref()` and returns the remote, the branch, and the
remote-tracking ref. The two commands therefore cannot disagree about which
branch is trunk. Fetching explicitly matters because a narrow fetch
configuration may omit the default branch, and a stale local `remote/HEAD`
alias is not trusted.

For a bare repository without a remote, `git donkey` skips that discovery and
uses the local `HEAD` ref as the implicit base. The calling checkout must be on
a branch. A detached caller exits with status 2 in both the bare directory and
a linked worktree. From an attached linked worktree, the command can use the
commit ID of a detached bare `HEAD`. If that commit cannot be resolved, the
command exits with status 2 and asks for an explicit base.

An explicit base is resolved locally. With no remote, the trunk is unknown and
represented by an empty string, so stack birth recording is disabled.

For the bare default, `bare_layout._remote_name()` extracts `remote_name` from
the first fetch URL. The adapter passes the expanded `bare_root`
(`~/.local/state/git-donkey/worktrees`) to `layout.default_worktrees_root()`.
The resulting `default_root` goes to `layout.select_layout()`. An explicit
`donkey.worktreesRoot` bypasses remote naming.

### Adding a pull mode

1. Add a boolean field to `_PullOptions` in `git_donkey.donkey_context`.
2. Extend the `_PullMode` literal in `git_donkey.donkey_pull` with the new
   strategy's flag string.
3. Map the field in `donkey_pull._pull_mode()`, adding it to the
   mutual-exclusion guard so the check stays exhaustive.
4. Extend `donkey_pull._pull_in_worktree()` with the matching `git pull`
   invocation, and `donkey_pull._pull_mode_label()` with the observation label.

The CLI wrapper passes `_PullOptions` through Cyclopts, which projects the
dataclass fields onto the flags `--pull-rebase` and `--pull-ff` today. A new
field therefore changes the command-line surface as well as the workflow.

### Workflow observability

The `base_kind` label is `implicit_remote_default` for the fetched default,
`implicit_local_default` for the local bare anchor and `explicit` for a
supplied base, including `.`.

The workflow reports what it did through `git_donkey.observability`, a small
adapter with a no-op default. A record is an `Observation`: an `operation`, an
`outcome`, and the labels that step reports, drawn from the fixed vocabularies
(`pull_mode`, `base_kind`, `error_kind`, `mode`, `skip_reason`). `mode` is the
git-plonk cleanup mode (`default`, `soft`, or `hard`) and `skip_reason` is why
the preflight left a worktree in place (`dirty` or `unavailable`). A removal
Git refuses leaves the worktree in place too; the run's result reports it with
the `removal_failed` skip reason, while its record is the `worktree_removal`
failure.

- `pull_mode_selection`: `not_requested`, `selected`, `rejected`.
- `remote_default_discovery`: `success`, or `failure` with
  `git_command_error` or `missing_advertised_default`.
- `default_branch_fetch`: `success`, or `failure` with `git_command_error`.
- `base_update`: `not_requested`, `not_behind`, `declined`, `started`,
  `success`, or `failure` with `git_command_error` or `base_not_in_worktree`.
- `worktree_creation`: `started`, `success`, or `failure`.
- `stack_record_write`: `started`, `success`, or `failure` with
  `stack_record_conflict` when the branch already had a record or the anchor
  ref could not be created.
- `template_overlay`: `unavailable` (with `selection_error` when the template
  directory cannot be selected), `started`, `success`, or `failure` with
  `os_error`.
- `comparison_fetch`: `not_requested` when `--no-fetch` is used or the
  comparison ref is a local ref owned by no remote, `success`, or `failure` with
  `git_command_error`.
- `comparison`: `found`, `empty`, `unavailable` when no upstream is configured
  and no explicit ref was supplied, or `failure` with `git_command_error`.
- `worktree_preflight`: `success`, or `skipped` with `skip_reason` `dirty` or
  `unavailable`; records `mode`.
- `worktree_removal`: `success`, or `failure` with `git_command_error`;
  records `mode`.
- `branch_deletion`: `success`, or `failure` with `git_command_error`;
  records `mode`.

Remote default discovery, the default-branch fetch, pull execution, worktree
creation, the stack-record write, the comparison fetch, the comparison, and the
cleanup boundaries (worktree preflight, worktree removal, and branch deletion)
are also timed; a span reports its operation name and duration only.

Every attribute comes from a fixed vocabulary, so records stay aggregatable.
Branch names, filesystem paths, remote URLs, Git output, exception text, and
template directory names are never recorded, because those values have
unbounded cardinality or disclose local information. The cleanup records keep
that guarantee: a skip reason is a bounded label, never a message.

The bounded vocabulary applies to `Observation` records recorded through the
`Recorder`; the operational log records described under
[Operational logging](#operational-logging) deliberately retain diagnostic
values such as `ref` and `remote`, because branch and remote names have
unbounded cardinality. This distinction is intentional and documented, not an
oversight.

Records are not exported. `NullRecorder` is the default and discards them; the
module starts no process and opens no connection. Installing `LoggingRecorder`
routes records through the structured `extra` convention described under
[Operational logging](#operational-logging) instead, and changes nothing else
about how the command behaves.

The project has no metrics backend, which is the same policy the remote
adoption classifier records: bounded reason values are the integration point
for future metrics rather than an ad hoc counter implementation. Here that
integration point is `Recorder` itself, so a metrics backend implements the
protocol and receives the bounded `operation` and `outcome` vocabulary plus
span durations; `comparison_fetch` and `comparison` can then be counted and
timed without changing the workflow.

## Machine-readable output

`git wheresat --json` prints one JSON object on **every** exit status, `2` and
`3` included, so a consumer never has to read prose to find out what happened
and never receives output it cannot parse. The object carries a `schema` string
— currently `git-wheresat/1` — and a `verdict` of `established`, `unresolved`,
`indeterminate`, or `error`. The first three label an assessment and are read
from the same table the run's observation is labelled from, so the word a
report prints and the word a recorder stores cannot drift apart; `error` is
printed by a run that collected no evidence at all.

These are the conventions for any command here that grows machine-readable
output, not rules about this one command's keys:

- A key may be added in a later minor revision. A key is never removed or
  retyped without incrementing the schema string, so a consumer reading a key
  under a schema it knows can keep reading it.
- Every key of the envelope is present on every path, with a key that holds no
  value written as `null` rather than omitted. A list is emitted when it is
  empty too — a consumer never has to tell a missing key from a run with
  nothing to say.
- The envelope is spelled out key by key rather than produced by
  `dataclasses.asdict`. Renaming a field of an internal value is then a private
  refactor, and the wire format changes only when a key is deliberately added
  or retyped.
- When `--json` is set, a failure is not routed through `helpers._die`, which
  prints prose; the run renders the error envelope instead. The envelope goes
  to standard output on every path, including this one, because a consumer
  reading the stream is reading one document and not a mixture of two.
- An argument the parser refuses never reaches the run, so its envelope is
  written at the console-script boundary in `git_donkey/cli.py`, which is the
  only place that sees the arguments as they arrived. That path reports the
  usage status rather than the status Cyclopts exits with, because `1` is this
  command's status for a boundary the evidence refused and not one a parser
  established; a run that did not ask for the envelope keeps Cyclopts' own
  diagnostic on standard error, and exits with the usage status just as the run
  that did ask for one does.

The [repository layout](repository-layout.md#git-wheresat-module-boundaries)
documents ownership of the fork-point adapter. The adapter returns evidence
only when the upstream ref's reflog stays unchanged across the query and
refuses shallow history through `wheresat_shallowness`. The collector in
`wheresat_collect` brackets each named-target fork-point query with two resolve
checks against the pinned target. Before resolving a named target,
`wheresat_request` obtains an opaque graph-port `reflog_snapshot` observation.
The immutable `BoundaryRequest.target_observation` carries that value, or its
read failure, to the collector. The collector delegates to
`wheresat_target_observation`, which compares it before the target check and
after the complete query, so ref movements between the individual checks cannot
escape detection. Snapshot failures are retained for the derived source without
vetoing stronger independent evidence. Tombstone refs retain their own identity
and query-local consistency checks.

`git_donkey.wheresat_report` is the presentation edge: it owns both renderers,
JSON serialization, and shell quoting, and neither renderer reads anything.
Exit-status and verdict tables (`EXIT_CODES`, `EXIT_USAGE`, `VERDICT_WORDS`,
`ERROR_VERDICT`) and the worktree warning policy live in
`git_donkey.wheresat_run_policy`, while bounded observations live in
`git_donkey.wheresat_observation`; the run adapter and recorder therefore read
the same policy without the adapter importing the renderer. The text report and
the envelope are projections of one assessment and one request, so they cannot
disagree about what a run found, and a snapshot test can pin every forensic
path without a repository. The command adapter in `git_donkey.wheresat` owns
`WheresatOptions`, while pure modules and the modules that raise domain errors
or write assessment reasons name no command-line option and import no Git
adapter; see `tests/unit/test_domain_imports.py`. Request and usage errors,
parent-head faults, and record expectation errors are domain values, and their
operator wording lives only in `git_donkey.wheresat_output`. The GitHub
transport's `open_github_session()` accepts an injectable token source, with
the default reading the environment and credential cache, so transport tests
supply a token directly without mutating the environment.

## Gate 7 restoration comparisons

Gate 7 distinguishes a temporary edit followed by restoration from replayed
parent work. For each prefix within the heuristic window, compare the
cumulative patch and track each landed path separately until it returns to its
landed state. The tree comparison first retains a whole-tree match when the
boundary tree differs from the landing; that branch needs no restoration
clearance. Path tracking runs for the other restoration comparisons. A reset or
several intermediate states can indicate reapplication even if unrelated child
edits prevent a whole-tree match. Missing evidence leaves the comparison
unanswered. The prefix clause also checks replay safety independently. See the
[module boundaries](repository-layout.md#git-wheresat-module-boundaries) for
the division between graph reads and pure comparisons.

Within one run, `_ReplayEvidence` groups the ranges, landing changes, ancestry
answers and prefix changes. Those answers travel together because each range
key, ancestry result and bounded prefix list must describe the same resolved
child tip. The record carries values rather than services. `_TreeComparison`
holds only the graph port, child tip and shared caches. Its matching-change,
inherited-content and repeated-content methods preserve explicit results and
faults while separating their decisions. An absent path-only scan is delegated
to the independent prefix clause, which returns indeterminate for unscanned
ranges; an empty tree-match result alone cannot clear Gate 7. Each distinct
matching commit costs at most one extra first-parent diff. The cache retains
the decision or fault for the rest of the run. See
[Gate 7 in the boundary recovery design](squash-restack-boundary-recovery.md#gates)
for the refusal criteria.

## Shared stack-record internal API

`git donkey`, `git plonk` and `git wheresat` share one versioned record of a
branch's parent and replay boundary. The per-module responsibilities of the
stack-record API are documented in the
[repository layout guide](repository-layout.md#git-wheresat-module-boundaries);
the behavioural contracts callers rely on are:

- `StackRecord.recorded_target` contains the resolved replay target captured
  at refresh and is `None` for birth and legacy records. The shared parser and
  `encode_refresh_evidence` in `stack_record_evidence` own the evidence format
  `stack-record-refreshed@v1:<JSON>`. The start is captured before lock
  admission, and the optional completion bound is written after the primary
  update under the same lock. Malformed targets or timestamps make the record
  malformed. See the [stack-record design](stack-records.md) for the canonical
  format.
- Before primary commit, refresh compares the complete record under the shared
  lock and attempts rollback if publication fails. Completion annotation runs
  after commit and never rolls back the successful record. See the
  [stack-record design](stack-records.md) for the mutation contract.
- Gate 8 asks one additional ancestry question when the landing excludes the
  boundary. The query planner takes completed initial answers as values before
  executing the extra question. A missing, ancestral, divergent or unreadable
  target needs independent UTC observations to order the events. Both renderers
  use the effective tier after demotion. A pending rival of equal or stronger
  rank blocks establishment of a different boundary. See the
  [recovery design](squash-restack-boundary-recovery.md) for the verdict policy.
- `git_donkey.stack_record_lock` owns the advisory lock every record mutation
  holds, placed in the repository's common directory so every linked worktree
  contends for the same lock; no other module locks a record directly.
- `git wheresat` reads through `GitStackRecordReader` and constructs a concrete
  record or ref writer only on a write path, through its injected factories:
  the fetch after a cache miss, an accepted `--record` refresh, or boundary
  retention. An unresolved refresh or an already durable boundary needs no
  writer for that step.
- `GitStackRecordReader.read` translates Git ref and configuration failures
  into `StackRecordError`, retaining the cause and Git's diagnostic detail.
  Command code captures that domain error as a malformed observation without
  depending on GitPython exceptions. Anchor reads and the writer's rollback
  capture also translate failed Git reads before any refresh mutation. The
  command reports those refusals with their diagnostic detail.
- `StackRecordRefresher.refresh` and `GitStackRecordWriter.refresh` require
  keyword-only `expected_record`, the complete record observed before
  assessment, and `completion_clock`, an explicit UTC callable. The writer
  compares the record under the shared mutation lock before the anchor
  compare-and-swap and raises `StackRecordConflictError` on any difference.
  `git wheresat --record` captures the record once as an explicit value and
  reuses that observation.
- Every completed `git plonk` cleanup run other than `--soft` (the default and
  hard modes) sweeps orphaned records and prunes expired tombstones, through
  `StackRecordWriter.sweep_outcome` (and its `preview_outcome` dry-run
  counterpart) and `prune`; `sweep` remains the rescued-name projection. A dry
  run uses the same read-only disposition check and expiry listing without
  writing, while `--soft` leaves the stack namespace untouched. The sweep
  revalidates a branch at its mutation boundary.

See [the stack-record design](stack-records.md) and
[ADR-005](adrs/adr-0005-shared-stack-records.md) for the record's shape,
versioning, and precedence rules.

## Module boundaries

Module responsibilities and the repository's path layout are documented in the
[repository layout guide](repository-layout.md), which is the canonical
location for the git-donkey, git-fafo, git-plonk, git-wheresat, and
git-incoming and git-outgoing module maps.

## Operational logging

`git-fafo`, `git-plonk`, and the `git incoming` and `git outgoing` workflows
log decision boundaries without logging secrets. Stable fields are provided
through `extra`, so callers can route records into structured logging later:

- `token_source` records whether credentials came from the environment, cache,
  or device flow.
- `operation` records GitHub and Git operations such as repository creation,
  local initialization, push, generated-path cleanup, worktree removal, and
  branch deletion.
- `repo_name`, `owner`, `branch`, `result`, and adoption `reason` provide
  diagnostic context for repository decisions.
- `mode`, `worktree`, `marker`, `candidate_count`, `completed_count`, and
  `removed_count` provide diagnostic context for plonk cleanup decisions. A
  skipped candidate also records `operation` of `skip_worktree` and a `reason`
  from the skip vocabulary, at `INFO` because leaving a worktree in place is a
  decision rather than a fault.
- Incoming and outgoing comparisons use `operation` (`compare` or `fetch`),
  `direction` (`incoming` or `outgoing`), `fetch_enabled`, `ref`, `remote`,
  `commit_count`, and `result` (`found`, `empty`, `unavailable`, `success`, or
  `failure`). Records are emitted at comparison start, ref resolution, fetch
  selection, fetch completion, fetch failure, and comparison completion; a
  successful fetch is confirmed at `INFO` once it returns, while failures are
  also reported with `_LOGGER.exception` (comparison failure) and
  `_LOGGER.warning` (fetch failure). An unset upstream is logged at `INFO` with
  `result` of `unavailable`, and a configured upstream that cannot be resolved
  is logged at `WARNING` with `result` of `failure`.

## Dead-code detection

`make lint` runs the installed `df12-skylos` command from
[df12-python-lints](https://github.com/leynos/df12-python-lints) as its final
check, after the checks enumerated under [Lint workflow](#lint-workflow). The
command's `skylos` extra carries the one Skylos pin, and `$(SKYLOS)` provisions
it at the commit in `DF12_SKYLOS_SHA`. It scans the production roots in
`[tool.df12_skylos]` (`git_donkey`), excludes the paths in
`[tool.skylos] exclude` (`tests`), reports only dead-code findings, does not
upload results or collect provenance, and blocks local linting and continuous
integration on unexplained code. Skylos parses source with its own runtime
Abstract Syntax Tree (AST), so the tool environment pins Python 3.14. The pin
prevents newer Python syntax from producing phantom dead-code findings.

Treat every finding as dead code until its caller is verified. Remove genuine
dead code. For a framework callback, protocol implementation, or another
implicit runtime caller, first add a narrow typed entry-point rule in
`[tool.skylos.dead_code]` with the fully qualified symbol and a caller-specific
reason. Only when no entry-point rule can model a verified false positive, run:

```shell
make skylos-allow SYMBOL=symbol REASON="Verified runtime caller"
```

The target hands both values to `df12-skylos allow`, which requires them to
contain non-whitespace text and records the symbol and explanation in
`[tool.skylos.whitelist]` in `pyproject.toml`. It rejects a missing or
whitespace-only value with exit status 2. Use `SYMBOL`, not `NAME`: Windows
Subsystem for Linux (WSL) injects `NAME` with the hostname. Do not add
speculative, bulk, or unexplained allow-list entries. The command holds the
ignored repository-local `.pyproject.toml.df12.lock` while it performs its
read-modify-write update, preventing concurrent contributors from losing a
verified exception.

`tests/unit/test_makeutil_ci_contract.py` parses the Makefile with Makeutil and
checks the continuous-integration boundaries. `make test` verifies that
`makeutil` is present before invoking the suite. Before running the full test
suite locally, install `makeutil` as CI does. CI uses the shared
`install-makeutil` action, which downloads a prebuilt release and checks it
against a pinned digest and the release's own `.sha256` file. Locally, download
`makeutil-x86_64-unknown-linux-musl` (or the `aarch64` build) from the release
the `install-makeutil` action defaults to, listed at
<https://github.com/leynos/makeutil/releases>, verify it against the matching
`.sha256` file, and put it on `PATH` as `makeutil`. Then run:

```shell
make test
```

## Tool pinning

The `Makefile` pins Ruff with `RUFF_VERSION` and ty with `TY_VERSION`, and
invokes each through the `RUFF` and `TY` variables, which run
`uv tool run ruff@$(RUFF_VERSION)` and `uv tool run ty@$(TY_VERSION)`. Every
invocation therefore uses the pinned version regardless of which `ruff` or
`ty`, if any, is on `PATH`, so local runs cannot silently diverge from
continuous integration.

Pin both deliberately. Rule sets differ between Ruff releases and diagnostics
differ between ty releases, so an unpinned tool reports problems in one
environment that never appear in the other.

`TY_VERSION` is the sole ty version declaration: continuous integration runs
`make typecheck` and installs no separate ty. Ruff is also installed as a
development dependency and as a continuous integration tool, so keep
`RUFF_VERSION`, the `ruff==` entry in `pyproject.toml`, and the
`uv tool install ruff==` step in `.github/workflows/ci.yml` in sync.

The `Install uv` step in `.github/workflows/ci.yml` and
`.github/workflows/coverage-main.yml` pins uv too. `make build` fills
`.uv-cache` with that uv, and the packaging tests in
`tests/integration/test_manpage_packaging.py` check that cache offline with the
uv that the `generate-coverage` shared action puts first on `PATH`. That
fixture warms the cache with one online build when it cannot resolve the
backends, so a mismatch no longer fails the tests; it costs an avoidable
download. uv releases that use different cache layouts (for example
`simple-v27` against `simple-v25`) cannot read each other's entries. Keep the
pin equal to the `version` input of the `setup-uv` step nested inside the pinned
`generate-coverage` action, and check that nested pin whenever the
shared-actions commit changes.

The `typecheck` target runs `ty check --python .venv`, naming the project
environment so ty resolves the repository's own `git_donkey` and `scripts`
modules. It adds no separate search path: a module that ty cannot resolve in
the project environment is a real resolution problem, not a missing option.

Hosted CI runs the normal type check on Ubuntu, then repeats it with a
temporary invalid assignment in the package. Only a diagnostic for that file
and rule satisfies the negative control. The shell removes the file on exit.
The same job runs actionlint through `make lint`. The distribution job builds
the pure Python wheel described in ADR-0004. These checks require no separate
runner profile or native build matrix.

## Lint workflow

`make lint` first runs its `yamllint` and `actionlint` prerequisites (see
[YAML lint](#yaml-lint)), then seven checks in order. The `lint` recipe invokes
those seven as:

```make
$(RUFF) check
$(MAKE) --no-print-directory interrogate
pyscn check git_donkey tests --skip-clones
$(PYLINT_BUILTIN) $(PYLINT_TARGETS)
$(PYLINT_DF12) $(PYLINT_TARGETS)
$(UV_ENV) uv run ambrleaks tests
$(SKYLOS) check --repository .
```

Taking each in turn:

- **Ruff** expands to `uv tool run ruff@$(RUFF_VERSION) check`, and is
  configured by `[tool.ruff]` in `pyproject.toml`.
- **interrogate** runs through the `interrogate` target: `--fail-under 100`
  over `INTERROGATE_TARGETS` (the package, `scripts`, `tests`, and
  `conftest.py`), and a failure if the report holds a `MISSED` row.
- **pyscn** runs complexity and dead-code analysis. It is a `PATH` tool that
  continuous integration installs with `uv tool install pyscn`; it is not a
  development dependency.
- **The built-in Pylint pass** expands to `uv run pylint` with `-j` and the
  shared targets, and is configured by the `[tool.pylint.*]` tables in
  `pyproject.toml`.
- **The df12-python-lints Pylint pass** adds `--rcfile=.pylintrc-df12.toml`,
  and is configured by that file.
- **ambrleaks** scans syrupy `.ambr` snapshot files for unredacted values such
  as absolute paths, hex strings, UUIDs, and e-mail addresses.
- **Skylos** performs strict production dead-code detection under its own
  pinned interpreter. See [Dead-code detection](#dead-code-detection) for its
  configuration and exception policy.

The two Pylint passes share `PYLINT_TARGETS`, which defaults to
`git_donkey tests scripts`, so both always analyse the same files. It is
declared with `?=` and can be overridden on the command line. `PYLINT_JOBS` is
a tenth of the machine's cores with a floor of two, keeping the pass parallel
on small continuous integration runners while leaving headroom on large shared
machines.

Running `make lint` requires `uv`, `pyscn`, `yamllint` and `actionlint` on
`PATH`; the Makefile's `TOOLS` list and `ensure_tool` check fail early with a
clear message if `uv` is missing. `pyscn` is the one Python lint tool `uv` does
not provide, so continuous integration installs it with
`uv tool install pyscn`; continuous integration installs `yamllint` and
`actionlint` with the `install-yaml-lint` action, and locally they need
installing as described in [YAML lint](#yaml-lint). Every other tool needs no
separate installation: Ruff and `df12-skylos` run via `uv tool run` at pinned
versions, while interrogate, both Pylint passes, and ambrleaks run via `uv run`
from the project virtual environment. The project requires Python 3.13 or
newer, but `uv` provisions a suitable CPython interpreter for the virtual
environment, so contributors need no matching system Python. No Node.js tooling
is needed for `make lint`; that belongs to the separate `markdownlint` and
`nixie` targets.

### Snapshot tests

Syrupy pins user-facing output that is too long or too detailed to restate
usefully inside a test body. The `snapshot` fixture compares the whole string
exactly, so a missing artefact fails the test and so does any difference in
wording, wrapping, or trailing whitespace. Artefacts live beside their tests in
`__snapshots__/<module>.ambr`.

Regenerate one module's snapshots serially:

```sh
uv run pytest tests/unit/test_fafo_error_messages.py --snapshot-update
```

Do not pass `-n` or `-k` to that command. Each artefact must be written once,
and an update run must cover every test in the module so unrelated snapshots
are neither refreshed nor silently pruned. Read the resulting `.ambr` diff
before committing it: the snapshot is the specification. Then run the module
again without `--snapshot-update` to prove the committed artefact matches, and
run `uv run ambrleaks tests` to confirm no absolute path, hex string, UUID, or
e-mail address leaked into the recording.

Application-owned output is asserted exactly, including its final newline. Only
a diagnostic produced by a third-party tool, such as Git's own fetch error, may
be normalized, and only through a trailing placeholder that matches the
newline-terminated remainder of the stream. The remainder must carry more than
whitespace, so a missing final newline and a bare newline both fail. When that
diagnostic follows application progress output, assert the complete stream with
`require_stream()`, or assert the diagnostic alone with `require_terminal()`,
which matches the literal template from a line boundary to the end of the
stream. Do not strip, lower-case, or substring-match application output to make
an assertion pass; narrow the snapshot, assert the whole line, or add a
placeholder instead.

### Development dependencies

The `[dependency-groups] dev` table in `pyproject.toml` provides `pylint`
(constrained to `>=4.0,<5`), `df12-python-lints` (pinned to the `v0.2.0` git
tag), `interrogate`, `crosshair-tool` (constrained to `>=0.0.118,<0.1`), and
`ruff`. The command `uv sync --group dev` installs them into `.venv`, and
`make build` runs exactly that.

`ambrleaks` is not a separate distribution. It is a console script entry point
of `df12-python-lints`, which is why `uv run` finds it once the development
group is installed.

The `lint` target deliberately does not depend on `build`. Continuous
integration runs `make build` as an explicit setup step, and every command in
`lint` that needs the virtual environment goes through `uv run`, which
synchronizes the project environment on demand. Continuous integration
therefore synchronizes exactly once, and `make lint` still works from a clean
checkout with no `.venv`.

### Model checking with CrossHair

`make crosshair` runs the CrossHair symbolic model checker over
`scripts/verify_wheresat_prefix.py`, the models for gate 7's per-prefix patch
and path comparisons. The models call the production
`wheresat_gates._prefix_clause` rather than restating it, so a change to that
clause is exercised rather than modelled twice. Each model states its claim as
a leading assertion (the precondition) and a final assertion (the obligation).

`crosshair-tool` (constrained to `>=0.0.118,<0.1`) is a development dependency,
so `make build` installs it into `.venv`. The target passes
`--analysis_kind=asserts` because the models use assertions rather than PEP 316
contracts, and `--report_all` so every model's outcome is reported. The
per-condition time limit is `CROSSHAIR_TIMEOUT`, which defaults to 60 seconds
and can be overridden on the command line:

```sh
make crosshair CROSSHAIR_TIMEOUT=120
```

Run it after changes to gate 7's prefix clause, its inputs, or the models, and
before a milestone commit. It is not part of `make lint` or continuous
integration: the symbolic search is slower and more sensitive to the host than
the rest of the gate suite, and the routine gate that exercises the same
behaviour over real repositories is `make test`.

### Why two Pylint passes

Pylint accepts a single configuration per invocation and a single
enable/disable message set, so two independently curated message sets cannot
share one run. Both passes start from a blanket disable and then enable an
explicit allowlist: the built-in allowlist tracks upstream Pylint messages,
while the df12 allowlist tracks the plugin's house-style checkers.

Separating them means the plugin is loaded only in the pass that needs it, and
editing one allowlist cannot silently change the other. Both passes run under
the same CPython interpreter from the project virtual environment, so they
analyse identical syntax.

## Test infrastructure

The root `conftest.py` provides GitHub API stubs shared by unit and integration
tests. Integration-specific Git repository helpers live in
`tests/integration/conftest.py`.

`tests/release_workflow.py` reads a workflow's `run` bodies and executes them
under Bash in a scratch directory, so the release tests assert what the
checked-in steps do rather than restating them. `tests/release_fake_tools.py`
stands in for `gh` and `curl`, holding the release's assets, PyPI's files, and
the attestation store in directories. The release step tests require Linux and
Bash.

The root `conftest.py` also registers two Hypothesis profiles, `default` (fifty
examples) and `nightly` (five hundred), and selects one with
`HYPOTHESIS_PROFILE`. Both disable the deadline and suppress the `too_slow`
health check, because every property here builds a repository or runs a Git
command: a deadline would fail on a slow machine rather than on a defect. A
property test that pins its own example budget, as the record lifecycle's state
machine does, overrides the profile's count on purpose — one generated step of
that machine is a dozen Git subprocesses.

`tests/unit/scratch_deep_tree.py` makes directory chains whose paths pass 4,095
bytes. Use it to test how scratch commands meet paths that Linux cannot report;
do not build such trees with full paths. `make_deep(base)` builds one below
`base` with calls relative to a directory descriptor, and `remove_deep(base)`
removes it. `holding(base, kind)` keeps a child process in one, with its `cwd`
or an open descriptor at the bottom. A failed `make_deep` and every way out of
`holding`, including a child that is killed, remove the tree; a test that calls
`make_deep` must still call `remove_deep`. An installed `git scratch` without
this handling fails for the same user while a process holds such a path, so
hold it briefly.

`tests/git_repo_helpers.py` provides shared builders that create real
repositories: `configure_repo()`, `seed_repo()`, and
`repo_with_remote_default()`. Both the unit and integration suites use them,
because these tests pin Git's own behaviour (which remote default a repository
advertises, and what `git worktree remove` refuses) rather than a Python
double's idea of it. The builders configure a local commit identity, so tests
never read or write the runner's global Git configuration.

Behavioural scenarios live in `tests/integration/features/`, each bound by a
`test_*_bdd.py` module that names it in a single `scenarios(...)` call at the
end. Give every step a wording of its own. A `parsers.parse` pattern matches a
step name with `fullmatch`, and a `{placeholder}` matches any run of
characters, so a pattern that leaves a phrase optional also accepts the text of
the step that spells it out, capturing the extra words as part of the
placeholder instead of failing to match. Two steps that both accept one line of
Gherkin therefore do not split it tidily and the collision is silent: the
scenario runs the wrong step with a plausible-looking argument. When two steps
differ only in what is absent, word them apart — "naming no base" rather than a
shared pattern with the base omitted.

`tests/observability_helpers.py` holds the recording recorder used to assert
bounded workflow records, plus `declared_attribute_values()`, which derives the
bounded vocabulary from the `git_donkey.observability` type aliases. The root
`conftest.py` installs it through the `recording_recorder` fixture.

`tests/integration/conftest.py` also provides the `stub_commands` fixture. It
creates temporary `git` and `copier` executables that append their command-line
arguments to a log file. Scaffold workflow tests should use this fixture
instead of writing per-test command stubs.

The same module provides three cassette fixtures. `github_api_cassette` loads
an empty cassette (`interactions: []`) from `tests/integration/cassettes/`
through `vcrpy` in its `none` record mode: because no interaction is recorded,
any HTTP request raises inside the code under test instead of reaching the
network. The worktree commands reach their remote over the Git protocol, which
the temporary bare repositories stand in for, so a scenario run under the
fixture proves that `git donkey` never consults the GitHub REST API, and that
`git plonk` does not reach it either: its GitHub tier runs the `gh` CLI, which
the suite stubs separately. `git plonk` consults that tier only when the
principal remote is GitHub, `gh` is installed, and `--no-github` is not set;
local-remote plonk scenarios record the stub and assert it was never invoked.
`wheresat_parent_metadata_cassette` and `wheresat_rate_limited_cassette` replay
the traffic `git wheresat` reads its parent evidence from. Record a real
cassette only for a command that is meant to call the API, and never edit a
recording by hand.

Every cassette is played through one `_recorder()` helper, which filters the
credential out of each request before the interaction is written, so no
recording can carry what the traffic was recorded with: the filtered set is the
`authorization` header itself. `vcrpy`'s `filter_headers` reaches a request and
nothing else, so the three headers GitHub's API sends in its answers are
dropped from each response instead, by a `before_record_response` hook. They
name the client and the access it was granted — `x-oauth-client-id`,
`x-oauth-scopes`, and `x-accepted-oauth-scopes` — and none of them is read by
any test. Replay does not miss either kind: `vcrpy` matches an interaction on
the request's method and URL rather than on what it carried, so a run holding a
token and a run holding none replay the same recording, and a response header
cannot make an interaction unfindable.

A recording made before the response hook existed may still carry those OAuth
headers on disk, and a recording that does is left as it was recorded: the rule
above holds for every recording, and a file that needs to say less is
re-recorded rather than repaired by hand. Nothing reads them there: the hook
drops them as a recording is loaded, which is what
`tests/integration/test_wheresat_github.py` asserts, and a re-recording pass
that writes a file strips them from it, because the file is written from the
interactions the recorder holds rather than from the bytes it read.

`vcrpy` 7.0.0 ships no pytest plugin, so the root `conftest.py` declares the
`--record-mode` option itself — `none`, `once`, or `new_episodes`, defaulting to
`none` — rather than relying on one a future release might provide. The
default is what the suite runs in, and it is the guarantee rather than a
convenience: an unrecorded request raises inside the code under test instead of
leaving the machine. Recording is a deliberate pass against live traffic:

```shell
env -u GH_TOKEN GITHUB_TOKEN="$(env -u GH_TOKEN gh auth token)" \
  uv run pytest tests/integration/test_wheresat_github.py \
  --record-mode=once -q
grep -c -i '^ *authorization:' tests/integration/cassettes/wheresat_*.yaml
```

`GH_TOKEN` is unset twice on purpose. An injected `GH_TOKEN` shadows the stored
`gh` session, so `gh auth token` prints the shadowing value and not the
session's; unsetting it only for the test process would leave the substitution
reading the wrong token. The `grep` must print `0` for every file: a recording
that carries a credential is a committed secret.

A recording cannot be shown to have been replayed by counting. `play_count` is
`0` while a cassette is being written, and `Cassette.requests` returns the
interactions the recording holds rather than the requests a run made.
Provenance is therefore the record mode plus an assertion: `_asked()` in
`tests/integration/test_wheresat_github.py` names the request each answer was
read from, so a test that starts asking a different question fails as the
change it is rather than replaying a stale answer.

Re-recording the rate-limit cassette is a deliberate act with a cost. GitHub
refuses a request whose endpoint allowance the credential has spent with a
`403` and `X-RateLimit-Remaining: 0`, and that header is how a spent allowance
is told from a missing scope, which an operator answers in the opposite way.
The only honest way to record it is to spend a real allowance and ask, so it is
kept in a cassette of its own and a pass over the other recordings does not
touch it. Spend `/search/code`'s ten-request-per-minute allowance to reproduce
it: that costs a minute and affects nobody else, where the core allowance and
the anonymous one are shared with every other caller of the API.

The parent-metadata cassette carries a dependency the rate-limit one does not.
Its stack question is put to the Stacks API, which GitHub serves as a public
preview, and the reader also takes the `stack` field of the pull request
payload; either may change or be withdrawn. What the recording holds is
`microsoft/vscode` pull requests 335346 and 335345, the second and first
entries of one four-deep stack, so re-recording it needs both pull requests to
still exist, still be in that stack, and still be readable with the credential
in use. No test depends on that being true today: the suite replays the
committed cassette in the default `none` record mode, so the cases keep passing
once the live stack moves on or the preview ends, and they fail only when the
reader starts asking a question the recording cannot answer.

The `github_cli_stub` autouse fixture in `tests/integration/conftest.py`
installs a recording `gh` executable first on `PATH` for every
`test_git_plonk*` module. The stub appends each argument line to `gh-calls.log`
and exits non-zero unless a payload file exists, so an accidental lookup in a
local-remote scenario fails closed and leaves evidence. A scenario that expects
the fallback calls `GitHubCliStub.stub_merged_pull_request()` with a
`StubbedPullRequest`, which writes the matching `gh pr list --json` payload, or
`stub_failure()` to remove it. `GitHubCliStub.calls()` returns the recorded
invocations, and `clear()` removes both the log and the payload.

The behaviours the
[worktree-management skill](../skill/git-donkey-worktrees/SKILL.md) documents
are pinned by behavioural suites that build ephemeral repositories and real
`git donkey` worktrees. `tests/integration/test_git_donkey_bases_bdd.py` binds
`features/git_donkey_bases.feature`: the mandatory fetch, the equivalence of
`--no-pull` and the default, the pull-option usage error raised before any
repository access, the non-interactive prompt, `.` as a base, the principal
remote, and the absence of GitHub API calls.
`tests/integration/test_git_donkey_reuse_bdd.py` binds
`features/git_donkey_reuse.feature`, and both share the `DonkeyScenario` record
and runners in `tests/integration/donkey_helpers.py`: branch reuse and its
upstream rules, occupied-branch and existing-path conflicts, detached `HEAD`,
nested branch paths, and overlay overwrites.
`tests/integration/test_git_plonk_trunk_bdd.py` and
`test_git_plonk_markers_bdd.py` cover trunk discovery (a non-`main` default, a
missing advertisement, an unreachable remote, the fetch a dry run performs, and
the absence of GitHub API calls) and completion-marker semantics.
`tests/integration/test_git_plonk_scope_bdd.py` and
`test_git_plonk_outcomes_bdd.py` cover the path-based worktree scope, remote
branches surviving hard mode, soft mode's reach, missing directories, skipped
previews, refused branch deletions, and exit statuses.
`tests/integration/test_git_plonk_github_bdd.py` binds
`features/git_plonk_github.feature`: a matching merged pull request, a failed
lookup, a base mismatch, and a reused branch name whose recorded head commit
differs. `tests/integration/test_git_plonk_upstream_bdd.py` binds
`features/git_plonk_upstream.feature`: gone, present, and never-configured
upstreams. The matching unit suites are `tests/unit/test_plonk_github.py` for
URL parsing, payload interpretation, and the lookup boundary;
`tests/unit/test_plonk_policy.py` for the branch grammars, history matchers,
evidence priority, and generated properties;
`tests/unit/test_plonk_fallbacks.py` for tier ordering, caching, and unverified
reporting; and `tests/unit/test_plonk_upstream_adapter.py` for the upstream
query's configuration rules, deadline, and observations.

`tests/integration/_fafo_adoption_stubs.py` builds local bare remotes with
specific histories for adoption tests. Use these helpers when adding new
existing-repository scenarios, so the tests stay focused on behaviour rather
than Git setup.

`tests/unit/test_fafo_error_messages.py` pins complete user-facing error
messages as syrupy snapshots in
`tests/unit/__snapshots__/test_fafo_error_messages.ambr`. Add a case there, and
generate its artefact, when a new `git-fafo` conflict or credential failure
path is introduced.

`tests/output_assertions.py` holds the exact-output helpers the integration
suites share. `stream()` builds a newline-terminated expectation,
`require_stream()` compares a whole stream and accepts only a trailing
`{git_error}` placeholder, with or without the stream's final newline after it,
standing in for a diagnostic Git itself produced; `require_line()` finds one
complete line inside a longer report; and `require_terminal()` matches a
`{git_error}` template from a line boundary to the end of the stream when
application progress output precedes it. Reach for the narrowest of these that
still specifies the behaviour, and never a substring check;
`tests/unit/test_output_assertions.py` pins their failure behaviour as well as
their success behaviour.

`tests/integration/manpage_backend_cache.py` prepares the uv build-backend
cache the packaging tests need. `run_uv()` runs uv offline by default, and
`run_measured_build()` names the packaging commands that must stay offline.
`environment(root, cache)` is the single source of `UV_CACHE_DIR`, and
`warm_backend_cache()` probes a minimal project written by
`write_backend_probe()` from the requirements returned by
`build_requirements()`. `reports_cache_miss()` recognizes uv's offline
cache-miss messages, and `BuildCacheError` carries the command output for every
other failure. `CacheWarmUpTools` injects the uv runner and file lock for
tests. A cold cache warms once online under an exclusive lock in the cache
directory, so pytest-xdist workers serialize; once cached, the probe and every
measured build stay offline.

Whole-stream assertions are preferred wherever a run emits only the text under
test. Where a run emits progress output first — a `Using remote:` line, a plonk
summary header — assert the complete line with `require_line()`, or the
diagnostic with `require_terminal()` when it ends in third-party text. Tests
that need several entries in a report derive their order from the repository
itself, for example `git worktree list --porcelain` for plonk recounting, so
the expectation describes production behaviour rather than test-run order.
`tests/integration/plonk_helpers.py` records the exit code and both captured
streams for every plonk invocation; assert against those rather than rendering
a summary inside the test.

The `git-plonk` test modules are split the same way as the production modules
they verify. `tests/integration/test_git_plonk_bdd.py` binds the scenarios in
`tests/integration/features/git_plonk.feature`: the default, soft, and hard
modes, their dry runs, the mutually exclusive `--soft --hard` usage error, and
the skip-and-report contract for completed worktrees holding a tracked
modification, a staged change, or an untracked file.
`tests/integration/test_git_plonk_trunk_history.py` proves cleanup follows the
advertised default branch's history rather than a topic worktree's own history
or a stale local `refs/remotes/origin/HEAD` alias, and never removes the
invoking worktree. `tests/integration/plonk_helpers.py` holds the repository
builders both suites compose: `PlonkScenario`, `commit_completion_marker()`,
`commit_ignore_rule()`, `create_git_donkey_worktree()`, `edit_tracked_file()`,
`stage_tracked_change()`, and the `TRACKED_FILE`, `MODIFIED_CONTENT`, and
`STAGED_CONTENT` constants. The stack-record shapes the cleanup policy's
boundary rules are pinned against — `PlonkStackScenario`,
`stacked_completed_worktree()`, `trunk_completed_worktree()`, the two orphan
routes, and `aged_tombstone()` — live apart in
`tests/integration/plonk_stack_helpers.py`, which imports the generic seeders
and adds only what a record and a tombstone need. On the unit side,
`tests/unit/test_plonk.py` keeps summary rendering,
`tests/unit/test_plonk_selection.py` covers selection,
`tests/unit/test_plonk_cleanup.py` the completed cleanup workflow,
`tests/unit/test_plonk_record_lifecycle.py` the record lifecycle each finished
branch leaves behind, `tests/unit/test_plonk_record_sweep.py` the sweep's
orphan and tombstone housekeeping, and
`tests/unit/test_plonk_worktree_adapter.py` the worktree adapter against real
Git; `tests/unit/test_plonk_soft_mode.py` covers the soft pass and
`tests/unit/test_cli_plonk.py` the CLI flags. The split exists because it runs
along the production boundaries each module verifies and keeps every module
below CodeScene's Low Cohesion threshold of four.

## Manual pages

Every console entrypoint has an authored reStructuredText source in
`docs/man/`, and the wheel build generates that command's section-one manual
from it. The `hatch-build-scripts` hook and Docutils are build-system
requirements, not runtime dependencies: they are declared in
`[build-system] requires` and must never appear in `[project] dependencies`. The
[manpage packaging design](manpages-design.md) records the decision, and the
[users' guide](users-guide.md) documents installation and how to read the
installed pages.

The hook's single entry in
`[[tool.hatch.build.targets.wheel.hooks.build-scripts.scripts]]` runs Docutils'
`rst2man` once per console script, reading `<command>.rst` and writing
`<command>.1`. The `git-scratch` source and generated manual are included in
the console-script inventory, `rst2man` command list and wheel `shared-data`
mapping. Generation is bounded to `docs/man/` by that entry's `work_dir` and
`out_dir`, with cleanup and artefact registration disabled, so the plugin never
scans the checkout root and cannot race with uv pruning its build cache.
`tests/unit/test_manpage_sources.py` pins those settings, the `rst2man` command
list, and the one-source-per-console-script inventory, so a revert to the
plugin's defaults fails the suite.

`docs/man/docutils.conf` makes warnings fatal, selects UTF-8 input and output,
and disables datestamps, generator metadata, raw content, and file insertion. A
malformed source therefore fails the build rather than shipping an incomplete
page or one that depends on the build host. A missing source fails it too: the
generator never falls back to a page already on disk.

The wheel's `shared-data` mapping puts each generated page under
`share/man/man1/` of the distribution's data scheme, so an installer unpacks it
as `<environment>/share/man/man1/<command>.1` without running a generator. The
source distribution instead keeps the `.rst` sources, the Docutils
configuration, and the build configuration, and excludes the generated `.1`
pages, so a subsequent wheel build regenerates them rather than reusing build
outputs.

Generated pages are build output only. They are ignored by Git and regenerated
in place whenever the wheel build hook runs, so a stale `docs/man/*.1` never
reaches a distribution. Edit the `.rst` source and rebuild; never edit or
commit a `.1` file.

Write the title, the command's name, with a line of `=` both above and below
it, followed by the one-line description underlined with `-`, then the
`:Manual section:` and `:Manual group:` fields. No other heading may be
overlined. A title that is only underlined shares its style with `SYNOPSIS`, so
Docutils reads it as an ordinary section: the page then has an empty `.TH`
line, ignores both fields and has a broken `NAME` section.

A change to a console script's arguments or options must update
`docs/man/<command>.rst` and the users' guide in the same change.
`tests/unit/test_manpage_sources.py` resolves the command-line parameters from
`git_donkey/cli.py` and fails when a manual omits one. It follows Cyclopts
`Parameter(name="*")` spreads: the annotated type's fields, not the parameter's
own name, are the options that the manual must document.
`tests/integration/test_manpage_packaging.py` builds both distributions and
checks the packaged and installed pages. It seeds stale pages and malformed or
missing sources, so it also proves that a build replaces or refuses them rather
than shipping what it found.

Build a wheel and preview the generated page:

```shell
uv build --wheel
man -l docs/man/git-donkey.1
```

Build both distributions to check the source boundary with the same hash-pinned
environment as the release workflow's build action:

```shell
make build-release
```

Run the focused manual tests:

```shell
uv run pytest tests/unit/test_manpage_sources.py \
  tests/integration/test_manpage_packaging.py \
  tests/integration/test_manpage_backend_cache.py
```

The packaging tests drive `uv` offline. They reuse the cache `make build`
populates, and a session fixture warms that cache with one online build when a
fresh checkout has not, using the helper described under
[Test infrastructure](#test-infrastructure). `make test` depends on
`make build` and runs all three manual test files as well.

## YAML lint

`make lint` runs `make yamllint` and `make actionlint` as prerequisites.
`make yamllint` runs `yamllint --strict` over every tracked `.yml` and `.yaml`
file, reading `.yamllint.yml`, which extends the estate base
`.yamllint-estate.yml` (a verbatim copy of the concordat canon; do not edit
it). The base ignores Helm chart templates (`**/charts/**/templates/`), so a
tracked file there is passed to yamllint but not checked, and a local `ignore`
in `.yamllint.yml` replaces that entry rather than adding to it. Run it from
the repository root, because yamllint resolves `extends` against the current
directory. `make actionlint` checks the GitHub Actions workflows, accepting the
runner labels in `.github/actionlint.yaml`, and runs ShellCheck over their
`run:` scripts when it is on `PATH`.

Install the tools locally at the versions CI uses:
`uv tool install yamllint==1.38.0`, and the `actionlint` 1.7.12 and
`shellcheck` 0.11.0 release binaries (a package manager's builds can differ and
change what the lint reports). CI installs the same pinned versions with the
`install-yaml-lint` action of `leynos/shared-actions` before it runs
`make lint`. The `YAMLLINT` and `ACTIONLINT` variables name the commands when
they are not on `PATH`.

### Refresh observation time

`StackRecord.recorded_at` and `GraphFacts.recorded_at` carry the aware UTC
start. `recorded_until` is the optional completion bound.
`WheresatDependencies.clock` injects both observation reads. Production uses
the host UTC clock. The adapter codec in `stack_record_evidence` owns the
evidence wire format. The primary commit includes a start-only observation. A
completion bound is sampled after primary publication and annotated as optional
metadata. The pure gate compares this interval with the validated forge
`merge_instant` at whole-second precision under the
[synchronized-clock assumption](squash-restack-boundary-recovery.md#refresh-observation-time).
An integration after completion demotes the record. An integration strictly
before the start preserves it. Overlapping and same-second observations remain
indeterminate. Read failures carry known boundary scope in `Fault.boundaries`,
so independent same-boundary evidence survives an unreadable refresh target.
The pure query planner consumes completed answer mappings and never reads
consumer mutations.

### Typed UTC observations

See [typed UTC observations](stack-records.md#typed-utc-observations) for the
timestamp, comparison and decoding contracts, and
[refresh interval bounds](stack-records.md#refresh-observation-time) for
completion metadata and rollback.

`stack_writes` calls `stack_record_refresh.publish_locked` while holding the
record lock. Its narrow `PrimaryPublication` operations write fields under an
invalid marker, then publish bound start-only evidence as the successful
primary commit. `RecoveryOperations` supplies only capture, fresh read and
restoration. A caller-supplied upper bound is discarded. After accepting an
ordinary `CommittedPublication`, the writer invokes `stack_record_completion`
with only an explicit clock and an evidence writer. Completion is sampled and
annotated under the same lock, outside the primary rollback unit. Normal clock
and annotation failures return a safe warning while preserving the success
status. Known incomplete publication attempts rollback, while cancellation
after commit propagates without undoing the successful primary. Cancellation of
the recovery probe leaves possible publication untouched.

`wheresat_ancestry` uses the pure `integration_time_outcome()` from
`wheresat_ordering` to decide whether an extra target ancestry question is
needed. `wheresat_gates` uses the same decision to apply Gate 8. The comparison
assumes synchronized clocks. A start without an upper bound cannot prove a
later integration. The canonical ownership map is the
[git-wheresat module-boundary guide](repository-layout.md#git-wheresat-module-boundaries).

The wire codec binds interval observations to the stored boundary, recorded
child tip and parent. `record_fields` checks that binding before passing typed
values to domain decisions. Stop older writers before using the new writer.
Released bare kinds remain readable. Unreleased delimiter-only extended forms
are rejected. A failed primary publication leaves the marker malformed when
repair cannot write configuration; failed annotation leaves a valid successful
primary record.

`StackRecordRefresher.refresh` preserves `None` for ordinary success and returns
`RefreshWarning` for a committed state requiring guidance. Its machine states
are `COMPLETION_UNCONFIRMED` and `PUBLICATION_RECOVERED`.
`stack_record_publication` probes a failed acknowledgement and returns one of
`CommittedPublication`, `IncompletePublication`, `UnknownPublication` or
`InterruptedPublication`, rolling back only a known pending marker. Results
carry the original failure and any explicit `RestorationState` without changing
an exception. `PublicationState` describes a completed probe; an interrupted
probe has no invented state. `stack_record_refresh_result` owns the caller's
raise-or-warning decision. `stack_record_refresh_messages` only renders text.
The `StackRecordRefresher.refresh` port returns `RefreshWarning | None`.
`refresh_record` returns a tuple of warning strings. It appends rendered
guidance when present and keeps the existing warnings when the writer returns
`None`. Warnings include no exception details and never assert that an
unconfirmed annotation is absent.

The command composition root binds `utc_clock.utc_now` when the public clock
dependency is omitted. `_PortFactories.clock` and the transaction's completion
clock are explicit callables. `WheresatWrites.clock` is required. Direct
callers must pass `completion_clock` to `refresh()`; the writer has no
`refresh_clock` constructor argument and no host-clock fallback. The same
composition-root callable supplies the start and optional completion samples.
Non-refresh writer construction needs no clock. Tests use explicit fixed UTC
clocks or controlled failure clocks.

### Refresh observability and query planning

`stack_record_recovery` records `success` for a confirmed primary, `rejected`
for known incomplete publication and `unverified` for an unknown or cancelled
probe. Its span measures the lock-held re-read through the writer's bound
`read` method. That reader must discard stale configuration listings, as the
Git implementation does on both entry and exit. A probe interruption propagates
without rollback.

The command records uncertain publication as `stack_record_write` failure with
`stack_record_publication_unverified`. A committed primary with unconfirmed
completion metadata uses outcome `unavailable` and
`stack_record_completion_unavailable`, while the command remains successful.
Recovered primary publication uses outcome `recovered` without the completion
error label. Write cancellation uses outcome `interrupted` and preserves the
original interruption, arguments and cause. `GateResult.ordering_uncertainty`
carries only `incomplete` or `overlapping` from the pure chronology decision.
`observe_assessment` maps these to `refresh_order_incomplete` or
`refresh_order_overlapping` error kinds. When both occur across candidate
gates, incomplete takes precedence. Provider times rejected by a decoder are
missing observations, never a new unbounded label. The error kinds describe
diagnostic availability, not command status.

The pure `wheresat_ancestry.ordering_questions` planner reuses
`integration_time_outcome` only to omit an irrelevant target-ancestry query.
Completed initial answers are inputs, not mutable state; the planner performs
no I/O and emits no verdict. `initial_questions` plans candidate and shared
ancestry pairs in evidence order, retaining strongest candidate tiers and
untiered shared fault scope. Both planners accept domain values without port
handles. The executor in `wheresat_facts` asks the questions, and Gate 8 uses
the same decision to judge the assembled facts. The command's
`evidence_collection` span covers all collection, including this optional
query. Recovery and collection spans carry only fixed operation names and
durations. No branch names, paths, commit identities, timestamps or exception
messages become observation labels.

### Stack-record restoration results

The adapter's `restore_configuration()` and `_undo_write()` return a boolean
covering every attempted anchor, marker and configuration restoration step.
Both create and refresh consume it. A create also accounts for restoration of a
tombstone retired by that attempt. The original error remains the raised object
with its arguments and cause. `StackRecordError.restoration_complete` exposes
complete, incomplete or unattempted repair. The domain error's `str()`,
arguments and cause remain the original diagnostic.
`stack_record_refresh_messages` owns `restoration_note()` and `error_text()`:
the result boundary attaches the static note, and create and refresh command
presentation adds the guidance from typed state. Cancellation keeps its
original exception and static note. Successful writes and command exit statuses
are unchanged.

`RecordRecovery` is a purpose-shaped internal protocol with capture, fresh read
and restore operations, bound by `RecoveryOperations`. `PrimaryPublication`
contains only anchor, marker and primary-value writes. The seven-operation
`RefreshTransaction` was removed. Completion annotation has no restoration or
primary-write capability. Restore callbacks return an explicit boolean;
`report_restoration` observes it and returns `RestorationState` without
receiving or changing an exception. Only `raise_original_failure` at the writer
result boundary attaches `restoration_complete` and static notes while
preserving the original error object, arguments and cause. Probe or repair
cancellation returns `InterruptedPublication` and reaches that same boundary
untouched.

`stack_record_faults` owns the bounded recovery observation wrapper separately
from publication recovery policy. It also maps incomplete restoration to
`stack_record_rollback_incomplete`. The `stack_record_restore` operation
records success or failure, and the command's write observation preserves that
error kind. Exception details and record identities are never observation
attributes. See [restoration outcomes](stack-records.md#restoration-outcomes)
for the operator contract and the conservative meaning of an incomplete result.

### Refresh command adapter boundaries

`RefreshWriter` carries only the lazy writer factory and required completion
clock. `wheresat_record_refresh` retains refresh admission, expected-record
checks and orchestration. `wheresat_refresh_queries` reads the retained record
or reader port and the separate anchor, without formatting or observation.
`wheresat_refresh_observation` times a supplied write and maps typed outcomes
to the existing bounded vocabulary, preserving failures unchanged.
`wheresat_refresh_messages` formats command refusals without opening a record
port or emitting observations. These adapters retain the existing command text,
exit statuses, lazy factory behaviour and comparison-token reuse.

Generated codec properties vary branch and pull-request parent identities,
SHA-1 and SHA-256 object spellings, replay targets and UTC intervals. They
check complete round-trips, rejection of identity mismatches and reversed
intervals, and unchanged released bare-kind behaviour. Separate restoration
properties preserve arbitrary repeated configuration values and their order.

## Running uv through the helper

Every `uv` call in the Makefile goes through `scripts/uv_gate.py`, a copy of
the helper in
[shared-actions](https://github.com/leynos/shared-actions/tree/main/uv_gate),
with one exception, which does not use the helper: the spelling baseline
requires typos-config-builder at a release tag to be called directly. The
helper cleans the environment, uses the global uv cache, runs offline first,
and goes online at most once, only when uv proves a cache entry, a managed
Python or a Git source is missing. The copy is vendored byte for byte and is
never edited in place: the concordat `uv-gate-baseline` rule audits its digest,
so the repository's file-length and scripting-stack conventions do not apply to
it, and Ruff excludes it. `make prepare` installs the locked environment, and
every gate that runs the project depends on it. A caller's `UV=/path/to/uv` is
honoured by putting that uv's directory on `PATH`, so the executable must be
named `uv`. A Git-sourced tool that is not cached yet needs uv 0.11.28 or
newer; with an older uv, running the tool once with `uvx` warms the cache.
`uv.lock` changes only through a manual `uv lock`; the gates never change it.

## Mutation testing

`.github/workflows/mutation-testing.yml` runs mutmut daily over what changed,
and over everything when started by hand, through the shared `shared-actions`
workflow. It is informational: a surviving mutant points at a test gap and
blocks nothing.
