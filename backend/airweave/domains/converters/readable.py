"""Gooclaim (T560): why a file cannot be read, told to who uploads it and not found out later.

🔴 A ".csv" was taken at upload and left out by the sync without a word (2026-12-24). Here a file is
only looked at from outside, in a moment: whether what is in it is there is the converter's to say.
"""

from __future__ import annotations

import io
import zipfile
from typing import Optional

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
#: What each kind of zip must hold.
_HOLDS = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}
_BARE = (b"\x09\x08", b"\x09\x04", b"\x09\x02")
_NEW = {".doc": ".docx", ".xls": ".xlsx"}

#: Unpacked, no more than this is opened: a zip of 50 MB may hold gigabytes, and a reader takes ten
#: times what it holds.
UNPACKED = 120 * 1024 * 1024
PASSWORD = "The file has a password. Remove it and upload the file again."


def unpacks_to_too_much(file: zipfile.ZipFile) -> bool:
    """Whether what is in it would fill the memory."""
    return sum(one.file_size for one in file.infolist()) > UNPACKED


def why_not(body: bytes, extension: str) -> Optional[str]:
    """What to do about a file of this kind that cannot be read; ``None`` when it looks well."""
    if extension in _HOLDS:
        return _why_no_zip(body, extension)
    if extension in _NEW:
        return _why_no_old_file(body, extension)
    if extension == ".csv" and b"\0" in body[:4_096] and body[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        return "This is no CSV file. Save it as CSV and upload it again."
    return None


def _why_no_zip(body: bytes, extension: str) -> Optional[str]:
    if body.startswith(_OLE):  # Office puts a file with a password into the old container
        if b"E\0n\0c\0r\0y\0p\0t\0e\0d\0P\0a\0c\0k\0a\0g\0e\0" in body:
            return PASSWORD
        return f"This is an older file with a new name. Save it as {extension} and upload it again."
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as file:
            is_one = any(name.startswith(_HOLDS[extension]) for name in file.namelist())
            if is_one and unpacks_to_too_much(file) and extension != ".pptx":
                return "There is too much in this file to read it. Upload it in parts."
    except Exception:  # what a damaged file does to a parser has no one name
        is_one = False
    return None if is_one else f"The file is damaged or no {extension} file. Save it again."


def _why_no_old_file(body: bytes, extension: str) -> Optional[str]:
    new = _NEW[extension]
    if extension == ".xls" and body[:2] in _BARE:  # Excel's own form, without the container
        return None
    if not body.startswith(_OLE):  # web pages and RTF with this name: many programs export them so
        return f"This is no real {extension} file. Open it, save it as {new} and upload that."
    if extension == ".doc":
        import olefile  # noqa: PLC0415

        try:
            with olefile.OleFileIO(io.BytesIO(body)) as file:
                word = file.openstream("WordDocument").read(12)
        except Exception:
            return f"The file is damaged. Save it as {new} and upload that."
        return PASSWORD if len(word) == 12 and word[11] & 0x01 else None
    import xlrd  # noqa: PLC0415

    try:
        xlrd.open_workbook(file_contents=body, on_demand=True, logfile=io.StringIO())
    except xlrd.XLRDError as error:
        if "encrypted" in str(error).lower():
            return PASSWORD
        return f"The file is damaged. Save it as {new} and upload that."
    except Exception:  # what a damaged file does to a parser has no one name
        return f"The file is damaged. Save it as {new} and upload that."
    return None
