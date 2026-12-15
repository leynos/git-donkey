"""How a GitHub answer that is not a ``200`` is read and reported.

One refusal with several causes would otherwise be worded in one place: a
``403`` and a ``429`` are both a rate limit and a missing scope, and an operator
answers the first by waiting and the second never. The status alone does not
tell them apart, so the headers are weighed beside it. Keeping that reasoning
in a module of its own leaves ``wheresat_github`` to the requests and their
payloads.
"""

from __future__ import annotations

import enum
import typing as typ

from git_donkey.wheresat_errors import WheresatGitHubError

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    import requests

_ANSWERED: typ.Final = 200

_RATE_LIMIT_HEADERS: typ.Final = (
    "Retry-After",
    "X-RateLimit-Reset",
    "X-RateLimit-Remaining",
)


class _Status(enum.IntEnum):
    """HTTP statuses whose refusal has a reason of its own.

    Members rather than module constants because :func:`_status_reason` weighs
    them in a ``match``: a case written as a bare name is a capture pattern,
    which matches every status and leaves the cases below it unreachable, so
    the names a case compares against have to be dotted.

    A ``429`` is GitHub's secondary rate limit, which is refused for the reason
    a rate-limited ``403`` is, so one case weighs both.
    """

    UNAUTHORIZED = 401
    FORBIDDEN = 403
    RATE_LIMITED = 429
    NOT_FOUND = 404
    SERVER_ERROR = 500


def _decoded(response: requests.Response, url: str) -> object:
    """Return the body of a ``200`` answer, or refuse everything else.

    Parameters
    ----------
    response : requests.Response
        What GitHub answered with.
    url : str
        Request the answer belongs to, which is what the operator needs to
        reproduce it.

    Returns
    -------
    object
        The decoded body, whose shape is the endpoint's business.

    Raises
    ------
    WheresatGitHubError
        If the status was not ``200``, or if the body was not JSON. A body
        that cannot be decoded is a question this version cannot read the
        answer to, which is a question that went unanswered rather than an
        answer of nothing.

    """
    if response.status_code != _ANSWERED:
        raise WheresatGitHubError(_status_reason(response, url))
    try:
        return response.json()
    except ValueError as exc:
        msg = f"GitHub answered {url} with a body that is not JSON"
        raise WheresatGitHubError(msg) from exc


def _status_reason(response: requests.Response, url: str) -> str:
    """Return why a status other than ``200`` is not an answer.

    Parameters
    ----------
    response : requests.Response
        What GitHub answered with.
    url : str
        Request the answer belongs to, which is what the operator needs to
        reproduce it.

    Returns
    -------
    str
        The reason, worded as one of the ways a question can go unanswered.

    """
    status = response.status_code
    match status:
        case _Status.UNAUTHORIZED:
            return (
                f"GitHub rejected the credential for {url} "
                f"(HTTP {_Status.UNAUTHORIZED}); the token may have been "
                "revoked or expired"
            )
        case _Status.FORBIDDEN | _Status.RATE_LIMITED:
            return _refusal_reason(response, url)
        case _Status.NOT_FOUND:
            return (
                f"GitHub has nothing at {url} (HTTP {_Status.NOT_FOUND}); a "
                "credential that cannot see a private repository is answered "
                "this way, so this is not evidence that the pull request or "
                "the commit does not exist"
            )
        # ``requests`` types a status code as optional, so the range guard
        # names the absent case before it compares; a response carrying no
        # status at all falls through to the message below.
        case _ if status is not None and status >= _Status.SERVER_ERROR:
            return (
                f"GitHub answered {url} with a server error (HTTP {status}); "
                "the question went unanswered"
            )
    return f"GitHub answered {url} with HTTP {status}, which is not an answer"


def _refusal_reason(response: requests.Response, url: str) -> str:
    """Return why a ``403`` or a ``429`` is not an answer, naming the cause.

    A rate limit and a missing scope are both ``403``, and they need opposite
    responses from an operator: one is answered by waiting, the other never is.
    What tells them apart is ``Retry-After`` or an exhausted remaining count —
    GitHub sends ``X-RateLimit-Reset`` on every answer, so its presence alone
    says nothing. A ``429`` needs neither header to be read as a rate limit, so
    the status answers for it. The headers are reported verbatim rather than
    converted, because they are the numbers the operator will be reconciling
    against GitHub's own rate-limit page.

    Parameters
    ----------
    response : requests.Response
        The ``403`` or ``429`` GitHub answered with.
    url : str
        Request the answer belongs to.

    Returns
    -------
    str
        The reason, naming the rate limit when the status or the headers say
        so.

    """
    status = response.status_code
    headers = {
        name: value
        for name in _RATE_LIMIT_HEADERS
        if (value := response.headers.get(name)) is not None
    }
    if status != _Status.RATE_LIMITED and not _headers_name_a_limit(headers):
        return (
            f"GitHub refused the request for {url} (HTTP {status}); the credential "
            "may lack the scopes this needs"
        )
    facts = (
        ", ".join(f"{name} {value}" for name, value in headers.items())
        or "no rate-limit headers were sent"
    )
    return (
        f"GitHub rate limited the credential for {url} (HTTP {status}); {facts}; "
        "the question went unanswered"
    )


def _headers_name_a_limit(headers: cabc.Mapping[str, str]) -> bool:
    """Return whether a refusal's headers say the credential is rate limited.

    ``Retry-After`` is sent beside a limit, and an exhausted remaining count is
    the other way GitHub says the same thing. ``X-RateLimit-Reset`` is sent
    with every answer, so its presence alone says nothing: it is reported to the
    operator but not read here.

    Parameters
    ----------
    headers : collections.abc.Mapping[str, str]
        The rate-limit headers the answer carried, which may be none of them.

    Returns
    -------
    bool
        Whether the headers name a limit rather than a missing scope.

    """
    return (
        headers.get("Retry-After") is not None
        or headers.get("X-RateLimit-Remaining") == "0"
    )
