"""Errors a project's author can fix, as opposed to bugs in Chano.

Lives in a leaf module so configuration and discovery code can raise these
without importing the response machinery behind ``chano.exceptions``, which
re-exports ``UserError``.
"""

from __future__ import annotations


class UserError(Exception):
    """A problem in the project or its environment that its author can fix.

    The ``chano`` command prints the message, and ``hint`` when present,
    without a traceback. Subclasses also derive from the builtin exception
    that fits, so callers catching ``ValueError`` and the like still work.
    """

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


class ProjectError(UserError, ValueError):
    """The project's configuration, layout or declarations are invalid."""


class ProjectTypeError(UserError, TypeError):
    """A project module exports a value of the wrong type."""


class ProjectNotFoundError(UserError, FileNotFoundError):
    """A file or directory the project needs does not exist."""


class BuildFailedError(UserError, RuntimeError):
    """A build step ran and failed: installing, importing or prerendering."""
