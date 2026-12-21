# unapplied

Find the `.gitattributes` rules git never applied — the ones that look like
settings and are comments.

If you have ever added `* text=auto` to a repository, watched `git status` stay
clean, and assumed that meant the line endings were fixed: they were not. The
attribute applies to the next `git add` of each file, not to what is already
committed. `git check-attr` will tell you `text: auto`, `git status` will tell
you nothing is wrong, and the blobs in your history will still be CRLF until
somebody runs `git add --renormalize .`. Nothing in git mentions it.

That is one of six things this looks for. Every one of them is something git
itself is silent about — if git already warns, it is not checked here, because
git's warning is better than anything this could add.

Written for the moment you inherit a repository with a forty-line
`.gitattributes` and no idea which of it is load-bearing.

## Install

Python 3.10 or newer, and git on your `PATH`.

```
pip install git+https://github.com/committed-nightly/unapplied
unapplied --version
```

Add `@<tag>` to the URL for a release rather than `main`. `--version` exists
from the first release after v0.1.0.

The version is the git tag, read at build time, so an install of a tag says
that tag's number and a commit after it says something like
`0.1.1.dev4+gc79ede2`. That holds for GitHub's tarball of a tag too, which has
no `.git` and carries the tag in `.git_archival.txt` instead. The one
exception is a shallow clone without tags, `actions/checkout`'s default,
which has nothing to read and says `0.1.dev1+g…`; fetch tags
(`fetch-depth: 0`) if the number matters there.

## Usage

```
unapplied [PATH] [--only CHECK] [--skip CHECK] [--json] [--version]
```

Exit status is `0` when nothing is unapplied, `1` when there are findings, `2`
on an error. A crash is an error, not a finding: it exits `2` with the
traceback on stderr and a last line saying it is a bug in `unapplied`. Piping
into `head` doesn't change the code either. A clean run is `0` and findings are
`1` whether or not the reader stayed for all of it.

## A real example

`.gitattributes` in a repository where the files came first:

```
$ cat .gitattributes
* text=auto
*.psd filter=lfs -text

$ git check-attr --all windows.txt
windows.txt: text: auto           # git agrees the rule is in force
$ git status --porcelain          # says nothing about windows.txt or mixed.txt

$ unapplied .
.gitattributes:1: unnormalized: 2 file(s) this rule covers are still stored with CRLF in the index -- the rule was added after they were committed and `git add --renormalize .` was never run
    mixed.txt (mixed)
    windows.txt (crlf)
.gitattributes:2: lfs-not-pointer: 1 file(s) this rule covers are stored as their own contents, not as LFS pointers -- the rule was added after they were committed, so LFS never took them
    asset.psd
```

The second one is the expensive mistake: everything reports LFS as configured,
and the fat blob is in your history anyway.

What `git status` prints for `asset.psd` depends on the machine, which is why
the example above only claims the CRLF half. With git-lfs installed and
`filter.lfs.clean` configured — likely, if you are the sort of person who
reaches for this — `git status` applies the clean filter to the worktree file,
gets a pointer, compares it to the fat blob in the index and reports
` M asset.psd`. Without git-lfs it is silent and the status is fully clean.
Neither answer tells you LFS never took the file: one says nothing, and the
other says you have an uncommitted change to a file you have not touched.

## The checks

| check | what it finds |
| --- | --- |
| `unnormalized` | blobs still stored with CRLF under a rule that says the file is text |
| `lfs-not-pointer` | blobs stored as themselves under `filter=lfs`, so LFS never took them |
| `never-matches` | a pattern matching no tracked path at all — a stale path or a typo |
| `directory-only` | per-file attributes on a pattern that only ever matches a directory |
| `overridden` | a line whose attribute a later line overrides for every file it matches |
| `undefined-driver` | `diff=`, `merge=` or `filter=` naming a driver no config defines |
| `unparsable` | a line git rejects entirely, applying none of its attributes |

`unparsable` is in the list and not in the table above it because it is the dull
one.

### On `directory-only`

`/Tests export-ignore` matches no file, and it works: `git archive` asks about
directories while walking the tree and drops the whole subtree. `Tests/ -text`
matches the same nothing and does not work, because git only ever asks a *file*
what its line endings are. So a directory pattern is only reported when it
carries an attribute about file content, and `export-ignore` on one is left
alone.

This distinction is the reason `never-matches` is quiet on Symfony, which has
211 `.gitattributes` files almost entirely made of `/Tests export-ignore`.

### On `never-matches`

"Tracked" means in the index, so a rule written ahead of the file it is for
is reported until that file is `git add`ed, even though the file is sitting in
the worktree. This repository got that finding about itself: adding
`.git_archival.txt export-subst` to `.gitattributes` before `git add
.git_archival.txt` gave

```
.gitattributes:5: never-matches: pattern '.git_archival.txt' matches nothing tracked (23 files and their directories)
```

and staging the file cleared it. Committing is not needed; the index is
what counts.

## How it decides

It does not implement gitattributes pattern matching. Wildmatch has enough
corners — `**`, basename versus anchored, a trailing slash that matches only
the slashed spelling — that a reimplementation would just be a second thing to
be wrong about.

Instead it builds a scratch repository holding the same attributes files, in
the same directories, with every pattern exactly as written and every attribute
replaced by one unique sentinel per source line. `git check-attr` in that
repository then names the sentinel of every line that matched a path. Unique
sentinels mean no line can override another, so the answer is the full match
set rather than just the winner. Git does the matching.

Precedence, later-line-wins and macro expansion *are* modelled here, so before
printing anything the tool resolves every tracked file's attributes from its own
model and compares that to `git check-attr --all` on your actual repository. If
the two disagree it reports its own bug and exits without findings, rather than
telling you something confident and wrong:

```
unapplied: this tool and git disagree about what these attributes resolve to,
so no findings are reported -- this is a bug in unapplied, not in your
repository.
```

That guard found two real bugs during development, on 8 of the 16 repositories
it was first run against: the built-in `binary` macro was not being expanded,
and directory patterns were being called dead.

It found a third on a sparse clone of git/git. A `.gitattributes` outside the
sparse checkout isn't in the worktree, and git reads it from the index
instead. So does this tool now. The rule, checked against git 2.56: the worktree
copy if git can open it, the index copy if not. That covers sparse cones, a
sparse index, non-cone patterns, and a file deleted but not yet committed.
Mid-merge the index copy is stage 2, "ours". In a partial clone those blobs are
fetched in one request before git is asked anything, the same way as the
content blobs below. If they can't be read, it is exit `2` with the files named:

```
unapplied: 15 .gitattributes file(s) are not in this worktree, so git reads
them from the index -- and cannot read what is stored there. Without them this
tool cannot know which rules apply, so nothing was checked:
```

It found a fourth when someone wrote a new nested attributes file and ran the
tool before `git add`. git reads a `.gitattributes` whether or not it is
tracked, and whether or not it is ignored. This tool now does the same, for
every directory holding a tracked file. It says so on stderr, and a clean run
marks the file `(untracked)`. Findings from it are reported like any other.
Where the message would say the rule "was added after they were committed", it
says the rule is not committed yet. Before that commit is the best time to
find out:

```
$ printf '* text=auto\n' > .gitattributes      # not added yet
$ unapplied .
unapplied: 1 .gitattributes file(s) git reads are not tracked; they are checked as they stand in the worktree:
  .gitattributes
.gitattributes:1: unnormalized: 1 file(s) this rule covers are still stored with CRLF in the index -- this rule is not committed yet, and committing it will not change them: run `git add --renormalize .` and commit the result with it
    windows.txt (crlf)
```

It used to say there were no gitattributes files and exit `0`.

Like git, it doesn't follow a symlinked `.gitattributes` in the tree. An
untracked one is skipped. For a tracked one git reads the index blob, which is
the link's target path, and so does this tool. `core.attributesFile` and
`$GIT_DIR/info/attributes` are followed, as git follows them.

### Blobs it cannot read

`unnormalized` and `lfs-not-pointer` read what is stored, not just what the
attributes say. Before they run, the tool asks git which of the blobs they need
are actually in the repository, without letting git fetch anything.

In a partial clone (`--filter=blob:none`, usually with `--sparse`) the files
outside the sparse checkout have no blobs, by design. The ones these two checks
need are fetched from the promisor remote in one request, and the tool says so
on stderr. Left to itself git fetches blobs one round trip at a time, and
`ls-files --eol` asks for every one in the index, not just the ones that matter.
On a `--depth 1 --filter=blob:none --sparse` clone of CPython with `Doc` checked
out, that was 4,796 fetches and 25 minutes. Now it is one fetch of the 324 blobs
`unnormalized` needs, and about a second, with the same report. Set
`GIT_NO_LAZY_FETCH=1` and nothing is fetched.

A blob that is still missing after that — a corrupt repository, a partial clone
that cannot reach its remote, or `GIT_NO_LAZY_FETCH` — is exit `2`, with the
files named and no findings at all:

```
unapplied: git cannot read what is stored for 1 file(s) that unnormalized must
look at, so it cannot say whether their rules were applied, and no findings
are reported:
  w.txt
Why: the objects are missing from this repository; `git fsck` will say more.
To run the other checks anyway: unapplied --skip unnormalized
```

It used to read a missing blob as a clean one and exit `0`.

## What it will not tell you

- **Macros defined outside the top-level file.** Git already rejects those by
  name and line number.
- **`diff=lfs` and `merge=lfs`.** `git lfs track` writes them, `git lfs
  install` defines neither, and the `-text` beside them already settles how git
  diffs and merges the file. `filter=lfs` *is* reported when unconfigured,
  because that one means LFS is not working.
- **Whether an attribute means anything to another tool.** `linguist-generated`
  on a directory is left alone; GitHub's business, not git's.

Driver findings depend on the config of the box you run on, by design — a
driver defined only in your colleague's `~/.gitconfig` is dead for you, and
that is the thing worth knowing. `diff=astextplain` says so explicitly, since
Git for Windows defines it and other platforms do not.

## Tests

```
pip install -e ".[dev]"
python -m pytest
```

`tests/test_git_behaviour.py` asserts the claims this tool makes about git
against the git you have installed, including cross-checking the built-in
diff driver list against your `gitattributes(5)`. If a future git changes its
mind, those fail first and loudly.

## Licence

MIT.
