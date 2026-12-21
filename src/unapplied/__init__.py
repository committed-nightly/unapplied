"""Find the .gitattributes rules git never applied."""

from importlib.metadata import PackageNotFoundError, version

try:
    # Whatever the installed distribution says, which hatch-vcs took from the
    # git tag at build time (logbook#120). Not a literal: a literal is what
    # said 0.1.0 through three fixes after v0.1.0.
    __version__ = version("unapplied")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0+unknown"
