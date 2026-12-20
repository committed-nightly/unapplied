"""Printing findings."""

from __future__ import annotations

import json
from typing import Iterable, TextIO

from .checks import Finding

#: How many detail lines the text report prints before it stops.
DETAIL_LINES = 10


def text(
    findings: Iterable[Finding],
    out: TextIO,
    scanned: int,
    sources: list[str],
    untracked: Iterable[str] = (),
) -> None:
    findings = list(findings)
    if not findings:
        untracked = set(untracked)
        named = [f"{s} (untracked)" if s in untracked else s for s in sources]
        where = ", ".join(named) if named else "no gitattributes files"
        print(f"unapplied: nothing unapplied in {where} ({scanned} tracked files)", file=out)
        return

    for finding in findings:
        print(f"{finding.location}: {finding.check}: {finding.message}", file=out)
        # Truncated for reading, never in --json: a thousand paths is a real
        # answer that a script should get in full.
        for line in finding.detail[:DETAIL_LINES]:
            print(f"    {line}", file=out)
        hidden = len(finding.detail) - DETAIL_LINES
        if hidden > 0:
            print(f"    ... and {hidden} more (--json for all of them)", file=out)

    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.check] = counts.get(finding.check, 0) + 1
    summary = ", ".join(f"{n} {check}" for check, n in sorted(counts.items()))
    print(f"\n{len(findings)} finding(s): {summary}", file=out)


def as_json(
    findings: Iterable[Finding],
    out: TextIO,
    scanned: int,
    sources: list[str],
    untracked: Iterable[str] = (),
) -> None:
    untracked = set(untracked)
    payload = {
        "tracked_files": scanned,
        "sources": sources,
        # read because git reads them, though nothing has added them
        "untracked_sources": [s for s in sources if s in untracked],
        "findings": [
            {
                "check": f.check,
                "location": f.location,
                "message": f.message,
                "detail": f.detail,
            }
            for f in findings
        ],
    }
    json.dump(payload, out, indent=2)
    print(file=out)
