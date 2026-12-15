"""The rungs that decide whether a forge may be asked at all.

A parent the user named is the strongest rung and the whole of the ladder's
work when it is read: the address came from the user, so no weaker question is
put. It is still a question *to the forge*, because the pull request it names
is read as any other, which is why ``--offline`` outranks ``--parent``.

Two things are deliberately not asked of a forge: a checkout that names no
GitHub repository has no question to put, and a run told ``--offline`` may not
put one. Both leave the walk skipped, because a question the run never asked is
not a question the forge failed to answer. A forge that is offered and cannot
be opened is the opposite case: it is an unanswered question, which the ladder
reports as a fault and as the bounded class of that fault, never as a reason to
stop the run.

The walk the ladder takes once a forge may be asked is in
``test_wheresat_parents_walk.py``, and the rungs that read what the child
itself carries are in ``test_wheresat_parents_child.py``.

Nothing here opens a repository or a socket: the record reader and the forge
are doubles, in ``wheresat_parents_record`` and ``wheresat_parents_forge``, and
the builders that put a question to the ladder are in
``tests.unit.wheresat_parents_helpers``.
"""

from __future__ import annotations

import typing as typ

from git_donkey.wheresat_errors import (
    WheresatCredentialError,
    WheresatGitHubError,
)
from tests.unit.wheresat_helpers import (
    PR_IDENTITY,
    parent_pull_request,
)
from tests.unit.wheresat_parents_corpus import (
    CHILD_IDENTITY,
    FOREIGN_IDENTITY,
    PARENT_IDENTIFICATION,
)
from tests.unit.wheresat_parents_forge import Forge, Opener
from tests.unit.wheresat_parents_helpers import (
    Run,
    ask,
    boundary_request,
    search_bounds,
)
from tests.unit.wheresat_parents_payloads import (
    child_payload,
)
from tests.unit.wheresat_parents_record import Records, stacked_on

if typ.TYPE_CHECKING:
    from tests.observability_helpers import RecordingRecorder


def test_a_named_parent_is_read_from_the_forge(
    recording_recorder: RecordingRecorder,
) -> None:
    """A parent the user named is the whole of the ladder's work."""
    forge = Forge(payloads={PR_IDENTITY: parent_pull_request()})
    opener = Opener(forge=forge)
    records = Records(record=stacked_on(PR_IDENTITY))

    identified = ask(
        boundary_request(parent=PR_IDENTITY),
        search_bounds(repository=None),
        run=Run(records=records, opener=opener),
    )

    assert identified.parent is not None, "the named parent should have been read"
    assert identified.parent.identity == PR_IDENTITY, (
        "the run should answer about the pull request it was told to consult"
    )
    assert identified.faults == (), "a parent the forge named is no fault"
    assert forge.read == [PR_IDENTITY], (
        "a named parent should be the only pull request read"
    )
    assert not records.reads, (
        "a stronger rung answered, so the child's record should not be read"
    )
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["found"], (
        "the identification should be recorded as found"
    )


def test_a_named_parent_carries_the_answer_its_own_repository_holds(
    recording_recorder: RecordingRecorder,
) -> None:
    """A pull request number names a pull request only within its repository.

    The child's own pull request and the parent named here share a number and
    differ in repository, so the forge holds two answers that a mapping keyed by
    number could not hold at once: a question about either would be answered
    with the other's payload. The named parent is the shortest rung that reaches
    a payload, so it is where the two are told apart, and the child's answer is
    seeded last so that a forge holding one answer for the shared number would
    be holding that one.
    """
    foreign_head = "parent-of-another-repository"
    forge = Forge(
        payloads={
            FOREIGN_IDENTITY: parent_pull_request(
                identity=FOREIGN_IDENTITY,
                head_ref=foreign_head,
                head_repository=FOREIGN_IDENTITY.repository,
            ),
            CHILD_IDENTITY: child_payload(),
        }
    )

    identified = ask(
        boundary_request(parent=FOREIGN_IDENTITY),
        search_bounds(),
        run=Run(opener=Opener(forge=forge)),
    )

    assert identified.parent is not None, "the named parent should have been read"
    assert identified.parent.head_ref == foreign_head, (
        "the payload read is the one held for the repository the number was "
        "asked under, not the child's payload for the same number"
    )
    assert forge.read == [FOREIGN_IDENTITY], (
        "the question is recorded as the pull request whole, so two repositories "
        "that share a number are two questions rather than one"
    )


def test_a_named_parent_is_skipped_when_no_opener_is_offered(
    recording_recorder: RecordingRecorder,
) -> None:
    """A caller with no forge to offer leaves every question unasked."""
    identified = ask(boundary_request(parent=PR_IDENTITY), search_bounds())

    assert identified.parent is None, "no forge means no parent"
    assert identified.faults == (), "asking nothing is not a question gone unanswered"
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["skipped"], (
        "the skip should be recorded rather than passed over in silence"
    )


def test_a_credential_that_cannot_be_opened_is_a_fault(
    recording_recorder: RecordingRecorder,
) -> None:
    """A missing credential is an unanswered question, not a refusal to start.

    The run's result is the evidence's, so the ladder reports the refusal as a
    fault rather than letting the class reach the usage handler: the exit
    status is Table 3's row for a credential that is not there, which is ``3``,
    and the reason the message carries is the one naming every source that was
    tried.
    """
    opener = Opener(refusal=WheresatCredentialError("no GitHub credential: set …"))

    identified = ask(
        boundary_request(parent=PR_IDENTITY), search_bounds(), run=Run(opener=opener)
    )

    assert identified.parent is None, "a credential that is not there names no parent"
    assert len(identified.faults) == 1, "the refusal should be reported once"
    assert "the forge could not be opened" in identified.faults[0], (
        "the fault should say which step failed"
    )
    assert "no GitHub credential" in identified.faults[0], (
        "the fault should carry the refusal's own account of what was missing"
    )
    assert identified.error_kind == "credential_unavailable", (
        "the run should report the credential as the bounded class of the fault"
    )
    assert recording_recorder.error_kinds(PARENT_IDENTIFICATION) == [
        "credential_unavailable"
    ], "the observation should carry the same class the identification reports"


def test_a_forge_that_will_not_answer_is_a_fault(
    recording_recorder: RecordingRecorder,
) -> None:
    """A forge that fails to open stops the ladder rather than the run."""
    opener = Opener(refusal=WheresatGitHubError("GitHub did not answer"))

    identified = ask(
        boundary_request(parent=PR_IDENTITY), search_bounds(), run=Run(opener=opener)
    )

    assert identified.parent is None, "a fault is never read as a parent"
    assert identified.error_kind == "github_api_error", (
        "a transport failure is the GitHub class of fault"
    )
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["unavailable"], (
        "an unanswered question should be recorded as unavailable"
    )


def test_a_checkout_that_names_no_repository_asks_nothing(
    recording_recorder: RecordingRecorder,
) -> None:
    """No GitHub repository to ask about is no question to put."""
    opener = Opener(forge=Forge())

    identified = ask(
        boundary_request(), search_bounds(repository=None), run=Run(opener=opener)
    )

    assert identified.parent is None, "a checkout with no repository names no parent"
    assert identified.faults == (), "having nothing to ask is not a failure to answer"
    assert not opener.opened, (
        "a run with no question should not open the forge to ask it"
    )


def test_an_offline_run_asks_nothing_of_an_offered_forge(
    recording_recorder: RecordingRecorder,
) -> None:
    """``--offline`` is a property of the run, not a promise the ladder keeps."""
    opener = Opener(forge=Forge())

    identified = ask(
        boundary_request(offline=True), search_bounds(), run=Run(opener=opener)
    )

    assert identified.parent is None, "an offline run names no parent from the forge"
    assert identified.faults == (), "declining to ask is not a question unanswered"
    assert not opener.opened, "an offline run should not open the forge at all"
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["skipped"], (
        "the skip should be recorded as such"
    )


def test_an_offline_run_does_not_read_a_parent_it_was_told_about(
    recording_recorder: RecordingRecorder,
) -> None:
    """``--offline`` outranks ``--parent``, because a named parent is a read.

    The strongest rung is still a question put to the forge — the address came
    from the user, but the pull request it names is read as any other — so a
    run that may not ask must not answer this one either. The parent is
    skipped rather than read, and the walk never reaches the opener it was
    offered.
    """
    opener = Opener(forge=Forge())

    identified = ask(
        boundary_request(parent=PR_IDENTITY, offline=True),
        search_bounds(),
        run=Run(opener=opener),
    )

    assert identified.parent is None, "an offline run names no parent, named or not"
    assert identified.faults == (), "declining to ask is not a question unanswered"
    assert not opener.opened, "an offline run should not open the forge at all"
    assert recording_recorder.outcomes(PARENT_IDENTIFICATION) == ["skipped"], (
        "the skip should be recorded as such"
    )
