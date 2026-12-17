"""Command line entry point. Exit 0 nothing unapplied, 1 findings, 2 error."""

from __future__ import annotations

import argparse
import io
import os
import sys
import traceback
from pathlib import Path

from . import attrfile, checks, report
from .gitrepo import BadPath, GitFailed, NotARepository, Repo
from .match import ProbeFailed, resolve_matches

EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="unapplied",
        description="Find the .gitattributes rules git never applied.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="a path inside the repository to check (default: the current directory)",
    )
    parser.add_argument(
        "--only",
        metavar="CHECK",
        action="append",
        default=[],
        help="run only this check; repeatable. One of: " + ", ".join(checks.ALL_CHECKS),
    )
    parser.add_argument(
        "--skip",
        metavar="CHECK",
        action="append",
        default=[],
        help="do not run this check; repeatable",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--list-checks",
        action="store_true",
        help="print the check names and exit",
    )
    return parser


class BadUsage(Exception):
    """Arguments that parse but name something that does not exist."""


def _enabled(only: list[str], skip: list[str]) -> set[str]:
    unknown = [c for c in (*only, *skip) if c not in checks.ALL_CHECKS]
    if unknown:
        raise BadUsage(
            f"unapplied: no such check: {', '.join(unknown)}\n"
            f"           known checks: {', '.join(checks.ALL_CHECKS)}"
        )
    enabled = set(only) if only else set(checks.ALL_CHECKS)
    return enabled - set(skip)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        return _run(args)
    except Exception as exc:
        # logbook#116. Python exits 1 on an uncaught exception, and 1 is the
        # findings code, so a bug in unapplied read as "your attributes have
        # problems" to anything checking the exit status. A crash is no
        # answer: exit 2, and keep the traceback, because it is the bug
        # report. Nothing has reached stdout by now -- the report is built
        # as a string and written once, last.
        traceback.print_exc()
        print(
            f"unapplied: crashed ({type(exc).__name__}). That is a bug in "
            "unapplied, not a finding about your repository, so the exit code "
            "is 2. The traceback above is what to report: "
            "https://github.com/committed-nightly/unapplied/issues",
            file=sys.stderr,
        )
        return EXIT_ERROR


def _write(text: str) -> None:
    """Print the report, and survive the reader having gone away.

    `unapplied | head -1` can close the pipe before the report is written.
    That is not a crash: the checks finished and the exit code is still the
    verdict. Flushing here is what puts the error where it can be caught --
    left to interpreter shutdown, a clean run exits 120. stdout then points
    at /dev/null so shutdown has nothing left to fail on.
    """
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)


def _run(args: argparse.Namespace) -> int:
    if args.list_checks:
        _write("".join(f"{check}\n" for check in checks.ALL_CHECKS))
        return EXIT_CLEAN

    # Raised SystemExit with a message before, which argparse-style looks fine
    # and exits 1 -- the code the README reserves for findings.
    try:
        enabled = _enabled(args.only, args.skip)
    except BadUsage as exc:
        print(exc, file=sys.stderr)
        return EXIT_ERROR

    try:
        repo = Repo(Path(args.path).resolve())
    except (BadPath, NotARepository, GitFailed) as exc:
        print(f"unapplied: {exc}", file=sys.stderr)
        return EXIT_ERROR

    try:
        tracked = repo.tracked_files()
        files = attrfile.discover(
            repo.root,
            repo.git_dir(),
            set(tracked),
            repo.config_get("core.attributesFile"),
        )
    except GitFailed as exc:
        print(f"unapplied: {exc}", file=sys.stderr)
        return EXIT_ERROR

    sources = [f.source for f in files]
    if not files:
        print(
            "unapplied: no gitattributes files in this repository, so there is "
            "nothing that could go unapplied",
            file=sys.stderr,
        )
        return EXIT_CLEAN

    ignorecase = (repo.config_get("core.ignorecase") or "false").lower() == "true"
    try:
        resolve_matches(files, tracked, ignorecase=ignorecase)
    except ProbeFailed as exc:
        print(f"unapplied: {exc}", file=sys.stderr)
        return EXIT_ERROR

    model = checks.build_model(files, tracked)

    problems = checks.disagreements(model, repo)
    if problems:
        # Refusing rather than guessing. Every finding is derived from this
        # model, so if the model and git disagree about what the attributes
        # resolve to, the findings cannot be trusted and should not be shown.
        print(
            "unapplied: this tool and git disagree about what these attributes "
            "resolve to, so no findings are reported -- this is a bug in "
            "unapplied, not in your repository. Please report it with the lines "
            "below:",
            file=sys.stderr,
        )
        for problem in problems[:20]:
            print(f"  {problem}", file=sys.stderr)
        if len(problems) > 20:
            print(f"  ... and {len(problems) - 20} more", file=sys.stderr)
        return EXIT_ERROR

    if not repo.has_commits():
        # unnormalized and lfs-not-pointer read the index, which exists, but
        # saying so is kinder than silently checking less than advertised.
        print(
            "unapplied: this repository has no commits yet; checking the index only",
            file=sys.stderr,
        )

    findings = checks.run_all(repo, files, model, enabled)

    out = io.StringIO()
    if args.json:
        report.as_json(findings, out, len(tracked), sources)
    else:
        report.text(findings, out, len(tracked), sources)
    _write(out.getvalue())

    return EXIT_FINDINGS if findings else EXIT_CLEAN


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
