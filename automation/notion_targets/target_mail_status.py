#!/usr/bin/env python3
"""Notion 후보/Target DB ← QQ mail ledger: per-target mail status and unanswered summary.

Reads (never writes) the private Google Sheet maintained by css_mail:
  - 'Canonical Mail Ledger'   sent/received headers  → 보낸 적 있음 / 답장 필요, counts, last dates
                                (답장 필요 = their last mail within 30 days, older → 오래된 수신)
  - 'Unanswered Emails Auto'  advisory unanswered    → 미회신 건수 / 최장 대기 / 최근 제목
Writes only the mail columns (and, unless disabled, the 상태 step-up) of the Notion
'후보 Candidates' database, and only for rows whose values changed.

Never sends mail or touches IMAP. Logs aggregate counts only (this repository is public).

Env:
  NOTION_TOKEN, NOTION_PARENT_PAGE    required (otherwise the run is skipped, exit 0)
  GCP_SERVICE_ACCOUNT_JSON            Sheets read access (same as css_mail)
  CSS_QQ_MAIL_ADDRESS                 own address, excluded from matching (optional)
  NOTION_TARGET_DELEGATES             comma list of colleague addresses whose CC'd customer mail counts as ours
                                      (default: tl.DEFAULT_DELEGATES, same as unanswered_auto.py)
  NOTION_TARGET_AUTO_STATE            'false' to disable Target→연락함→회신함 (default true)
Args: --dry-run (compute, write nothing)   --setup (create/verify Notion databases only)
"""
import collections
import datetime as dt
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "css_mail"))

import target_logic as tl  # noqa: E402
from notion_store import T_CAND, T_PROJ, Notion, StoreError  # noqa: E402


def env_list(name):
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


def main(argv):
    dry, setup_only = "--dry-run" in argv, "--setup" in argv
    if not (os.environ.get("NOTION_TOKEN") and os.environ.get("NOTION_PARENT_PAGE")):
        print("NOTION_TARGET_STATUS_SKIPPED reason=NOTION_TOKEN/NOTION_PARENT_PAGE not configured")
        return 0
    notion = Notion(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"])
    created = []
    notion.setup(log=lambda msg: created.append(msg))  # idempotent; adds missing columns
    print(f"NOTION_SCHEMA_OK changes={sum(1 for m in created if '생성' in m or '추가' in m or '변경' in m)}")
    print(f"NOTION_VIEWS created={sum('뷰 생성' in m for m in created)} skipped={sum('뷰 건너뜀' in m for m in created)}")
    for m in created:
        if "뷰 건너뜀" in m:
            print("NOTION_VIEWS_SKIPPED " + m.strip())
    if setup_only:
        return 0

    import canonical_mail_reader as canonical  # needs google-auth (css_mail)
    import incremental_sync as src
    import unanswered_auto as ua

    session = src.authorize()
    messages = tl.ledger_messages(canonical.read_canonical_rows(session), env_list("NOTION_TARGET_DELEGATES") or tl.DEFAULT_DELEGATES)
    if not messages:
        raise RuntimeError("LEDGER_EMPTY; Notion left unchanged")
    own = tl.addresses(os.environ.get("CSS_QQ_MAIL_ADDRESS", ""))
    index = tl.MailIndex(messages, own)
    customers = tl.ProjectIndex(messages, own)
    project_ids = {}
    for rec in notion.records(T_PROJ):
        amea = str((rec.get("fields") or {}).get("AMEA") or "").strip().upper()
        if amea:
            project_ids[amea] = rec["record_id"]
    try:
        unanswered_rows = ua.table(session, ua.OUTPUT, "U", 1600)
        unanswered = tl.unanswered_index(unanswered_rows)
    except Exception as e:  # tab missing/unreadable: keep previous unanswered values in Notion
        print(f"UNANSWERED_READ_SKIPPED reason={type(e).__name__}")
        unanswered_rows, unanswered = None, None

    import notion_store
    # Validate the snapshot before it can reset candidate counts or owner skips.
    if unanswered_rows is None and type(notion) is notion_store.Notion:
        raise StoreError("unanswered source unavailable")
    readback_error = None
    # One row per unanswered mail, any sender (real Notion only; offline tests use a fake).
    if unanswered_rows is not None and type(notion) is notion_store.Notion:
        import unanswered_mail
        try:
            unanswered_mail.attach_body_cells(session, src, unanswered_rows)
        except Exception as exc:
            # A temporary cache failure must not stop mail sync or erase existing links.
            print(f"MAIL_BODY_LINKS_SKIPPED reason={type(exc).__name__}")
        try:
            unanswered_mail.sync(os.environ["NOTION_TOKEN"], os.environ["NOTION_PARENT_PAGE"], unanswered_rows, dry=dry)
        except unanswered_mail.ReadbackMismatch as exc:
            readback_error = exc  # valid snapshot, still refresh the separate candidate table

    auto_state = os.environ.get("NOTION_TARGET_AUTO_STATE", "true").strip().lower() != "false"
    now = tl.to_ms(dt.datetime.now(dt.timezone.utc))
    updates, stats, moves = [], collections.Counter(), collections.Counter()
    tracked, inquiries = set(), set()
    for rec in notion.records(T_CAND):
        f = rec.get("fields") or {}
        target = tl.normalize_target(f.get("이메일"))
        state = str(f.get("상태") or "후보")
        if not target or state == "제외":
            stats["skipped"] += 1
            continue
        tracked.add(target)
        mail = index.status(target)
        if mail["status"] == "first_inquiry":
            inquiries.add(rec["record_id"])
        want = tl.desired_fields(state, mail, unanswered.get(target) if unanswered is not None else None, auto_state)
        if unanswered is None:
            for k in ("미회신 건수", "미회신 최장 대기(일)", "미회신 최근 제목", "미회신 최근 대기(일)"):
                want.pop(k)
        found = customers.projects(target, project_ids) if not target.startswith("@") else set()
        orders = customers.order_summary(target) if not target.startswith("@") else (0, None)
        if found:
            stats["linked"] += 1
        if orders[0]:
            stats["ordered"] += 1
        want.update(tl.customer_fields(want.get("상태", state), f.get("고객 프로젝트"), found, auto_state, orders))
        if want.get("상태") == state:
            want.pop("상태")
        if not f.get("지역") and (region := tl.region_of(f.get("기관"))):
            want["지역"] = region  # only fills blanks; a typed region is never replaced
            stats["region_filled"] += 1
        if tl.skip_cleared(f, want):
            want["답장 스킵"] = False
            stats["skip_cleared"] += 1
        diff = tl.changes(f, want)
        stats[mail["status"]] += 1
        if unanswered is not None and want["미회신 건수"]:
            stats["with_unanswered"] += 1
        if "상태" in diff:
            moves[f"{state}->{diff['상태']}"] += 1
        if diff:
            diff["메일 갱신 시각"] = now
            updates.append((rec["record_id"], diff))
    if unanswered_rows is not None:
        # Count each source row once even when an address and domain both match.
        matched = sum(not tracked.isdisjoint(tl.unanswered_index([r])) for r in unanswered_rows)
        print(f"NOTION_MAIL_COVERAGE source={len(unanswered_rows)} matched={matched} unmatched={len(unanswered_rows)-matched}")
    if not dry:
        notion.update(T_CAND, updates)
        if stats["first_inquiry"]:
            actual = {r["record_id"] for r in notion.records(T_CAND)
                      if r["fields"].get("메일 상태") == tl.MAIL_STATUS["first_inquiry"]}
            if not inquiries.issubset(actual):
                raise StoreError("first inquiry verification failed")
            print(f"FIRST_INQUIRY_VERIFIED rows={len(inquiries)}")
    if readback_error:
        raise readback_error
    print("NOTION_TARGET_STATUS_" + ("DRY_RUN" if dry else "PASS"),
          f"messages={len(messages)} rows_changed={len(updates)}",
          " ".join(f"{k}={v}" for k, v in sorted(stats.items())),
          ("state_moves=" + ",".join(f"{k}:{v}" for k, v in sorted(moves.items()))) if moves else "state_moves=0")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (StoreError, RuntimeError) as e:
        reason = str(e) if str(e).startswith("unanswered ") else type(e).__name__
        print("NOTION_TARGET_STATUS_FAILED " + reason, file=sys.stderr)
        sys.exit(1)
    except Exception as e:  # public logs: no traceback, it can quote mail data
        print(f"NOTION_TARGET_STATUS_FAILED {type(e).__name__}", file=sys.stderr)
        sys.exit(1)
