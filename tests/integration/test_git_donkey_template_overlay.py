"""Integration tests for git-donkey template overlay application.

The template overlay workflow spans ``git_donkey.donkey`` and
``git_donkey.templates``. These tests use real temporary repositories from
``tests.integration.conftest`` to verify copied files and slugged template
paths.
"""

from __future__ import annotations

import typing as typ

from git_donkey import donkey, slugs, templates
from tests.integration.conftest import _setup_repo
from tests.output_assertions import require_stream, stream

if typ.TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_git_donkey_applies_template_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """git-donkey should apply template overlay files when template exists."""
    local_path, remote_path = _setup_repo(tmp_path)

    # Set up template directory structure
    remote_url = remote_path.as_posix()
    repo_slug = slugs.slug_dash_adler32(remote_url)

    template_base = tmp_path / "templates"
    template_dir = template_base / repo_slug
    template_dir.mkdir(parents=True)

    # Create template files
    (template_dir / ".editorconfig").write_text("[*]\nindent_size = 2\n")
    (template_dir / "config").mkdir()
    (template_dir / "config" / "settings.json").write_text('{"key": "value"}\n')

    # Mock the template base directory
    monkeypatch.setattr(templates, "_get_template_base_dir", lambda: template_base)

    monkeypatch.chdir(local_path)
    exit_code = donkey.run_git_donkey("feature/template-test", no_pull=True)

    assert exit_code == 0, "expected git-donkey to exit successfully"

    worktree_root = local_path.parent / f"{local_path.name}.worktrees"
    worktree_path = worktree_root / "feature/template-test"

    # Verify template files were copied
    assert (worktree_path / ".editorconfig").exists(), (
        "expected .editorconfig to be copied from template"
    )
    assert (worktree_path / ".editorconfig").read_text() == "[*]\nindent_size = 2\n", (
        "expected .editorconfig content to match template"
    )
    assert (worktree_path / "config" / "settings.json").exists(), (
        "expected nested config file to be copied from template"
    )
    assert (worktree_path / "config" / "settings.json").read_text() == (
        '{"key": "value"}\n'
    ), "expected settings.json content to match template"


def test_git_donkey_reports_template_overlay_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """git-donkey should report a failed overlay and keep the new worktree."""
    local_path, remote_path = _setup_repo(tmp_path)

    template_base = tmp_path / "templates"
    template_dir = template_base / slugs.slug_dash_adler32(remote_path.as_posix())
    template_dir.mkdir(parents=True)
    monkeypatch.setattr(templates, "_get_template_base_dir", lambda: template_base)

    def _fail_apply(*_args: object, **_kwargs: object) -> list[Path]:
        """Simulate a filesystem failure while copying the overlay."""
        msg = "simulated overlay failure"
        raise OSError(msg)

    monkeypatch.setattr(templates, "apply_template", _fail_apply)

    monkeypatch.chdir(local_path)
    exit_code = donkey.run_git_donkey("feature/overlay-failure", no_pull=True)

    assert exit_code == 1, "expected git-donkey to report the overlay failure"
    require_stream(
        capsys.readouterr().err,
        stream(
            "Using remote: origin",
            "Creating new branch 'feature/overlay-failure' from "
            "'refs/remotes/origin/main' in a new worktree",
            f"Applying template overlay from: {template_dir}",
            f"git-donkey: Error applying template overlay from {template_dir}: "
            "simulated overlay failure",
            "git-donkey: Worktree created but template overlay failed",
        ),
        context="git donkey stderr",
    )

    worktree_root = local_path.parent / f"{local_path.name}.worktrees"
    worktree_path = worktree_root / "feature/overlay-failure"
    assert worktree_path.exists(), (
        "expected the created worktree to be retained after the overlay failure"
    )


def test_git_donkey_without_template_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """git-donkey should work normally when no template exists."""
    local_path, _remote_path = _setup_repo(tmp_path)

    # No template directory created
    template_base = tmp_path / "templates"
    monkeypatch.setattr(templates, "_get_template_base_dir", lambda: template_base)

    monkeypatch.chdir(local_path)
    exit_code = donkey.run_git_donkey("feature/no-template", no_pull=True)

    assert exit_code == 0, "expected git-donkey to exit successfully without template"

    worktree_root = local_path.parent / f"{local_path.name}.worktrees"
    worktree_path = worktree_root / "feature/no-template"
    assert worktree_path.exists(), "expected worktree to be created"


def test_a_failed_worktree_creation_applies_no_template_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing was created, so there is no worktree to overlay.

    Only a record refusal leaves a worktree behind to finish setting up. A
    creation Git refuses — here, a target path that already exists — leaves
    nothing at the path, so the template must not be copied onto a directory
    this run did not make.
    """
    local_path, remote_path = _setup_repo(tmp_path)
    template_base = tmp_path / "templates"
    template_dir = template_base / slugs.slug_dash_adler32(remote_path.as_posix())
    template_dir.mkdir(parents=True)
    (template_dir / ".editorconfig").write_text("[*]\nindent_size = 2\n")
    monkeypatch.setattr(templates, "_get_template_base_dir", lambda: template_base)

    worktree_root = local_path.parent / f"{local_path.name}.worktrees"
    target_path = worktree_root / "feature/clash"
    target_path.mkdir(parents=True)

    monkeypatch.chdir(local_path)
    try:
        status = donkey.run_git_donkey("feature/clash", no_pull=True)
    except SystemExit as exc:
        status = typ.cast("int | None", exc.code)

    assert status == 1, "a creation Git refuses is a failure"
    output = capsys.readouterr()
    assert "Applying template overlay" not in output.out + output.err, (
        "no overlay is applied when no worktree was created"
    )
    assert not (target_path / ".editorconfig").exists(), (
        "the existing directory was left as it was found"
    )
