"""HTTP transport and credential loading for the GitHub adapter.

Every GitHub question goes through the transport here, so the failure
vocabulary is complete in one place: an answer that is not ``200`` becomes
:class:`~git_donkey.wheresat_errors.WheresatGitHubError` there and nowhere
else. The adapter in :mod:`git_donkey.wheresat_github` composes these calls
with payload decoding and association search.
"""

from __future__ import annotations

import os
import typing as typ
import urllib.parse

import github3.session as github3_session
import requests

from git_donkey import github_credentials, observability
from git_donkey.wheresat_errors import (
    WheresatCredentialError,
    WheresatGitHubError,
    WheresatUsageError,
)
from git_donkey.wheresat_github_refusals import _decoded

if typ.TYPE_CHECKING:
    import collections.abc as cabc

REQUEST_TIMEOUT_SECONDS: typ.Final = 10.0
"""How long one request may take before it is reported as unanswered."""

NETWORK_BUDGET_SECONDS: typ.Final = 60.0
"""How long the commit-to-pull-request association search may take in total."""

_API_ROOT: typ.Final = "https://api.github.com"
_ACCEPT: typ.Final = "application/vnd.github+json"
_API_VERSION_HEADER: typ.Final = "X-GitHub-Api-Version"
_API_VERSION: typ.Final = "2026-03-10"
"""Version every request names, so the payloads read are the ones written for.

The API answers the version a request asks for, and a request that asks for
none is answered as the oldest still-supported one rather than as an error.
"""
_TOKEN_VARIABLES: typ.Final = ("GITHUB_TOKEN", "GH_TOKEN")


def _token() -> str:
    """Return a GitHub token, or give up as only a script may.

    Returns
    -------
    str
        The token the environment or the credential cache holds.

    Raises
    ------
    WheresatCredentialError
        If no source holds a token, naming every source that was tried.

    """
    for variable in _TOKEN_VARIABLES:
        token = os.environ.get(variable)
        if token:
            return token

    path = github_credentials.credentials_path()
    token = github_credentials.read_token(path)
    if token:
        return token

    msg = (
        "no GitHub credential: set GITHUB_TOKEN or GH_TOKEN, or run git fafo "
        f"to authorize one and cache it in {path}; git wheresat never prompts"
    )
    raise WheresatCredentialError(msg)


def open_github_session(
    token_source: cabc.Callable[[], str] = _token,
) -> requests.Session:
    """Return an authenticated GitHub session.

    Parameters
    ----------
    token_source : collections.abc.Callable[[], str], optional
        Source called to obtain the token the session authenticates with. The
        default reads ``GITHUB_TOKEN``, then ``GH_TOKEN``, then the credential
        cache; tests that exercise the transport inject a source directly.

    Returns
    -------
    requests.Session
        A session carrying the token as its authentication.

    """
    session = github3_session.GitHubSession(
        default_connect_timeout=REQUEST_TIMEOUT_SECONDS,
        default_read_timeout=REQUEST_TIMEOUT_SECONDS,
    )
    session.headers.update({"Accept": _ACCEPT, _API_VERSION_HEADER: _API_VERSION})
    session.token_auth(token_source())
    return session


def request_json(
    session: requests.Session,
    *parts: str,
    params: typ.Mapping[str, str] | None = None,
) -> object:
    """Return decoded JSON for one API path, or refuse the transport fault."""
    encoded = tuple(_path_component(part) for part in parts)
    url = "/".join((_API_ROOT, *encoded))
    with observability.get_recorder().span("parent_identification"):
        return _decoded(_answered(session, url, params), url)


def _answered(
    session: requests.Session, url: str, params: typ.Mapping[str, str] | None
) -> requests.Response:
    """Return GitHub's answer to one request, or refuse the transport fault."""
    try:
        return session.get(
            url,
            params=params,
            timeout=REQUEST_TIMEOUT_SECONDS,
            headers={"Accept": _ACCEPT, _API_VERSION_HEADER: _API_VERSION},
        )
    except requests.Timeout as exc:
        msg = f"GitHub did not answer {url} within {REQUEST_TIMEOUT_SECONDS:g} seconds"
        raise WheresatGitHubError(msg) from exc
    except requests.ConnectionError as exc:
        msg = f"GitHub could not be reached at {url}: {exc}"
        raise WheresatGitHubError(msg) from exc
    except requests.RequestException as exc:
        msg = f"the request for {url} failed before GitHub answered: {exc}"
        raise WheresatGitHubError(msg) from exc


def _path_component(value: str) -> str:
    """Return one component of an API path, percent-encoded."""
    if value in {".", ".."}:
        msg = f"{value!r} is a step of a path, not a component of an API path"
        raise WheresatUsageError(msg)
    return urllib.parse.quote(value, safe="")
