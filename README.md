# 🫏 git-donkey

[![Ask DeepWiki][dw]][deepwiki] [![PyPI Version][pypi]][package]

[dw]: https://deepwiki.com/badge.svg
[deepwiki]: https://deepwiki.com/leynos/git-donkey
[pypi]: https://img.shields.io/pypi/v/git-donkey "PyPI package"
[package]: https://pypi.org/project/git-donkey/
[worktree-management skill]: https://github.com/leynos/git-donkey/blob/main/skill/git-donkey-worktrees/SKILL.md
[cleanup checklist]: https://github.com/leynos/git-donkey/blob/main/skill/git-donkey-worktrees/references/cleanup.md
[users' guide]: https://github.com/leynos/git-donkey/blob/main/docs/users-guide.md
[license]: https://github.com/leynos/git-donkey/blob/main/LICENSE
[agents.md]: https://github.com/leynos/git-donkey/blob/main/AGENTS.md

*Because sometimes you need a worktree, and a donkey's got your back.*

git-donkey is a collection of Git subcommands that make branch-based
development less of a… well, you know. Stop wrestling with worktrees, tracking
branches, and repository scaffolding—let the donkey do the heavy lifting.

## What does it do?

git-donkey gives you Git subcommands for branch-based work:

- **`git donkey`** – Creates linked worktrees at
  `../{repo}.worktrees/{branch}` so you can work on multiple branches without
  the constant stash-switch-unstash dance. Bare repositories use
  `~/.local/state/git-donkey/worktrees/{repo_remote_name}.worktrees/{branch}`.
  Bonus: automatically applies template overlays from your personal template
  directory!

- **`git track`** – Fetch and switch to (or create) tracking branches in one
  command. No more "did I create this branch yet?" confusion.

- **`git incoming`** / **`git in`** – Preview upstream commits that would be
  pulled into the current branch.

- **`git outgoing`** / **`git out`** – Preview local commits that would be
  pushed to the current branch's upstream.

- **`git fafo`** – Scaffold and publish a new GitHub repository from your
  `agent-template` projects. Find out what happens when you want to start a new
  project *fast*.

- **`git plonk`** – Reclaim disk space from completed, clean `git donkey`
  worktrees, optionally cleaning generated directories or deleting completed
  local branches. Worktrees holding uncommitted work are reported and left
  alone rather than discarded.

- **`git wheresat`** – Report the replay boundary for a stacked branch: the old
  base its own work sits on, which a rebase passes as its upstream while
  rebasing onto the target, so that work already landed in the trunk is
  dropped. It moves no branch and no worktree. A default run writes only
  evidence refs under `refs/wheresat/`; `--record` also refreshes the stack
  record.

- **`git donkey-template`** – Manage template directories that get
  automatically copied into new worktrees. Perfect for per-repository config
  files like `.editorconfig` or `.vscode/settings.json`.

- **`git scratch`** – Create, inspect, migrate, update, audit and review
  repository scratch sidecars with task manifests and expiry dates.

## Quick start

```shell
# Create a worktree from the principal remote's default branch
# Existing checkouts are not pulled or rebased by default.
git donkey feature/awesome-stuff

# Opt in to a fast-forward-only update of an explicit local base
git donkey feature/from-main main --pull-ff

# Track a remote branch
git track feature/from-teammate


# Preview pull and push candidates
git incoming
git outgoing

# Scaffold a new GitHub repo from a template
git fafo my-new-project python

# Remove completed git-donkey worktrees
git plonk

# Find the replay boundary of a stacked branch
git wheresat --branch feature/awesome-stuff

# Set up a template directory for this repo
git donkey-template

# Create a task in this checkout's scratch sidecar
git scratch create experiments issue-42-probe --purpose "Reproduce issue 42"
```

## Agent skill

The [worktree-management skill] provides an agent workflow for `git donkey` and
`git plonk`, including remote-default bases, existing-worktree reuse, stacked
branches, and reviewed cleanup. Its bundled [cleanup checklist] covers the
cleanliness check, completion-marker limitations, and other agents' active work.

To install it in a compatible agent's skill directory, copy or symlink the whole
`skill/git-donkey-worktrees/` directory, retaining the directory name and its
`references/` subdirectory. Select the agent's documented skill location; the
Python package installation does not install this skill automatically.

## Learn more

Check out the [**Users' Guide**][users' guide] for detailed usage, options, and
examples. The donkey's got a lot of tricks up its… hooves?

## License

This project is licensed under the **ISC License**. See the [LICENSE] file for
details.

## Contributing

Found a bug? Have an idea? The donkey welcomes contributions! Please ensure
your changes follow the project's guidelines in [AGENTS.md].
