"""The walk the parent ladder takes once it asks the forge: which rung answers.

The rungs that short-circuit the walk are pinned beside it. A parent the user
named is read and no weaker question is asked; a checkout that names no GitHub
repository, or a run told ``--offline``, asks nothing at all. The walk itself
is what remains: the association search, the stack GitHub records, and the
child's own pull request, which the walk must pass rather than report.

What the search may read is bounded, and a search that could not see the whole
history is a refusal rather than a short answer: the bound the run set, the
shallow clone, and the adapter's own truncation are three failures of the same
question. The faults the walkers raise are reported as faults, never walked
past (ADR-006, INV-5).

The rungs that read what the child itself carries are stated in
``test_wheresat_parents_child.py``, and the rungs that decide whether a forge
may be asked at all are in ``test_wheresat_parents_named.py``.

Nothing here opens a repository or a socket: the history and the forge are
doubles, one to a module named for what it answers, over the values in
``wheresat_parents_corpus``, with the builders that put a question to the
ladder in ``tests.unit.wheresat_parents_helpers``. Every rung is therefore
driven without a network, and the assertions can be about what was asked as
much as about what was answered.
"""

from __future__ import annotations

import typing as typ

import pytest

from git_donkey import (
    wheresat_github,
    wheresat_parents,
)
from git_donkey.wheresat_errors import (
    ShallowHistoryError,
)
from tests.unit.wheresat_helpers import (
    CHILD_BELOW,
    CHILD_TIP,
    parent_pull_request,
)
from tests.unit.wheresat_parents_corpus import (
    ASSOCIATION_REPOSITORY,
    CHILD_BRANCH,
    CHILD_IDENTITY,
    DECOY_IDENTITY,
    PARENT_IDENTIFICATION,
    PARENT_IDENTITY,
    SECOND_CHILD_IDENTITY,
    SILENT_BODY,
)
from tests.unit.wheresat_parents_forge import Forge, Opener
from tests.unit.wheresat_parents_helpers import (
    Run,
    ask,
    boundary_request,
    search_bounds,
)
from tests.unit.wheresat_parents_history import History, graph_over
from tests.unit.wheresat_parents_payloads import (
    association_page,
    child_payload,
    parent_payload,
)

if typ.TYPE_CHECKING:
    from tests.observability_helpers import RecordingRecorder


def test_a_history_longer_than_the_window_refuses_the_search(
    recording_recorder: RecordingRecorder,
) -> None:
    """A window that stopped short cannot say that nothing names a boundary.

    The refusal names the bound and the way out of it, because the answer the
    search would otherwise give is a negative one — "no pull request is
    associated with these commits" — that a partial history cannot support.
    """
    limit = 3
    # Twice the bound, and one commit per value, so a window taken from the tip
    # is a different four commits from one taken from the root: the refusal is
    # the same either way, and only the values the read kept tell the two apart.
    commits = tuple(f"{index:040d}" for index in range(limit * 2))
    opener = Opener(forge=Forge())
    history = graph_over(*commits)

    identified = ask(
        boundary_request(),
        search_bounds(limit=limit),
        run=Run(history=history, opener=opener),
    )

    assert identified.parent is None, "a truncated window names no parent"
    assert len(identified.faults) == 1, "the refusal should be reported once"
    assert f"more commits than the {limit}" in identified.faults[0], (
        "the refusal should name the bound the history exceeded"
    )
    assert "--parent" in identified.faults[0], (
        "the refusal should name the way out of the search"
    )
    assert history.limits == [limit + 1], (
        "one commit beyond the bound is asked for, so a full window is recognizable"
    )
    assert history.windows == [commits[-(limit + 1) :]], (
        "the read keeps the newest commits, which are the ones a squash lands"
    )
    assert identified.error_kind == "search_incomplete", (
        "the bound the run set is what stopped the search, not the forge"
    )


def test_a_shallow_history_is_reported_as_a_shallow_history(
    recording_recorder: RecordingRecorder,
) -> None:
    """A graft that stopped the read is labelled for the operator."""
    refusal = ShallowHistoryError("cannot trust the history: the clone is shallow")
    opener = Opener(forge=Forge())

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=History(refusal=refusal), opener=opener),
    )

    assert identified.parent is None, "a history that could not be read names nothing"
    assert identified.error_kind == "shallow_history", (
        "the operator should be told to deepen the clone rather than to debug Git"
    )
    assert "could not be read" in identified.faults[0], (
        "the fault should say the history was the question that failed"
    )


def test_the_childs_own_pull_request_is_walked_past(
    recording_recorder: RecordingRecorder,
) -> None:
    """The first association that is not the child's own is the parent.

    The walk is ordered: the newest commit is asked about first, because it is
    the commit most likely to be the child's own, and the pull request reached
    through the commit below it is the parent.
    """
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(),
            PARENT_IDENTITY: parent_payload(),
        },
        stacks={CHILD_IDENTITY: None},
        bodies={CHILD_IDENTITY: SILENT_BODY},
        page=association_page({
            CHILD_TIP: (CHILD_IDENTITY,),
            CHILD_BELOW: (PARENT_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, "the commit below the child should name one"
    assert identified.parent.identity == PARENT_IDENTITY, (
        "the parent is the association that is not the child's own pull request"
    )
    assert forge.read == [CHILD_IDENTITY, PARENT_IDENTITY], (
        "the child's own pull request is read before the parent's"
    )
    assert forge.bodies_read == [CHILD_IDENTITY], (
        "the child's body is read once, before the walk continues past the child"
    )
    assert history.revisions == [CHILD_TIP], (
        "the walk should read the history from the child's own tip"
    )
    assert identified.faults == (), "a parent the search found is no fault"


def test_a_native_stack_names_the_parent_before_the_walk_continues(
    recording_recorder: RecordingRecorder,
) -> None:
    """A stack GitHub records is a statement, and outranks an inference."""
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(stacked=True),
            PARENT_IDENTITY: parent_payload(),
        },
        stacks={CHILD_IDENTITY: PARENT_IDENTITY},
        page=association_page({
            CHILD_TIP: (CHILD_IDENTITY,),
            CHILD_BELOW: (DECOY_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, "the stack should name the parent"
    assert identified.parent.identity == PARENT_IDENTITY, (
        "the pull request below the child in the stack is the parent"
    )
    assert DECOY_IDENTITY not in forge.read, (
        "the association below the child should not be reached once the stack answers"
    )
    assert not forge.bodies_read, "a stronger rung answered, so no body should be read"


def test_a_stack_is_asked_before_a_non_child_association_is_reported(
    recording_recorder: RecordingRecorder,
) -> None:
    """A stack GitHub records outranks an association reached through a commit.

    The walk's stated order is strongest evidence first, and a stack is a
    statement while an association is an inference from shared history. A
    non-child pull request associated with the child's newest commit can be
    reached before the child's own pull request appears, and reporting it as
    the parent would answer from the weaker rung without ever asking the
    stronger one. The child must therefore be found first, and its stack asked,
    before any non-child association is reported.
    """
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(stacked=True),
            PARENT_IDENTITY: parent_payload(),
            DECOY_IDENTITY: parent_pull_request(identity=DECOY_IDENTITY),
        },
        stacks={CHILD_IDENTITY: PARENT_IDENTITY},
        page=association_page({
            CHILD_TIP: (DECOY_IDENTITY,),
            CHILD_BELOW: (CHILD_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, "the stack should name the parent"
    assert identified.parent.identity == PARENT_IDENTITY, (
        "the stack answers before the decoy association is reported"
    )


def test_a_second_child_head_is_not_asked_for_a_stack(
    recording_recorder: RecordingRecorder,
) -> None:
    """A branch that heads two pull requests asks its stack question once.

    The first association whose head is the child branch is the child, and the
    stack question belongs to the child rather than to the association it was
    reached through, so a second pull request the branch heads is read and
    walked past without asking GitHub about its stack.
    """
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(),
            SECOND_CHILD_IDENTITY: parent_pull_request(
                identity=SECOND_CHILD_IDENTITY, head_ref=CHILD_BRANCH
            ),
        },
        stacks={CHILD_IDENTITY: None},
        bodies={CHILD_IDENTITY: SILENT_BODY},
        page=association_page({
            CHILD_TIP: (CHILD_IDENTITY,),
            CHILD_BELOW: (SECOND_CHILD_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is None, (
        "neither child pull request should be reported as the parent"
    )
    assert identified.faults == (), "reading two child pull requests is no fault"
    assert forge.read == [CHILD_IDENTITY, SECOND_CHILD_IDENTITY], (
        "both pull requests the branch heads should be read, newest association first"
    )
    assert forge.bodies_read == [CHILD_IDENTITY], (
        "only the child whose stack was asked about should have its body read"
    )
    assert history.revisions == [CHILD_TIP], (
        "reading two child pull requests is still one history question"
    )
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["empty"], (
        "the walk should run out of associations without a stack answer"
    )


def test_a_same_named_branch_from_another_repository_is_the_parent(
    recording_recorder: RecordingRecorder,
) -> None:
    """A pull request whose head lives elsewhere is not the child, whatever it is named.

    ``head_ref`` alone cannot identify the child: a fork that reuses the child's
    branch name has the same ``head_ref``, and treating it as the child would
    skip the very pull request that is the parent. The walk therefore matches
    the head's repository as well as its ref, so a same-named branch from
    another repository is the parent rather than a second child.
    """
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(),
            PARENT_IDENTITY: parent_pull_request(
                identity=PARENT_IDENTITY,
                head_ref=CHILD_BRANCH,
                head_repository="someone/elsewhere",
            ),
        },
        stacks={CHILD_IDENTITY: None},
        bodies={CHILD_IDENTITY: SILENT_BODY},
        page=association_page({
            CHILD_TIP: (CHILD_IDENTITY,),
            CHILD_BELOW: (PARENT_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, (
        "the differently-homed pull request is the parent, not the child"
    )
    assert identified.parent.identity == PARENT_IDENTITY, (
        "a same-named branch from another repository is the parent"
    )
    assert forge.read == [CHILD_IDENTITY, PARENT_IDENTITY], (
        "the child is read first, then the parent whose head lives elsewhere"
    )


def test_the_child_is_matched_however_its_repository_is_capitalised(
    recording_recorder: RecordingRecorder,
) -> None:
    """A checkout's URL spelling and the API's stored spelling name one repository.

    The child's repository comes from a configured remote, while every payload
    the walk compares it with comes from the API's own stored casing. GitHub
    treats the two as the same repository, so an exact comparison would read
    the child's own pull request as a different pull request and report it as
    the parent — the one answer this walk must never give.
    """
    forge = Forge(
        payloads={
            CHILD_IDENTITY: child_payload(head_repository="Acme/Widget"),
            PARENT_IDENTITY: parent_pull_request(identity=PARENT_IDENTITY),
        },
        stacks={CHILD_IDENTITY: None},
        bodies={CHILD_IDENTITY: SILENT_BODY},
        page=association_page({
            CHILD_TIP: (CHILD_IDENTITY,),
            CHILD_BELOW: (PARENT_IDENTITY,),
        }),
    )
    history = graph_over(CHILD_BELOW, CHILD_TIP)

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=history, opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, "the parent below the child is reported"
    assert identified.parent.identity == PARENT_IDENTITY, (
        "a child whose repository is spelled with capitals is still the child"
    )
    assert forge.read == [CHILD_IDENTITY, PARENT_IDENTITY], (
        "the child is walked past and the next association is the parent"
    )


def test_a_search_that_found_nothing_is_empty_and_not_a_fault(
    recording_recorder: RecordingRecorder,
) -> None:
    """A search that saw the whole history and found none has answered."""
    forge = Forge(page=association_page({CHILD_TIP: (), CHILD_BELOW: ()}))

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(
            history=graph_over(CHILD_BELOW, CHILD_TIP),
            opener=Opener(forge=forge),
        ),
    )

    assert identified.parent is None, "nothing was associated with the child"
    assert identified.faults == (), "an answer of nothing is not a fault"
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["empty"], (
        "the empty answer should be recorded as its own outcome"
    )


def test_a_search_that_stopped_short_refuses(
    recording_recorder: RecordingRecorder,
) -> None:
    """A page the adapter truncated is a refusal, not a short answer."""
    forge = Forge(page=association_page({CHILD_TIP: ()}, truncated=True))

    identified = ask(
        boundary_request(),
        search_bounds(),
        run=Run(history=graph_over(CHILD_TIP), opener=Opener(forge=forge)),
    )

    assert identified.parent is None, "a search that stopped short names no parent"
    assert len(identified.faults) == 1, "the refusal should be reported once"
    assert "stopped after 1" in identified.faults[0], (
        "the refusal should name how much of the history the search saw"
    )
    assert "--parent" in identified.faults[0], (
        "the refusal should name the way out of the search"
    )
    assert identified.error_kind == "search_incomplete", (
        "the adapter's budget is what stopped the search, and it is not the forge"
    )


def test_the_window_is_capped_by_the_adapter_ceiling(
    recording_recorder: RecordingRecorder,
) -> None:
    """``--limit`` may ask for fewer commits, and never for more."""
    history = graph_over(CHILD_TIP)

    ask(
        boundary_request(),
        search_bounds(limit=wheresat_parents.SEARCH_CEILING * 10),
        run=Run(
            history=history,
            opener=Opener(forge=Forge(page=association_page({CHILD_TIP: ()}))),
        ),
    )

    assert history.limits == [wheresat_parents.SEARCH_CEILING + 1], (
        "the search is bounded by the domain's own ceiling, not the adapter's"
    )
    assert history.revisions == [CHILD_TIP], (
        "the bounded history should still be read from the child's tip"
    )


def test_the_domain_ceiling_matches_the_adapter_endpoint_limit() -> None:
    """The two ceilings are one number, and this is what keeps them equal.

    The domain clamps its own ``SEARCH_CEILING`` and the adapter clamps its own
    endpoint limit; keeping the domain out of the adapter's constant is the
    point. Two separately-declared numbers can drift, so the drift is what this
    pins: a run must never ask the forge for more commits than it will examine.
    """
    assert (
        wheresat_parents.SEARCH_CEILING == wheresat_github.ASSOCIATION_SEARCH_LIMIT
    ), (
        "the domain's search ceiling and the adapter's endpoint limit are one "
        "number, and must move together"
    )


def test_a_limit_below_one_is_read_as_one(
    recording_recorder: RecordingRecorder,
) -> None:
    """A search allowed no commits has nothing to report but that it saw none."""
    history = graph_over(CHILD_TIP)
    forge = Forge(page=association_page({CHILD_TIP: ()}))

    ask(
        boundary_request(),
        search_bounds(limit=0),
        run=Run(
            history=history,
            opener=Opener(forge=forge),
        ),
    )

    assert history.limits == [2], (
        "a limit below one should ask about one commit, and one beyond it"
    )
    assert forge.searches == [(ASSOCIATION_REPOSITORY, (CHILD_TIP,))], (
        "the search should be put to the run's repository with the one commit "
        "the bound allows, and no other"
    )


@pytest.mark.parametrize("limit", [1, 2, 20])
def test_a_history_within_the_window_is_searched(
    limit: int, recording_recorder: RecordingRecorder
) -> None:
    """A window that saw the whole history is an answer about that history."""
    commits = tuple(f"{index:040d}" for index in range(limit))
    forge = Forge(page=association_page(dict.fromkeys(commits, ())))

    identified = ask(
        boundary_request(),
        search_bounds(limit=limit),
        run=Run(history=graph_over(*commits), opener=Opener(forge=forge)),
    )

    assert identified.faults == (), "a history inside the bound is not a refusal"
    assert forge.searches == [(ASSOCIATION_REPOSITORY, tuple(reversed(commits)))], (
        "the search should be put to the run's repository for the window the "
        "walk read, newest commit first"
    )
