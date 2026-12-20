"""A .gitattributes git reads although nobody has added it (logbook#119).

git opens `<dir>/.gitattributes` in the worktree for every directory on the
way to a path, tracked or not, ignored or not. This tool looked only at
tracked files, so the moment you would most want an answer -- a new rule
written and not yet added -- its model and git's disagreed and the run was
refused as "a bug in unapplied".

These read untracked files like any other source, and report on them as
normal. The only difference is the wording where it said the rule was
committed: it isn't yet, and committing it will not fix files already in.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from unapplied.cli import EXIT_CLEAN, EXIT_FINDINGS


def _check_attr(path: Path, attr: str, *files: str) -> str:
    return subprocess.run(
        ["git", "check-attr", attr, "--", *files],
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _base(repo) -> None:
    repo.write("s/f.txt", "x\n")
    repo.write(".gitattributes", "* text=auto\n")
    repo.commit("base")


def test_the_issue_repro(repo, run):
    """logbook#119 verbatim: a nested file written and not yet added."""
    _base(repo)
    repo.write("s/.gitattributes", "*.txt whitespace=-trail\n*.nonesuch text\n")
    assert "whitespace: -trail" in _check_attr(repo.path, "whitespace", "s/f.txt")

    code, out, err = run(repo.path)

    assert "disagree" not in err
    assert code == EXIT_FINDINGS, err
    assert "s/.gitattributes:2: never-matches" in out
    assert "1 .gitattributes file(s) git reads are not tracked" in err
    assert "  s/.gitattributes\n" in err


def test_an_ignored_one_is_read_too(repo, run):
    """git does not consult .gitignore when it looks for attributes."""
    _base(repo)
    repo.write(".git/info/exclude", "s/.gitattributes\n")
    repo.write("s/.gitattributes", "*.txt whitespace=-trail\n*.nonesuch text\n")
    assert repo.git("status", "--porcelain") == ""
    assert "whitespace: -trail" in _check_attr(repo.path, "whitespace", "s/f.txt")

    code, out, err = run(repo.path)

    assert code == EXIT_FINDINGS, err
    assert "s/.gitattributes:2: never-matches" in out


def test_the_only_attributes_file_untracked_is_not_nothing(repo, run):
    """Before: 'no gitattributes files in this repository', exit 0, while git
    applied every line of it."""
    repo.write("a.txt", "a\n")
    repo.commit("files")
    repo.write(".gitattributes", "*.nonesuch text\n")

    code, out, err = run(repo.path)

    assert code == EXIT_FINDINGS, err
    assert ".gitattributes:1: never-matches" in out


def test_clean_run_names_it_as_untracked(repo, run):
    _base(repo)
    repo.write("s/.gitattributes", "*.txt whitespace=-trail\n")

    code, out, err = run(repo.path)

    assert code == EXIT_CLEAN, err
    assert "nothing unapplied in .gitattributes, s/.gitattributes (untracked)" in out


def test_json_lists_it_in_sources_and_untracked(repo, run):
    _base(repo)
    repo.write("s/.gitattributes", "*.txt whitespace=-trail\n")

    code, out, err = run(repo.path, "--json")

    assert code == EXIT_CLEAN, err
    payload = json.loads(out)
    assert payload["sources"] == [".gitattributes", "s/.gitattributes"]
    assert payload["untracked_sources"] == ["s/.gitattributes"]


def test_json_untracked_is_empty_when_everything_is_tracked(repo, run):
    _base(repo)
    code, out, err = run(repo.path, "--json")
    assert code == EXIT_CLEAN, err
    assert json.loads(out)["untracked_sources"] == []
    assert "not tracked" not in err


def test_a_directory_with_no_tracked_files_is_not_read(repo, run):
    """git only looks in directories on the way to a path, and the only paths
    this asks about are tracked. A rules file in a directory of untracked
    scratch affects nothing tracked; reporting its lines as dead would be
    noise about files nobody committed."""
    _base(repo)
    repo.write("scratch/.gitattributes", "*.txt whitespace=-trail\n")
    repo.write("scratch/notes.txt", "n\n")

    code, out, err = run(repo.path)

    assert code == EXIT_CLEAN, err
    assert "scratch" not in out + err


def test_unnormalized_says_the_rule_is_not_committed_yet(repo, run):
    """The best moment to run it: before the commit that adds the rule, while
    the renormalize can still go in that same commit."""
    repo.write("w.txt", b"a\r\nb\r\n")
    repo.commit("files first")
    repo.write(".gitattributes", "* text=auto\n")

    code, out, err = run(repo.path, "--only", "unnormalized")

    assert code == EXIT_FINDINGS, err
    assert ".gitattributes:1: unnormalized" in out
    assert "the rule was added after" not in out
    assert "this rule is not committed yet" in out
    assert "git add --renormalize ." in out


def test_lfs_says_the_rule_is_not_committed_yet(repo, run):
    repo.write("a.psd", "real bytes\n")
    repo.commit("files first")
    repo.write(".gitattributes", "*.psd filter=lfs -text\n")

    code, out, err = run(repo.path, "--only", "lfs-not-pointer")

    assert code == EXIT_FINDINGS, err
    assert ".gitattributes:1: lfs-not-pointer" in out
    assert "the rule was added after" not in out
    assert "this rule is not committed yet" in out


def test_the_committed_wording_is_unchanged(repo, run):
    repo.write("w.txt", b"a\r\nb\r\n")
    repo.commit("files first")
    repo.write(".gitattributes", "* text=auto\n")
    repo.commit_only("attrs", ".gitattributes")

    code, out, err = run(repo.path, "--only", "unnormalized")

    assert code == EXIT_FINDINGS, err
    assert "the rule was added after they were committed" in out
    assert "not tracked" not in err


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_an_untracked_symlink_is_not_read(repo, run, tmp_path):
    """git opens in-tree attributes files without following symlinks; an
    untracked one is warned about and skipped. Following it, as this tool
    did for every file, would be a new disagreement."""
    _base(repo)
    target = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    target.write_text("*.txt whitespace=-trail\n", encoding="utf-8")
    (repo.path / "s" / ".gitattributes").symlink_to(target)
    assert "whitespace: unspecified" in _check_attr(repo.path, "whitespace", "s/f.txt")

    code, out, err = run(repo.path)

    assert "disagree" not in err
    assert code == EXIT_CLEAN, err
    assert "s/.gitattributes" not in out


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_a_tracked_symlink_is_read_from_the_index(repo, run, tmp_path):
    """The odd one, checked against git 2.56: the worktree symlink is not
    followed, so git falls back to the index -- whose blob is the link's
    target text, read as if it were an attributes file."""
    _base(repo)
    target = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    target.write_text("*.txt whitespace=from-target\n", encoding="utf-8")
    link = repo.path / "s" / ".gitattributes"
    link.symlink_to(target)
    repo.commit("tracked symlink")
    # the blob is the target's path, which says nothing as attributes
    assert "whitespace: unspecified" in _check_attr(repo.path, "whitespace", "s/f.txt")

    code, out, err = run(repo.path)

    assert "disagree" not in err
    # the target's path, read as a line, is a pattern with no attributes
    assert code == EXIT_FINDINGS, err
    assert "s/.gitattributes:1: unparsable" in out
    assert "from-target" not in out


def test_precedence_is_by_depth_not_by_whether_it_is_tracked(repo, run):
    """An untracked toplevel file still loses to a tracked nested one, and an
    untracked nested one still beats a tracked toplevel one."""
    repo.write("s/f.txt", "x\n")
    repo.write("t/g.txt", "y\n")
    repo.write("s/.gitattributes", "*.txt whitespace=nested\n")
    repo.write(".gitattributes", "*.md text\n")
    repo.commit("tracked")
    repo.write(".gitattributes", "*.txt whitespace=top\n")  # now modified
    repo.git("rm", "-q", "--cached", ".gitattributes")  # and untracked
    repo.write("t/.gitattributes", "*.txt whitespace=t-nested\n")
    attrs = _check_attr(repo.path, "whitespace", "s/f.txt", "t/g.txt")
    assert "s/f.txt: whitespace: nested" in attrs
    assert "t/g.txt: whitespace: t-nested" in attrs

    code, out, err = run(repo.path)

    assert "disagree" not in err
    assert "  .gitattributes\n" in err and "  t/.gitattributes\n" in err
    assert code == EXIT_FINDINGS, err
    # the toplevel line is overridden for every file it matches
    assert ".gitattributes:1: overridden" in out


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_a_symlinked_info_attributes_is_still_followed(repo, run, tmp_path):
    """Only in-tree files are opened without following; git follows a
    symlink to $GIT_DIR/info/attributes or core.attributesFile (2.56)."""
    _base(repo)
    target = tmp_path.parent / f"{tmp_path.name}-info"
    target.write_text("*.txt whitespace=via-info\n*.nonesuch text\n", encoding="utf-8")
    (repo.path / ".git" / "info").mkdir(exist_ok=True)
    (repo.path / ".git" / "info" / "attributes").symlink_to(target)
    assert "whitespace: via-info" in _check_attr(repo.path, "whitespace", "s/f.txt")

    code, out, err = run(repo.path)

    assert "disagree" not in err
    assert code == EXIT_FINDINGS, err
    assert "$GIT_DIR/info/attributes:2: never-matches" in out
