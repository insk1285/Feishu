"""Offline recovery transaction contract, NOT an enabled production writer.

A future adapter must supply a verified exclusive-write window spanning archive,
preflight, write and readback. Google Sheets has no cell compare-and-swap.
No credentials, network client, command-line entrypoint or production adapter
are provided here. Archive payloads contain private values and must stay private.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from canonical_thread_preview import preview, val

TAB = "Canonical Mail Ledger"
FIELDS = {22: "W", 23: "X"}


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def normalized(rows):
    """Treat trailing absent cells and literal empty cells equally."""
    out = []
    for row in rows:
        clean = ["" if value is None else value for value in row]
        while clean and clean[-1] == "":
            clean.pop()
        out.append(clean)
    while out and not out[-1]:
        out.pop()
    return out


@dataclass(frozen=True)
class Approval:
    plan_sha256: str
    expected_rows: int
    expected_cells: int


def build_plan(snapshot, source_header, target_header):
    source, target, formulas = snapshot
    report, simulated = preview(source, target, source_header, target_header, formulas)
    if report["blocked_cells"]:
        raise RuntimeError("RECOVERY_PREVIEW_BLOCKED")
    changes = []
    for index, (old, new) in enumerate(zip(target, simulated), 1):
        for col in range(max(len(old),len(new))):
            before, after = val(old,col), val(new,col)
            if before == after:
                continue
            if index < 2 or col not in FIELDS or before != "" or not after.strip():
                raise RuntimeError("RECOVERY_SCOPE_VIOLATION")
            changes.append({"row": index, "column": FIELDS[col],
                            "key": val(old,0), "before": before, "after": after})
    if len(changes) != report["eligible_cells"]:
        raise RuntimeError("RECOVERY_COUNT_MISMATCH")
    if len({(c["row"],c["column"]) for c in changes}) != len(changes):
        raise RuntimeError("RECOVERY_DUPLICATE_CELL")
    plan = {"version":1, "tab":TAB, "snapshot_sha256":digest(snapshot),
            "rows":report["eligible_rows"], "cells":len(changes), "changes":changes}
    return plan, simulated


def raw_payload(plan):
    """One scoped values.batchUpdate RAW request; no formulas or append."""
    return {"valueInputOption":"RAW", "includeValuesInResponse":False,
            "data":[{"range":f"'{TAB}'!{c['column']}{c['row']}",
                     "majorDimension":"ROWS","values":[[c["after"]]]}
                    for c in plan["changes"]]}


def execute_contract(backend, approval, source_header, target_header):
    """Exercise the recovery protocol with an injected backend.

    Approval is a binding contract, not authentication. Only a future trusted
    approval service may construct it for live use. Backend must guarantee
    exclusive access (including humans and other writers); otherwise HOLD.
    No automatic retry or rollback after ambiguous writes.
    """
    with backend.exclusive_window() as exclusive:
        if exclusive is not True:
            raise RuntimeError("RECOVERY_EXCLUSIVE_WINDOW_REQUIRED")
        snapshot = backend.read_snapshot()
        plan, simulated = build_plan(snapshot, source_header, target_header)
        plan_hash = digest(plan)
        if (not isinstance(approval,Approval) or approval.plan_sha256 != plan_hash
                or approval.expected_rows != plan["rows"]
                or approval.expected_cells != plan["cells"]):
            raise RuntimeError("RECOVERY_APPROVAL_MISMATCH")
        if not plan["cells"]:
            return {"status":"NO_CHANGES","writes":0}
        # Preserve affected row keys and previous literal values. Keep the
        # immutable private archive bound to the exact plan and preimage.
        archive = {"plan_sha256":plan_hash,"snapshot_sha256":plan["snapshot_sha256"],
                   "preimage":[{"row":c["row"],"column":c["column"],"key":c["key"],
                                "before":c["before"]} for c in plan["changes"]]}
        archive_id = backend.archive_create(archive)
        if not archive_id or backend.archive_read(archive_id) != archive:
            raise RuntimeError("RECOVERY_ARCHIVE_READBACK_FAILED")
        if digest(backend.read_snapshot()) != plan["snapshot_sha256"]:
            raise RuntimeError("RECOVERY_PREFLIGHT_DRIFT")
        try:
            backend.batch_update_once(raw_payload(plan))
        except Exception:
            raise RuntimeError("RECOVERY_WRITE_OUTCOME_UNKNOWN") from None
        try:
            after_source, after_target, after_formulas = backend.read_snapshot()
        except Exception:
            raise RuntimeError("RECOVERY_READBACK_UNAVAILABLE") from None
        source, _, formulas = snapshot
        expected_formulas = [list(row) for row in formulas]
        for c in plan["changes"]:
            i = c["row"] - 2
            j = 0 if c["column"] == "W" else 1
            while len(expected_formulas) <= i:
                expected_formulas.append([])
            row = expected_formulas[i]
            row.extend([""] * max(0,j+1-len(row)))
            row[j] = c["after"]
        if (normalized(after_source) != normalized(source)
                or normalized(after_target) != normalized(simulated)
                or normalized(after_formulas) != normalized(expected_formulas)):
            raise RuntimeError("RECOVERY_READBACK_MISMATCH")
        return {"status":"VERIFIED", "writes":1, "cells":plan["cells"],
                "rows":plan["rows"], "archive_verified":True}
