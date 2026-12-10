"""Read-only blank thread-field repair preview; no writer or exported raw plan."""
from collections import Counter
import re

THREAD_FIELDS = ((16, 22, "in_reply_to"), (17, 23, "references"))


def val(row, index):
    return str(row[index]) if index < len(row) and row[index] is not None else ""


def preview(source_rows, target_rows, source_header, target_header, formula_rows):
    if not source_rows or source_rows[0] != source_header:
        raise RuntimeError("PREVIEW_SOURCE_SCHEMA")
    if not target_rows or target_rows[0] != target_header:
        raise RuntimeError("PREVIEW_TARGET_SCHEMA")
    if len(formula_rows) > len(target_rows)-1:
        raise RuntimeError("PREVIEW_FORMULA_EXTENT")
    source = {}
    for number, row in enumerate(source_rows[1:], 2):
        key = val(row, 0)
        if not key:
            continue
        if key in source:
            raise RuntimeError("PREVIEW_SOURCE_DUPLICATE")
        source[key] = (number, row)
    seen = set()
    target_keys = set()
    changes = []
    blocked = Counter()
    candidates = Counter()
    for number, row in enumerate(target_rows[1:], 2):
        key = val(row, 0)
        if not key:
            continue
        if key in seen:
            raise RuntimeError("PREVIEW_TARGET_DUPLICATE")
        seen.add(key)
        if val(row, 1) != "CSS Git Ingest":
            continue
        if not key.startswith("imap:"):
            raise RuntimeError("PREVIEW_TARGET_KEY_FORMAT")
        key = key[5:]
        target_keys.add(key)
        if key not in source:
            continue
        source_number, original = source[key]
        fields = [(si, ti, name) for si, ti, name in THREAD_FIELDS
                  if val(original, si).strip() and val(row, ti) == ""]
        if not fields:
            continue
        for _, _, name in fields:
            candidates[name] += 1
        expected_tuple = "|".join(val(original, i) for i in (3,4,2))
        target_tuple = "|".join(val(row, i) for i in (4,6,5))
        if (not re.fullmatch(r"[^|]+\|[1-9][0-9]*\|[1-9][0-9]*", key)
                or expected_tuple != key or target_tuple != key
                or val(row, 2) != str(source_number)
                or not val(original, 1).strip()
                or val(original, 1).strip() != val(row, 7).strip()
                or not val(original, 5) or val(original, 5) != val(row, 8)
                or val(original, 9).strip() != val(row, 14).strip()):
            blocked["IDENTITY_UNVERIFIED"] += len(fields)
            continue
        formula_row = formula_rows[number-2] if number-2 < len(formula_rows) else []
        for si, ti, name in fields:
            # FORMULA rendering exposes formulas even when their displayed value is blank.
            if val(formula_row, ti-22) != "":
                blocked["TARGET_NOT_LITERAL_BLANK"] += 1
                continue
            changes.append((number, ti, val(original, si), name))
    if source.keys() != target_keys:
        raise RuntimeError("PREVIEW_KEY_MEMBERSHIP")
    summary = {
        "candidate_cells": sum(candidates.values()),
        "candidate_by_field": dict(sorted(candidates.items())),
        "eligible_cells": len(changes),
        "eligible_rows": len({item[0] for item in changes}),
        "eligible_by_field": dict(sorted(Counter(item[3] for item in changes).items())),
        "blocked_cells": sum(blocked.values()),
        "blocked_reasons": dict(sorted(blocked.items())),
        "source_writes": 0, "target_writes": 0,
        "apply_allowed": False,
    }
    # Simulate only explicitly blank target cells on a private in-memory copy.
    simulated = [list(row) for row in target_rows]
    for number, index, value, _ in changes:
        row = simulated[number-1]
        if val(row,index) != "":
            raise RuntimeError("PREVIEW_NONBLANK_TARGET")
        row.extend([""] * max(0, index+1-len(row)))
        row[index] = value
    return summary, simulated
