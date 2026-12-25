"""What every test run from the repo root shares: CI's python and firmware jobs alike."""

import os
from collections import Counter
from typing import Any

import pytest

# The failures listed on the run's page: the rest are in the log. GitHub takes at most
# 1 MiB of summary from a step.
MOST_LISTED = 50
_SHOWN = {
    "failed": ("❌", "failure", "failures"),
    "passed": ("✅", "pass", "passes"),
    "expected": ("🔵", "expected failure", "expected failures"),
}


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """On GitHub, sum the run up on its page too, as the dashboard's Vitest does there:
    what failed, linked to its line, without looking through the log for it, and why
    tests were skipped, which in the firmware job means they tested nothing. GitHub gives
    each step a file for it (`GITHUB_STEP_SUMMARY`); elsewhere there is none."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(_summary(terminalreporter.stats))


def _summary(stats: dict[str, list[Any]]) -> str:
    def ids(*keys: str) -> set[str]:
        return {report.nodeid for key in keys for report in stats.get(key, ())}

    # An error is a test that could not be set up or torn down, or a file that could not
    # be collected (its nodeid the file's). A test can pass and then fail its teardown.
    failed = ids("failed", "error")
    passed = ids("passed", "xpassed") - failed
    expected = ids("xfailed")
    skipped = ids("skipped") - failed - passed
    failed_files = _files(failed)
    passed_files = _files(passed | expected) - failed_files

    files = _tally(failed=len(failed_files), passed=len(passed_files))
    results = _tally(failed=len(failed), passed=len(passed), expected=len(expected))
    lines = ["## Pytest Test Report", "", "### Summary", "",
             f"- **Test Files**: {files}", f"- **Test Results**: {results}"]
    if skipped:
        lines.append(f"- **Other**: {_counted(len(skipped), 'skip', 'skips')} · "
                     f"{len(skipped)} total")

    reports: dict[str, Any] = {}  # the first by each test: its call, before its teardown
    for report in [*stats.get("failed", ()), *stats.get("error", ())]:
        reports.setdefault(report.nodeid, report)
    if reports:
        lines += ["", "### Failures", ""]
        for report in list(reports.values())[:MOST_LISTED]:
            lines.append(f"- {_linked(report)}: {_code(_crash(report))}")
        if len(reports) > MOST_LISTED:
            lines.append(f"- and {len(reports) - MOST_LISTED} more, in the log")

    reasons = Counter(_skipped(report) for report in stats.get("skipped", ()))
    if reasons:
        lines += ["", "### Skips", ""]
        lines += [f"- {n} in {_code(file)}: {reason}" for (file, reason), n in reasons.items()]
    return "\n".join(lines) + "\n\n"


def _files(nodeids: set[str]) -> set[str]:
    return {nodeid.split("::")[0] for nodeid in nodeids}


def _tally(**counts: int) -> str:
    """As Vitest puts it: "❌ **1 failure** · ✅ **4 passes** · 5 total", leaving out
    what there is none of."""
    shown = [f"{_SHOWN[kind][0]} **{_counted(n, *_SHOWN[kind][1:])}**"
             for kind, n in counts.items() if n]
    return " · ".join([*shown, f"{sum(counts.values())} total"])


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _linked(report: Any) -> str:
    """The test, linked to its line in the commit that ran, where GitHub says which."""
    path, line, _ = report.location
    env = os.environ
    at = [env.get(name) for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_SHA")]
    if not all(at):
        return _code(report.nodeid)
    server, repository, sha = at
    anchor = f"#L{line + 1}" if line is not None else ""
    return f"[{_code(report.nodeid)}]({server}/{repository}/blob/{sha}/{path}{anchor})"


def _crash(report: Any) -> str:
    """The first line of why it failed: the assertion or exception, not its traceback."""
    crash = getattr(report.longrepr, "reprcrash", None)
    text = crash.message if crash is not None else str(report.longrepr)
    first = next((line for line in text.splitlines() if line.strip()), "")
    return first if len(first) <= 200 else first[:199] + "…"


def _skipped(report: Any) -> tuple[str, str]:
    """The file and the reason, by which skips are counted together."""
    reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else ""
    return report.nodeid.split("::")[0], reason.removeprefix("Skipped: ")


def _code(text: str) -> str:
    """Markdown code, which shows `<Msg.READY: 'ready'>` as it is, not as HTML."""
    return "`" + text.replace("`", "'") + "`"
