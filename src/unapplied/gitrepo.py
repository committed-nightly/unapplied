"""Thin wrappers over the git commands this tool treats as ground truth.

Every question that git can answer about itself is asked of git. The only
thing computed here is bookkeeping.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


class NotARepository(Exception):
    pass


class BadPath(Exception):
    """The path given is not a directory this tool can look in."""


class GitFailed(Exception):
    pass


class GitNotRun(GitFailed):
    """git never started: no git on PATH, or its working directory went away.

    A subclass of GitFailed so that every caller already handling a failed
    git command handles this too -- but a distinct type, because it must not
    be mistaken for git answering "this is not a repository".
    """


def _no_lazy_fetch() -> dict[str, str]:
    """The environment for every git command that reads blob contents.

    In a partial clone a missing blob is otherwise fetched behind the
    command's back, one round trip per object -- 22 fetches for 22 files on a
    sparse clone -- and when the fetch fails, `ls-files --eol` reports the
    blob as `i/none` and exits 0 (logbook#117). Missing blobs are found and
    fetched up front instead, in one batch; after that nothing fetches quietly.
    """
    return {**os.environ, "GIT_NO_LAZY_FETCH": "1"}


def _run(
    args: list[str],
    cwd: Path,
    check: bool = True,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            env=env,
            input=stdin,
        )
    except OSError as exc:
        # subprocess raises out of _execute_child, before git runs at all, when
        # the executable is missing or `cwd` is not an enterable directory.
        # CPython puts the offending path in .filename, which is the only way
        # to tell those two apart; the generic message covers it if that ever
        # stops being true.
        if isinstance(exc, FileNotFoundError) and exc.filename == "git":
            raise GitNotRun("git is not installed, or not on PATH") from exc
        raise GitNotRun(f"could not run git in {cwd}: {exc.strerror}") from exc
    if check and proc.returncode != 0:
        raise GitFailed(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


@dataclass
class EolRecord:
    """One line of `git ls-files --eol`."""

    path: str
    index_eol: str  # lf, crlf, mixed, none, or "" when git did not say
    worktree_eol: str
    attr: str  # the text/eol attribute git resolved, e.g. "text=auto"


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        # Checked before git is invoked. git is given this path as a working
        # directory, and a working directory that does not exist is not a
        # question git ever gets asked -- the process fails to start instead.
        if not path.exists():
            raise BadPath(f"{path}: no such file or directory")
        if not path.is_dir():
            raise BadPath(f"{path}: not a directory")
        try:
            top = _run(["rev-parse", "--show-toplevel"], path).strip()
        except GitNotRun:
            # Not git's answer about the path. Say what actually happened.
            raise
        except GitFailed as exc:
            raise NotARepository(f"{path} is not inside a git repository") from exc
        if not top:
            raise NotARepository(f"{path} is not inside a git repository")
        self.root = Path(top)

    def git_dir(self) -> Path:
        out = _run(["rev-parse", "--absolute-git-dir"], self.root).strip()
        return Path(out)

    def has_commits(self) -> bool:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        return proc.returncode == 0

    def tracked_files(self) -> list[str]:
        out = _run(["ls-files", "-z"], self.root)
        return [p for p in out.split("\0") if p]

    def config_get(self, key: str) -> str | None:
        proc = subprocess.run(
            ["git", "config", "--get", key],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    def config_keys(self) -> set[str]:
        """Every config key visible from this repo, lowercased.

        Includes system and global config, because that is where a diff or
        merge driver is usually defined -- and a driver defined only in the
        author's ~/.gitconfig is the whole reason this check is interesting.
        """
        proc = subprocess.run(
            ["git", "config", "--list", "--name-only", "-z"],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return set()
        return {k.lower() for k in proc.stdout.split("\0") if k}

    def check_attr_all(self, paths: list[str]) -> dict[str, dict[str, str]]:
        """`git check-attr --all --stdin` for a batch of paths.

        Returns {path: {attribute: value}}. Values are git's own words:
        "set", "unset", "unspecified", or a literal string.
        """
        return _check_attr_all(self.root, paths)

    def ls_files_eol(self) -> list[EolRecord]:
        # Without lazy fetch: a blob that is not here reads as `i/none`, which
        # is why every blob the caller needs is checked for first.
        out = _run(["ls-files", "--eol", "-z"], self.root, env=_no_lazy_fetch())
        records = []
        for entry in out.split("\0"):
            if not entry:
                continue
            fields, _, path = entry.partition("\t")
            # The attr field runs to the tab and can contain spaces -- git
            # prints `attr/text eol=crlf` as one field -- so it cannot be
            # recovered by splitting on whitespace.
            head, sep, attr = fields.partition("attr/")
            parts = head.split()
            index_eol = worktree_eol = ""
            for part in parts:
                if part.startswith("i/"):
                    index_eol = part[2:]
                elif part.startswith("w/"):
                    worktree_eol = part[2:]
            records.append(
                EolRecord(path, index_eol, worktree_eol, attr.strip() if sep else "")
            )
        return records

    def blob_head(self, path: str, size_limit: int = 512) -> bytes | None:
        """The first `size_limit` bytes of this path's blob in the index."""
        proc = subprocess.run(
            ["git", "cat-file", "--filters", "--path", path, ":" + path],
            cwd=self.root,
            capture_output=True,
        )
        if proc.returncode != 0:
            proc = subprocess.run(
                ["git", "show", ":" + path],
                cwd=self.root,
                capture_output=True,
            )
            if proc.returncode != 0:
                return None
        return proc.stdout[:size_limit]

    def blob_raw(self, path: str, size_limit: int = 512) -> bytes | None:
        """The bytes stored in the index, with no filters applied.

        None only when the path is not in the index. A blob git cannot read
        raises: returning None for it too made the lfs-not-pointer check skip
        the file and call the repository clean (logbook#117).
        """
        oid = self.index_oid(path)
        if oid is None:
            return None
        proc = subprocess.run(
            ["git", "cat-file", "blob", oid],
            cwd=self.root,
            capture_output=True,
            env=_no_lazy_fetch(),
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise GitFailed(f"{path}: git cannot read its blob {oid}: {err}")
        return proc.stdout[:size_limit]

    def index_blobs(self) -> dict[str, list[str]]:
        """{path: [blob ids]} for every index entry that is a blob.

        A list, because a conflicted path has one entry per stage. Submodules
        are left out: a gitlink names a commit in another repository, and its
        absence here is normal.
        """
        out = _run(["ls-files", "-s", "-z"], self.root)
        blobs: dict[str, list[str]] = {}
        for entry in out.split("\0"):
            if not entry:
                continue
            fields, _, path = entry.partition("\t")
            mode, oid, _stage = fields.split()
            if mode == "160000":
                continue
            blobs.setdefault(path, []).append(oid)
        return blobs

    def attributes_blobs(self, paths: list[str]) -> dict[str, str]:
        """{path: blob id} of the index copy git reads attributes from.

        Stage 0, or stage 2 ("ours") for a conflicted path -- the entry attr.c
        reads in the middle of a merge. A path with neither is left out.
        """
        if not paths:
            return {}
        # Literal: a directory named `a[1]` is not a glob here.
        out = _run(
            ["--literal-pathspecs", "ls-files", "-s", "-z", "--", *paths], self.root
        )
        wanted = set(paths)
        by_stage: dict[str, dict[str, str]] = {}
        for entry in out.split("\0"):
            if not entry:
                continue
            fields, _, path = entry.partition("\t")
            _mode, oid, stage = fields.split()
            if path in wanted:
                by_stage.setdefault(path, {})[stage] = oid
        return {
            path: stages.get("0") or stages["2"]
            for path, stages in by_stage.items()
            if "0" in stages or "2" in stages
        }

    def blob_text(self, oid: str) -> str:
        """A whole blob as text, without fetching it. Raises when git cannot
        read it, so a missing attributes file is never read as an empty one."""
        proc = subprocess.run(
            ["git", "cat-file", "blob", oid],
            cwd=self.root,
            capture_output=True,
            env=_no_lazy_fetch(),
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise GitFailed(f"git cannot read blob {oid}: {err}")
        return proc.stdout.decode("utf-8", "replace")

    def missing_objects(self, oids: set[str]) -> set[str]:
        """The objects in `oids` that are not in this repository, asked
        without fetching anything."""
        if not oids:
            return set()
        out = _run(
            ["cat-file", "--batch-check"],
            self.root,
            env=_no_lazy_fetch(),
            stdin="".join(f"{oid}\n" for oid in sorted(oids)),
        )
        return {
            line.split()[0] for line in out.splitlines() if line.endswith(" missing")
        }

    def promisor_remotes(self) -> list[str]:
        """Remotes a partial clone may fetch missing objects from, in the
        order git asks them: extensions.partialClone's first."""
        names: list[str] = []
        first = self.config_get("extensions.partialClone")
        if first:
            names.append(first)
        proc = subprocess.run(
            ["git", "config", "--get-regexp", r"^remote\..*\.promisor$"],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        for line in proc.stdout.splitlines():
            key, _, value = line.partition(" ")
            name = key[len("remote.") : -len(".promisor")]
            if value.strip().lower() in ("true", "yes", "on", "1") and name not in names:
                names.append(name)
        return names

    def fetch_objects(self, remote: str, oids: set[str]) -> None:
        """Fetch these objects from a promisor remote in one request.

        The same command git runs for itself when it lazily fetches, given
        every id at once instead of one per invocation.
        """
        _run(
            [
                "-c",
                "fetch.negotiationAlgorithm=noop",
                "fetch",
                remote,
                "--no-tags",
                "--no-write-fetch-head",
                "--recurse-submodules=no",
                "--filter=blob:none",
                "--stdin",
            ],
            self.root,
            stdin="".join(f"{oid}\n" for oid in sorted(oids)),
        )

    def index_oid(self, path: str) -> str | None:
        proc = subprocess.run(
            ["git", "ls-files", "-s", "--", path],
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return proc.stdout.split()[1]


def _check_attr_all(cwd: Path, paths: list[str]) -> dict[str, dict[str, str]]:
    """Run check-attr over paths in batches.

    `--stdin` with NUL separators, because a path can contain a newline and
    this tool is pointed at other people's repositories.
    """
    result: dict[str, dict[str, str]] = {p: {} for p in paths}
    if not paths:
        return result

    batch_size = 2000
    for start in range(0, len(paths), batch_size):
        batch = paths[start : start + batch_size]
        proc = subprocess.run(
            ["git", "check-attr", "--all", "-z", "--stdin"],
            cwd=cwd,
            input="\0".join(batch),
            capture_output=True,
            text=True,
            errors="replace",
        )
        # check-attr writes complaints about malformed lines to stderr and
        # still answers for everything it could parse, so stderr is not fatal.
        fields = proc.stdout.split("\0")
        # -z output is a flat stream of path, attribute, value triples.
        for i in range(0, len(fields) - 2, 3):
            path, attr, value = fields[i], fields[i + 1], fields[i + 2]
            if path in result:
                result[path][attr] = value
    return result
