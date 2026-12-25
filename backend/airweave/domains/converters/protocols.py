"""Protocols for the converters domain."""

from __future__ import annotations

from typing import Optional, Protocol

from airweave.domains.converters._base import BaseTextConverter


class ReadAgain(str):
    """Gooclaim: a converter's text that is not final, for a reason that may pass.

    It is used as it is, and the next sync converts the file again though it has not changed.
    Empty: nothing could be read now, and an earlier version of the document stays.
    """

    #: How many parts (pages) of the document are missing in the text.
    missing: int = 0

    @classmethod
    def with_missing(cls, text: str, missing: int) -> "ReadAgain":
        """Text of which ``missing`` parts are not there."""
        made = cls(text)
        made.missing = missing
        return made


class ConverterRegistryProtocol(Protocol):
    """Registry that maps file extensions to converter instances."""

    def for_extension(self, ext: str) -> Optional[BaseTextConverter]:
        """Return the converter for a given file extension, or None."""
        ...

    def for_web(self) -> BaseTextConverter:
        """Return the web converter."""
        ...
