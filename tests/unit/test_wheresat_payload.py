"""What the payload readers accept from GitHub, and what they refuse.

Every body read here was written by somebody else, so the readers are asked
what they do with a field this version cannot make sense of. The rule the
module states is that a body which is not the shape its endpoint promises is a
question that went unanswered, and the case below is where filtering and
refusing come apart: an association list holding an entry the reader cannot
read is a list this version cannot read, and a reader that silently dropped
that entry would report a successful search of a body it did not understand.

Usage
-----
Run this module directly with pytest::

    python -m pytest -k test_wheresat_payload -q
"""

from __future__ import annotations

import pytest

from git_donkey import wheresat_payload
from git_donkey.wheresat_errors import WheresatGitHubError

_REPOSITORY: str = "acme/widget"
"""Repository the association answers were asked about."""


def test_an_association_entry_without_a_number_is_refused() -> None:
    """A malformed entry is an unreadable body, not an absence of pull requests.

    The association endpoint promises a list of pull requests, and an entry
    that names none of its number is not one. Dropping it would answer "no pull
    request here" for a body this version failed to read, which is the one
    confusion the module's strict readers exist to prevent.
    """
    with pytest.raises(WheresatGitHubError):
        wheresat_payload.associated([{"number": "12"}], _REPOSITORY)


def test_an_association_entry_that_is_not_an_object_is_refused() -> None:
    """An entry of the wrong shape is refused like one that names no number."""
    with pytest.raises(WheresatGitHubError):
        wheresat_payload.associated([None], _REPOSITORY)


def test_an_empty_association_list_is_an_answer_of_none() -> None:
    """A commit GitHub associates with nothing is an answer, and it is empty."""
    assert wheresat_payload.associated([], _REPOSITORY) == (), (
        "the empty list is the one empty reading a body may have"
    )


def test_an_association_list_reads_every_entry_in_githubs_own_order() -> None:
    """A readable list answers one identity per entry, in the body's order."""
    first, second = 3, 12

    identities = wheresat_payload.associated(
        [{"number": first}, {"number": second}], _REPOSITORY
    )

    assert [identity.number for identity in identities] == [first, second], (
        "every entry is read, in the order GitHub gave it"
    )
    assert {identity.repository for identity in identities} == {_REPOSITORY}, (
        "and each identity names the repository the search was put to"
    )
