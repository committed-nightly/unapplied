"""Exit 1 means findings. Nothing else is allowed to produce it (logbook#116).

A crash used to exit 1, because that is what Python does with an uncaught
exception, so `unapplied || echo "fix your attributes"` blamed the repository
for a bug in the tool. And a reader closing the pipe early made a clean run
exit 120.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from unapplied import checks, report
from unapplied.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS


def _clean(repo):
    repo.write("a.py", "x\n")
    repo.write(".gitattributes", "*.py text\n")
    repo.commit()


def _findings(repo, count=1):
    for i in range(count):
        repo.write(f"f{i}.py", "x\n")
    repo.write(".gitattributes", "*.rb text\n*.py text\n")
    repo.commit()


def test_a_crash_in_a_check_exits_2_not_1(repo, run, monkeypatch):
    _clean(repo)

    def bug(*args, **kwargs):
        raise RuntimeError("a bug in a check")

    monkeypatch.setattr(checks, "run_all", bug)
    code, out, err = run(repo.path)

    assert code == EXIT_ERROR
    assert out == ""
    # The traceback is the bug report, so it stays.
    assert "Traceback (most recent call last)" in err
    assert "RuntimeError: a bug in a check" in err
    last = err.strip().splitlines()[-1]
    assert last.startswith("unapplied: crashed (RuntimeError).")
    assert "not a finding about your repository" in last


@pytest.mark.parametrize("writer, args", [("text", ()), ("as_json", ("--json",))])
def test_a_crash_while_writing_the_report_leaves_stdout_empty(
    repo, run, monkeypatch, writer, args
):
    """Half a report followed by exit 2 would read as a report.

    So the report is built whole before anything is written.
    """
    _findings(repo)

    def half(findings, out, *rest):
        print('{"findings": [', file=out)
        raise ValueError("a bug in the report")

    monkeypatch.setattr(report, writer, half)
    code, out, err = run(repo.path, *args)

    assert code == EXIT_ERROR
    assert out == ""
    assert "ValueError: a bug in the report" in err


def test_a_crash_while_checking_against_git_exits_2(repo, run, monkeypatch):
    """The self-check is not exempt: it is code too."""
    _clean(repo)

    def bug(*args, **kwargs):
        raise KeyError("a.py")

    monkeypatch.setattr(checks, "disagreements", bug)
    code, out, err = run(repo.path)

    assert code == EXIT_ERROR
    assert out == ""
    assert "unapplied: crashed (KeyError)." in err


def test_usage_errors_are_still_argparse_s(repo, run):
    _clean(repo)
    with pytest.raises(SystemExit) as exc:
        run(repo.path, "--no-such-flag")
    assert exc.value.code == EXIT_ERROR


def _closed_pipe(path, *args):
    """Run the real CLI with a reader that has already gone away."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from unapplied.cli import main; sys.exit(main(sys.argv[1:]))",
            str(path),
            *args,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    # Closed before the child gets round to writing: it runs git first.
    proc.stdout.close()
    err = proc.stderr.read().decode()
    return proc.wait(), err


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_a_closed_pipe_on_a_clean_run_exits_0(repo, args):
    _clean(repo)
    code, err = _closed_pipe(repo.path, *args)
    assert (code, err) == (EXIT_CLEAN, "")


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_a_closed_pipe_on_findings_still_exits_1(repo, args):
    """Large enough to overrun a pipe buffer, which is the --json case."""
    _findings(repo, count=3000)
    code, err = _closed_pipe(repo.path, *args)
    assert (code, err) == (EXIT_FINDINGS, "")


def test_a_closed_pipe_on_list_checks_exits_0(tmp_path):
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from unapplied.cli import main; sys.exit(main(['--list-checks']))",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=tmp_path,
    )
    proc.stdout.close()
    assert (proc.wait(), proc.stderr.read().decode()) == (EXIT_CLEAN, "")
