"""Command line entry point. Exit 0 nothing unapplied, 1 findings, 2 error."""

from __future__ import annotations

import argparse
import io
import os
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from . import __version__, attrfile, checks, report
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
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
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
        # logbook#118: git reads a tracked .gitattributes the worktree does
        # not have from the index -- every one outside a sparse cone. In a
        # partial clone their blobs may not be here; they are fetched with
        # the rest, once, before anything asks git about attributes, since
        # check-attr would otherwise fetch each one by itself.
        absent = attrfile.not_in_worktree(repo.root, set(tracked))
        index_copies = repo.attributes_blobs(absent)
        unreadable, why = _fetch_missing(
            repo,
            {path: [oid] for path, oid in index_copies.items()},
            lambda _missing: "git reads attributes from",
        )
        if unreadable:
            _refuse_unreadable_attributes(unreadable, why)
            return EXIT_ERROR
        files = attrfile.discover(
            repo.root,
            repo.git_dir(),
            set(tracked),
            repo.config_get("core.attributesFile"),
            # No entry: a conflict with no stage 0 or 2 (deleted on our
            # side). attr.c reads nothing from it, and nor does this.
            read_index=lambda path: (
                repo.blob_text(index_copies[path]) if path in index_copies else None
            ),
        )
    except GitFailed as exc:
        print(f"unapplied: {exc}", file=sys.stderr)
        return EXIT_ERROR

    sources = [f.source for f in files]
    untracked = [f.source for f in files if f.untracked]
    if untracked:
        # logbook#119. git reads these, so the model must, and findings from
        # them are reported like any other. Said once here because the
        # findings that follow may be about rules nobody has committed.
        print(
            f"unapplied: {len(untracked)} .gitattributes file(s) git reads are "
            "not tracked; they are checked as they stand in the worktree:",
            file=sys.stderr,
        )
        for path in untracked[:20]:
            print(f"  {path}", file=sys.stderr)
        if len(untracked) > 20:
            print(f"  ... and {len(untracked) - 20} more", file=sys.stderr)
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

    needed = checks.blobs_needed(model, enabled)
    try:
        unreadable, why = _fetch_or_name_missing(repo, needed)
        if not unreadable:
            findings = checks.run_all(repo, files, model, enabled)
    except GitFailed as exc:
        print(f"unapplied: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if unreadable:
        _refuse_unreadable(needed, unreadable, why)
        return EXIT_ERROR

    out = io.StringIO()
    if args.json:
        report.as_json(findings, out, len(tracked), sources, untracked)
    else:
        report.text(findings, out, len(tracked), sources, untracked)
    _write(out.getvalue())

    return EXIT_FINDINGS if findings else EXIT_CLEAN


def _fetch_or_name_missing(
    repo: Repo, needed: dict[str, set[str]]
) -> tuple[list[str], str]:
    """The needed paths whose blob git cannot read, and why.

    logbook#117: unnormalized and lfs-not-pointer took an unreadable blob as
    nothing to report, so a corrupt repository or a sparse partial clone with
    no network was "nothing unapplied", exit 0. A partial clone is allowed to
    be missing blobs, so those are fetched -- once, all together -- and only
    what is still missing afterwards is a reason to stop.
    """
    if not needed:
        return [], ""
    blobs = repo.index_blobs()
    return _fetch_missing(
        repo,
        {path: blobs.get(path, []) for path in needed},
        lambda missing: f"{_checks_named(needed, missing, blobs)} need",
    )


def _fetch_missing(
    repo: Repo,
    blobs: dict[str, list[str]],
    purpose: Callable[[set[str]], str],
) -> tuple[list[str], str]:
    """Fetch the blobs this repository is missing, in one request per
    promisor remote. Returns the paths still unreadable afterwards, and why.
    `purpose` finishes "does not have N blob(s) that ..." for the progress
    line, given the missing ids."""
    if not blobs:
        return [], ""
    wanted = {oid for oids in blobs.values() for oid in oids}
    missing = repo.missing_objects(wanted)
    if not missing:
        return [], ""

    why = "the objects are missing from this repository; `git fsck` will say more"
    remotes = repo.promisor_remotes()
    if remotes and os.environ.get("GIT_NO_LAZY_FETCH", "") not in ("", "0"):
        why = (
            "this is a partial clone without them, and GIT_NO_LAZY_FETCH is set, "
            "so they were not fetched"
        )
    elif remotes:
        print(
            f"unapplied: this partial clone does not have {len(missing)} blob(s) "
            f"that {purpose(missing)}; fetching them "
            f"from {remotes[0]} in one request",
            file=sys.stderr,
        )
        failures = []
        for remote in remotes:
            try:
                repo.fetch_objects(remote, missing)
            except GitFailed as exc:
                failures.append(f"{remote}: {_git_complaint(str(exc))}")
            missing = repo.missing_objects(missing)
            if not missing:
                return [], ""
        why = "this is a partial clone without them, and fetching them failed -- " + (
            "; ".join(failures) or "the fetch succeeded but did not bring them"
        )

    unreadable = sorted(
        path for path, oids in blobs.items() if any(oid in missing for oid in oids)
    )
    return unreadable, why


def _checks_named(
    needed: dict[str, set[str]], missing: set[str], blobs: dict[str, list[str]]
) -> str:
    names = {
        check
        for path, wanted_by in needed.items()
        if any(oid in missing for oid in blobs.get(path, []))
        for check in wanted_by
    }
    return " and ".join(c for c in checks.CONTENT_CHECKS if c in names)


def _git_complaint(text: str) -> str:
    """git's first `fatal:` or `error:` line -- the cause. A failed fetch ends
    with "Please make sure you have the correct access rights / and the
    repository exists.", which is advice, not what went wrong."""
    for line in text.splitlines():
        line = line.strip()
        for marker in ("fatal: ", "error: "):
            if marker in line:
                return line[line.index(marker) + len(marker) :].rstrip(".")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1].rstrip(".") if lines else "no message from git"


def _refuse_unreadable(
    needed: dict[str, set[str]], unreadable: list[str], why: str
) -> None:
    """Say which files, and that no findings are reported -- not even the
    ones that did not need a blob. A report missing part of what it claims
    to have checked reads as a complete one."""
    names = sorted({c for path in unreadable for c in needed[path]})
    shown = " and ".join(c for c in checks.CONTENT_CHECKS if c in names)
    skips = " ".join(f"--skip {c}" for c in checks.CONTENT_CHECKS if c in names)
    print(
        f"unapplied: git cannot read what is stored for {len(unreadable)} "
        f"file(s) that {shown} must look at, so it cannot say whether their "
        "rules were applied, and no findings are reported:",
        file=sys.stderr,
    )
    for path in unreadable[:20]:
        print(f"  {path}", file=sys.stderr)
    if len(unreadable) > 20:
        print(f"  ... and {len(unreadable) - 20} more", file=sys.stderr)
    print(f"Why: {why}.", file=sys.stderr)
    print(f"To run the other checks anyway: unapplied {skips}", file=sys.stderr)


def _refuse_unreadable_attributes(unreadable: list[str], why: str) -> None:
    """Not the same refusal as for content: every check depends on what the
    attributes are, so there is nothing to skip past."""
    print(
        f"unapplied: {len(unreadable)} .gitattributes file(s) are not in this "
        "worktree, so git reads them from the index -- and cannot read what "
        "is stored there. Without them this tool cannot know which rules "
        "apply, so nothing was checked:",
        file=sys.stderr,
    )
    for path in unreadable[:20]:
        print(f"  {path}", file=sys.stderr)
    if len(unreadable) > 20:
        print(f"  ... and {len(unreadable) - 20} more", file=sys.stderr)
    print(f"Why: {why}.", file=sys.stderr)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
