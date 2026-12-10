#!/usr/bin/env python3
"""Read-only, bounded IMAP diagnostic for QQ historical invoice Backfill gaps.

No sheet writes or cursor updates. Default mode reads metadata only; explicitly
opted-in bounded PDF content is processed in memory with no raw output or storage.
No identifiers or amounts in stdout/CI artifact. Checking a source is NOT booking Revenue.
"""
import base64
import binascii
from collections import Counter
import datetime as dt
from email.parser import BytesParser
from email.policy import default
from email.utils import parseaddr
import imaplib
import json
import os
from pathlib import Path
import re
import sys
import subprocess

# Work both as a package (unit tests) and as an Actions script entrypoint.
if __package__:
    from .qq_precursor_replay_readiness import summarize_replay
    from .qq_precursor_prewrite_gate import prewrite_readback
    from .qq_precursor_replay_protocol import plan_cases
else:
    from qq_precursor_replay_readiness import summarize_replay
    from qq_precursor_prewrite_gate import prewrite_readback
    from qq_precursor_replay_protocol import plan_cases

SHEET = os.getenv("CSS_SHEET_ID", "1753nq7_zX-6ae7srmJryHrFECEG5L9Mjf7JvjrbFxVY")
MAX_TARGETS = 64  # bounded read-only proof; never silently truncate or authorize writes
MAX_MIME_HEADER_PROBES = 16  # manual opt-in only
MAX_PDF_PROBES = 16
MAX_PDF_ENCODED_BYTES = 4 * 1024 * 1024
MAX_PDF_BYTES = 3 * 1024 * 1024


class TargetScopeTooLarge(ValueError):
    def __init__(self, count):
        super().__init__("TARGET_SCOPE_TOO_LARGE")
        self.count = count
ISSUED = re.compile(r"^\s*(?:❗️\s*)?Notice:\s*Invoice Issued\s*&\s*Statement Confirmed\b", re.I)
REPLY = re.compile(r"^\s*(?:re|fw|fwd|회신|답장|전달)\s*[:：]", re.I)


def classify_invoice_document_text(text, expected_number, expected_amount):
    """Synthetic/offline document-text contract, not authenticated PDF proof.

    Recognize a deliberately narrow English layout. Return only fixed
    categories, never the document, ID, amount, date or a write authorization.
    The caller must independently bind the document to the original MIME
    attachment and verify the extraction before accepting an issue date.
    """
    if not isinstance(text, str) or not text or len(text) > 100000:
        return "DOCUMENT_TEXT_UNAVAILABLE"
    if not isinstance(expected_number, str) or not re.fullmatch(r"[0-9]{10,15}", expected_number):
        return "DOCUMENT_EXPECTATION_INVALID"
    if type(expected_amount) is not int or expected_amount <= 0:
        return "DOCUMENT_EXPECTATION_INVALID"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if sum(line.upper() == "TAX INVOICE" for line in lines) != 1:
        return "DOCUMENT_LAYOUT_UNVERIFIED"
    def fields(label):
        prefix = re.compile(r"^" + label + r"[ \t]*:", re.I)
        return [line.split(":", 1)[1].strip() for line in lines if prefix.match(line)]
    numbers = fields(r"Invoice[ \t]+(?:No\.?|Number)")
    amounts = fields(r"Total[ \t]+(?:Amount[ \t]+)?\(KRW\)")
    dates = fields(r"(?:Invoice[ \t]+Issue[ \t]+Date|Invoice[ \t]+Date|Issue[ \t]+Date)")
    if len(numbers) != 1 or len(amounts) != 1 or len(dates) != 1:
        return "DOCUMENT_FIELDS_UNVERIFIED"
    if numbers[0] != expected_number:
        return "DOCUMENT_ID_MISMATCH"
    if len(amounts[0]) > 24 or not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.00)?", amounts[0]):
        return "DOCUMENT_AMOUNT_UNVERIFIED"
    if int(amounts[0].split(".", 1)[0].replace(",", "")) != expected_amount:
        return "DOCUMENT_AMOUNT_MISMATCH"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", dates[0]):
        return "DOCUMENT_DATE_UNVERIFIED"
    try:
        date = dt.date.fromisoformat(dates[0])
    except ValueError:
        return "DOCUMENT_DATE_UNVERIFIED"
    if date.year != 2026:
        return "DOCUMENT_DATE_OUTSIDE_SCOPE"
    return "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY"


def norm(x):
    return str(x or "").strip().upper()


def instant(x):
    try:
        t = dt.datetime.fromisoformat(str(x or "").replace("Z", "+00:00"))
        if t.tzinfo is None:
            raise ValueError()
        return t.astimezone(dt.timezone.utc)
    except (TypeError, ValueError):
        raise ValueError("TIMESTAMP_UNVERIFIED") from None


def keyed(rows, name):
    if not rows or "invoice_number" not in rows[0]:
        raise ValueError(name + "_SCHEMA_MISSING")
    ret = {}
    for row in rows:
        key = norm(row.get("invoice_number"))
        if not key:
            continue
        if not re.fullmatch(r"\d{10,15}", key) or key in ret:
            raise ValueError(name + "_INVALID_OR_DUPLICATE_ID")
        ret[key] = row
    return ret


def pick_targets(qq_rows, css_rows, extract_rows, cursor_rows, audit_rows):
    """Return private in-memory 7/14/1 targets with no external writes."""
    qq = keyed(qq_rows, "QQ")
    css = keyed(css_rows, "CSS")
    extracts = keyed(extract_rows, "EXTRACT")
    inbox = [x for x in cursor_rows
             if str(x.get("year")) == "2026" and norm(x.get("folder")) == "INBOX"]
    audits = [x for x in audit_rows if str(x.get("year")) == "2026"]
    if len(inbox) != 1 or len(audits) != 1:
        raise ValueError("QQ_CURSOR_OR_AUDIT_NOT_UNIQUE")
    cursor, audit = inbox[0], audits[0]
    if not valid_epoch(str(cursor.get("uidvalidity") or "")):
        raise ValueError("QQ_CURSOR_EPOCH_MISSING")
    if str(audit.get("status")) != "SCAN_COMPLETE":
        raise ValueError("QQ_SCAN_NOT_COMPLETE")
    scanned = instant(audit.get("last_run_utc"))
    try:
        last_uid = int(cursor["last_uid"])
        if last_uid <= 0:
            raise ValueError()
    except (ValueError, KeyError):
        raise ValueError("QQ_CURSOR_UID_INVALID") from None
    targets = []
    for number, evidence in extracts.items():
        if norm(evidence.get("validation_status")) != "FILENAME_PARSED":
            continue
        q = qq.get(number)
        if q is not None and not str(q.get("issued_month") or "").strip():
            category = "BLANK_ISSUED_MONTH"
        elif q is None and number not in css:
            collected = instant(evidence.get("extracted_at_utc"))
            try:
                uid = int(evidence.get("imap_uid") or "0")
            except ValueError:
                uid = 0
            if collected <= scanned and 0 < uid <= last_uid:
                category = "PRE_CURSOR_MISSING"
            elif collected > scanned and uid > last_uid:
                category = "POST_CURSOR_PENDING"
            else:
                category = "INCONSISTENT_CURSOR"
        else:
            continue
        targets.append({"category": category, "number": number,
                        "extract": evidence, "qq": q, "css": css.get(number)})
    if len(targets) > MAX_TARGETS:
        raise TargetScopeTooLarge(len(targets))
    return sorted(targets, key=lambda x: (x["category"], x["number"])), cursor, scanned


def original_mail_header_state(parts):
    """Classify official-header evidence without exposing header contents."""
    payload = next((v[1] for v in parts or []
                    if isinstance(v, tuple) and len(v) > 1
                    and isinstance(v[1], bytes)), None)
    if not payload:
        return "HEADER_PAYLOAD_MISSING"
    try:
        header = BytesParser(policy=default).parsebytes(payload, headersonly=True)
        sender = parseaddr(str(header.get("From") or ""))[1].lower()
        subject = str(header.get("Subject") or "").strip()
        reply = str(header.get("In-Reply-To") or "").strip()
    except (ValueError, TypeError, UnicodeError, IndexError):
        return "HEADER_PARSE_UNVERIFIED"
    if sender != "css@novogene-amea.com":
        return "HEADER_SENDER_UNVERIFIED"
    if REPLY.match(subject) or reply:
        return "HEADER_REPLY_OR_FORWARD"
    if not ISSUED.match(subject):
        return "HEADER_SUBJECT_UNVERIFIED"
    return "HEADER_VERIFIED"


def original_mail_header(parts):
    return original_mail_header_state(parts) == "HEADER_VERIFIED"


def valid_epoch(value):
    return (isinstance(value, str) and
            re.fullmatch(r"[1-9][0-9]{0,9}", value) is not None and
            int(value) <= 4294967295)


def resolve_epoch(im):
    """Only exact selected response or mailbox-bound STATUS proves INBOX epoch."""
    _, values = im.response("UIDVALIDITY")
    epochs = set()
    for v in values or []:
        if v is None or v == b"" or v == "":
            continue
        raw = v.decode("ascii", "replace") if isinstance(v, bytes) else v
        match = re.fullmatch(r"(?:UIDVALIDITY\s+)?([0-9]+)", raw.strip(), re.I) if isinstance(raw, str) else None
        if not match or not valid_epoch(match.group(1)):
            raise ValueError("IMAP_EPOCH_UNAVAILABLE")
        epochs.add(match.group(1))
    if len(epochs) == 1:
        return next(iter(epochs))
    if epochs:
        raise ValueError("IMAP_EPOCH_UNAVAILABLE")
    status, values = im.status('"INBOX"', "(UIDVALIDITY)")
    if status != "OK":
        raise ValueError("IMAP_EPOCH_UNAVAILABLE")
    allowed = {"MESSAGES", "RECENT", "UIDNEXT", "UIDVALIDITY",
               "UNSEEN", "HIGHESTMODSEQ", "SIZE", "DELETED"}
    for v in values or []:
        if v is None or v == b"" or v == "":
            continue
        raw = v.decode("ascii", "replace") if isinstance(v, bytes) else v
        match = re.fullmatch(r'(?:INBOX|"INBOX")\s+\(([^()]*)\)\s*', raw, re.I) if isinstance(raw, str) else None
        if not match:
            raise ValueError("IMAP_EPOCH_UNAVAILABLE")
        fields = match.group(1).split()
        attrs = {}
        if not fields or len(fields) % 2:
            raise ValueError("IMAP_EPOCH_UNAVAILABLE")
        for key, value in zip(fields[::2], fields[1::2]):
            key = key.upper()
            if key not in allowed or key in attrs or not re.fullmatch(r"[0-9]+", value):
                raise ValueError("IMAP_EPOCH_UNAVAILABLE")
            attrs[key] = value
        if not valid_epoch(attrs.get("UIDVALIDITY")):
            raise ValueError("IMAP_EPOCH_UNAVAILABLE")
        epochs.add(attrs["UIDVALIDITY"])
    if len(epochs) == 1:
        return next(iter(epochs))
    raise ValueError("IMAP_EPOCH_UNAVAILABLE")


def historical_backfill_search(im, year="2026", max_hits=120000):
    """Reproduce both original QQ Backfill subject searches, readonly.

    The candidate UID sets are kept private in process memory. Search results
    never appear in public artifacts or CI console output.
    """
    if year != "2026":
        raise ValueError("SEARCH_YEAR_NOT_ALLOWED")
    found = set()
    for phrase in ("Invoice Issued", "TAX INVOICE"):
        status, rows = im.uid(
            "SEARCH", None, "SINCE", "01-Jan-2026", "BEFORE", "01-Jan-2027",
            "SUBJECT", '"' + phrase + '"')
        if status != "OK" or not rows or not isinstance(rows[0], bytes):
            raise ValueError("BACKFILL_ORIGINAL_SEARCH_UNAVAILABLE")
        for token in rows[0].split():
            if not token.isdigit():
                raise ValueError("BACKFILL_ORIGINAL_SEARCH_INVALID_UID")
            found.add(token.decode("ascii"))
            if len(found) > max_hits:
                raise ValueError("BACKFILL_ORIGINAL_SEARCH_TOO_BROAD")
    return found


def classify_internaldate_response(status, parts):
    """Only classify fetch encoding; never expose or infer an Invoice issue date."""
    if status != "OK":
        return "FETCH_STATUS_ERROR"
    if not parts:
        return "EMPTY_RESPONSE"
    chunks = []
    for item in parts:
        if isinstance(item, bytes):
            chunks.append(item)
        elif isinstance(item, tuple):
            chunks.extend(v for v in item if isinstance(v, bytes))
    if not chunks:
        return "NO_BYTE_PAYLOAD"
    payload = b" ".join(chunks).decode("ascii", "replace")
    if "INTERNALDATE" not in payload.upper():
        return "DATE_TOKEN_ABSENT"
    match = re.search(
        r'INTERNALDATE\s+"( ?\d{1,2}-[A-Za-z]{3}-\d{4} \d{2}:\d{2}:\d{2} [+-]\d{4})"',
        payload, re.I)
    if not match:
        # Classify only structure, never print or persist private IMAP values.
        if re.search(r'INTERNALDATE\s+NIL\b', payload, re.I):
            return "DATE_NIL"
        if re.search(r'INTERNALDATE\s+\d{1,2}-[A-Za-z]{3}-\d{4}', payload, re.I):
            return "DATE_UNQUOTED"
        # Single-digit days are valid IMAP arrival dates, not errors.
        if re.search(r'INTERNALDATE\s+"\d{2}-[A-Za-z]{3}-\d{4} \d{2}:\d{2}:\d{2} [+-]\d{2}:\d{2}', payload, re.I):
            return "DATE_COLON_TIMEZONE"
        if re.search(r'INTERNALDATE\s+\{\d+\}', payload, re.I):
            return "DATE_IMAP_LITERAL"
        return "DATE_FORMAT_OTHER"
    try:
        dt.datetime.strptime(match.group(1).strip(), "%d-%b-%Y %H:%M:%S %z")
        return "VALID_ARRIVAL_DATE"
    except ValueError:
        return "DATE_INVALID"


def extract_date_metadata(parts):
    """Validate IMAP arrival timestamp only; never treat as Invoice issue date.

    Real Exmail sends one-digit or space-padded day numbers. Reuse the same
    strict parser as the aggregate classifier and never emit raw timestamps.
    """
    return classify_internaldate_response("OK", parts) == "VALID_ARRIVAL_DATE"


def parsed_matches(value, expected):
    if not value or value[5] != "FILENAME_PARSED":
        return False
    inv, h, po, project, amount, state = value
    e = expected
    try:
        positive = int(str(e.get("amount_krw") or "").strip())
    except ValueError:
        return False
    return (norm(inv) == norm(e.get("invoice_number"))
            and norm(h) == norm(e.get("h_project_number"))
            and norm(po) == norm(e.get("po_reference"))
            and norm(project) == norm(e.get("project_id"))
            and amount == positive and amount > 0)


def compare_legacy_uid(im, qq, expected, current_candidates, filenames, parser):
    """Inspect only a known INBOX candidate in current verified epoch.

    A matching current UID does not prove the legacy row's historical epoch.
    Return a fixed label, not the UID, attachment or customer data.
    """
    if norm(qq.get("imap_folder")) != "INBOX":
        return "FOLDER_UNBOUND"
    uid = str(qq.get("imap_uid") or "").strip()
    if not valid_epoch(uid):
        return "UID_INVALID"
    if uid not in current_candidates:
        return "NOT_IN_CURRENT_SEARCH"
    status, payload = im.uid(
        "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO)])")
    if status != "OK":
        return "HEADER_FETCH_UNAVAILABLE"
    header_state = original_mail_header_state(payload)
    if header_state != "HEADER_VERIFIED":
        return header_state
    status, payload = im.uid("FETCH", uid, "(BODYSTRUCTURE)")
    if status != "OK":
        return "MIME_UNAVAILABLE"
    chunks = []
    literals = []
    for item in payload or []:
        if isinstance(item, bytes):
            chunks.append(item)
        elif isinstance(item, tuple):
            chunks.extend(x for x in item if isinstance(x, bytes))
            if len(item)>1 and isinstance(item[1], bytes):
                literals.append(item[1])
    if not chunks:
        return "MIME_UNAVAILABLE"
    groups = chunks + [b"".join(chunks), b" ".join(chunks)]
    if literals:
        groups += [b"".join(literals), b" ".join(literals)]
    for group in groups:
        if any(parsed_matches(parser(name), expected) for name in filenames(group)):
            return "CURRENT_IDENTITY_MATCH"
    return "CURRENT_IDENTITY_UNVERIFIED"


def bound_message_id(im, uid):
    """Require a single explicit UID-bound HEADER literal; never return it to logs."""
    try:
        status, rows = im.uid("FETCH", uid, "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        if status != "OK":
            return "FETCH_UNAVAILABLE", None
        if (not isinstance(rows, (list, tuple)) or len(rows) != 2
            or not isinstance(rows[0], tuple) or len(rows[0]) != 2
            or not all(isinstance(v, bytes) for v in rows[0])
            or rows[1] != b")"):
            return "FRAME_UNVERIFIED", None
        frame, literal = rows[0]
        match = re.fullmatch(rb"[1-9][0-9]* \(UID ([1-9][0-9]*) BODY\[HEADER\.FIELDS \(MESSAGE-ID\)\] \{([0-9]+)\}", frame, re.I)
        if not match or int(match.group(2)) != len(literal):
            return "FRAME_UNVERIFIED", None
        if match.group(1) != uid.encode("ascii"):
            return "UID_MISMATCH", None
        header = BytesParser(policy=default).parsebytes(literal, headersonly=True)
        ids = header.get_all("Message-ID", [])
        if header.defects or len(ids) != 1 or getattr(ids[0], "defects", ()):
            return "MESSAGE_ID_UNVERIFIED", None
        value = str(ids[0]).strip()
        if not re.fullmatch(r"<[^<>\s@]+@[^<>\s@]+>", value, re.ASCII):
            return "MESSAGE_ID_UNVERIFIED", None
        return "BOUND", value
    except (imaplib.IMAP4.error, OSError, ValueError, TypeError, UnicodeError):
        return "FETCH_OR_PARSE_UNVERIFIED", None


RECONSTRUCTION_STATES = (
    "OK", "ROW_CONTAINER", "ROW_COUNT", "SINGLE_FRAME_SIZE",
    "TERMINATOR_TYPE", "TERMINATOR_PREFIX", "LITERAL_TUPLE_SHAPE",
    "CONTINUATION_PREFIX", "FRAME_SIZE", "LITERAL_SIZE",
    "LITERAL_MARKER", "LITERAL_LENGTH_MISMATCH",
    "LITERAL_CONTROL", "LITERAL_NONASCII_UTF8", "LITERAL_NONASCII_OTHER",
    "LITERAL_MIXED_CONTROL_NONASCII",
    "RECONSTRUCTED_SIZE",
)


CONTROL_LAYOUTS = (
    "FOLD_ONLY", "TAB_ONLY", "CRLF_WITHOUT_WSP", "BARE_CR_LF",
    "NUL", "DEL", "OTHER_CONTROL", "MIXED",
)
CONTROL_CONTEXTS = ("NAME_HINT", "FILENAME_HINT", "OTHER_OR_UNKNOWN")


def rejected_control_layout(literal):
    """Classify bounded rejected ASCII bytes; never return or normalize data."""
    if b"\x00" in literal:
        return "NUL" if not any((b < 32 and b != 0) or b == 127 for b in literal) else "MIXED"
    if b"\x7f" in literal:
        return "DEL" if not any(b < 32 for b in literal) else "MIXED"
    if any(b < 32 and b not in (9, 10, 13) for b in literal):
        return "OTHER_CONTROL" if not any(b in (9, 10, 13) for b in literal) else "MIXED"
    # RFC 5322 folding shape is only a hint, not proof of a valid header.
    if re.search(rb"\r\n[ \t]+", literal):
        remainder = re.sub(rb"\r\n[ \t]+", b"", literal)
        return "FOLD_ONLY" if not any(b < 32 for b in remainder) else "MIXED"
    if b"\r\n" in literal:
        remainder = literal.replace(b"\r\n", b"")
        return "CRLF_WITHOUT_WSP" if not any(b < 32 for b in remainder) else "MIXED"
    if b"\r" in literal or b"\n" in literal:
        return "BARE_CR_LF" if b"\t" not in literal else "MIXED"
    return "TAB_ONLY"


def rejected_control_context(frame):
    """Suffix hint only; not parsed MIME parameter identity."""
    match = re.search(rb'(?:^|[ (])"(NAME|FILENAME)" \{[0-9]{1,5}\}$', frame, re.I)
    if not match:
        return "OTHER_OR_UNKNOWN"
    return "NAME_HINT" if match.group(1).upper() == b"NAME" else "FILENAME_HINT"


FOLDED_NAME_MARKER = "__QQ_FOLDED_NAME_CANDIDATE__"
FOLDED_FILENAME_MARKER = "__QQ_FOLDED_FILENAME_CANDIDATE__"


def exact_folded_name(literal, expected):
    """Read-only compatibility check; no substring or arbitrary whitespace removal."""
    if rejected_control_layout(literal) != "FOLD_ONLY":
        return False
    unfolded = literal.replace(b"\r\n", b"")
    if unfolded == expected:
        return True
    # Observed legacy mail may use adjacent RFC 2047 B encoded words.
    # Only complete, bounded ASCII/UTF-8 words with strict Base64 are considered.
    word = rb"=\?(?:UTF-8|US-ASCII)\?B\?([A-Za-z0-9+/]+={0,2})\?="
    if not re.fullmatch(word + rb"(?:[ \t]+" + word + rb")+", unfolded, re.I):
        return False
    try:
        parts = re.findall(word, unfolded, re.I)
        return b"".join(base64.b64decode(part, validate=True) for part in parts) == expected
    except (ValueError, binascii.Error):
        return False


FOLD_COMPARE_STATES = (
    "EXACT_PLAIN", "EXACT_ENCODED", "EXACT_MISMATCH_ENCODED",
    "ENCODED_WORD_OTHER_SHAPE", "FOLD_WHITESPACE_VARIANT",
    "PLAIN_MISMATCH", "NOT_FOLD_ONLY",
)
FOLD_BLOCK_STATES = ("NAME_MISMATCH", "MULTIPLE_CONTROLS", "CONTEXT_UNSUPPORTED")


def folded_comparison_state(literal, expected):
    """Fixed diagnostic only; alternate comparisons do not authorize candidates."""
    if rejected_control_layout(literal) != "FOLD_ONLY":
        return "NOT_FOLD_ONLY"
    unfolded = literal.replace(b"\r\n", b"")
    if unfolded == expected:
        return "EXACT_PLAIN"
    if exact_folded_name(literal, expected):
        return "EXACT_ENCODED"
    word = rb"=\?(?:UTF-8|US-ASCII)\?B\?([A-Za-z0-9+/]+={0,2})\?="
    if re.fullmatch(word + rb"(?:[ \t]+" + word + rb")+", unfolded, re.I):
        return "EXACT_MISMATCH_ENCODED"
    if b"=?" in unfolded or b"?=" in unfolded:
        return "ENCODED_WORD_OTHER_SHAPE"
    if (re.sub(rb"\r\n[ \t]+", b" ", literal) == expected
        or re.sub(rb"\r\n[ \t]+", b"", literal) == expected):
        return "FOLD_WHITESPACE_VARIANT"
    return "PLAIN_MISMATCH"


def reconstruct_bodystructure_with_state(rows, control_diagnostics=None, folded_expected=None, fold_diagnostics=None, allow_folded_pair=False):
    """Return fixed reason and private bytes; preserve the existing strict limits."""
    if not isinstance(rows, (list, tuple)):
        return "ROW_CONTAINER", None
    if not 1 <= len(rows) <= 33:
        return "ROW_COUNT", None
    if len(rows) == 1 and isinstance(rows[0], bytes):
        if folded_expected is not None:
            return "LITERAL_CONTROL", None  # no authenticated folded literal to bind
        return ("OK", rows[0]) if len(rows[0]) <= 65536 else ("SINGLE_FRAME_SIZE", None)
    if not isinstance(rows[-1], bytes):
        return "TERMINATOR_TYPE", None
    if not rows[-1].startswith((b" ", b")")):
        return "TERMINATOR_PREFIX", None
    chunks = []
    total = 0
    folded_count = 0
    for index, item in enumerate(rows[:-1]):
        if (not isinstance(item, tuple) or len(item) != 2
            or not all(isinstance(v, bytes) for v in item)):
            return "LITERAL_TUPLE_SHAPE", None
        frame, literal = item
        if index and not frame.startswith((b" ", b")")):
            return "CONTINUATION_PREFIX", None
        if len(frame) > 65536:
            return "FRAME_SIZE", None
        if not 0 < len(literal) <= 4096:
            return "LITERAL_SIZE", None
        marker = re.search(rb"(?: |\()\{([0-9]{1,5})\}$", frame)
        if not marker:
            return "LITERAL_MARKER", None
        if int(marker.group(1)) != len(literal):
            return "LITERAL_LENGTH_MISMATCH", None
        # Preserve strict printable ASCII only, with grammar-safe escaping.
        has_control = any(byte < 32 or byte == 127 for byte in literal)
        has_nonascii = any(byte > 127 for byte in literal)
        if has_control and has_nonascii:
            return "LITERAL_MIXED_CONTROL_NONASCII", None
        if has_control:
            if control_diagnostics is not None:
                control_diagnostics["layout"] = rejected_control_layout(literal)
                control_diagnostics["context"] = rejected_control_context(frame)
            if folded_expected is None:
                return "LITERAL_CONTROL", None
            if folded_count:
                # Only one additional literal, exactly the folded FILENAME.
                # Its independent value must equal the persisted expectation.
                # The semantic parser must bind both markers to the same part.
                if not (allow_folded_pair and folded_count == 1
                        and rejected_control_context(frame) == "FILENAME_HINT"
                        and rejected_control_layout(literal) == "FOLD_ONLY"
                        and literal.replace(b"\r\n", b"") == folded_expected):
                    if fold_diagnostics is not None:
                        fold_diagnostics["block"] = "MULTIPLE_CONTROLS"
                    return "LITERAL_CONTROL", None
                folded_count += 1
                literal = FOLDED_FILENAME_MARKER.encode("ascii")
            else:
                if rejected_control_context(frame) != "NAME_HINT":
                    if fold_diagnostics is not None:
                        fold_diagnostics["block"] = "CONTEXT_UNSUPPORTED"
                    return "LITERAL_CONTROL", None
                if fold_diagnostics is not None:
                    fold_diagnostics["comparison"] = folded_comparison_state(literal, folded_expected)
                if not exact_folded_name(literal, folded_expected):
                    if fold_diagnostics is not None:
                        fold_diagnostics["block"] = "NAME_MISMATCH"
                    return "LITERAL_CONTROL", None
                folded_count += 1
                literal = FOLDED_NAME_MARKER.encode("ascii")
        if has_nonascii:
            # Classification only: neither valid UTF-8 nor other encodings
            # are accepted by the current strict reconstruction contract.
            try:
                literal.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                return "LITERAL_NONASCII_OTHER", None
            return "LITERAL_NONASCII_UTF8", None
        prefix = frame[:marker.start() + 1]
        quoted = b'"' + literal.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        total += len(prefix) + len(quoted)
        if total > 65536:
            return "RECONSTRUCTED_SIZE", None
        chunks.extend((prefix, quoted))
    if total + len(rows[-1]) > 65536:
        return "RECONSTRUCTED_SIZE", None
    chunks.append(rows[-1])
    reconstructed = b"".join(chunks)
    if folded_expected is not None:
        if (folded_count not in ((1, 2) if allow_folded_pair else (1,))
            or reconstructed.count(FOLDED_NAME_MARKER.encode("ascii")) != 1
            or reconstructed.count(FOLDED_FILENAME_MARKER.encode("ascii")) != folded_count - 1):
            return "LITERAL_CONTROL", None
    return "OK", reconstructed


def reconstruct_bodystructure_rows(rows):
    """Compatibility wrapper; never expose raw response in diagnostics."""
    return reconstruct_bodystructure_with_state(rows)[1]

def bodystructure_envelope(status, rows, folded_expected=None, fold_diagnostics=None, allow_folded_pair=False):
    """Recognize two bounded UID/BODYSTRUCTURE orders; no raw diagnostics."""
    reason, reconstructed = (reconstruct_bodystructure_with_state(
        rows, folded_expected=folded_expected, fold_diagnostics=fold_diagnostics,
        allow_folded_pair=allow_folded_pair)
        if status == "OK" else ("FETCH_STATUS_UNVERIFIED", None))
    if fold_diagnostics is not None:
        fold_diagnostics["reconstruction"] = reason
    if reconstructed is None:
        return "RECONSTRUCTION_UNSUPPORTED", None, None
    leading = re.fullmatch(rb"[1-9][0-9]{0,9} \(UID ([1-9][0-9]{0,9}) BODYSTRUCTURE (\(.*\))\)", reconstructed, re.I)
    if leading:
        return "UID_FIRST", leading.group(1), leading.group(2)
    trailing = re.fullmatch(rb"[1-9][0-9]{0,9} \(BODYSTRUCTURE (\(.*\)) UID ([1-9][0-9]{0,9})\)", reconstructed, re.I)
    if trailing:
        return "UID_LAST", trailing.group(2), trailing.group(1)
    return "FRAME_UNSUPPORTED", None, None


def select_attachment_preflight(status, rows, uid, expected_filename, folded_name_diagnostic=False, fold_diagnostics=None, allow_folded_pair=False, *, return_folded_section=False):
    """Offline narrow BODYSTRUCTURE subset; no FETCH, no write authorization.

    A single UID-bound response may contain bounded printable ASCII literals.
    Reject unsupported extensions, message/rfc822, ambiguous names and
    unknown structures rather than guessing section numbers or sizes.
    """
    if not isinstance(uid, str) or not valid_epoch(uid):
        return "PREFLIGHT_UID_INVALID", None, None
    if (not isinstance(expected_filename, str) or not expected_filename
        or len(expected_filename) > 512 or not expected_filename.isascii()
        or not expected_filename.lower().endswith(".pdf")):
        return "PREFLIGHT_FILENAME_UNVERIFIED", None, None
    if folded_name_diagnostic and (FOLDED_NAME_MARKER in expected_filename or FOLDED_FILENAME_MARKER in expected_filename or any(ord(ch) < 32 or ord(ch) > 126 for ch in expected_filename)):
        return "PREFLIGHT_FILENAME_UNVERIFIED", None, None
    folded_expected = expected_filename.encode("ascii") if folded_name_diagnostic else None
    envelope, observed_uid, raw = bodystructure_envelope(status, rows, folded_expected, fold_diagnostics, allow_folded_pair)
    if fold_diagnostics is not None:
        fold_diagnostics["envelope"] = envelope
    if observed_uid is None or raw is None:
        return "PREFLIGHT_RESPONSE_UNSUPPORTED", None, None
    if observed_uid != uid.encode("ascii"):
        return "PREFLIGHT_UID_MISMATCH", None, None
    # Tokenize only quoted ASCII strings, integers, NIL and parentheses.
    # An IMAP literal marker or unrecognized token is never normalized.
    # Parentheses can be immediately followed by a quoted token.
    token_re = re.compile(rb'\s*(\(|\)|"(?:[^"\\\x00-\x1f\x7f-\xff]|\\["\\])*"|(?:[0-9]{1,10}|NIL)(?=\s|\(|\)|$))', re.I)
    pos = 0
    stack = []
    root = None
    count = 0
    try:
        while pos < len(raw):
            match = token_re.match(raw, pos)
            if not match:
                raise ValueError()
            pos = match.end()
            token = match.group(1)
            count += 1
            if count > 4096:
                raise ValueError()
            if token == b"(":
                if len(stack) >= 16:
                    raise ValueError()
                node = []
                if stack:
                    stack[-1].append(node)
                elif root is not None:
                    raise ValueError()
                else:
                    root = node
                stack.append(node)
            elif token == b")":
                if not stack:
                    raise ValueError()
                stack.pop()
            else:
                if not stack:
                    raise ValueError()
                if token.startswith(b'"'):
                    value = re.sub(rb'\\(["\\])', rb'\1', token[1:-1]).decode("ascii")
                elif token.upper() == b"NIL":
                    value = None
                else:
                    value = int(token)
                stack[-1].append(value)
        if stack or not root:
            raise ValueError()
        def params(value):
            if value is None:
                return {}
            if not isinstance(value, list) or len(value) % 2:
                raise ValueError()
            out = {}
            for key, val in zip(value[::2], value[1::2]):
                if not isinstance(key, str) or not isinstance(val, str):
                    raise ValueError()
                key = key.upper()
                if key in out or "*" in key:
                    raise ValueError()
                out[key] = val
            return out

        matches = []
        folded_matches = []
        paired_matches = []
        def visit(node, path):
            if not isinstance(node, list) or not node or len(path) > 8:
                raise ValueError()
            if isinstance(node[0], list):
                n = 0
                while n < len(node) and isinstance(node[n], list):
                    visit(node[n], path + [n + 1])
                    n += 1
                if n >= len(node) or not isinstance(node[n], str):
                    raise ValueError()
                return
            if len(node) < 7 or not all(isinstance(v, str) for v in (node[0], node[1], node[5])) or type(node[6]) is not int:
                raise ValueError()
            kind, subtype = node[0].upper(), node[1].upper()
            if kind == "MESSAGE" or kind not in ("APPLICATION", "TEXT", "IMAGE", "AUDIO", "VIDEO", "FONT", "MODEL"):
                raise ValueError()
            disposition_index = 9 if kind == "TEXT" else 8
            names = params(node[2])
            disposition = node[disposition_index] if len(node) > disposition_index else None
            disp_name = None
            disp_params = {}
            if disposition is not None:
                if not isinstance(disposition, list) or len(disposition) != 2 or not isinstance(disposition[0], str):
                    raise ValueError()
                disp_name = disposition[0].upper()
                disp_params = params(disposition[1])
            name, filename = names.get("NAME"), disp_params.get("FILENAME")
            folded_name = folded_name_diagnostic and name == FOLDED_NAME_MARKER
            folded_filename = folded_name_diagnostic and filename == FOLDED_FILENAME_MARKER
            if folded_filename:
                if not (allow_folded_pair and folded_name):
                    raise ValueError()
                filename = expected_filename
            if folded_name:
                name = expected_filename
            if expected_filename in (name, filename):
                if (kind, subtype, node[5].upper(), disp_name) != ("APPLICATION", "PDF", "BASE64", "ATTACHMENT") or filename != expected_filename or (name is not None and name != filename):
                    raise ValueError()
                matches.append((".".join(map(str, path or [1])), node[6]))
                if folded_name:
                    folded_matches.append(matches[-1])
                if folded_filename:
                    paired_matches.append(matches[-1])
        visit(root, [])
    except (ValueError, TypeError, UnicodeError):
        return "PREFLIGHT_STRUCTURE_UNVERIFIED", None, None
    if len(matches) != 1 or (folded_name_diagnostic and folded_matches != matches):
        return "PREFLIGHT_PART_NOT_UNIQUE", None, None
    section, octets = matches[0]
    if not 0 < octets <= 4 * 1024 * 1024:
        return "PREFLIGHT_SIZE_UNVERIFIED", None, None
    if folded_name_diagnostic:
        # The fallback never supplies a section to a subsequent FETCH.
        if FOLDED_FILENAME_MARKER.encode("ascii") in raw:
            if paired_matches != matches:
                return "PREFLIGHT_STRUCTURE_UNVERIFIED", None, None
            if return_folded_section:
                # Explicit opt-in caller may verify the MIME header only.
                # The default diagnostic still never releases section coordinates.
                return "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY", section, octets
            return "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY", None, None
        return "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY", None, None
    return "PREFLIGHT_PART_CANDIDATE_ONLY", section, octets


def bound_attachment_literal(status, rows, uid, section, limit):
    """Offline contract for one exact UID/section FETCH literal; no IMAP call."""
    if not isinstance(uid, str) or not valid_epoch(uid):
        return "ATTACHMENT_UID_INVALID", None
    if not isinstance(section, str) or not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[1-9][0-9]{0,3}){0,7}(?:\.MIME)?", section):
        return "ATTACHMENT_SECTION_INVALID", None
    if type(limit) is not int or not 0 < limit <= 4 * 1024 * 1024:
        return "ATTACHMENT_LIMIT_INVALID", None
    if status != "OK":
        return "ATTACHMENT_FETCH_UNAVAILABLE", None
    if (not isinstance(rows, (list, tuple)) or len(rows) != 2
        or not isinstance(rows[0], tuple) or len(rows[0]) != 2
        or not all(isinstance(v, bytes) for v in rows[0])
        or rows[1] != b")"):
        return "ATTACHMENT_FRAME_UNVERIFIED", None
    frame, literal = rows[0]
    if len(literal) > limit or len(frame) > 256:
        return "ATTACHMENT_SIZE_UNVERIFIED", None
    match = re.fullmatch(rb"[1-9][0-9]{0,9} \(UID ([1-9][0-9]{0,9}) BODY\["
                         + re.escape(section.encode("ascii"))
                         + rb"\] \{([0-9]{1,10})\}", frame, re.I)
    if not match or int(match.group(2)) != len(literal):
        return "ATTACHMENT_FRAME_UNVERIFIED", None
    if match.group(1) != uid.encode("ascii"):
        return "ATTACHMENT_UID_MISMATCH", None
    return "ATTACHMENT_LITERAL_BOUND", literal


def classify_attachment_candidate(uid, section, expected_filename, mime_reply, body_reply):
    """Synthetic/offline candidate only; caller must prove epoch and unique part.

    No network, disk, PDF interpretation, or raw output. A caller must
    independently establish the original message and bounded BODYSTRUCTURE
    part size before retrieving these two replies.
    """
    if not isinstance(section, str) or not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[1-9][0-9]{0,3}){0,7}", section):
        return "ATTACHMENT_SECTION_INVALID"
    if (not isinstance(expected_filename, str) or not expected_filename
        or len(expected_filename) > 512 or not expected_filename.lower().endswith(".pdf")):
        return "ATTACHMENT_FILENAME_UNVERIFIED"
    if any(not isinstance(reply, (list, tuple)) or len(reply) != 2
           for reply in (mime_reply, body_reply)):
        return "ATTACHMENT_FRAME_UNVERIFIED"
    state, literal = bound_attachment_literal(*mime_reply, uid, section + ".MIME", 16384)
    if literal is None:
        return state
    try:
        if not literal.endswith(b"\r\n\r\n"):
            return "ATTACHMENT_MIME_UNVERIFIED"
        header = BytesParser(policy=default).parsebytes(literal, headersonly=True)
        if header.defects or header.get_payload() not in ("", None):
            return "ATTACHMENT_MIME_UNVERIFIED"
        for name in ("Content-Type", "Content-Disposition", "Content-Transfer-Encoding"):
            values = header.get_all(name, [])
            if len(values) != 1 or getattr(values[0], "defects", ()):
                return "ATTACHMENT_MIME_UNVERIFIED"
        if (header.get_content_type() != "application/pdf"
            or header.get_content_disposition() != "attachment"
            or str(header["Content-Transfer-Encoding"]).strip().lower() != "base64"):
            return "ATTACHMENT_MIME_UNVERIFIED"
        if header.get_filename() != expected_filename:
            return "ATTACHMENT_FILENAME_MISMATCH"
        state, literal = bound_attachment_literal(*body_reply, uid, section, 4 * 1024 * 1024)
        if literal is None:
            return state
        encoded = re.sub(rb"[ \t\r\n]", b"", literal)
        pdf = base64.b64decode(encoded, validate=True)
        if len(pdf) > 3 * 1024 * 1024 or not re.match(rb"%PDF-[12]\.[0-9](?:\r\n|\r|\n)", pdf):
            return "ATTACHMENT_PDF_SIGNATURE_UNVERIFIED"
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        return "ATTACHMENT_DECODE_UNVERIFIED"
    return "ATTACHMENT_FIELDS_MATCH_CANDIDATE_ONLY"


def compare_conflicting_message_ids(im, qq, extract, current_candidates):
    """Read only current INBOX candidates; matching IDs are not historical proof."""
    if norm(qq.get("imap_folder")) != "INBOX":
        return "FOLDER_UNBOUND"
    old, new = (str(row.get(key) or "").strip()
                for row, key in ((qq, "imap_uid"), (extract, "imap_uid")))
    if not valid_epoch(old) or not valid_epoch(new) or old == new:
        return "UID_UNVERIFIED"
    if old not in current_candidates or new not in current_candidates:
        return "SEARCH_UNBOUND"
    old_state, old_id = bound_message_id(im, old)
    new_state, new_id = bound_message_id(im, new)
    if old_state != "BOUND":
        return "LEGACY_" + old_state
    if new_state != "BOUND":
        return "EXTRACT_" + new_state
    return "CURRENT_MESSAGE_ID_EQUAL" if old_id == new_id else "CURRENT_MESSAGE_ID_DIFFERENT"


PREFLIGHT_DIAGNOSTICS = (
    "PREFLIGHT_FILENAME_UNVERIFIED", "PREFLIGHT_UID_INVALID",
    "PREFLIGHT_RESPONSE_UNSUPPORTED", "PREFLIGHT_UID_MISMATCH",
    "PREFLIGHT_STRUCTURE_UNVERIFIED", "PREFLIGHT_PART_NOT_UNIQUE",
    "PREFLIGHT_SIZE_UNVERIFIED", "PREFLIGHT_PART_CANDIDATE_ONLY",
    "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY", "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY",
)


def folded_stored_filename(filename, expected, parser):
    """Unfold a persisted filename for comparison only; preserve all WSP."""
    if (not isinstance(filename, str) or not filename.isascii()
        or len(filename) > 512 or filename != filename.strip()
        or not filename.lower().endswith(".pdf")
        or rejected_control_layout(filename.encode("ascii")) != "FOLD_ONLY"):
        return None
    normalized = filename.replace("\r\n", "")
    if (not normalized or normalized != normalized.strip()
        or FOLDED_NAME_MARKER in normalized or FOLDED_FILENAME_MARKER in normalized
        or any(ord(ch) < 32 or ord(ch) > 126 for ch in normalized)
        or not parsed_matches(parser(normalized), expected)):
        return None
    return normalized


def attachment_metadata_state(status, rows, uid, expected, parser, fold_diagnostics=None):
    """Bind exact persisted Extract filename to strict UID-bound MIME parameters.

    The legacy scanner emits substring/concatenated filename candidates.
    Their cardinality is not MIME part cardinality. Never choose one by
    order, shorten a stored filename, or promote a parsed substring.
    """
    filename = expected.get("attachment_filename")
    if (not isinstance(filename, str) or not filename
        or len(filename) > 512 or not filename.isascii()
        or filename != filename.strip()
        or not filename.lower().endswith(".pdf")
        or not parsed_matches(parser(filename), expected)):
        return "PREFLIGHT_FILENAME_UNVERIFIED"
    state, _, _ = select_attachment_preflight(status, rows, uid, filename)
    if state == "PREFLIGHT_RESPONSE_UNSUPPORTED":
        normalized = folded_stored_filename(filename, expected, parser)
        if fold_diagnostics is not None:
            fold_diagnostics["stored_expectation"] = (
                "FOLD_UNFOLDED" if normalized is not None else
                "STRICT_OR_UNSUPPORTED")
        candidate, _, _ = select_attachment_preflight(status, rows, uid,
            normalized if normalized is not None else filename,
            folded_name_diagnostic=True, fold_diagnostics=fold_diagnostics,
            allow_folded_pair=normalized is not None)
        if fold_diagnostics is not None:
            fold_diagnostics["result"] = candidate
        if candidate in ("PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY", "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY"):
            return candidate
    return state if state in PREFLIGHT_DIAGNOSTICS else "PREFLIGHT_RESPONSE_UNSUPPORTED"


def probe_folded_mime_header(im, status, rows, uid, expected, parser, *, return_binding=False):
    """Independent UID/section-bound MIME header proof, never PDF body proof.

    The stored folded filename must normalize exactly and match all invoice
    identity fields. Only a unique folded NAME/FILENAME pair on the same
    bounded PDF part permits one read-only MIME header FETCH. No raw data
    escapes this function and a mismatch cannot trigger a body download.
    """
    filename = folded_stored_filename(expected.get("attachment_filename"), expected, parser)
    if filename is None:
        return "MIME_HEADER_EXPECTATION_UNVERIFIED"
    state, section, octets = select_attachment_preflight(
        status, rows, uid, filename, folded_name_diagnostic=True,
        allow_folded_pair=True, return_folded_section=True)
    if (state != "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY" or not section
            or not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[1-9][0-9]{0,3}){0,7}", section)
            or type(octets) is not int or not 0 < octets <= 4 * 1024 * 1024):
        return "MIME_HEADER_SECTION_UNVERIFIED"
    try:
        # Fetch only the selected part's MIME headers, not its PDF content.
        status, reply = im.uid("FETCH", uid, "(UID BODY.PEEK[" + section + ".MIME])")
        state, literal = bound_attachment_literal(status, reply, uid, section + ".MIME", 16384)
        if literal is None:
            return "MIME_HEADER_LITERAL_UNVERIFIED"
        if not literal.endswith(b"\r\n\r\n"):
            return "MIME_HEADER_FORMAT_UNVERIFIED"
        header = BytesParser(policy=default).parsebytes(literal, headersonly=True)
        if header.defects or header.get_payload() not in ("", None):
            return "MIME_HEADER_FORMAT_UNVERIFIED"
        for name in ("Content-Type", "Content-Disposition", "Content-Transfer-Encoding"):
            values = header.get_all(name, [])
            if len(values) != 1 or getattr(values[0], "defects", ()):
                return "MIME_HEADER_FORMAT_UNVERIFIED"
        if (header.get_content_type() != "application/pdf"
                or header.get_content_disposition() != "attachment"
                or str(header["Content-Transfer-Encoding"]).strip().lower() != "base64"):
            return "MIME_HEADER_FORMAT_UNVERIFIED"
        observed = header.get_filename()
        name = header.get_param("name", header="content-type")
        if observed != filename or (name is not None and name != filename):
            return "MIME_HEADER_FILENAME_MISMATCH"
        if not parsed_matches(parser(observed), expected):
            return "MIME_HEADER_IDENTITY_MISMATCH"
        if return_binding is True:
            return ("MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY", section, octets)
        return "MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY"
    except (OSError, imaplib.IMAP4.error, ValueError, TypeError, UnicodeError):
        return "MIME_HEADER_FETCH_OR_PARSE_UNVERIFIED"


# The subprocess returns only these fixed, non-sensitive classifications.
# Fixed categories only. No source text, values, positions or per-invoice output.
PDF_LAYOUT_STATES = frozenset({
    "DOCUMENT_LAYOUT_UNVERIFIED_NO_VISIBLE_TEXT",
    "DOCUMENT_LAYOUT_UNVERIFIED_LOW_TEXT",
    "DOCUMENT_LAYOUT_UNVERIFIED_KOREAN_TAX_TITLE",
    "DOCUMENT_LAYOUT_UNVERIFIED_ENGLISH_TAX_TITLE_VARIANT",
    "DOCUMENT_LAYOUT_UNVERIFIED_OTHER_INVOICE_TITLE",
    "DOCUMENT_LAYOUT_UNVERIFIED_KOREAN_TEXT",
    "DOCUMENT_LAYOUT_UNVERIFIED_EXPECTED_ID_VISIBLE",
    "DOCUMENT_LAYOUT_UNVERIFIED_OTHER_TEXT",
})


def classify_pdf_layout_diagnostic(text, expected_number):
    """Diagnostic only, deliberately never changes a document's HOLD result."""
    import unicodedata
    if not isinstance(text, str) or len(text) > 100000:
        return "DOCUMENT_LAYOUT_UNVERIFIED_OTHER_TEXT"
    normalized = unicodedata.normalize("NFKC", text)
    visible = [ch for ch in normalized if ch.isalnum()]
    if not visible:
        return "DOCUMENT_LAYOUT_UNVERIFIED_NO_VISIBLE_TEXT"
    if len(visible) < 20:
        return "DOCUMENT_LAYOUT_UNVERIFIED_LOW_TEXT"
    # Allow whitespace between title glyphs only for diagnosis; never for proof.
    compact = re.sub(r"\s+", "", normalized).upper()
    if "세금계산서" in compact:
        return "DOCUMENT_LAYOUT_UNVERIFIED_KOREAN_TAX_TITLE"
    if "TAXINVOICE" in compact:
        return "DOCUMENT_LAYOUT_UNVERIFIED_ENGLISH_TAX_TITLE_VARIANT"
    if "INVOICE" in compact:
        return "DOCUMENT_LAYOUT_UNVERIFIED_OTHER_INVOICE_TITLE"
    if re.search(r"[\uac00-\ud7a3]", normalized):
        return "DOCUMENT_LAYOUT_UNVERIFIED_KOREAN_TEXT"
    if (isinstance(expected_number, str) and re.fullmatch(r"[0-9]{10,15}", expected_number)
            and re.search(r"(?<![0-9])" + re.escape(expected_number) + r"(?![0-9])", normalized)):
        return "DOCUMENT_LAYOUT_UNVERIFIED_EXPECTED_ID_VISIBLE"
    return "DOCUMENT_LAYOUT_UNVERIFIED_OTHER_TEXT"


# A closed, finite diagnostic protocol. Each bit describes a predefined
# signal, not a value or a proven association between labels and values.
KOREAN_PDF_SIGNALS = (
    "tax_title", "approval_or_invoice_label", "written_date_label",
    "issued_date_label", "gross_label", "expected_id_token",
    "expected_gross_token", "valid_2026_date_token",
)
KOREAN_PDF_PREFIX = "DOCUMENT_LAYOUT_UNVERIFIED_KOREAN_TEXT"
KOREAN_PDF_MASK_MAX = (1 << len(KOREAN_PDF_SIGNALS)) - 1


def korean_pdf_shape(text, expected_number, expected_amount):
    """Return a fixed bitmask; no source text, actual date or financial value."""
    import unicodedata
    if not isinstance(text, str) or not 0 < len(text) <= 100000:
        return None
    normalized = unicodedata.normalize("NFKC", text)
    compact = re.sub(r"\s+", "", normalized)
    def present(labels):
        return any(label in compact for label in labels)
    valid_date = False
    for match in re.finditer(r"(?<![0-9])2026[ \t]*(?:[-./]|년)[ \t]*([0-9]{1,2})[ \t]*(?:[-./]|월)[ \t]*([0-9]{1,2})(?![0-9])", normalized):
        try:
            dt.date(2026, int(match.group(1)), int(match.group(2)))
            valid_date = True
            break
        except ValueError:
            continue
    id_token = (isinstance(expected_number, str)
                and bool(re.fullmatch(r"[0-9]{10,15}", expected_number))
                and bool(re.search(r"(?<![0-9])" + re.escape(expected_number) + r"(?![0-9])", normalized)))
    gross_token = False
    if type(expected_amount) is int and 0 < expected_amount < 10**15:
        for token in (str(expected_amount), f"{expected_amount:,}"):
            if re.search(r"(?<![0-9,])" + re.escape(token) + r"(?![0-9,])", normalized):
                gross_token = True
                break
    bits = (
        present(("세금계산서",)),
        present(("승인번호", "세금계산서번호", "계산서번호", "청구서번호")),
        present(("작성일자", "작성일", "작성년월일")),
        present(("발행일자", "발행일", "발급일자", "발급일")),
        present(("합계금액", "총합계", "청구금액", "총금액", "공급대가")),
        id_token, gross_token, valid_date,
    )
    return sum(1 << i for i, value in enumerate(bits) if value)


KOREAN_BINDING_STATES = frozenset({
    "LABEL_SCOPE_UNVERIFIED", "LABEL_MISSING", "LABEL_AMBIGUOUS",
    "VALUE_UNBOUND", "ID_MISMATCH", "AMOUNT_MISMATCH",
    "ISSUE_DATE_INVALID", "BOUND_FIELDS_CANDIDATE_ONLY",
})
# Fixed diagnostic vocabulary: no actual text, number, amount or date.
KOREAN_UNBOUND_STATES = frozenset({
    "VALUE_UNBOUND_PREFIX",
    "VALUE_UNBOUND_NEXT_LINE_MISSING",
    "VALUE_UNBOUND_SEPARATOR",
    "VALUE_UNBOUND_EMPTY_OR_LONG",
    "VALUE_UNBOUND_ID_FORMAT",
    "VALUE_UNBOUND_GROSS_FORMAT",
})
KOREAN_PREFIX_STATES = frozenset({
    "VALUE_UNBOUND_PREFIX_PIPE_CANDIDATE",
    "VALUE_UNBOUND_PREFIX_PIPE_HOLD",
    "VALUE_UNBOUND_PREFIX_MULTI_LABEL",
    "VALUE_UNBOUND_PREFIX_OTHER",
})
KOREAN_BINDING_PROTOCOL_STATES = KOREAN_BINDING_STATES | KOREAN_UNBOUND_STATES | KOREAN_PREFIX_STATES
KOREAN_BINDING_LABELS = {
    "id": ("세금계산서번호", "계산서번호", "승인번호", "청구서번호"),
    "gross": ("합계금액", "총합계", "총금액", "공급대가", "청구금액"),
    "date": ("발행일자", "발급일자", "발행일", "발급일"),
}


def classify_korean_label_binding(pages, expected_number, expected_amount, *, detailed=False):
    """Narrow candidate only: unique explicit label and value on one page.

    No title is inferred from the attachment. A written date is not an issue
    date. Neither arbitrary number proximity nor cross-page joins are allowed.
    """
    import unicodedata
    if (not isinstance(pages, list) or not 1 <= len(pages) <= 4
            or any(not isinstance(p, str) for p in pages)
            or sum(map(len, pages)) > 100000
            or not isinstance(expected_number, str)
            or not re.fullmatch(r"[0-9]{10,15}", expected_number)
            or type(expected_amount) is not int or not 0 < expected_amount < 10**15):
        return "LABEL_SCOPE_UNVERIFIED"
    # Only intra-label horizontal whitespace is normalized; no joining lines.
    patterns = {
        key: "(?:" + "|".join("[ \\t]*".join(map(re.escape, label))
                              for label in sorted(labels, key=len, reverse=True)) + ")"
        for key, labels in KOREAN_BINDING_LABELS.items()
    }
    normalized = [unicodedata.normalize("NFKC", p) for p in pages]
    locations = {}
    for key, pattern in patterns.items():
        found = []
        # Count labels document-wide, including unbound occurrences.
        for page_index, page in enumerate(normalized):
            for line_index, line in enumerate(page.splitlines()):
                for match in re.finditer(r"(?<![가-힣])" + pattern + r"(?![가-힣])", line):
                    found.append((page_index, line_index, match.start(), match.end()))
        if not found:
            return "LABEL_MISSING"
        if len(found) != 1:
            return "LABEL_AMBIGUOUS"
        locations[key] = found[0]
    if len({v[0] for v in locations.values()}) != 1:
        return "LABEL_SCOPE_UNVERIFIED"
    def unbound(reason):
        return "VALUE_UNBOUND_" + reason if detailed else "VALUE_UNBOUND"

    values = {}
    for key, (page_index, line_index, start, end) in locations.items():
        lines = normalized[page_index].splitlines()
        line = lines[line_index]
        if line[:start].strip():
            return unbound("PREFIX")
        tail = line[end:]
        # Explicit colon/horizontal whitespace or a stand-alone label
        # followed immediately by a single value line on the same page.
        if tail.strip() in ("", ":"):
            if line_index + 1 >= len(lines):
                return unbound("NEXT_LINE_MISSING")
            value = lines[line_index + 1].strip()
        elif re.match(r"(?:[ \t]*:[ \t]*|[ \t]+)", tail):
            value = re.sub(r"^(?:[ \t]*:[ \t]*|[ \t]+)", "", tail).strip()
        else:
            return unbound("SEPARATOR")
        if not value or len(value) > 64:
            return unbound("EMPTY_OR_LONG")
        values[key] = value
    if not re.fullmatch(r"[0-9]{10,15}", values["id"]):
        return unbound("ID_FORMAT")
    if values["id"] != expected_number:
        return "ID_MISMATCH"
    amount = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:[ \t]*원)?", values["gross"])
    if not amount or len(amount.group(1)) > 24:
        return unbound("GROSS_FORMAT")
    if int(amount.group(1).replace(",", "")) != expected_amount:
        return "AMOUNT_MISMATCH"
    date = re.fullmatch(r"2026([./-])([0-9]{1,2})\1([0-9]{1,2})\.?", values["date"])
    korean = re.fullmatch(r"2026[ \t]*년[ \t]*([0-9]{1,2})[ \t]*월[ \t]*([0-9]{1,2})[ \t]*일", values["date"])
    if not date and not korean:
        return "ISSUE_DATE_INVALID"
    try:
        dt.date(2026, int(date.group(2) if date else korean.group(1)),
                int(date.group(3) if date else korean.group(2)))
    except ValueError:
        return "ISSUE_DATE_INVALID"
    return "BOUND_FIELDS_CANDIDATE_ONLY"


def classify_korean_prefix_boundary(pages, expected_number, expected_amount):
    """Diagnose explicit pipe-delimited fields, never promote the legacy result.

    Require the original unique, same-page label scope, and three complete
    inline label-colon-value segments. No inferred spaces, proximity or
    cross-line joins; the candidate is structural only, not official proof.
    """
    import unicodedata
    baseline = classify_korean_label_binding(
        pages, expected_number, expected_amount, detailed=True)
    if baseline != "VALUE_UNBOUND_PREFIX":
        return baseline
    patterns = {
        key: "(?:" + "|".join("[ \\t]*".join(map(re.escape, label))
                              for label in sorted(labels, key=len, reverse=True)) + ")"
        for key, labels in KOREAN_BINDING_LABELS.items()
    }
    normalized = [unicodedata.normalize("NFKC", page) for page in pages]
    segments = {}
    pipe_prefix = False
    multi_label = False
    valid = True
    for page in normalized:
        for line in page.splitlines():
            found = [(key, m) for key, pattern in patterns.items()
                     for m in re.finditer(r"(?<![가-힣])" + pattern + r"(?![가-힣])", line)]
            multi_label |= len(found) > 1
            for key, m in found:
                prefix = line[:m.start()]
                pipe_prefix |= bool(prefix.strip() and prefix.rstrip().endswith("|"))
                left = line.rfind("|", 0, m.start()) + 1
                right = line.find("|", m.end())
                segment = line[left:right if right >= 0 else len(line)].strip()
                # Only complete inline segments, never let the strict parser
                # consume a following segment as a value.
                match = re.fullmatch(patterns[key] + r"[ \t]*:[ \t]*(\S.{0,63}|\S)", segment)
                if not match or key in segments:
                    valid = False
                else:
                    segments[key] = segment
    if pipe_prefix:
        if valid and set(segments) == set(patterns):
            candidate = classify_korean_label_binding(
                ["\n".join(segments[key] for key in patterns)],
                expected_number, expected_amount)
            if candidate == "BOUND_FIELDS_CANDIDATE_ONLY":
                return "VALUE_UNBOUND_PREFIX_PIPE_CANDIDATE"
        return "VALUE_UNBOUND_PREFIX_PIPE_HOLD"
    if multi_label:
        return "VALUE_UNBOUND_PREFIX_MULTI_LABEL"
    return "VALUE_UNBOUND_PREFIX_OTHER"


KOREAN_LAYOUT_FAILURES = frozenset({
    "LAYOUT_EMPTY_OUTPUT", "LAYOUT_INVALID_TYPE", "LAYOUT_SIZE_LIMIT",
    "LAYOUT_MEMORY_ERROR", "LAYOUT_TYPE_ERROR", "LAYOUT_NOT_IMPLEMENTED",
    "LAYOUT_VALUE_ERROR", "LAYOUT_OTHER_EXCEPTION",
})


def korean_layout_shape(reader, expected_number, expected_amount):
    """Bounded layout-only diagnostics. Never emit text, coordinates or dates."""
    pages, length = [], 0
    try:
        for page in reader.pages:
            value = page.extract_text(extraction_mode="layout")
            if not isinstance(value, str):
                return None, "LAYOUT_INVALID_TYPE"
            length += len(value)
            if length > 100000:
                return None, "LAYOUT_SIZE_LIMIT"
            pages.append(value)
        mask = korean_pdf_shape("\n".join(pages), expected_number, expected_amount)
        return (None, "LAYOUT_EMPTY_OUTPUT") if mask is None else (mask, None)
    except MemoryError:
        return None, "LAYOUT_MEMORY_ERROR"
    except TypeError:
        return None, "LAYOUT_TYPE_ERROR"
    except NotImplementedError:
        return None, "LAYOUT_NOT_IMPLEMENTED"
    except ValueError:
        return None, "LAYOUT_VALUE_ERROR"
    except Exception:
        return None, "LAYOUT_OTHER_EXCEPTION"


def korean_pdf_diagnostic_code(plain, layout, binding=None, layout_failure=None):
    def valid(mask):
        return type(mask) is int and 0 <= mask <= KOREAN_PDF_MASK_MAX
    if not valid(plain):
        return KOREAN_PDF_PREFIX
    code = KOREAN_PDF_PREFIX + ":" + str(plain) + ":" + (str(layout) if valid(layout) else "NA")
    if binding in KOREAN_BINDING_PROTOCOL_STATES:
        code += ":" + binding
    if layout is None and layout_failure in KOREAN_LAYOUT_FAILURES:
        code += ":" + layout_failure
    return code


def decode_korean_pdf_diagnostic(code):
    if not isinstance(code, str) or len(code) > 140:
        return None
    original = code
    layout_failure = None
    if code.rsplit(":", 1)[-1] in KOREAN_LAYOUT_FAILURES:
        code, layout_failure = code.rsplit(":", 1)
    match = re.fullmatch(re.escape(KOREAN_PDF_PREFIX) + r":([0-9]{1,3}):([0-9]{1,3}|NA)(?::([A-Z_]{1,40}))?", code)
    if not match:
        return None
    plain = int(match.group(1))
    layout = None if match.group(2) == "NA" else int(match.group(2))
    if plain > KOREAN_PDF_MASK_MAX or (layout is not None and layout > KOREAN_PDF_MASK_MAX):
        return None
    binding = match.group(3)
    if binding is not None and binding not in KOREAN_BINDING_PROTOCOL_STATES:
        return None
    if original != korean_pdf_diagnostic_code(plain, layout, binding, layout_failure):
        return None
    return plain, layout


def accumulate_korean_pdf_shape(totals, code):
    """Convert private worker protocol to aggregate counters only."""
    pair = decode_korean_pdf_diagnostic(code)
    if pair is None:
        return code
    for mode, mask in zip(("plain", "layout"), pair):
        if mask is None:
            totals["pdf_korean_" + mode + "_unavailable"] += 1
            continue
        totals["pdf_korean_" + mode + "_available"] += 1
        for i, signal in enumerate(KOREAN_PDF_SIGNALS):
            totals["pdf_korean_" + mode + "_" + signal] += int(bool(mask & (1 << i)))
    suffix = code.rsplit(":", 1)[-1]
    if suffix in KOREAN_LAYOUT_FAILURES:
        totals["pdf_korean_" + suffix.lower()] += 1
        suffix = code.rsplit(":", 1)[0].rsplit(":", 1)[-1]
    if suffix in KOREAN_BINDING_PROTOCOL_STATES:
        totals["pdf_korean_binding_" + suffix.lower()] += 1
        if suffix in KOREAN_UNBOUND_STATES or suffix in KOREAN_PREFIX_STATES:
            # Preserve the existing parent counters and all fail-closed semantics.
            totals["pdf_korean_binding_value_unbound"] += 1
        if suffix in KOREAN_PREFIX_STATES:
            totals["pdf_korean_binding_value_unbound_prefix"] += 1
    return KOREAN_PDF_PREFIX


PDF_DOCUMENT_STATES = frozenset({
    "DOCUMENT_TEXT_UNAVAILABLE", "DOCUMENT_EXPECTATION_INVALID",
    "DOCUMENT_LAYOUT_UNVERIFIED", "DOCUMENT_FIELDS_UNVERIFIED",
    "DOCUMENT_ID_MISMATCH", "DOCUMENT_AMOUNT_UNVERIFIED",
    "DOCUMENT_AMOUNT_MISMATCH", "DOCUMENT_DATE_UNVERIFIED",
    "DOCUMENT_DATE_OUTSIDE_SCOPE", "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY",
    "PDF_PARSE_UNVERIFIED", "PDF_PAGE_SCOPE_UNVERIFIED",
    "PDF_ENCRYPTED_UNVERIFIED", "PDF_WORKER_UNAVAILABLE",
}) | PDF_LAYOUT_STATES


def extract_pdf_document_candidate(pdf, expected_number, expected_amount):
    """Worker-only pure classification; never emit PDF text or date."""
    import io
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(pdf), strict=True)
        if reader.is_encrypted:
            return "PDF_ENCRYPTED_UNVERIFIED"
        if not 1 <= len(reader.pages) <= 4:
            return "PDF_PAGE_SCOPE_UNVERIFIED"
        pages = []
        length = 0
        for page in reader.pages:
            value = page.extract_text()
            if not isinstance(value, str):
                return "DOCUMENT_TEXT_UNAVAILABLE"
            length += len(value)
            if length > 100000:
                return "DOCUMENT_TEXT_UNAVAILABLE"
            pages.append(value)
        text = "\n".join(pages)
        result = classify_invoice_document_text(text, expected_number, expected_amount)
        if result == "DOCUMENT_LAYOUT_UNVERIFIED":
            diagnostic = classify_pdf_layout_diagnostic(text, expected_number)
            if diagnostic == KOREAN_PDF_PREFIX:
                plain = korean_pdf_shape(text, expected_number, expected_amount)
                layout, layout_failure = korean_layout_shape(reader, expected_number, expected_amount)
                binding = classify_korean_prefix_boundary(pages, expected_number, expected_amount)
                return korean_pdf_diagnostic_code(plain, layout, binding, layout_failure)
            return diagnostic
        if result == "DOCUMENT_TEXT_UNAVAILABLE" and not text.strip():
            return "DOCUMENT_LAYOUT_UNVERIFIED_NO_VISIBLE_TEXT"
        return result
    except Exception:
        return "PDF_PARSE_UNVERIFIED"


def pdf_worker_main():
    """Isolated Linux worker with bounded memory, CPU and input. No raw output."""
    try:
        import resource
        import logging
        import warnings
        resource.setrlimit(resource.RLIMIT_AS, (384 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        logging.disable(logging.CRITICAL)
        warnings.simplefilter("ignore")
        data = sys.stdin.buffer.read(MAX_PDF_ENCODED_BYTES + 4097)
        if len(data) > MAX_PDF_ENCODED_BYTES + 4096:
            raise ValueError()
        obj = json.loads(data)
        pdf = base64.b64decode(obj["pdf"], validate=True)
        if not 0 < len(pdf) <= MAX_PDF_BYTES:
            raise ValueError()
        result = extract_pdf_document_candidate(pdf, obj["number"], obj["amount"])
    except Exception:
        result = "PDF_WORKER_UNAVAILABLE"
    print(result if result in PDF_DOCUMENT_STATES or decode_korean_pdf_diagnostic(result) is not None else "PDF_WORKER_UNAVAILABLE")
    return 0


def isolated_pdf_candidate(pdf, number, amount):
    """Run parser in a time/memory-limited subprocess; discard private stderr."""
    if (not isinstance(pdf, bytes) or not 0 < len(pdf) <= MAX_PDF_BYTES
            or not re.match(rb"%PDF-[12]\.[0-9](?:\r\n|\r|\n)", pdf)):
        return "PDF_PARSE_UNVERIFIED"
    if not isinstance(number, str) or not re.fullmatch(r"[0-9]{10,15}", number):
        return "DOCUMENT_EXPECTATION_INVALID"
    if type(amount) is not int or not 0 < amount < 10**15:
        return "DOCUMENT_EXPECTATION_INVALID"
    try:
        payload = json.dumps({"pdf": base64.b64encode(pdf).decode("ascii"),
                              "number": number, "amount": amount}).encode("ascii")
        # Do not inherit the parent job's mail/Sheets credentials.
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")
               if key in os.environ}
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--pdf-worker"],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=12, check=False, env=env)
        result = completed.stdout.decode("ascii").strip()
        if completed.returncode == 0 and (result in PDF_DOCUMENT_STATES or decode_korean_pdf_diagnostic(result) is not None):
            return result
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        pass
    return "PDF_WORKER_UNAVAILABLE"


def probe_pdf_document(im, uid, binding, expected):
    """One bounded PEEK, exact advertised size and UID/section/offset only."""
    if not isinstance(binding, tuple) or len(binding) != 3:
        return "PDF_HEADER_BINDING_UNVERIFIED"
    state, section, octets = binding
    if (state != "MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY"
            or not isinstance(uid, str) or not valid_epoch(uid)
            or not isinstance(section, str)
            or not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[1-9][0-9]{0,3}){0,7}", section)
            or type(octets) is not int or not 0 < octets < MAX_PDF_ENCODED_BYTES):
        return "PDF_HEADER_BINDING_UNVERIFIED"
    try:
        number = str(expected.get("invoice_number") or "").strip()
        amount = int(str(expected.get("amount_krw") or "").strip())
        if not re.fullmatch(r"[0-9]{10,15}", number) or not 0 < amount < 10**15:
            return "DOCUMENT_EXPECTATION_INVALID"
        status, rows = im.uid("FETCH", uid, "(UID BODY.PEEK[" + section
                              + "]<0." + str(octets + 1) + ">)")
        if (status != "OK" or not isinstance(rows, (tuple, list)) or len(rows) != 2
                or not isinstance(rows[0], tuple) or len(rows[0]) != 2
                or not all(isinstance(x, bytes) for x in rows[0]) or rows[1] != b")"):
            return "PDF_LITERAL_UNVERIFIED"
        frame, literal = rows[0]
        if len(frame) > 256 or len(literal) != octets:
            return "PDF_LITERAL_SIZE_UNVERIFIED"
        pattern = (rb"[1-9][0-9]{0,9} \(UID " + re.escape(uid.encode("ascii"))
                   + rb" BODY\[" + re.escape(section.encode("ascii"))
                   + rb"\]<0> \{" + str(octets).encode("ascii") + rb"\}")
        if not re.fullmatch(pattern, frame, re.I):
            return "PDF_LITERAL_UNVERIFIED"
        pdf = base64.b64decode(re.sub(rb"[ \t\r\n]", b"", literal), validate=True)
        return isolated_pdf_candidate(pdf, number, amount)
    except (OSError, imaplib.IMAP4.error, ValueError, TypeError, UnicodeError, binascii.Error):
        return "PDF_FETCH_OR_DECODE_UNVERIFIED"


def check_imap(targets, cursor, ingest, imap_factory, filenames, parser, *, mime_header_probe=False, pdf_document_probe=False):
    """Use readonly EXAMINE and metadata-only FETCH; fail closed on missing UID epoch."""
    totals = Counter()
    # Stable zero-valued diagnostics make audit output and test assertions
    # independent of whether a particular failure category occurred.
    for label in ("original_mime_verified",
                  "historical_single_chunk_parser_would_match",
                  "fragmented_mime_legacy_parser_gap",
                  "blank_month_qq_extract_uid_conflict",
                  "imap_arrival_metadata_available",
                  "imap_arrival_metadata_unavailable",
                  "original_invoice_issue_date_proved",
                  "non_official_or_missing_header",
                  "mime_filename_or_identity_mismatch",
                  "cursor_inconsistent",
                  "ingest_metadata_missing",
                  "ingest_uid_or_epoch_conflict",
                  "mime_filename_missing",
                  "mime_fetch_unavailable"):
        totals[label] = 0
    totals["blank_month_metadata_preflight_attempted"] = 0
    totals["mime_header_probe_enabled"] = int(mime_header_probe is True)
    totals["mime_header_probe_attempted"] = 0
    totals["mime_header_exact_match_candidate_only"] = 0
    totals["mime_header_probe_unverified"] = 0
    totals["mime_header_probe_scope_blocked"] = 0
    blank_count = sum(t["category"] == "BLANK_ISSUED_MONTH" for t in targets)
    totals["pdf_document_probe_enabled"] = int(pdf_document_probe is True)
    totals["pdf_document_probe_attempted"] = 0
    totals["pdf_document_fields_match_candidate_only"] = 0
    totals["pdf_document_probe_unverified"] = 0
    for state in sorted(PDF_LAYOUT_STATES):
        totals["pdf_result_" + state.lower()] = 0
    totals["pdf_result_document_layout_unverified"] = 0
    for binding in sorted(KOREAN_BINDING_PROTOCOL_STATES):
        totals["pdf_korean_binding_" + binding.lower()] = 0
    for reason in sorted(KOREAN_LAYOUT_FAILURES):
        totals["pdf_korean_" + reason.lower()] = 0
    for mode in ("plain", "layout"):
        for signal in ("available", "unavailable") + KOREAN_PDF_SIGNALS:
            totals["pdf_korean_" + mode + "_" + signal] = 0
    pdf_allowed = pdf_document_probe is True and mime_header_probe is True and blank_count <= MAX_PDF_PROBES
    totals["pdf_document_probe_scope_blocked"] = int(pdf_document_probe is True and not pdf_allowed)
    probe_allowed = mime_header_probe is True and blank_count <= MAX_MIME_HEADER_PROBES
    if mime_header_probe is True and not probe_allowed:
        totals["mime_header_probe_scope_blocked"] = 1
    for reason in RECONSTRUCTION_STATES:
        totals["blank_month_metadata_reconstruction_" + reason.lower()] = 0
    for layout in CONTROL_LAYOUTS:
        totals["blank_month_control_layout_" + layout.lower()] = 0
    for context in CONTROL_CONTEXTS:
        totals["blank_month_control_context_" + context.lower()] = 0
    for shape in ("RECONSTRUCTION_UNSUPPORTED", "FRAME_UNSUPPORTED", "UID_FIRST", "UID_LAST"):
        totals["blank_month_metadata_envelope_" + shape.lower()] = 0
    for state in PREFLIGHT_DIAGNOSTICS:
        totals["blank_month_metadata_" + state.lower()] = 0
    fold_states = {
        "stored_expectation": ("FOLD_UNFOLDED", "STRICT_OR_UNSUPPORTED"),
        "comparison": FOLD_COMPARE_STATES,
        "block": FOLD_BLOCK_STATES,
        "reconstruction": RECONSTRUCTION_STATES + ("FETCH_STATUS_UNVERIFIED",),
        "envelope": ("RECONSTRUCTION_UNSUPPORTED", "FRAME_UNSUPPORTED", "UID_FIRST", "UID_LAST"),
        "result": PREFLIGHT_DIAGNOSTICS,
    }
    for stage, states in fold_states.items():
        for state in states:
            totals["blank_month_fold_fallback_" + stage + "_" + state.lower()] = 0
    totals.update({x["category"]: 0 for x in targets})
    totals["targeted"] = len(targets)
    # Per-source key remains in memory; only counts enter report/artifacts.
    replay_evidence = {
        t["number"]: {"search_matched": False, "ingest_present": False,
                      "ingest_epoch_matched": False, "header_verified": False,
                      "mime_verified": False}
        for t in targets if t["category"] == "PRE_CURSOR_MISSING"
    }
    if not targets:
        raise ValueError("NO_TARGETS_CHECK_SOURCE_FRESHNESS")
    with imap_factory("imap.exmail.qq.com", 993, timeout=60) as im:
        im.login(os.environ["CSS_QQ_MAIL_ADDRESS"], os.environ["CSS_QQ_MAIL_AUTH_CODE"])
        status, _ = im.select("INBOX", readonly=True)
        if status != "OK":
            raise ValueError("IMAP_READONLY_SELECT_FAILED")
        if resolve_epoch(im) != str(cursor["uidvalidity"]):
            raise ValueError("IMAP_UIDVALIDITY_CHANGED")
        # Search uses the *original production criteria*; it is independent
        # from targeted MIME FETCH. This identifies search-filter vs
        # parser/cursor problems without advancing any persistent checkpoint.
        legacy_candidates = historical_backfill_search(im)
        totals["historical_search_verified"] = 1
        for target in targets:
            category = target["category"]
            totals[category] += 1
            uid_for_search = str(target["extract"].get("imap_uid", "")).strip()
            marker = ("search_matched_" if uid_for_search in legacy_candidates
                      else "search_absent_") + category.lower()
            totals[marker] += 1
            if category == "PRE_CURSOR_MISSING":
                replay_evidence[target["number"]]["search_matched"] = (
                    uid_for_search in legacy_candidates)
            if category == "INCONSISTENT_CURSOR":
                totals["cursor_inconsistent"] += 1
                continue
            e = target["extract"]
            origin = ingest.get(norm(e.get("ingest_key")))
            if not origin:
                totals["ingest_metadata_missing"] += 1
                continue
            if category == "PRE_CURSOR_MISSING":
                replay_evidence[target["number"]]["ingest_present"] = True
            # Reconcile the two separate capture processes before IMAP fetch.
            if (norm(origin.get("folder")) != "INBOX"
                or str(origin.get("uidvalidity")) != str(cursor["uidvalidity"])
                or str(origin.get("imap_uid")) != str(e.get("imap_uid"))):
                totals["ingest_uid_or_epoch_conflict"] += 1
                continue
            if category == "PRE_CURSOR_MISSING":
                replay_evidence[target["number"]]["ingest_epoch_matched"] = True
            uid = str(e.get("imap_uid"))
            if not uid.isdigit() or int(uid) <= 0:
                totals["invalid_source_uid"] += 1
                continue
            status, payload = im.uid(
                "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO)])")
            if status != "OK" or not original_mail_header(payload):
                totals["non_official_or_missing_header"] += 1
                continue
            totals["official_header_verified"] += 1
            if category == "PRE_CURSOR_MISSING":
                replay_evidence[target["number"]]["header_verified"] = True
            status, payload = im.uid("FETCH", uid, "(BODYSTRUCTURE)")
            if status != "OK":
                totals["mime_fetch_unavailable"] += 1
                continue
            chunks = []
            for item in payload or []:
                if isinstance(item, bytes):
                    chunks.append(item)
                elif isinstance(item, tuple):
                    chunks.extend(x for x in item if isinstance(x, bytes))
            if not chunks:
                totals["mime_filename_missing"] += 1
                continue
            # Old incremental backfill checked each chunk separately.
            # The original issued proof reassembled fragmented MIME filenames.
            old_names = [name for part in chunks for name in filenames(part)]
            # IMAP tuple[0] may contain FETCH framing bytes between the actual
            # literal tuple[1] fragments. Joining all bytes can corrupt a
            # filename; first reassemble only literal payloads.
            literal_parts = [item[1] for item in payload or []
                             if isinstance(item, tuple) and len(item) > 1
                             and isinstance(item[1], bytes)]
            joined_names = filenames(b"".join(literal_parts)) if literal_parts else []
            joined_names += filenames(b" ".join(literal_parts)) if literal_parts else []
            joined_names += filenames(b"".join(chunks))
            joined_names += filenames(b" ".join(chunks))
            matching_old = any(parsed_matches(parser(n), e) for n in old_names)
            matching_joined = any(parsed_matches(parser(n), e) for n in joined_names)
            if not (matching_old or matching_joined):
                totals["mime_filename_or_identity_mismatch"] += 1
                continue
            totals["original_mime_verified"] += 1
            if category == "PRE_CURSOR_MISSING":
                replay_evidence[target["number"]]["mime_verified"] = True
            if matching_old:
                totals["historical_single_chunk_parser_would_match"] += 1
            elif matching_joined:
                totals["fragmented_mime_legacy_parser_gap"] += 1
            if category == "BLANK_ISSUED_MONTH":
                # Diagnostic only: reuse the existing BODYSTRUCTURE reply, not
                # an attachment FETCH. Never authorize a date or a write.
                totals["blank_month_metadata_preflight_attempted"] += 1
                control = {}
                reason, _ = reconstruct_bodystructure_with_state(payload, control)
                totals["blank_month_metadata_reconstruction_" + reason.lower()] += 1
                if reason == "LITERAL_CONTROL":
                    totals["blank_month_control_layout_" + control["layout"].lower()] += 1
                    totals["blank_month_control_context_" + control["context"].lower()] += 1
                shape, _, _ = bodystructure_envelope(status, payload)
                totals["blank_month_metadata_envelope_" + shape.lower()] += 1
                fold = {}
                state = attachment_metadata_state(
                    status, payload, uid, e, parser, fold)
                totals["blank_month_metadata_" + state.lower()] += 1
                for stage, value in fold.items():
                    if stage in fold_states and value in fold_states[stage]:
                        totals["blank_month_fold_fallback_" + stage + "_" + value.lower()] += 1
                q = target["qq"]
                if probe_allowed:
                    totals["mime_header_probe_attempted"] += 1
                    binding = probe_folded_mime_header(im, status, payload, uid, e, parser, return_binding=pdf_allowed)
                    header_state = binding[0] if isinstance(binding, tuple) else binding
                    totals[header_state.lower()] += 1
                    if pdf_allowed and isinstance(binding, tuple):
                        totals["pdf_document_probe_attempted"] += 1
                        document_state = probe_pdf_document(im, uid, binding, e)
                        document_state = accumulate_korean_pdf_shape(totals, document_state)
                        totals["pdf_result_" + document_state.lower()] += 1
                        if document_state in PDF_LAYOUT_STATES:
                            totals["pdf_result_document_layout_unverified"] += 1
                        if document_state == "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY":
                            totals["pdf_document_fields_match_candidate_only"] += 1
                        else:
                            totals["pdf_document_probe_unverified"] += 1
                    if header_state != "MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY":
                        totals["mime_header_probe_unverified"] += 1
                if norm(q.get("imap_uid")) != norm(e.get("imap_uid")):
                    totals["blank_month_qq_extract_uid_conflict"] += 1
                    comparison = compare_legacy_uid(im, q, e, legacy_candidates, filenames, parser)
                    totals["legacy_uid_comparison_" + comparison.lower()] += 1
                    id_comparison = compare_conflicting_message_ids(im, q, e, legacy_candidates)
                    totals["legacy_uid_message_id_" + id_comparison.lower()] += 1
                status, date_data = im.uid("FETCH", uid, "(INTERNALDATE)")
                date_state = classify_internaldate_response(status, date_data)
                totals["internaldate_" + date_state.lower()] += 1
                if date_state == "VALID_ARRIVAL_DATE":
                    totals["imap_arrival_metadata_available"] += 1
                else:
                    totals["imap_arrival_metadata_unavailable"] += 1
                # Mail arrival time is *not* an official invoice issue date.
                totals["original_invoice_issue_date_proved"] += 0
        # Re-EXAMINE after evidence collection; repeated observation is not
        # an atomic snapshot or authorization to write.
        status, _ = im.select("INBOX", readonly=True)
        if status != "OK":
            raise ValueError("IMAP_FINAL_READONLY_SELECT_FAILED")
        if resolve_epoch(im) != str(cursor["uidvalidity"]):
            raise ValueError("IMAP_UIDVALIDITY_CHANGED")
        totals["final_epoch_revalidated"] = 1
        im.logout()
    totals.update(summarize_replay(targets, replay_evidence))
    totals["business_writes"] = 0
    totals["qq_cursor_writes"] = 0
    totals["approved_canonical_promotions"] = 0
    return dict(sorted(totals.items()))


def main():
    # Explicitly read-only Sheets token; never import the Backfill writer module.
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    from qq_invoice_parity_audit import load_rows
    from invoice_provenance_triage import source_relevant_keys, load_ingest_subset
    from tax_invoice_extract import bodystructure_filenames, extract
    from qq_invoice_parity_audit import SHEET as DEFAULT_SHEET

    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["CKD_DRIVE_SA_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    session = AuthorizedSession(creds)
    qq = load_rows(session, "QQ 2026 Invoice Backfill", 10000)
    css = load_rows(session, "CSS Tax Invoice List", 2000)
    extracts = load_rows(session, "CSS Tax Invoice Extract", 2000)
    cursor = load_rows(session, "QQ Backfill Cursor", 100)
    audit = load_rows(session, "QQ Backfill Audit", 100)
    targets, checkpoint, scan = pick_targets(qq, css, extracts, cursor, audit)
    needed = source_relevant_keys(qq, css, extracts)
    ingest = load_ingest_subset(session, DEFAULT_SHEET, needed)
    report = check_imap(
        targets, checkpoint, ingest, imaplib.IMAP4_SSL,
        bodystructure_filenames, extract,
        mime_header_probe=os.getenv("QQ_MIME_HEADER_PROBE", "") == "true",
        pdf_document_probe=os.getenv("QQ_PDF_DOCUMENT_PROBE", "") == "true")
    # Second live readback after original IMAP verification. This detects
    # intervening changes but DOES NOT provide atomic compare-and-swap.
    after = {
        "qq": load_rows(session, "QQ 2026 Invoice Backfill", 10000),
        "css": load_rows(session, "CSS Tax Invoice List", 2000),
        "extract": load_rows(session, "CSS Tax Invoice Extract", 2000),
        "cursor": load_rows(session, "QQ Backfill Cursor", 100),
        "audit": load_rows(session, "QQ Backfill Audit", 100),
    }
    before = {"qq": qq, "css": css, "extract": extracts,
              "cursor": cursor, "audit": audit}
    report.update(prewrite_readback(before, after, targets))
    # Contract-only approval inventory, no user approvals are inferred or
    # created by Actions. The source keys/amounts remain private in memory.
    precursor = [t for t in targets if t["category"] == "PRE_CURSOR_MISSING"]
    verified_all = (
        report["replay_source_proved_hold"] == len(precursor)
        and report["replay_prewrite_stable_readback_count"] == len(precursor)
        and report["replay_prewrite_snapshot_changed"] == 0)
    approval_cases = [
        {"invoice_number":t["number"],
         "amount_krw":str(t["extract"].get("amount_krw") or ""),
         "imap_folder":"INBOX",
         "imap_uid":str(t["extract"].get("imap_uid") or ""),
         "uidvalidity":str(checkpoint.get("uidvalidity") or ""),
         "evidence":str(t["extract"].get("validation_status") or "")}
        for t in precursor]
    if approval_cases:
        report.update(plan_cases(
            approval_cases, {}, before, after,
            {t["number"]:verified_all for t in precursor},
            dt.datetime.now(dt.timezone.utc)))
    from qq_cursor_checkpoint_policy import assess_writer_cursor_order
    # Static read-only scan. NO Backfill writer import or execution.
    writer = Path(__file__).with_name("qq_historical_invoice_backfill.py")
    report.update(assess_writer_cursor_order(writer.read_text(encoding="utf-8")))
    report["status"] = "HOLD"  # read-only evidence cannot authorize payment posting
    report["target_count"] = len(targets)
    report["target_limit"] = MAX_TARGETS
    report["scan_at"] = scan.isoformat()
    report["verified_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return report


if __name__ == "__main__":
    if sys.argv[1:] == ["--pdf-worker"]:
        sys.exit(pdf_worker_main())
    try:
        output = main()
        result = 2  # Known unlinked source data remains HOLD until approval.
    except Exception as err:
        output = {
            "status": "SOURCE_UNAVAILABLE" if isinstance(err, (OSError, KeyError, imaplib.IMAP4.error)) else "BLOCK",
            "error_code": str(err) if isinstance(err, ValueError) and
                          str(err) in {
                              "IMAP_UIDVALIDITY_CHANGED", "IMAP_EPOCH_UNAVAILABLE",
                              "IMAP_FINAL_READONLY_SELECT_FAILED",
                              "INGEST_EVIDENCE_MISSING", "QQ_CURSOR_OR_AUDIT_NOT_UNIQUE",
                              "QQ_SCAN_NOT_COMPLETE", "TARGET_SCOPE_TOO_LARGE"
                          } else type(err).__name__,
            "business_writes": 0,
            "qq_cursor_writes": 0,
        }
        if isinstance(err, TargetScopeTooLarge):
            output["target_count"] = err.count
            output["target_limit"] = MAX_TARGETS
        result = 2
    # All fields in output are safe aggregate counters / timestamps / status.
    target = os.getenv("QQ_TARGETED_PROOF_SUMMARY_PATH", "").strip()
    if target:
        Path(target).write_text(json.dumps(output, sort_keys=True) + "\n", encoding="utf-8")
    print("QQ_TARGETED_BACKFILL_PROOF " + json.dumps(output, sort_keys=True))
    sys.exit(result)
