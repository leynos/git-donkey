"""Which GitHub repository this checkout's remotes name, and which remote does.

Two questions are asked of a remote here, and both are answered by reading the
repository's configuration. The association search is a question about a
repository — what belongs with these commits is a fact about the repository
that holds them — so the checkout has to name one. And the parent's head must
be fetched from the repository it actually lives in, so the fetch has to name
a remote rather than a URL assembled from a guess.

A remote may carry more than one URL, and a URL may name no GitHub repository
at all: another host, a local path, a bundle, an ``insteadOf`` short form. Such
a URL is answered with nothing rather than read as a near miss, because each
caller is looking for the one remote that holds a particular repository, and a
guess would fetch a parent's head from a stranger or ask about the child's
commits in somebody else's repository.

The configuration is read directly rather than through ``git remote get-url``
with its all-versions option, which reads the same keys but also applies
``url.<base>.insteadOf`` rewrites. A checkout whose remotes are reachable only
through a rewrite therefore names no repository to this reader, and the run
reports the head as unfetchable rather than fetching from a guess: the rewrite
is a fact about the user's configuration, and the command will not turn it
into an assumption about which repository the evidence came from.

"""

from __future__ import annotations

import configparser
import dataclasses
import typing as typ

from git_donkey import stack_records
from git_donkey.wheresat_errors import WheresatConfigurationError

if typ.TYPE_CHECKING:
    from git import Repo
    from git.config import GitConfigParser

_CONFIG_SECTION: typ.Final = 'remote "{remote}"'
"""Section a remote's own settings are configured under."""

_GITHUB_HOST: typ.Final = "github.com"
"""Host a remote URL must name for its path to be read as a repository slug."""

_GIT_SUFFIX: typ.Final = ".git"
"""Suffix a remote URL may carry on the repository name, and which is not one."""


def repository_from_remote_url(url: str) -> str | None:
    """Return the ``owner/name`` a remote URL names, when it names one here.

    Git writes a GitHub remote URL in one of three spellings —
    ``https://github.com/owner/name``, ``git@github.com:owner/name``, and
    ``ssh://git@github.com/owner/name`` — and any of them may end in ``.git``.
    All three are read, because a clone's spelling is the user's choice rather
    than the tool's, and the answer is the slug alone: the scheme, the user,
    and the port say nothing about which repository the remote holds. The host
    is compared without regard to case, since a host name is case-insensitive
    and a remote is configured by hand: ``https://GitHub.com/owner/name`` names
    the same repository as the lower-case spelling does.

    An answer of ``None`` is not a failure to parse. It is the refusal to
    guess, because the caller is looking for the one remote that holds a
    particular repository: a URL naming another host, or a path that is not an
    ``owner/name`` pair, must not be read as a near miss for the repository it
    was compared against.

    Parameters
    ----------
    url : str
        URL a remote is configured with, as Git stores it.

    Returns
    -------
    str | None
        The ``owner/name`` the URL names on GitHub, or ``None`` when it names
        no repository there.

    """
    parts = _url_host_and_path(url)
    if parts is None:
        return None
    host, path = parts
    if host.lower() != _GITHUB_HOST:
        return None
    slug = path.removesuffix(_GIT_SUFFIX)
    owner, slash, name = slug.partition("/")
    if not stack_records.is_repository_slug(owner, slash, name):
        return None
    return slug


def _url_host_and_path(url: str) -> tuple[str, str] | None:
    """Return the host and path a remote URL names, when it names both.

    Both shapes Git writes are read here and told apart by separator: a URL
    proper has a scheme, so its host follows ``://`` and its path follows the
    first slash after it, while the scp-like form has no scheme and puts its
    host after the ``@`` and its path after the colon. That second shape is
    only read when no slash precedes the colon, because Git reads an input with
    a slash before its first colon as a local path: ``/tmp/git@github.com:acme``
    names a directory on this machine, and reading ``github.com`` and
    ``acme`` out of it would fetch a parent's head from that host. Anything
    else — a local path, a bundle, a file URL — is answered with ``None``
    rather than read as whichever shape it most resembles.

    Parameters
    ----------
    url : str
        URL a remote is configured with.

    Returns
    -------
    tuple[str, str] | None
        The host and the path, or ``None`` when the URL names neither.

    """
    if "://" in url:
        _, _, remainder = url.partition("://")
        host, _, path = remainder.partition("/")
        host = host.rpartition("@")[2].partition(":")[0]
        return (host, path) if host and path else None
    if _names_scp_like_host(url):
        _, _, remainder = url.partition("@")
        host, _, path = remainder.partition(":")
        return (host, path) if host and path else None
    return None


def _names_scp_like_host(url: str) -> bool:
    """Return whether ``url`` has the shape scp-like syntax reads as one.

    A slash before the first colon makes Git read the input as a local path —
    ``/tmp/git@github.com:acme`` names a directory on this machine — so the
    scp-like form is recognised only without one. Both the ``@`` that carries
    the user and the colon that separates host from path have to be there for
    anything to be read out of it.

    Parameters
    ----------
    url : str
        URL a remote is configured with.

    Returns
    -------
    bool
        Whether ``url`` may be read as an scp-like URL.

    """
    before_colon = url.partition(":")[0]
    return "@" in before_colon and ":" in url and "/" not in before_colon


@dataclasses.dataclass(frozen=True, slots=True)
class RemoteRepository:
    """A configured remote and the GitHub repository its URL names.

    Parameters
    ----------
    remote : str
        Name of the remote, as Git is configured with it.
    repository : str
        ``OWNER/REPOSITORY`` the remote's URL names.

    """

    remote: str
    repository: str


def remote_repositories(repo: Repo) -> tuple[RemoteRepository, ...]:
    """Return every remote whose URL names a GitHub repository.

    A remote is reported once, under the first of its URLs that names a
    repository, and remotes are reported in configuration order: a caller that
    wants the principal remote reads the first, and a caller looking for the
    remote that holds one particular repository searches the whole tuple.

    Parameters
    ----------
    repo : git.Repo
        Repository whose remotes are read.

    Returns
    -------
    tuple[RemoteRepository, ...]
        One entry per remote that names a GitHub repository, in the order Git
        is configured with them.

    Raises
    ------
    WheresatConfigurationError
        If the repository configuration cannot be read or parsed. A remote
        with no URL is a missing value and names nothing, but a configuration
        that cannot be read is a permission or format fault rather than an
        answer that no remote exists.

    """
    named: list[RemoteRepository] = []
    try:
        with repo.config_reader() as reader:
            for remote in repo.remotes:
                repository = _first_repository(_urls(reader, remote.name))
                if repository is not None:
                    named.append(
                        RemoteRepository(remote=remote.name, repository=repository)
                    )
    except configparser.Error as exc:
        msg = f"the repository configuration could not be read: {exc}"
        raise WheresatConfigurationError(msg) from exc
    return tuple(named)


def named_remote(repo: Repo, repository: str) -> str | None:
    """Return the name of the remote whose URL names ``repository``, if any.

    Parameters
    ----------
    repo : git.Repo
        Repository whose remotes are read.
    repository : str
        ``OWNER/REPOSITORY`` slug to look for among the remotes' URLs.

    Returns
    -------
    str | None
        The remote's name, or ``None`` when no configured remote names that
        repository. The first remote that names it wins, because two remotes
        naming one repository are the same repository to fetch from. The slug
        is compared without regard to case: a remote is configured by hand,
        while the slug it is looked up by comes from the API's own stored
        spelling, and GitHub treats the two as the same repository.

    Raises
    ------
    WheresatConfigurationError
        If the repository configuration cannot be read or parsed.

    """
    wanted = repository.casefold()
    for named in remote_repositories(repo):
        if named.repository.casefold() == wanted:
            return named.remote
    return None


def principal_repository(repo: Repo) -> str | None:
    """Return the repository the checkout's own commits are read in, if any.

    The first remote that names a GitHub repository is read as the one the
    child's commits live in, which is the checkout's principal remote in the
    sense this command needs: the repository a question about those commits is
    put to.

    Parameters
    ----------
    repo : git.Repo
        Repository whose remotes are read.

    Returns
    -------
    str | None
        The ``OWNER/REPOSITORY`` slug, or ``None`` when no configured remote
        names one, which is a run with no question to put rather than a
        question that went unanswered.

    Raises
    ------
    WheresatConfigurationError
        If the repository configuration cannot be read or parsed.

    """
    named = remote_repositories(repo)
    return named[0].repository if named else None


def _first_repository(urls: tuple[str, ...]) -> str | None:
    """Return the repository a remote's first URL names, if it names one.

    Only the first URL is read, because it is the only one ``git fetch`` uses:
    reporting a remote under a later URL would name a repository the fetch
    never contacts, so a head fetched from the first URL's repository would be
    refused against the one the API named. A first URL that names no GitHub
    repository therefore makes the remote name none, whatever its other URLs
    say.

    Parameters
    ----------
    urls : tuple[str, ...]
        Every URL one remote carries, in configuration order.

    Returns
    -------
    str | None
        The ``OWNER/REPOSITORY`` slug the first URL names, or ``None`` when it
        names no GitHub repository or the remote carries no URL.

    """
    if urls:
        return repository_from_remote_url(urls[0])
    return None


def _urls(reader: GitConfigParser, remote: str) -> tuple[str, ...]:
    """Return every URL a remote is configured with.

    A remote with no URL is read as carrying none rather than as an error: the
    question is which remote names one repository, and a remote that names
    nothing is not an answer to it.

    Parameters
    ----------
    reader : git.config.GitConfigParser
        Reader over the repository's configuration.
    remote : str
        Name of the remote to read.

    Returns
    -------
    tuple[str, ...]
        The URLs the remote carries, in configuration order.

    Raises
    ------
    configparser.Error
        If the configuration cannot be parsed or read while the URLs are
        looked up. A read failure is deliberately not turned into an empty
        tuple: ``remote_repositories`` converts it into an explicit command
        fault, whereas only a missing URL key means the remote carries none.

    """
    try:
        # GitPython reads a remote that carries no URL as a ``KeyError``. The
        # option is asked for without a default, because a default is returned
        # as ``[default]``: it would make a URL-less remote carry the string of
        # whatever default was passed instead of carrying nothing.
        urls = reader.get_values(_CONFIG_SECTION.format(remote=remote), "url")
    except KeyError:
        return ()
    return tuple(str(url) for url in urls)
