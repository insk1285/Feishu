"""Read key-bearing mail rows without a fixed row ceiling.

The key column defines the extent. Preserve blank interior rows and compare
keys on each page and after reading. This is not an atomic content snapshot.
"""
import re

PAGE_ROWS = 5000


def _key(row):
    if not isinstance(row, list):
        raise RuntimeError("MAIL_READ_ROW_SHAPE")
    return str(row[0]) if row and row[0] is not None else ""


def read_keyed_rows(fetch, tab, last_column, *, page_rows=PAGE_ROWS):
    if not re.fullmatch(r"[A-Z]+", last_column) or page_rows < 1:
        raise ValueError("INVALID_MAIL_READ_RANGE")
    before = fetch(tab, "A:A")
    if not isinstance(before, list) or not before or not _key(before[0]):
        raise RuntimeError("MAIL_KEY_COLUMN_MISSING")
    expected = [_key(row) for row in before]
    if not expected[-1]:
        raise RuntimeError("MAIL_KEY_EXTENT_UNVERIFIED")
    if last_column == "A":
        result = before
    else:
        result = []
        for start in range(1, len(expected) + 1, page_rows):
            end = min(start + page_rows - 1, len(expected))
            page = fetch(tab, f"A{start}:{last_column}{end}")
            if not isinstance(page, list) or len(page) > end - start + 1:
                raise RuntimeError("MAIL_PAGE_SHAPE")
            # Sheets omits trailing empty rows. Restore physical row offsets.
            page = page + [[] for _ in range(end - start + 1 - len(page))]
            if [_key(row) for row in page] != expected[start - 1:end]:
                raise RuntimeError("MAIL_PAGE_KEY_DRIFT")
            result.extend(page)
    after = fetch(tab, "A:A")
    if not isinstance(after, list) or [_key(row) for row in after] != expected:
        raise RuntimeError("MAIL_KEY_SNAPSHOT_DRIFT")
    return result
