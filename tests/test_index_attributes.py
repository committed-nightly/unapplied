"""A .gitattributes git reads from the index, not the worktree (logbook#118).

git opens each directory's .gitattributes in the worktree and, when that
fails, reads the copy in the index. Outside a sparse checkout's cone the
worktree never has it. This tool skipped those files, so its model and git's
disagreed and every sparse clone with a nested attributes file was refused
as "a bug in unapplied".
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from unapplied.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS
from unapplied.gitrepo import GitFailed, Repo

from test_missing_blobs import _fetches


def _nested(repo, sub: str = "far") -> None:
    """A rule in a nested attributes file that check-attr and the model must
    agree on, and one finding only that file can produce."""
    repo.write("keep/k.txt", "k\n")
    repo.write(f"{sub}/f.txt", "f\n")
    repo.write(f"{sub}/.gitattributes", "*.txt whitespace=-trailing-space\n*.nonesuch text\n")
    repo.commit("nested attributes")


def _run_git_check_attr(path: Path, *files: str) -> str:
    return subprocess.run(
        ["git", "check-attr", "whitespace", "--", *files],
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_a_nested_file_outside_the_sparse_cone_is_read(repo, run):
    _nested(repo)
    repo.git("sparse-checkout", "set", "keep")
    assert not (repo.path / "far" / ".gitattributes").exists()
    # git still applies it
    assert "whitespace: -trailing-space" in _run_git_check_attr(repo.path, "far/f.txt")

    code, out, err = run(repo.path)

    assert "disagree" not in err
    assert code == EXIT_FINDINGS, err
    assert "far/.gitattributes:2: never-matches" in out


def test_with_a_sparse_index_too(repo, run):
    """Cone mode with a sparse index collapses far/ to one index entry.
    `ls-files` still lists far/.gitattributes, and git still reads it."""
    _nested(repo)
    repo.git("sparse-checkout", "init", "--cone", "--sparse-index")
    repo.git("sparse-checkout", "set", "keep")
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert "far/.gitattributes:2: never-matches" in out


def test_a_deleted_but_tracked_file_is_read_from_the_index(repo, run):
    """Not only sparse checkouts: `rm far/.gitattributes` before committing
    the deletion leaves git reading the committed copy."""
    _nested(repo)
    (repo.path / "far" / ".gitattributes").unlink()
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert "far/.gitattributes:2: never-matches" in out


def test_when_both_exist_the_worktree_wins(repo, run):
    _nested(repo)
    repo.write("far/.gitattributes", "*.txt whitespace=-trailing-space\n*.other text\n")
    assert "whitespace: -trailing-space" in _run_git_check_attr(repo.path, "far/f.txt")
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert "'*.other'" in out
    assert "nonesuch" not in out


def test_the_toplevel_file_too(repo, run):
    repo.write("a.txt", "a\n")
    repo.write(".gitattributes", "*.nonesuch text\n")
    repo.commit("top")
    (repo.path / ".gitattributes").unlink()
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert ".gitattributes:1: never-matches" in out


def test_a_directory_name_that_is_pathspec_magic(repo, run):
    """A path that reads as pathspec magic is still the path. Without
    --literal-pathspecs `:!x/.gitattributes` means "everything except
    x/.gitattributes"; the lookup's own filter would still pick the right
    entry, so this pins the behaviour, not the flag."""
    _nested(repo, sub=":!x")
    repo.git("sparse-checkout", "set", "keep")
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert ":!x/.gitattributes:2: never-matches" in out


def test_a_conflicted_file_is_read_from_ours(repo):
    """Mid-merge there is no stage 0. attr.c reads stage 2, and so must this
    -- checked against git, not assumed."""
    _nested(repo)
    repo.git("checkout", "-q", "-b", "other")
    repo.write("far/.gitattributes", "*.txt whitespace=theirs\n")
    repo.commit("theirs")
    repo.git("checkout", "-q", "main")
    repo.write("far/.gitattributes", "*.txt whitespace=ours\n")
    repo.commit("ours")
    subprocess.run(["git", "merge", "-q", "other"], cwd=repo.path, capture_output=True)
    (repo.path / "far" / ".gitattributes").unlink()

    assert "whitespace: ours" in _run_git_check_attr(repo.path, "far/f.txt")
    r = Repo(repo.path)
    blobs = r.attributes_blobs(["far/.gitattributes"])
    assert r.blob_text(blobs["far/.gitattributes"]) == "*.txt whitespace=ours\n"


def test_a_conflict_deleted_on_our_side_reads_nothing(repo, run):
    """Only stages 1 and 3: git applies none of that file, and the run must
    not crash looking for an entry that is not there."""
    _nested(repo)
    repo.git("checkout", "-q", "-b", "other")
    repo.write("far/.gitattributes", "*.txt whitespace=theirs\n")
    repo.commit("theirs")
    repo.git("checkout", "-q", "main")
    repo.git("rm", "-q", "far/.gitattributes")
    repo.commit("ours deletes it")
    subprocess.run(["git", "merge", "-q", "other"], cwd=repo.path, capture_output=True)
    (repo.path / "far" / ".gitattributes").unlink()
    stages = repo.git("ls-files", "-s", "far/.gitattributes")
    assert [line.split()[2] for line in stages.splitlines()] == ["1", "3"]
    assert "whitespace: unspecified" in _run_git_check_attr(repo.path, "far/f.txt")

    code, out, err = run(repo.path)

    assert code == EXIT_CLEAN, err
    assert "crashed" not in err


def test_an_unreadable_index_copy_is_exit_2_naming_it(repo, run):
    _nested(repo)
    repo.git("sparse-checkout", "set", "keep")
    oid = repo.git("rev-parse", ":far/.gitattributes").strip()
    (repo.path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()

    code, out, err = run(repo.path)

    assert (code, out) == (EXIT_ERROR, "")
    assert "  far/.gitattributes\n" in err
    assert "nothing was checked" in err
    assert "git fsck" in err
    assert "bug in unapplied" not in err


def test_blob_text_raises_rather_than_reading_empty(repo):
    _nested(repo)
    oid = repo.git("rev-parse", ":far/.gitattributes").strip()
    (repo.path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(GitFailed, match=f"cannot read blob {oid}"):
        Repo(repo.path).blob_text(oid)


# --- partial clones ---------------------------------------------------------


@pytest.fixture
def nested_sparse_clone(tmp_path):
    """The issue's shape: a blobless sparse clone whose nested attributes
    files are all outside the cone, served over file://."""
    src = tmp_path / "src"
    src.mkdir()

    def git(cwd: Path, *args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    git(src, "init", "-q", "-b", "main")
    for key, value in [
        ("user.email", "t@example.invalid"),
        ("user.name", "T"),
        ("uploadpack.allowFilter", "true"),
        ("uploadpack.allowAnySHA1InWant", "true"),
    ]:
        git(src, "config", key, value)
    (src / "keep").mkdir()
    (src / "keep" / "k.txt").write_text("k\n")
    (src / ".gitattributes").write_text("*.txt whitespace=trail\n")
    for i in range(3):
        d = src / f"far{i}"
        d.mkdir()
        (d / "f.txt").write_text("f\n")
        (d / ".gitattributes").write_text(f"*.txt whitespace=-trail{i}\n")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "nested")

    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--sparse", src.as_uri(), str(clone))
    git(clone, "sparse-checkout", "set", "keep")
    return clone


def test_a_partial_clone_fetches_them_in_one_request(nested_sparse_clone, run, monkeypatch, tmp_path):
    trace = tmp_path / "trace.json"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    code, out, err = run(nested_sparse_clone, "--only", "never-matches")

    assert "disagree" not in err
    assert code == EXIT_CLEAN, err
    assert "does not have 3 blob(s) that git reads attributes from" in err
    # Before: check-attr lazily fetched each, one process per file.
    assert _fetches(trace) == 1


def test_a_partial_clone_that_cannot_fetch_them_is_exit_2(nested_sparse_clone, run, monkeypatch):
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "1")
    code, out, err = run(nested_sparse_clone)
    assert (code, out) == (EXIT_ERROR, "")
    for i in range(3):
        assert f"  far{i}/.gitattributes\n" in err
    assert "GIT_NO_LAZY_FETCH is set" in err


def test_json_lists_the_index_copy_as_a_source(repo, run):
    _nested(repo)
    repo.git("sparse-checkout", "set", "keep")
    code, out, _ = run(repo.path, "--json")
    assert "far/.gitattributes" in json.loads(out)["sources"]
