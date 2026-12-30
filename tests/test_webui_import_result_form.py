"""Workday receiving: the check result must leave the form ready to retry.

README step 3 checks the faulty delivery file, fixes it, checks again,
then ticks **Apply the good rows**. The result page used to reload with
the result below the whole form and every choice reset -- file kind
back to the first option, entry kind blank, authorization number
gone -- so the operator had to restate what the file is before every
retry, and could tick Apply on a form that no longer said "stock".
The result now comes first and the stated choices stay selected.
"""

from __future__ import annotations

from frostline.webui_pages import import_page


def test_check_result_keeps_stated_choices_and_shows_first() -> None:
    page = import_page(
        entities=("customers", "products", "stock"),
        summary={
            "entity": "stock",
            "entry_kind": "receiving",
            "authorization_number": "AUTH-2606",
            "applied": False,
            "created": 0,
            "updated": 0,
            "skipped": 0,
            "total_rows": 4,
            "errors": [{"line": 3, "error": "expiry_date must be a date", "guidance": "x"}],
            "warnings": [],
        },
    )
    assert "<option value='stock' selected>" in page
    assert "<option value='receiving' selected>" in page
    assert "name='reference' value='AUTH-2606'" in page
    assert page.index("Result for stock") < page.index("Check / import file")
