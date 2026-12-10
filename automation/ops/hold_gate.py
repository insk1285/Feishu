#!/usr/bin/env python3
"""Run one fail-closed audit command and record its HOLD blockers.

Usage: hold_gate.py AUDIT_ID -- COMMAND [ARGS...]

The audits wrapped here already follow one exit convention:
  0  = PASS
  2  = HOLD (a known data blocker; the audit refused to certify)
  else = ERROR (crash, credentials, policy violation)

Outside the Integrity HOLD Board nothing changes: the command's exit code is
returned as-is. With HOLD_BOARD=true a HOLD exits 0 so that the board, which
compares blockers against the previous run, decides what is new. ERROR is
never softened. The audit itself still refuses to certify or write.

One line, ``HOLD_RECORD audit=.. state=.. rc=.. blockers=A,B``, carries the audit id, state and blocker
codes. Codes are the same uppercase identifiers the audits already print to
their logs; no record values or identifiers are added.
"""
import os
import re
import subprocess
import sys

AUDIT_ID = re.compile(r"^[a-z0-9_]{3,48}$")
CODE = re.compile(r"^[A-Z][A-Z0-9_]{3,79}$")
PATTERNS = (
    re.compile(r"\bBlockers:\s*([A-Z0-9_, ]+)"),
    re.compile(r"\bblockers=([A-Z0-9_,]+)"),
    re.compile(r"\bCODE=([A-Z0-9_]+)"),
    re.compile(r"_STATUS[:=]\s*((?:BLOCKED|HOLD)_[A-Z0-9_]+)"),
    re.compile(r"^([A-Z][A-Z0-9_]+_(?:FAILED|NOT_COMPLETE))\b"),
)
JSON_FLAG = re.compile(r'"([a-z][a-z0-9_]{2,60})":\s*"(STALE|BLOCK|BLOCKED|MISSING|MISMATCH)"')


def blockers(lines):
    found = set()
    for raw in lines:
        line = raw.strip()
        for pattern in PATTERNS:
            for match in pattern.finditer(line):
                for part in re.split(r"[,\s]+", match.group(1)):
                    if CODE.match(part):
                        found.add(part)
        for key, value in JSON_FLAG.findall(line):
            code = (key + "_" + value).upper()
            if CODE.match(code):
                found.add(code)
    return sorted(found)


def classify(rc):
    if rc == 0:
        return "PASS"
    if rc == 2:
        return "HOLD"
    return "ERROR"


def record(audit, rc, lines):
    state = classify(rc)
    codes = blockers(lines) if state != "PASS" else []
    if state == "HOLD" and not codes:
        codes = ["HOLD_UNSPECIFIED"]
    return {"audit": audit, "state": state, "rc": rc, "blockers": codes}


def format_record(rec):
    # Plain key=value: Actions log masking can replace "{" or "}" with ***,
    # which made JSON records unreadable on the first board run.
    return "HOLD_RECORD audit={audit} state={state} rc={rc} blockers={codes}".format(
        codes=",".join(rec["blockers"]) or "-", **rec)


def upstream_block(spec):
    """HOLD_UPSTREAM='audit_id=STATE'; returns a blocker code unless STATE is PASS."""
    if not spec:
        return None
    name, _, state = spec.partition("=")
    if not AUDIT_ID.match(name):
        raise ValueError("HOLD_UPSTREAM_INVALID")
    return None if state == "PASS" else "UPSTREAM_" + name.upper() + "_NOT_PASS"


def write_output(rec):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write("state=" + rec["state"] + "\n")


def exit_code(rec, board):
    return 0 if board and rec["state"] == "HOLD" else rec["rc"]


def main(argv):
    if len(argv) < 4 or argv[2] != "--" or not AUDIT_ID.match(argv[1]):
        print("usage: hold_gate.py AUDIT_ID -- COMMAND [ARGS...]", file=sys.stderr)
        return 64
    audit, command = argv[1], argv[3:]
    board = os.environ.get("HOLD_BOARD") == "true"
    upstream = upstream_block(os.environ.get("HOLD_UPSTREAM", ""))
    if upstream:
        # Board mode only: the step this one reads from held, so its input is
        # not current. Record that instead of auditing stale evidence.
        rec = {"audit": audit, "state": "HOLD", "rc": 2, "blockers": [upstream]}
        print(format_record(rec), flush=True)
        write_output(rec)
        return exit_code(rec, board)
    lines = []
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", bufsize=1)
    for line in proc.stdout:
        sys.stdout.write(line)
        lines.append(line)
    rc = proc.wait()
    rec = record(audit, rc, lines)
    print(format_record(rec), flush=True)
    write_output(rec)
    return exit_code(rec, board)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
