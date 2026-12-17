"""Private 1,000-character previews. No writes to the raw cache or mailbox."""
import email
import imaplib
import os
from email import policy
from collections import Counter

import incremental_sync as src
import web_body_sync as web
import unanswered_auto as ua

TAB = "미회신 메일 보기"
HEAD = ["수신 시각", "보낸 사람", "메일 제목", "메일 본문  ·  최대 1,000자", "Mail UID"]
LIMIT = 1000
PREFIX = 524288


def preview(text):
    text = web.normalize_body(text).strip()
    return text if len(text) <= LIMIT else text[:LIMIT - 1].rstrip() + "…"


def partial_body(raw, meta):
    if not web.verified_oversize_header(raw, meta):
        return ""
    msg = email.message_from_bytes(raw[:PREFIX], policy=policy.default)
    def parts(p):
        if p.get_content_disposition() == "attachment" or p.get_filename():
            return
        if p.get_content_maintype() == "multipart":
            for child in p.iter_parts():
                yield from parts(child)
        elif p.get_content_type() in ("text/plain", "text/html"):
            yield p
    for part in sorted(parts(msg), key=lambda p: p.get_content_type() != "text/plain"):
        text = preview(web.body_text(part))
        if text:
            return text
    return ""


def recover(session, pending):
    ingest = src.api(session, "GET", web.url(src.BOOK, "'CSS Git Ingest'!A1:R100000"))["values"]
    if ingest[0] != src.COLS:
        raise RuntimeError("ingest schema changed")
    found = {}
    with imaplib.IMAP4_SSL("imap.exmail.qq.com", 993, timeout=45) as im:
        im.login(os.environ["CSS_QQ_MAIL_ADDRESS"], os.environ["CSS_QQ_MAIL_AUTH_CODE"])
        if im.select("INBOX", readonly=True)[0] != "OK":
            raise RuntimeError("inbox unavailable")
        validity = im.response("UIDVALIDITY")[1][0].decode()
        if not validity.isdigit():
            raise RuntimeError("missing validity")
        for meta in ingest[1:]:
            uid = web.candidate_key(meta)
            if uid not in pending or web.value(meta, 4) != validity:
                continue
            num = web.value(meta, 2)
            if (web.value(meta, 0) != pending[uid][2] or
                    web.value(meta, 0) != web.value(meta, 3)+"|"+validity+"|"+num):
                continue
            status, data = im.uid("FETCH", num, f"(BODY.PEEK[]<0.{PREFIX}>)")
            chunks = [p[1] for p in data or [] if isinstance(p, tuple) and isinstance(p[1], bytes)]
            if status == "OK" and len(chunks) == 1:
                text = partial_body(chunks[0][:PREFIX], meta)
                if text:
                    found[uid] = text
    return found


def run():
    session = src.authorize()
    def read(span):
        return src.api(session, "GET", web.url(web.SFDC, span))["values"]
    base = "https://sheets.googleapis.com/v4/spreadsheets/" + web.SFDC
    tabs = src.api(session, "GET", base+"?fields=sheets.properties(sheetId,title)")["sheets"]
    if not any(t["properties"] == {"sheetId": 126171000, "title": TAB} for t in tabs):
        raise RuntimeError("preview destination mismatch")
    rows = ua.table(session, ua.OUTPUT, "U", 1600)
    wanted = {r["uid"].strip().lower() for r in rows if not ua.truth(r.get("exclude"))}
    if not wanted or len(rows) >= 1599:
        raise RuntimeError("invalid mail snapshot")
    old = read(f"'{TAB}'!A1:E10000")
    if old[0] != HEAD or any(len(r) != 5 for r in old[1:]):
        raise RuntimeError("invalid preview schema")
    known = {r[4] for r in old[1:]}
    if len(known) != len(old)-1:
        raise RuntimeError("duplicate preview key")
    cache = read("'CSS Mail Inbox Raw'!A1:J10000")
    if cache[0] != web.HEADERS:
        raise RuntimeError("invalid source schema")
    keys = Counter(web.value(r, 0) for r in cache[1:])
    source = {r[0]:r for r in cache[1:] if len(r)>=9 and r[0] in wanted-known
              and keys[r[0]] == 1 and r[0].startswith("inbox:")}
    pending = {k:r for k,r in source.items() if not web.value(r,9)}
    recovered = recover(session, pending) if pending else {}
    fresh = []
    for uid,r in reversed(list(source.items())):
        text = preview(web.value(r,9) or recovered.get(uid,""))
        if text:
            fresh.append([r[3], r[4], r[8], text, uid])
    if len(old)+len(fresh)>10000:
        raise RuntimeError("preview capacity")
    if fresh:
        if read(f"'{TAB}'!E1:E10000") != [[r[4]] for r in old]:
            raise RuntimeError("preview rows changed")
        src.api(session,"POST",web.url(web.SFDC,f"'{TAB}'!A:E") +
                ":append?valueInputOption=RAW&insertDataOption=OVERWRITE",json={"values":fresh})
        if read(f"'{TAB}'!A{len(old)+1}:E{len(old)+len(fresh)}") != fresh:
            raise RuntimeError("preview readback mismatch")
    print(f"PREVIEW_PASS active={len(wanted)} created={len(fresh)} recovered={len(recovered)} "
          f"missing={len(wanted-known)-len(fresh)} max_chars={max([len(r[3]) for r in fresh] or [0])}")


if __name__ == "__main__":
    try:
        run()
    except Exception as exc:
        print("PREVIEW_FAILURE", type(exc).__name__)
        raise SystemExit(1) from None
