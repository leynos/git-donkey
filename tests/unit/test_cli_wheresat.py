"""Exercise the argument boundary git-wheresat reports its failures through.

Cyclopts reports a parse failure as a panel on standard error and exits ``1``,
and ``1`` is this command's status for a boundary the evidence refused, which
is an answer about the evidence rather than a parser's refusal. The console
entrypoint therefore intercepts the failure in both modes: the caller that
asked for the envelope reads it on standard output, the caller that did not
reads Cyclopts' own panel on standard error, and both exit with the usage
status. These tests pin that interception and the ordinary paths it must leave
alone.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest

from git_donkey import cli, wheresat, wheresat_report, wheresat_run_policy

# An argument the parser cannot coerce, which is the failure a caller reading a
# stream of envelopes meets most often.
_COERCION = ("--limit", "notanumber")

# An option the parser does not know at all.
_UNKNOWN_OPTION = "--nope"

# The window a successful parse is asked for, and the value it must hand over.
_LIMIT = 3


def test_an_argument_the_parser_cannot_coerce_is_an_envelope(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run that asked for --json is given the envelope however it fails."""
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main(["--json", *_COERCION])

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        "a refused argument is a usage failure, not a refused boundary"
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["schema"] == wheresat_report.JSON_SCHEMA, (
        "the envelope is the versioned one a reader is told to expect"
    )
    assert payload["exitCode"] == wheresat_run_policy.EXIT_USAGE, (
        "the status the process exits with is the one the envelope carries"
    )
    assert "notanumber" in payload["error"], (
        "the parser's own message names the value it refused"
    )
    assert not captured.err, "the envelope is the only document written"


def test_an_unknown_option_asked_for_as_json_is_an_envelope(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The flag is found wherever it stands, not only before the failure."""
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main([_UNKNOWN_OPTION, "--json"])

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        "an option the parser refuses is a usage failure too"
    )
    payload = json.loads(capsys.readouterr().out)
    assert _UNKNOWN_OPTION in payload["error"], (
        "the parser's message names the option it did not know"
    )


def test_a_parse_failure_without_json_keeps_the_parser_diagnostic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run that did not ask for the envelope keeps its prose, not its status.

    The panel is the parser's own, which is what every console script here
    reports a refused argument with. The status is this command's usage status
    rather than the ``1`` the parser would exit with, because ``1`` is the
    answer a run gives about evidence that refused a boundary, and a report
    naming what refused is what that answer carries.
    """
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main(list(_COERCION))

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        "a refused argument is a usage failure whether or not a report was asked for"
    )
    captured = capsys.readouterr()
    assert not captured.out, "no envelope is written unasked"
    assert "notanumber" in captured.err, "the parser's panel is still printed"


@pytest.mark.parametrize(
    "asking",
    ["--json=false", "--json=0", "--no-json", "--no-json=true", "--no-json=yes"],
)
def test_json_turned_off_is_not_a_request_for_the_envelope(
    asking: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A flag that turns the envelope off is read as turning it off."""
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main([asking, *_COERCION])

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        f"{asking} is a refused argument, and refusals carry the usage status"
    )
    captured = capsys.readouterr()
    assert not captured.out, f"{asking} did not ask for the envelope"
    assert "notanumber" in captured.err, (
        f"{asking} leaves the parser's panel where it reports it"
    )


@pytest.mark.parametrize(
    "off",
    ["--no-json", "--no-json=true", "--no-json=yes"],
)
def test_an_assigned_no_json_still_turns_an_earlier_request_off(
    off: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A later turn-off overrides an earlier ``--json``, in either spelling.

    The scan reads raw arguments because it runs when parsing has failed, and a
    later flag overriding an earlier one is what Cyclopts does. ``--no-json``
    turns the envelope off as a bare flag; its assigned form must do the same,
    or ``--json --no-json=true`` writes an envelope the caller turned off.
    """
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main(["--json", off, *_COERCION])

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        "the refused argument still carries the usage status"
    )
    captured = capsys.readouterr()
    assert not captured.out, f"{off} turned the earlier --json off"


@pytest.mark.parametrize(
    ("assigned", "asks"),
    [
        ("--no-json=false", True),
        ("--no-json=no", True),
        ("--no-json=0", True),
        ("--no-json=maybe", True),
        ("--no-json=true", False),
        ("--json=false", False),
    ],
    ids=["false", "no", "zero", "invalid-value", "true", "json-false"],
)
def test_an_assigned_negation_reads_its_value_the_way_cyclopts_does(
    assigned: str,
    *,
    asks: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``--no-json=<value>`` is the negation of the value, not a bare turn-off.

    Cyclopts enables JSON on ``--no-json=false`` and refuses values that are
    not booleans at all. A refusal still owes an asking caller the envelope,
    so an invalid value must stay on the JSON error path: an earlier value
    that turned the envelope off does not carry past it.
    """
    with pytest.raises(SystemExit) as exc_info:
        cli._wheresat_main(["--json=false", assigned, *_COERCION])

    assert exc_info.value.code == wheresat_run_policy.EXIT_USAGE, (
        "the refused argument still carries the usage status"
    )
    captured = capsys.readouterr()
    if asks:
        payload = json.loads(captured.out)
        assert payload["exitCode"] == wheresat_run_policy.EXIT_USAGE, (
            f"{assigned} asks for the envelope, so the refusal is written in it"
        )
    else:
        assert not captured.out, f"{assigned} turned the envelope off"


def test_a_run_that_parses_is_left_to_the_command() -> None:
    """A parse that succeeds reaches the command, envelope asked for or not."""
    seen: list[wheresat.WheresatOptions] = []

    def run_wheresat_stub(options: wheresat.WheresatOptions) -> int:
        """Record the options the parser resolved and report success."""
        seen.append(options)
        return 0

    with (
        mock.patch.object(wheresat, "run_git_wheresat", run_wheresat_stub),
        pytest.raises(SystemExit) as exc_info,
    ):
        cli._wheresat_main(["--json", "--limit", str(_LIMIT)])

    assert exc_info.value.code == 0, "the run's own status is untouched"
    assert seen[0].limit == _LIMIT, "the command is handed what the parser read"
    assert seen[0].json is True, "and the envelope flag with it"
