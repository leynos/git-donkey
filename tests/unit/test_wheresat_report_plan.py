"""The replay a ``git wheresat`` report asks a user to paste, and its safety.

An established report ends with commands, not prose: it backs the child tip up
under a ref, replays the child onto the target, and names how to undo the
replay. Those commands are run later than the run that proposed them, so the
tests here pin three things about them. They carry full object IDs rather than
abbreviations, because an abbreviation would be resolved against a history
that may have moved. The backup keeps a reflog, so a second run cannot discard
the value the undo line names. And every ref name is quoted, because Git
allows shell metacharacters in a ref and a branch name can arrive from a shared
remote.

A range holding a merge is the one case where no executable replay is offered:
``git rebase`` drops merges, and a merge records a resolution that exists on
neither parent, so the report says it needs replaying by hand instead.

The cases and accessors live in the shared corpus, ``test_wheresat_report``;
the text snapshots, the envelope, and the warnings are pinned in their own
modules.
"""

from __future__ import annotations

import dataclasses
import json

from git_donkey import wheresat_report as report
from git_donkey.stack_record_git import backup_ref
from git_donkey.wheresat_records import COMMIT_ABBREVIATION
from tests.unit.test_wheresat_report import (
    _HOSTILE_NAME,
    _established,
    _quoted,
    _x_dollar_cmd,
)


def test_the_backup_command_keeps_the_refs_previous_value() -> None:
    """Re-running the plan must not silently discard the original child tip.

    A custom ref outside ``refs/heads`` keeps no reflog unless
    ``core.logAllRefUpdates`` says otherwise, so a second ``git update-ref``
    over the backup ref would lose the pre-replay tip the undo line names.
    ``--create-reflog`` records the old value, which keeps the plan idempotent
    and the undo still correct after a second run.
    """
    assessment, request = _established()

    rendered = report.render_text(assessment, request)

    assert "git update-ref --create-reflog " in rendered, (
        "the backup command keeps a reflog of the values it replaced"
    )
    assert f"  git update-ref {backup_ref(request.branch)} " not in rendered, (
        "and the plain form, which would lose the old value, is not printed"
    )


def test_a_hierarchical_branch_gets_a_single_component_backup_ref() -> None:
    """A slashed branch must not make the backup ref a directory.

    If the branch name kept its slashes, a backup for ``release`` and one for
    ``release/fix`` would name a ref and a ref directory, and Git would refuse
    the second. The encoded form is one component, so the two backups are
    distinct refs.
    """
    parent = backup_ref("release")
    child = backup_ref("release/fix")

    assert child == "refs/wheresat-backup/release%2Ffix", (
        "the slash is encoded rather than mirrored into the ref path"
    )
    assert not child.startswith(f"{parent}/"), "neither backup blocks the other"


def test_a_branch_name_that_a_shell_would_expand_is_quoted() -> None:
    """A ref name may carry shell metacharacters, and the plan is pasted.

    Git ref names allow ``$``, ``;``, backticks and parentheses, and a branch
    carrying them can arrive from a shared remote. The report prints commands
    to be pasted, so an unquoted name would be expanded by the shell rather
    than passed to Git. The envelope carries the same command as one string, so
    both renderers quote; an ordinary name such as ``issue-123-fix`` is left
    unchanged by ``shlex`` and so is not quoted.
    """
    assessment, ordinary = _established()
    hostile = dataclasses.replace(ordinary, branch=_HOSTILE_NAME)

    rendered = report.render_text(assessment, hostile)
    payload = json.loads(report.render_json(assessment, hostile))

    # The heading names the branch in prose; the commands are the indented
    # lines a user pastes. Every place the hostile name appears there must be
    # inside quotes, which is what keeps the shell from expanding it.
    commands = [line for line in rendered.splitlines() if line.startswith("  git ")]
    assert any(_x_dollar_cmd(line) for line in commands), (
        "the text plan replays the branch, so it appears in a command"
    )
    assert all(_quoted(line) for line in commands), (
        "and every appearance of the name is a quoted one"
    )
    assert payload["rebaseCommand"] == (
        f"git rebase --onto {hostile.target} {assessment.old_base} {_HOSTILE_NAME!r}"
    ), "the envelope's command is quoted the same way"
    assert f"'{backup_ref(_HOSTILE_NAME)}'" in rendered, (
        "the backup ref is built from the same hostile name and quoted too"
    )
    assert payload["backupRef"] == backup_ref(_HOSTILE_NAME), (
        "and the envelope's ref field stays the ref itself, not a shell word"
    )


def test_a_range_holding_a_merge_prints_no_rebase() -> None:
    """A merge cannot be replayed by ``git rebase``, so no rebase is printed.

    ``git rebase`` drops merge commits under its default settings, and a merge
    records a resolution that exists on neither parent. Printing the rebase
    would lose that resolution silently, so the report keeps the range for
    inspection and says the merge needs a manual replay instead.
    """
    assessment, request = _established()
    merged = dataclasses.replace(assessment, included_merges=(assessment.included[0],))

    rendered = report.render_text(merged, request)

    assert "git rebase --onto" not in rendered, (
        "no executable rebase is offered for a range holding a merge"
    )
    assert "by hand" in rendered, (
        "the report says the merge's resolution needs replaying by hand"
    )
    assert assessment.included[0][:COMMIT_ABBREVIATION] in rendered, (
        "the merge is named so the user can find it"
    )


def test_the_envelope_offers_no_rebase_for_a_merge_range() -> None:
    """The machine-readable form makes the same refusal as the text plan."""
    assessment, request = _established()
    merged = dataclasses.replace(assessment, included_merges=(assessment.included[0],))

    payload = json.loads(report.render_json(merged, request))

    assert payload["rebaseCommand"] is None, (
        "no executable replay is offered for a range holding a merge"
    )
    assert payload["includedMerges"] == [assessment.included[0]], (
        "the merges are named so a consumer can tell what needs manual replay"
    )


def test_a_linear_range_still_prints_the_rebase() -> None:
    """A range with no merge renders exactly as before."""
    assessment, request = _established()
    assert not assessment.included_merges, "the corpus range holds no merge"

    rendered = report.render_text(assessment, request)

    assert "git rebase --onto" in rendered, "a linear range is replayed as before"


def test_the_replay_plan_is_pasteable_and_reversible() -> None:
    """The commands are full object IDs, and a backup ref precedes them.

    A detail line may be abbreviated, because a reader resolves it against the
    repository in front of them; these commands are run later than the run that
    proposed them, so an abbreviation would be resolved against a history that
    may have moved. The ref is what the user returns to if the replay is wrong,
    and the child tip is stated beside the commands so the premise the answer
    was computed against can be checked before they are run.
    """
    assessment, request = _established()
    rendered = report.render_text(assessment, request)
    backup = backup_ref(request.branch)
    width = COMMIT_ABBREVIATION
    tip = request.child_tip

    assert f"git update-ref --create-reflog {backup} {tip}" in rendered, (
        "the plan keeps the child tip under a ref the user creates"
    )
    assert (
        f"git rebase --onto {request.target} {assessment.old_base} {request.branch}"
        in rendered
    ), "and replays onto the target with the boundary in full"
    assert f"git reset --hard {backup}" in rendered, (
        "and says how to undo the replay from that ref"
    )
    assert f"the child tip must still be {tip[:width]}" in rendered, (
        "and states the child tip the answer was computed against"
    )
