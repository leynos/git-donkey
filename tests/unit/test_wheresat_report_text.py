"""The text a ``git wheresat`` report prints, pinned as exactly that text.

The text report is what a user reads first, so the three verdicts and the
truncation tails are pinned as snapshots: a change to the wording, the order of
a section, or the count a tail states is a change to the contract, and a
snapshot is what refuses one that nobody reviewed.

Two claims are asserted beside the snapshots rather than through them. The
first is that ``--explain`` adds the gate table and nothing else, which is a
claim about the difference between two renderings rather than about either.
The second is that the two reasons a listing can be short — a range the run saw
in part, and a range the report shortened itself — are reported in different
words, because a count the run cannot vouch for must not read as a size it
established.

The cases and accessors these tests render are in the module's shared corpus,
``test_wheresat_report``; the machine envelope, the pasteable plan, and the
warnings a replay cannot run under are pinned in their own modules.
"""

from __future__ import annotations

import dataclasses
import json
import typing as typ

import pytest

from git_donkey import wheresat_report as report
from tests.unit.test_wheresat_report import (
    _CASES,
    _TRUNCATION_CASES,
    _established,
    _rendered,
    _side,
    assessment_of,
)
from tests.unit.wheresat_variants import long_replay_range, truncated_history

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion


@pytest.mark.parametrize("name", tuple(_CASES))
def test_text_report_matches_snapshot(name: str, snapshot: SnapshotAssertion) -> None:
    """Each verdict should render the text it rendered when it was reviewed."""
    assert _rendered(name) == snapshot, (
        "expected the rendered report to match the recorded snapshot"
    )


@pytest.mark.parametrize("name", ["established", "established-with-parent"])
def test_explained_report_matches_snapshot(
    name: str, snapshot: SnapshotAssertion
) -> None:
    """An established run asked to explain itself should print its gate table."""
    assert _rendered(name, explain=True) == snapshot, (
        "expected the explained report to match the recorded snapshot"
    )


def test_explaining_an_established_run_adds_only_the_gate_table() -> None:
    """The gate table is the whole of what ``--explain`` adds."""
    assessment, _ = _established()
    gates = "\n".join(report._text_gates(assessment)) + "\n"
    plain = _rendered("established")
    explained = _rendered("established", explain=True)

    assert gates in explained, "the gate table is rendered where it belongs"
    assert explained.replace(gates, "", 1) == plain, (
        "expected --explain to add the gate table and change nothing else"
    )


def test_a_refusal_prints_the_gate_table_without_being_asked() -> None:
    """Nothing was established, so the gates are what the reasons are about."""
    rendered = _rendered("unresolved")

    assert "Gates" in rendered, "a refusal prints the gates unasked"
    assert "Reasons" in rendered, "a refusal names why it refused"


def test_established_report_names_the_ref_that_retains_it() -> None:
    """The durability line reports what a reader can check the answer against."""
    assessment, request = _established()
    assert "a ref that outlives this run already reaches the boundary" in (
        report.render_text(assessment, request)
    ), "an unretained boundary says a durable ref already reaches it"

    retained = dataclasses.replace(
        assessment, durable_ref="refs/wheresat/boundary/child"
    )
    assert "retained by refs/wheresat/boundary/child" in (
        report.render_text(retained, request)
    ), "a retained boundary names the ref that keeps it"


@pytest.mark.parametrize("name", tuple(_TRUNCATION_CASES))
def test_truncation_tails_match_snapshots(
    name: str, snapshot: SnapshotAssertion
) -> None:
    """A range that was listed in part must report the part it left out."""
    case = _TRUNCATION_CASES[name]()
    rendered = report.render_text(assessment_of(case), case.request)
    assert rendered == snapshot, (
        "expected the truncated report to match the recorded snapshot"
    )


def test_the_two_reasons_a_listing_is_short_are_reported_apart() -> None:
    """A withheld commit and an unseen commit are different claims.

    The report cuts its own listings at :data:`RENDER_COMMIT_LIMIT`, and a range
    the run saw cut short may hold commits it never saw at all. Reporting the
    second as the first states a count the run cannot vouch for as though it
    could; reporting neither leaves a partial range reading as a whole one,
    which is how a replay loses work.
    """
    unseen = truncated_history()
    withheld = long_replay_range(report.RENDER_COMMIT_LIMIT + 1)
    cut_short = report.render_text(assessment_of(unseen), unseen.request)
    listed = report.render_text(assessment_of(withheld), withheld.request)

    assert "the range was cut short" in cut_short, (
        "a range the run did not see the end of must say so"
    )
    assert "more not listed" not in cut_short, (
        "a range the run never saw the end of withheld nothing it holds"
    )
    assert "more not listed" in listed, (
        "a listing the report shortened must name what it left out"
    )
    assert "cut short" not in listed, (
        "a complete range the report shortened was not cut short"
    )


def test_the_envelope_keeps_the_two_reasons_a_listing_is_short_apart() -> None:
    """A script must be able to tell a range seen in part from one seen whole.

    The text report states the two reasons in different words; a script reading
    the envelope has only the keys, so a single boolean for both would let a
    count the run never vouched for be read as the size of the range.
    """
    unseen = truncated_history()
    withheld = long_replay_range(report.RENDER_COMMIT_LIMIT + 1)
    cut_short = _side(
        json.loads(report.render_json(assessment_of(unseen), unseen.request)),
        "excluded",
    )
    listed = _side(
        json.loads(report.render_json(assessment_of(withheld), withheld.request)),
        "included",
    )

    assert cut_short["cutShort"] is True, "a range the run saw in part says so"
    assert cut_short["withheld"] == 0, "the report withheld nothing from that range"
    assert listed["cutShort"] is False, "a range the run saw whole was not cut short"
    assert listed["withheld"] == 1, "the listing names the commit it left out"
    assert listed["count"] == report.RENDER_COMMIT_LIMIT + 1, (
        "a complete range reports its size"
    )
