"""Reading operator CSV files without losing characters.

Spreadsheet programs in Arabic and European locales commonly save
CSV as Windows-1256 (or another legacy encoding) and with semicolon
separators. Decoding such a file with ``errors="replace"`` silently
destroys names, so non-UTF-8 bytes are refused with instructions
instead. A file that is valid UTF-8 but already carries the
replacement character U+FFFD lost its letters earlier still, so it
is refused by line and field rather than stored damaged. The same
goes for double-encoded text: Arabic UTF-8 bytes misread as
Windows-1252 and saved again arrive as valid UTF-8 mojibake
(``Ø§Ù„Ù†ÙŠÙ„`` for ``النيل``), and misread as Windows-1256 --
the Arabic-locale spreadsheet path -- as ``ط§ظ„ظ†ظٹظ„``; both
are refused by line and field instead of being stored garbled.
Semicolon separators are read as the file intends, and a file
whose rows use a different separator than its header is refused
as a delimiter
mismatch rather than blamed on a column.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

from frostline.errors import ValidationError

_ENCODING_HINT = (
    "this file is not UTF-8 text, so some characters would be lost "
    "reading it; it was probably saved in a legacy encoding such as "
    "Windows-1256. In the spreadsheet program, save it again as "
    "'CSV UTF-8' and import that file. Nothing was imported."
)


_EXCEL_HINT = (
    "this is an Excel workbook (.xlsx), not a CSV file. In Excel, "
    "save it again as 'CSV UTF-8' and import that file. "
    "Nothing was imported."
)


def decode_import_bytes(payload: bytes) -> str:
    """Decode uploaded CSV bytes strictly; never replace characters."""
    if payload[:4] == b"PK\x03\x04":
        raise ValidationError(_EXCEL_HINT)
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError(_ENCODING_HINT) from None


def read_import_file(source: Path) -> str:
    """Read a CSV file from disk strictly; never replace characters."""
    try:
        if source.read_bytes()[:4] == b"PK\x03\x04":
            raise ValidationError(f"{source.name}: {_EXCEL_HINT}")
        return source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationError(f"{source.name}: {_ENCODING_HINT}") from None
    except OSError as exc:
        raise ValidationError(f"import file cannot be read: {exc}") from exc


def csv_delimiter(text: str) -> str:
    """Separator the header row uses: semicolon files are read too.

    Only the header decides, and only when it has semicolons and no
    commas, so a comma file whose values contain semicolons is
    untouched.
    """
    header = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
    if ";" in header and "," not in header:
        return ";"
    return ","


_SEPARATOR_NAMES = {";": "semicolon", ",": "comma"}


def _first_bad_field(text: str, is_bad: Callable[[str], bool]) -> tuple[int, str, str] | None:
    """First (line, where, value) whose value ``is_bad`` rejects."""
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=csv_delimiter(text))
    try:
        records = list(reader)
    except csv.Error:
        return None  # malformed CSV is the importer's own refusal to make
    if not records:
        return None
    header = [name.strip().lower() for name in records[0]]
    for line_number, record in enumerate(records, start=1):
        for index, value in enumerate(record):
            if not is_bad(value):
                continue
            field = header[index] if index < len(header) and header[index] else ""
            where = f"field '{field}'" if field else f"column {index + 1}"
            return line_number, where, value
    return None


def check_no_replacement_characters(text: str) -> None:
    """Refuse a file already carrying the replacement character.

    U+FFFD in a value means letters were lost before the file
    reached Frostline -- saved through a program or encoding that
    could not hold them, as happens to Arabic names. The file is
    valid UTF-8, so decoding cannot catch it, and storing the
    damaged value would put a wrong name on file with nobody told.
    Name the line and field and refuse the whole file, like the
    non-UTF-8 refusal, so the operator fixes the source value.
    """
    if "\ufffd" not in text:
        return
    bad = _first_bad_field(text, lambda value: "\ufffd" in value)
    if bad is None:
        return
    line_number, where, _value = bad
    raise ValidationError(
        f"line {line_number}, {where} contains the replacement "
        "character '�', which means some letters were already "
        "lost before this file was saved, through a program or "
        "encoding that could not hold them. Fix that value in "
        "the source program, save the file as 'CSV UTF-8', and "
        "import it again. Nothing was imported."
    )


# An Arabic letter is two UTF-8 bytes, 0xD8 or 0xD9 then a
# continuation byte 0x80-0xBF. Read as Windows-1252 (or Latin-1) and
# saved as UTF-8 again, each letter becomes 'Ø' or 'Ù' followed by
# the character that encoding gives the continuation byte: the
# U+0080-U+00BF range, or a Windows-1252 punctuation mark such as
# '„' for 0x84. Genuine Latin text puts a letter after 'Ø'/'Ù'
# (Østergaard), never such a pair, so even one pair -- a single
# garbled letter at the end of an otherwise sound name -- is
# refused. A non-breaking space or soft hyphen after 'Ø'/'Ù' is
# typesetting, not garble, so those two tails do not count.
_MOJIBAKE_LEADS = "ØÙ"
_CONTINUATION_BYTES = bytes(range(0x80, 0xC0))
_MOJIBAKE_TAILS = (
    _CONTINUATION_BYTES.decode("latin-1") + _CONTINUATION_BYTES.decode("cp1252", errors="ignore")
).translate({0xA0: None, 0xAD: None})

# Read as Windows-1256 instead -- what an Arabic-locale spreadsheet
# does to UTF-8 bytes -- 0xD8/0xD9 become the genuine Arabic letters
# 'ط'/'ظ', and each continuation byte becomes the character
# Windows-1256 gives it: mostly symbols ('±', 'ƒ', '©', '§') but
# also some Arabic-script letters and punctuation ('،', '؛', '؟').
# A symbol tail after 'ط'/'ظ' never occurs in genuine Arabic, so
# one such pair is garble. An Arabic-script tail can be genuine
# ('الشرط،'), so those count only as a run of two or more pairs
# back to back, which is how a garbled word arrives and genuine
# text never does. Zero-width joiners and the non-breaking space
# are genuine after Arabic letters (Persian names carry them), so
# they are not tails at all.
_CP1256_LEADS = "طظ"
_CP1256_TAILS = "".join(
    bytes([byte]).decode("cp1256")
    for byte in range(0x80, 0xC0)
    if byte not in (0x9D, 0x9E, 0xA0, 0xAD)
)


def looks_double_encoded(value: str) -> bool:
    """Whether one value carries double-encoded (mojibake) Arabic.

    Shared with the service-boundary text checks, so a garbled
    name pasted into a screen form is refused exactly as the
    same name in an imported file is.
    """
    if any(lead in _MOJIBAKE_LEADS and tail in _MOJIBAKE_TAILS for lead, tail in pairwise(value)):
        return True
    run = 0
    index = 0
    while index < len(value) - 1:
        lead, tail = value[index], value[index + 1]
        if lead in _CP1256_LEADS and tail in _CP1256_TAILS:
            if not 0x0600 <= ord(tail) <= 0x06FF:
                return True
            run += 1
            if run >= 2:
                return True
            index += 2
        else:
            run = 0
            index += 1
    return False


def check_no_double_encoded_text(text: str) -> None:
    """Refuse a file carrying double-encoded (mojibake) Arabic.

    The file is valid UTF-8, so decoding cannot catch it, but its
    Arabic was already garbled before it was saved: UTF-8 bytes
    misread as Windows-1252 and re-saved turn ``شركة النيل`` into
    ``Ø§Ù„Ù†ÙŠÙ„``, and misread as Windows-1256 into
    ``ط§ظ„ظ†ظٹظ„``. Storing that would put a garbled
    name on file and on invoices with nobody told. Name the line
    and field and refuse the whole file, like the replacement
    character refusal, so the operator fixes the source value.
    """
    if not any(lead in text for lead in _MOJIBAKE_LEADS + _CP1256_LEADS):
        return
    bad = _first_bad_field(text, looks_double_encoded)
    if bad is None:
        return
    line_number, where, value = bad
    sample = value.strip()
    if len(sample) > 32:
        sample = sample[:32] + "…"
    raise ValidationError(
        f"line {line_number}, {where} looks like Arabic text damaged "
        f"by double encoding: {sample!r}. Its letters were read "
        "through the wrong encoding before this file was saved, so "
        "storing it would put a garbled name on file. Fix that "
        "value in the source program, save the file as 'CSV UTF-8', "
        "and import it again. Nothing was imported."
    )


def check_delimiter_match(text: str) -> None:
    """Refuse a file whose rows use the other separator than its header.

    A semicolon header over comma rows (or the reverse) cannot be
    split into columns: the whole row lands in the first column and
    the refusal then blames that column, showing the entire row as
    its value. Name the real problem instead. A row that does split
    into fields is never judged here, so a genuine semicolon file
    whose values contain commas reads as before.
    """
    delimiter = csv_delimiter(text)
    other = "," if delimiter == ";" else ";"
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    try:
        records = list(reader)
    except csv.Error:
        return  # malformed CSV is the importer's own refusal to make
    if not records or len(records[0]) < 2:
        return
    for line_number, record in enumerate(records[1:], start=2):
        if len(record) == 1 and other in record[0]:
            raise ValidationError(
                "delimiter mismatch: the header row is separated by "
                f"{_SEPARATOR_NAMES[delimiter]}s but line {line_number} "
                f"is separated by {_SEPARATOR_NAMES[other]}s, so its "
                "values cannot be split into columns. Save the whole "
                "file with one separator and import it again. "
                "Nothing was imported."
            )
