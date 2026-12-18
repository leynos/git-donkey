"""Native-stack parent lookup at the GitHub boundary.

``ApiWheresatGitHub.stack_parent`` reads a pull request's own payload for its
stack position and then asks the stack endpoint for its members. Because the
listing is a second request, these cases pin the refusal of a listing that
moved the child, omitted it, named it twice, named a member below it without a
number, or held a member this version cannot read, alongside the unchanged
listing that answers with the pull request directly below the child.
"""

from __future__ import annotations

import typing as typ

import pytest

from git_donkey import stack_records
from git_donkey.wheresat_errors import WheresatGitHubError
from tests.unit.test_wheresat_github_faults import (
    _IDENTITY,
    _URL,
    _client,
    _RoutedSession,
    _StubResponse,
)

_STACKS_URL = "https://api.github.com/repos/leynos/git-donkey/stacks"

if typ.TYPE_CHECKING:
    from syrupy.assertion import SnapshotAssertion


def test_a_stack_member_this_version_cannot_read_refuses() -> None:
    """A member left out of a stack would shift the position, so it refuses.

    The pull request's own payload says it sits third in a stack of four, and
    the stack itself says who is in it. :meth:`stack_parent` finds the pull
    request's position in that list, so a member quietly dropped would shift
    every pull request above the gap; the listing must be refused rather than
    read as if it still placed the child where the payload reported.
    """
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        "a member this version cannot read",
                        {"number": 79},
                        {"number": 80},
                        {"number": 81},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert session.calls == [_URL, _STACKS_URL], (
        "the refusal should come from the stack the pull request names; "
        f"the adapter asked for {session.calls!r}"
    )
    assert "does not understand" in str(raised.value), (
        "the refusal should say the body could not be read rather than name a "
        f"parent; it says {raised.value!r}"
    )


def test_a_stack_listing_that_moves_the_child_refuses_its_position(
    snapshot: SnapshotAssertion,
) -> None:
    """A stack mutated between the two reads must not place the child elsewhere.

    The child's own payload places it third, but the members listing is a
    second request and the stack can change between them. A listing that puts
    the child at a different position is inconsistent with the payload that
    named the slot, so the answer is refused rather than read as a parent.
    """
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 79},
                        {"number": 80},
                        {"number": 81},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert str(raised.value) == snapshot, (
        "the refusal names both the reported and listed positions and says the "
        "stack changed while it was read"
    )


def test_a_shifted_stack_listing_refuses_instead_of_naming_a_wrong_parent(
    snapshot: SnapshotAssertion,
) -> None:
    """A listing that shifted the child must not name the old slot's occupant.

    The child's own payload places it third, but the later listing has gained a
    pull request below it, so the child now sits fourth. Indexing the old slot
    would return the listing's second member — a different wrong parent, not
    the child itself — so the adapter must refuse the inconsistent listing
    rather than answer with that pull request.
    """
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 90},
                        {"number": 79},
                        {"number": 81},
                        {"number": 80},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert session.calls == [_URL, _STACKS_URL], (
        "the refusal should come from the stack the pull request names; "
        f"the adapter asked for {session.calls!r}"
    )
    assert str(raised.value) == snapshot, (
        "the refusal names both the reported and listed positions and says the "
        "stack changed while it was read"
    )


def test_a_stack_listing_without_the_child_refuses() -> None:
    """A listing that omits the child cannot say which pull request is below it."""
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 90},
                        {"number": 79},
                        {"number": 81},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert "does not list" in str(raised.value), (
        f"the refusal should say the listing omits the child; it says {raised.value!r}"
    )


def test_a_stack_listing_naming_the_child_twice_refuses() -> None:
    """A listing that names the child twice cannot say which position is its own."""
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 80},
                        {"number": 79},
                        {"number": 80},
                        {"number": 81},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert "more than one position" in str(raised.value), (
        f"the refusal should say the child appears twice; it says {raised.value!r}"
    )


def test_an_unchanged_stack_listing_names_the_predecessor() -> None:
    """A listing that still places the child at its reported position answers."""
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 90},
                        {"number": 79},
                        {"number": 80},
                        {"number": 81},
                    ]
                }
            ],
        ),
    })

    parent = _client(session).stack_parent(_IDENTITY)

    assert parent == stack_records.PullRequestIdentity(
        repository=_IDENTITY.repository, number=79
    ), "the listing's member directly below the child is the parent"
    assert session.calls == [_URL, _STACKS_URL], (
        "the answer should come from the child's payload and its stack; "
        f"the adapter asked for {session.calls!r}"
    )


def test_a_stack_member_that_names_no_number_refuses() -> None:
    """A member naming no number would answer with nothing, so it refuses.

    A member that is readable but names no pull request resolves to ``None``,
    which is the same answer as a pull request GitHub records no stack for.
    Reading it as the bottom of a stack would report a parent this run never
    found, and name a different pull request than the one below, so the member
    is refused where it is resolved rather than answered.
    """
    session = _RoutedSession({
        _URL: _StubResponse(200, body={"stack": {"position": 3}}),
        _STACKS_URL: _StubResponse(
            200,
            body=[
                {
                    "pull_requests": [
                        {"number": 79},
                        {"title": "a member that names no pull request"},
                        {"number": 80},
                        {"number": 82},
                    ]
                }
            ],
        ),
    })

    with pytest.raises(WheresatGitHubError) as raised:
        _client(session).stack_parent(_IDENTITY)

    assert session.calls == [_URL, _STACKS_URL], (
        "the refusal should come from the stack the pull request names; "
        f"the adapter asked for {session.calls!r}"
    )
    assert "position 2" in str(raised.value), (
        "the refusal should name the position that answered nothing; "
        f"it says {raised.value!r}"
    )
