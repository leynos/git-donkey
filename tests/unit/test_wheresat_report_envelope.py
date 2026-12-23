"""What a ``git wheresat`` envelope carries, pinned for the script that reads it.

The envelope is the machine-readable half of the report, and a consumer parses
it rather than reading it, so every claim here is about a key: that a completed
envelope names the verdict and the exit status the process will report, and the
child, target and boundary the text report prints; that the parent head is
reported whichever way the run read it; that an error envelope carries every
key a completed one does, so a reader never branches on shape; and that the two
"no boundary" verdicts are not conflated.

The envelope is untyped JSON, so each test parses it and asserts the shape of
the part it reads before reading it. The cases and accessors live in the
shared corpus, ``test_wheresat_report``; the text snapshots, the pasteable
plan, and the warnings are pinned in their own modules.
"""

from __future__ import annotations

import dataclasses
import json
import typing as typ

import pytest

from git_donkey import stack_records
from git_donkey import wheresat_report as report
from git_donkey.stack_record_git import backup_ref
from git_donkey.wheresat_records import (
    AttestedCandidate,
    Established,
    EvidenceKind,
    Indeterminate,
    Unresolved,
    demoted,
)
from git_donkey.wheresat_run_policy import EXIT_CODES, EXIT_USAGE, VERDICT_WORDS
from tests.unit.test_wheresat_report import (
    _CASES,
    _envelope,
    _established,
    _gates,
    _generated,
    _refused,
    assessment_of,
)
from tests.unit.wheresat_candidates import attested
from tests.unit.wheresat_helpers import OLD_BASE, PR_IDENTITY, parented
from tests.unit.wheresat_variants import parented_without_landed

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion


def _fetched_head(commit: str) -> AttestedCandidate:
    """Return the candidate a run collects for the parent head it fetched."""
    return attested(
        commit,
        EvidenceKind.PULL_REQUEST_HEAD,
        source=f"the head of {stack_records.identity_text(PR_IDENTITY)}",
    )


def test_every_verdict_has_a_word_and_an_exit_status() -> None:
    """The report's vocabulary and the process's statuses cover each other."""
    assert set(VERDICT_WORDS) == set(EXIT_CODES), (
        "a verdict that can be reported must have a word and an exit status"
    )
    assert sorted(VERDICT_WORDS.values()) == [
        "established",
        "indeterminate",
        "unresolved",
    ], "the verdict words are the command's stable vocabulary"


def test_json_envelopes_match_snapshot(snapshot: SnapshotAssertion) -> None:
    """The envelope should stay byte-stable for a consumer that parses it."""
    rendered = {name: report.render_json(*_generated(name)) for name in sorted(_CASES)}
    assert rendered == snapshot, "expected the envelopes to match the snapshot"


@pytest.mark.parametrize("name", tuple(_CASES))
def test_json_envelope_agrees_with_the_text_report(name: str) -> None:
    """Both renderers must report one verdict, one status, and one boundary."""
    assessment, request = _generated(name)
    payload = _envelope(name)

    assert payload["verdict"] == VERDICT_WORDS[type(assessment)], (
        "the envelope names the verdict the assessment reached"
    )
    assert payload["exitCode"] == EXIT_CODES[type(assessment)], (
        "and the status the process will exit with"
    )
    assert payload["child"] == {
        "branch": request.branch,
        "tip": request.child_tip,
    }, "and the child the request asked about"
    assert payload["target"] == request.target, (
        "and the target the child would be replayed onto"
    )
    assert payload["error"] is None, "a completed run reports no error"


def test_the_envelope_names_the_parent_head_the_evidence_carries() -> None:
    """A run that fetched a parent head reports it, rather than null.

    ``parentHead`` is not a field of an assessment: it is the commit a
    ``PULL_REQUEST_HEAD`` candidate names. Both established snapshots carry
    null because neither calls for that evidence — the first consulted no
    parent, and the second's support is the record's birth boundary alone — so
    the populated case, where the head the run fetched is the boundary the run
    established, is pinned here.
    """
    case = dataclasses.replace(
        parented(),
        candidates=(
            attested(OLD_BASE, EvidenceKind.STACK_RECORD_BIRTH),
            _fetched_head(OLD_BASE),
        ),
    )
    assessment = assessment_of(case)
    assert isinstance(assessment, Established), "the case is built to establish"
    payload = json.loads(report.render_json(assessment, case.request))

    assert payload["parentHead"] == OLD_BASE, (
        "an established run names the head its evidence carries"
    )
    assert payload["oldBase"] == OLD_BASE, "and the boundary it was established at"


def test_an_unestablished_run_names_the_parent_head_it_read() -> None:
    """The head a run read is reported even when nothing was established.

    It is the same evidence read the other way round: the run fetched the
    parent's head, the gates could not accept it as a boundary, and the
    envelope names what the run read rather than the null of a run that read
    nothing.
    """
    case = dataclasses.replace(
        parented_without_landed(), candidates=(_fetched_head(OLD_BASE),)
    )
    assessment = assessment_of(case)
    assert isinstance(assessment, Indeterminate), "the case answers no boundary"
    payload = json.loads(report.render_json(assessment, case.request))

    assert payload["parentHead"] == OLD_BASE, (
        "an unestablished run names the head it read, rather than reporting nothing"
    )


def test_error_envelope_carries_every_key_a_completed_one_does() -> None:
    """A consumer must never have to branch on the shape before reading it."""
    payload = json.loads(
        report.render_error_json(EXIT_USAGE, "not inside a Git repository")
    )
    completed = _envelope("established")

    assert set(payload) == set(completed), (
        "the error envelope and a completed envelope carry the same keys"
    )
    assert payload["schema"] == report.JSON_SCHEMA, (
        "an error envelope declares the schema too"
    )
    assert payload["verdict"] == "error", (
        "with a verdict the assessment itself can never reach"
    )
    assert payload["exitCode"] == EXIT_USAGE, (
        "and the usage status, which is no verdict's status"
    )
    assert payload["error"] == "not inside a Git repository", (
        "and carries the reason the run could not answer"
    )


def test_the_established_envelope_names_the_partition_and_the_replay() -> None:
    """The envelope is a script's whole view, so it carries the answer too."""
    assessment, request = _established()
    payload = json.loads(report.render_json(assessment, request))

    assert payload["oldBase"] == assessment.old_base, (
        "the envelope names the same boundary the assessment does"
    )
    assert payload["included"]["commits"] == list(assessment.included), (
        "and lists the included side commit for commit"
    )
    assert payload["excluded"]["commits"] == list(assessment.excluded), (
        "and the excluded side just as completely"
    )
    assert payload["rebaseCommand"] == (
        f"git rebase --onto {request.target} {assessment.old_base} {request.branch}"
    ), "the envelope names the same replay the text report prints"
    assert payload["backupRef"] == backup_ref(request.branch), (
        "and the ref the report tells the user to keep the child tip under"
    )
    assert [entry["commit"] for entry in payload["support"]] == [
        candidate.commit for candidate in assessment.support
    ], "the support is reported in the order the assessment holds it"


def test_a_refusal_envelope_lists_the_candidates_it_collected() -> None:
    """A refusal a script reads must carry the evidence it was made from."""
    assessment, request = _refused()
    payload = json.loads(report.render_json(assessment, request))

    assert payload["support"] == [], "nothing was established, so nothing supported"
    assert [entry["commit"] for entry in payload["candidates"]] == [
        candidate.commit for candidate in assessment.candidates
    ], "and the candidates it weighed are all reported"
    assert payload["reasons"] == list(assessment.reasons), (
        "the refusal's reasons are carried verbatim"
    )
    assert [gate["name"] for gate in payload["gates"]] == [
        gate.name.value for gate in assessment.gates
    ], "the gate table is reported in the order the procedure lists the gates"


def test_the_envelope_reports_every_gate_even_when_not_applicable() -> None:
    """A consumer counting gates must see the same gate set on every path."""
    established = _envelope("established")
    indeterminate = _envelope("indeterminate")

    assert _gates(established) != [], "gates are listed"
    for payload in (established, indeterminate):
        for gate in _gates(payload):
            assert isinstance(gate["applicable"], bool), "applicability is stated"
            assert isinstance(gate["detail"], str), "every gate explains itself"


def test_an_indeterminate_envelope_is_not_an_unresolved_one() -> None:
    """The two "no boundary" verdicts must not be conflated by a consumer."""
    assessment, _ = _generated("indeterminate")
    assert isinstance(assessment, Indeterminate), (
        "the case built here is the indeterminate one, or nothing below proves it"
    )
    payload = _envelope("indeterminate")

    assert payload["verdict"] == "indeterminate", (
        "the envelope reports that the run could not tell"
    )
    assert payload["exitCode"] != EXIT_CODES[Unresolved], (
        "an environment that could not answer is not a refusal"
    )


def test_reports_use_the_effective_tier_of_a_demoted_record() -> None:
    """A superseded record supports a boundary only as derived evidence."""
    established, request = _established()
    record = demoted(attested(OLD_BASE, EvidenceKind.STACK_RECORD_REFRESHED))
    result = dataclasses.replace(established, support=(record, _fetched_head(OLD_BASE)))
    payload = json.loads(report.render_json(result, request))
    assert payload["support"][0]["tier"] == "derived", payload
    text = report.render_text(result, request, explain=True)
    row = next(line for line in text.splitlines() if "stack-record-refreshed" in line)
    assert row.split()[0] == "derived", row
