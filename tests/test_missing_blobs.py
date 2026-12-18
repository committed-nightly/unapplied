"""A blob git cannot read is no answer, not a clean one (logbook#117).

unnormalized and lfs-not-pointer read what is stored. When the object was
missing -- a corrupt repository, or a sparse partial clone with no way to
fetch -- `ls-files --eol` said `i/none`, blob_raw returned None, and the run
said "nothing unapplied", exit 0.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from unapplied.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS
from unapplied.gitrepo import GitFailed, Repo


def _drop(repo, path: str) -> str:
    """Delete the loose object behind this path's index entry."""
    oid = repo.git("rev-parse", f":{path}").strip()
    (repo.path / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    return oid


def _files_then_attributes(repo):
    repo.write("w.txt", b"a\r\n")
    repo.write("a.psd", b"real bytes\n")
    repo.write("plain.dat", b"x\r\n")
    repo.commit_only("files", "w.txt", "a.psd", "plain.dat")
    repo.write(".gitattributes", "*.txt text=auto\n*.psd filter=lfs -text\n")
    repo.commit_only("attributes", ".gitattributes")


def test_the_issue_shape_is_found_with_the_blob_present(repo, run):
    _files_then_attributes(repo)
    code, out, _ = run(repo.path)
    assert code == EXIT_FINDINGS
    assert "w.txt (crlf)" in out and "a.psd" in out


@pytest.mark.parametrize(
    "path, check",
    [("w.txt", "unnormalized"), ("a.psd", "lfs-not-pointer")],
)
def test_a_missing_blob_a_check_needs_is_exit_2(repo, run, path, check):
    _files_then_attributes(repo)
    _drop(repo, path)

    code, out, err = run(repo.path)

    assert code == EXIT_ERROR
    assert out == ""  # no findings at all, not a partial report
    assert f"  {path}\n" in err
    assert f"that {check} must look at" in err
    assert "git fsck" in err
    assert f"--skip {check}" in err


def test_json_mode_does_not_print_a_report_either(repo, run):
    _files_then_attributes(repo)
    _drop(repo, "w.txt")
    code, out, _ = run(repo.path, "--json")
    assert (code, out) == (EXIT_ERROR, "")


def test_skipping_the_checks_that_need_it_runs_the_rest(repo, run):
    _files_then_attributes(repo)
    _drop(repo, "w.txt")
    _drop(repo, "a.psd")
    code, out, err = run(repo.path, "--skip", "unnormalized", "--skip", "lfs-not-pointer")
    assert code == EXIT_CLEAN, err


def test_a_missing_blob_no_check_reads_is_not_an_error(repo, run):
    """plain.dat has no text, eol or filter attribute: nothing reads it."""
    _files_then_attributes(repo)
    _drop(repo, "plain.dat")
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err
    assert "w.txt (crlf)" in out


def test_a_missing_blob_under_minus_text_is_not_read(repo, run):
    repo.write("w.txt", b"a\r\n")
    repo.write("b.bin", b"\x00\x01")
    repo.commit_only("files", "w.txt", "b.bin")
    repo.write(".gitattributes", "*.txt text\n*.bin -text\n")
    repo.commit_only("attributes", ".gitattributes")
    _drop(repo, "b.bin")
    code, out, err = run(repo.path)
    assert code == EXIT_FINDINGS, err


def test_a_submodule_is_not_a_missing_blob(repo, run):
    """A gitlink names a commit in another repository. It is never here."""
    repo.write(".gitattributes", "* text=auto\n")
    repo.git("add", ".gitattributes")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub")
    repo.git("commit", "-qm", "with a submodule")
    code, out, err = run(repo.path)
    assert code == EXIT_CLEAN, err


def test_blob_raw_raises_rather_than_answering_none(repo):
    _files_then_attributes(repo)
    _drop(repo, "a.psd")
    r = Repo(repo.path)
    with pytest.raises(GitFailed, match="a.psd: git cannot read its blob"):
        r.blob_raw("a.psd")
    assert r.blob_raw("not-tracked") is None


# --- partial clones ---------------------------------------------------------
#
# The realistic way to be missing blobs: `--filter=blob:none --sparse` fetches
# only what the sparse checkout writes out. Served over file:// so the tests
# need no network.


@pytest.fixture
def sparse_clone(tmp_path):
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
        ("core.autocrlf", "false"),
        ("uploadpack.allowFilter", "true"),
        ("uploadpack.allowAnySHA1InWant", "true"),
    ]:
        git(src, "config", key, value)
    (src / "keep").mkdir()
    (src / "far").mkdir()
    (src / "keep" / "k.txt").write_bytes(b"k\n")
    (src / "far" / "w.txt").write_bytes(b"a\r\n")
    for i in range(10):
        (src / "far" / f"f{i}.txt").write_bytes(f"{i}\n".encode())
    git(src, "add", "-A")
    git(src, "commit", "-qm", "files")
    (src / ".gitattributes").write_text("*.txt text=auto\n")
    git(src, "add", ".gitattributes")
    git(src, "commit", "-qm", "attributes")

    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--filter=blob:none", "--sparse", src.as_uri(), str(clone))
    git(clone, "sparse-checkout", "set", "keep")

    def missing() -> int:
        oids = "".join(
            line.split()[1] + "\n" for line in git(clone, "ls-files", "-s").splitlines()
        )
        proc = subprocess.run(
            ["git", "cat-file", "--batch-check"],
            cwd=clone,
            input=oids,
            capture_output=True,
            text=True,
            env={**__import__("os").environ, "GIT_NO_LAZY_FETCH": "1"},
        )
        return proc.stdout.count(" missing")

    assert missing() == 11, "the fixture is meant to start with far/ unfetched"
    return clone, src, missing


def _fetches(trace: Path) -> int:
    """How many `git fetch` processes ran, from a trace2 event log.

    Every git process logs a `start` event with its argv, whether this tool
    started it or git started it to fetch lazily.
    """
    count = 0
    for line in trace.read_text().splitlines():
        event = json.loads(line)
        if event.get("event") == "start" and "fetch" in event.get("argv", [])[1:4]:
            count += 1
    return count


def test_a_sparse_partial_clone_is_fetched_in_one_request(sparse_clone, run, monkeypatch, tmp_path):
    clone, _, missing = sparse_clone
    trace = tmp_path / "trace.json"
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))

    code, out, err = run(clone)

    assert code == EXIT_FINDINGS, err
    assert "far/w.txt (crlf)" in out
    assert "does not have 11 blob(s) that unnormalized need" in err
    assert missing() == 0
    # Before: one lazy fetch per blob, 11 of them.
    assert _fetches(trace) == 1


def test_a_partial_clone_that_cannot_fetch_is_exit_2(sparse_clone, run, tmp_path):
    clone, src, missing = sparse_clone
    subprocess.run(
        ["git", "remote", "set-url", "origin", (tmp_path / "gone").as_uri()],
        cwd=clone,
        check=True,
    )

    code, out, err = run(clone)

    assert (code, out) == (EXIT_ERROR, "")
    assert "  far/w.txt\n" in err
    assert "fetching them failed -- origin: " in err
    assert "does not appear to be a git repository" in err
    # git's closing advice is not the cause
    assert "repository exists" not in err


def test_GIT_NO_LAZY_FETCH_is_honoured(sparse_clone, run, monkeypatch):
    clone, _, missing = sparse_clone
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "1")

    code, out, err = run(clone)

    assert (code, out) == (EXIT_ERROR, "")
    assert "GIT_NO_LAZY_FETCH is set, so they were not fetched" in err
    assert missing() == 11


def test_the_cone_alone_needs_no_fetch(sparse_clone, run, tmp_path, monkeypatch):
    """Checks that read no blobs fetch nothing."""
    clone, _, missing = sparse_clone
    code, out, err = run(clone, "--only", "never-matches")
    assert code == EXIT_CLEAN, err
    assert missing() == 11
