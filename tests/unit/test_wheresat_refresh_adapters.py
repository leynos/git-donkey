"""Keep refresh queries, recovery decisions, observations and presentation separate.

Use the existing collection fixtures without repositories to check comparison
record reuse, pure message translation, typed recovery results and bounded write
observations. Real Git publication and cancellation contracts remain covered by
the acknowledgement and interval integration suites.
"""

from __future__ import annotations

import dataclasses
import typing as typ
from unittest import mock

import pytest

from git_donkey import (
    stack_record_ports,
    stack_record_publication,
    stack_record_refresh_messages,
    stack_record_refresh_result,
    wheresat_refresh_messages,
    wheresat_refresh_observation,
    wheresat_refresh_queries,
)
from git_donkey.stack_record_publication import PublicationState
from tests.unit.test_wheresat_writes import _context, _record
from tests.unit.wheresat_helpers import OLD_BASE

if typ.TYPE_CHECKING:
    from tests.observability_helpers import RecordingRecorder


@pytest.mark.parametrize("observed", [False, True])
def test_record_query_reuses_the_observed_comparison_token(
    recording_recorder: RecordingRecorder, *, observed: bool
) -> None:
    """Querying a retained record does not re-read it or emit observations."""
    record = _record()
    context = _context()
    context = dataclasses.replace(context, observed_record=record if observed else None)
    with mock.patch.object(type(context.records), "read", return_value=record) as read:
        assert wheresat_refresh_queries.recorded_record(context) is record, (
            "the original comparison value survives the query"
        )
        assert read.call_count == (0 if observed else 1), (
            "only an absent observation asks the read port"
        )
    assert wheresat_refresh_queries.record_anchor(context) == OLD_BASE, (
        "the anchor is read through the existing port"
    )
    assert not recording_recorder.observations, "queries emit no outcome observations"
    assert not recording_recorder.spans, "queries do not own timing or presentation"


@pytest.mark.parametrize("state", list(PublicationState))
def test_publication_result_boundary_retains_failure_or_returns_typed_success(
    state: PublicationState,
) -> None:
    """The caller translates recovery state without asking the repository."""
    diagnostic = "private primary diagnostic"
    failure = stack_record_ports.StackRecordError(diagnostic)
    if state is PublicationState.COMMITTED:
        warning = stack_record_refresh_result.finish_publication(
            stack_record_publication.failed_publication(failure, state=state)
        )
        assert warning is stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED, (
            "the caller receives a typed degraded success"
        )
    elif state is PublicationState.INCOMPLETE:
        with pytest.raises(stack_record_ports.StackRecordError) as caught:
            stack_record_refresh_result.finish_publication(
                stack_record_publication.failed_publication(failure, state=state)
            )
        assert caught.value is failure, (
            "known incomplete work retains its original error"
        )
    else:
        with pytest.raises(
            stack_record_ports.StackRecordPublicationUncertainError
        ) as caught:
            stack_record_refresh_result.finish_publication(
                stack_record_publication.failed_publication(failure, state=state)
            )
        assert caught.value.__cause__ is failure, (
            "unknown publication retains the original cause"
        )
        assert diagnostic not in str(caught.value), (
            "probe diagnostics stay out of uncertainty guidance"
        )


@pytest.mark.parametrize("state", list(PublicationState))
def test_publication_result_boundary_preserves_cancellation(
    state: PublicationState,
) -> None:
    """Static guidance never converts cancellation into a successful refresh."""
    interruption = "original interruption"
    failure = KeyboardInterrupt(interruption)
    with pytest.raises(KeyboardInterrupt) as caught:
        stack_record_refresh_result.finish_publication(
            stack_record_publication.failed_publication(failure, state=state)
        )
    assert caught.value is failure, "presentation preserves cancellation identity"
    assert caught.value.args == (interruption,), (
        "the original cancellation remains intact"
    )


@pytest.mark.parametrize(
    ("warning", "outcome", "kind"),
    [
        (None, "success", None),
        (
            stack_record_ports.RefreshWarning.COMPLETION_UNCONFIRMED,
            "unavailable",
            "stack_record_completion_unavailable",
        ),
        (stack_record_ports.RefreshWarning.PUBLICATION_RECOVERED, "recovered", None),
    ],
)
def test_observer_preserves_typed_outcome_without_formatting(
    warning: stack_record_ports.RefreshWarning | None,
    outcome: str,
    kind: str | None,
    recording_recorder: RecordingRecorder,
) -> None:
    """A write observation returns the same typed result and bounded labels."""
    assert wheresat_refresh_observation.observed_write(lambda: warning) is warning, (
        "the observer passes the typed result through unchanged"
    )
    assert recording_recorder.outcomes("stack_record_write") == ["started", outcome], (
        "degraded success remains visible independently of message rendering"
    )
    assert recording_recorder.error_kinds("stack_record_write") == (
        [] if kind is None else [kind]
    ), "each typed state has only its own bounded error category"
    assert not recording_recorder.unbounded_values(), (
        "all labels use fixed vocabularies"
    )
    if warning is not None:
        text = stack_record_refresh_messages.warning_text(warning)
        assert "committed" in text, (
            "presentation explains that primary publication succeeded"
        )


def test_uncertainty_message_does_not_render_private_failure() -> None:
    """Formatting an unknown outcome never exposes the underlying probe text."""
    diagnostic = "private probe diagnostic"
    error = stack_record_ports.StackRecordPublicationUncertainError(diagnostic)
    rendered = wheresat_refresh_messages.write_refusal("child", error)
    assert "could not be verified" in str(rendered), (
        "the caller gets safe operator guidance"
    )
    assert diagnostic not in str(rendered), (
        "the original diagnostic is not presentation data"
    )


def test_write_interruption_is_observed_and_raised_unchanged(
    recording_recorder: RecordingRecorder,
) -> None:
    """The write observation includes cancellation without swallowing it."""
    message = "private interruption detail"
    interruption = KeyboardInterrupt(message)
    original_cause = ValueError("private original cause")
    interruption.__cause__ = original_cause

    def write() -> None:
        """Represent the cancellation reported by the write port."""
        raise interruption

    with pytest.raises(KeyboardInterrupt) as caught:
        wheresat_refresh_observation.observed_write(write)
    assert caught.value is interruption, "the interruption retains its identity"
    assert caught.value.args == (message,), "the original arguments survive"
    assert caught.value.__cause__ is original_cause, "the original cause survives"
    assert recording_recorder.outcomes("stack_record_write") == [
        "started",
        "interrupted",
    ], "cancellation has an explicit bounded observation"
    assert not recording_recorder.unbounded_values(), (
        "all observation values are bounded"
    )
    assert not recording_recorder.leaked_details(("private",)), (
        "private diagnostics remain unobserved"
    )
