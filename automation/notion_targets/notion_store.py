"""Notion candidate/target store (후보 · 근거 · 프로젝트 databases).

Shared by target_mail_status.py (GitHub Actions) and push_candidates.py (local).
Standard library only. Never logs record contents.

Record shape: {"record_id": id, "fields": {"열 이름": value}}
  text=str, number=int/float, select=str, multi_select=[str], date=epoch ms,
  checkbox=bool, url=str, relation=[page id]
"""
import json, re, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone


T_CAND, T_EVID, T_PROJ = "후보 Candidates", "근거 Evidence", "프로젝트 Projects"
SERVICES = ["Olink", "NGS", "LC-MS", "기타"]
STATES = ["후보", "Target", "연락함", "회신함", "고객", "제외"]
ACTIVE_STATES = ["Target", "연락함", "회신함", "고객"]   # 메일 앱이 Target으로 보는 상태
MAIL_STATUS = {"first_inquiry": "최초 문의", "never_sent": "보낸 적 없음", "sent": "보낸 적 있음", "reply_needed": "답장 필요",
               "stale_received": "오래된 수신"}
SOURCE_TYPES = ["논문", "프로젝트 결과", "학회", "웹", "기타"]
FOUND_BY = ["Claude", "수동"]
VERIFY_STATES = ["검증 대기", "검증 완료", "보류", "제외"]   # 소속·이메일 확인 여부
PRIORITIES = ["A+", "A", "B", "C"]


class StoreError(RuntimeError):
    pass


def text_of(v):
    """셀 값을 문자열로 (텍스트 세그먼트, URL, 선택 등)."""
    if v is None:
        return ""
    if isinstance(v, (str, int, float)):
        return str(v)
    if isinstance(v, list):
        if v and all(isinstance(x, dict) and "text" in x for x in v):  # 텍스트 세그먼트
            return "".join(str(x.get("text") or "") for x in v)
        return ", ".join(text_of(x) for x in v)
    if isinstance(v, dict):
        for k in ("text", "link", "email", "name"):
            if v.get(k):
                return str(v[k])
    return str(v)


def link_ids(v):
    """연결 필드 값에서 record_id 목록 추출."""
    if not v:
        return []
    if isinstance(v, dict):
        return list(v.get("link_record_ids") or v.get("record_ids") or [])
    ids = []
    for x in v:
        if isinstance(x, str):
            ids.append(x)
        elif isinstance(x, dict):
            ids += x.get("record_ids") or x.get("link_record_ids") or ([x["record_id"]] if x.get("record_id") else []) \
                or ([x["id"]] if x.get("id") else [])
    return ids


def ms(dt):
    return int(dt.timestamp() * 1000) if dt else None


def from_ms(v):
    try:
        return datetime.fromtimestamp(int(v) / 1000).strftime("%Y-%m-%d %H:%M") if v else None
    except (TypeError, ValueError):
        return None


class TableBackend:
    name = "?"

    # ----- 하위 클래스가 구현
    def tables(self, refresh=False): raise NotImplementedError
    def records(self, table_name): raise NotImplementedError
    def create(self, table_name, rows): raise NotImplementedError      # → [{"record_id", "fields"}]
    def update(self, table_name, updates): raise NotImplementedError   # updates: [(record_id, fields)]
    def setup(self, log=print): raise NotImplementedError

    def url_value(self, link, text=None):
        return link

    def tid(self, name):
        t = self.tables().get(name)
        if not t:
            raise StoreError(f"'{name}' 표가 없습니다. target_mail_status.py --setup 을 먼저 실행하세요.")
        return t

    # ----- candidates
    @staticmethod
    def cand_view(rec):
        f = rec.get("fields") or {}
        sv = f.get("서비스") or []
        return {
            "id": rec["record_id"],
            "email": text_of(f.get("이메일")).strip().lower(),
            "name": text_of(f.get("이름")), "org": text_of(f.get("기관")), "country": text_of(f.get("국가")),
            "region": text_of(f.get("지역")), "verify": text_of(f.get("검증 상태")),
            "priority": text_of(f.get("우선순위")),
            "memo": text_of(f.get("메모")), "owner": text_of(f.get("담당자")),
            "services": sv if isinstance(sv, list) else [sv],
            "state": text_of(f.get("상태")) or "후보",
            "unsub": bool(f.get("수신거부")),
            "evidence_count": len(link_ids(f.get("근거"))),
            "added": from_ms(f.get("발견일")),
        }

    def candidates(self):
        return [c for c in (self.cand_view(r) for r in self.records(T_CAND)) if c["email"]]

    # ----- upsert (Claude가 찾은 후보 넣기)
    def upsert(self, payload, log=print):
        """payload = {"project": {...}?, "candidates": [{email, name, org, country, services, memo, state?,
                       evidence: [{summary, source_type, link, services, date, project?}]}]}"""
        now = ms(datetime.now())
        projects = {text_of((r.get("fields") or {}).get("프로젝트명")).strip(): r["record_id"] for r in self.records(T_PROJ)}

        def project_id(p):
            if not p:
                return None
            if isinstance(p, str):
                p = {"name": p}
            name = p["name"].strip()
            if name not in projects:
                f = {"프로젝트명": name}
                if p.get("services"): f["서비스"] = p["services"]
                if p.get("summary"): f["결과 요약"] = p["summary"]
                if p.get("link"): f["링크"] = self.url_value(p["link"], p.get("link_text"))
                projects[name] = self.create(T_PROJ, [f])[0]["record_id"]
                log(f"프로젝트 추가: {name}")
            return projects[name]

        default_pid = project_id(payload.get("project"))

        by_email = {}
        for r in self.records(T_CAND):
            e = text_of((r.get("fields") or {}).get("이메일")).strip().lower()
            if e:
                by_email[e] = r
        new_rows, new_keys, ups = [], [], []
        stats = {"new": 0, "merged": 0, "evidence": 0, "skipped": 0}
        for c in payload.get("candidates") or []:
            e = (c.get("email") or "").strip().lower()
            if not re.fullmatch(r"([^@\s]+)?@[^@\s]+\.[A-Za-z]{2,}", e):  # 이메일 또는 @도메인
                stats["skipped"] += 1
                continue
            if e in by_email:
                old = by_email[e].get("fields") or {}
                f = {}
                svc = old.get("서비스") or []
                svc = svc if isinstance(svc, list) else [svc]
                merged = list(dict.fromkeys(svc + (c.get("services") or [])))
                if merged != svc:
                    f["서비스"] = merged
                for key, col in (("name", "이름"), ("org", "기관"), ("country", "국가"), ("region", "지역"),
                                 ("verify", "검증 상태"), ("priority", "우선순위")):
                    if c.get(key) and not text_of(old.get(col)):
                        f[col] = c[key]
                if f:
                    ups.append((by_email[e]["record_id"], f))
                stats["merged"] += 1
            elif e not in new_keys:
                f = {"이메일": e, "상태": c.get("state") or "후보", "발견일": now}
                for key, col in (("name", "이름"), ("org", "기관"), ("country", "국가"), ("memo", "메모"), ("owner", "담당자"),
                                 ("region", "지역"), ("verify", "검증 상태"), ("priority", "우선순위")):
                    if c.get(key):
                        f[col] = c[key]
                if c.get("services"):
                    f["서비스"] = c["services"]
                new_rows.append(f); new_keys.append(e)
                stats["new"] += 1
        if ups:
            self.update(T_CAND, ups)
        for rec in self.create(T_CAND, new_rows) if new_rows else []:
            by_email[text_of(rec["fields"].get("이메일")).strip().lower()] = rec

        # 근거 (같은 후보 + 같은 링크/요약은 중복 생성 안 함)
        seen = set()
        for r in self.records(T_EVID):
            f = r.get("fields") or {}
            key = text_of(f.get("링크")) or text_of(f.get("요약"))
            for cid in link_ids(f.get("후보")):
                seen.add((cid, key))
        ev_rows = []
        for c in payload.get("candidates") or []:
            e = (c.get("email") or "").strip().lower()
            if e not in by_email:
                continue
            cid = by_email[e]["record_id"]
            for ev in c.get("evidence") or []:
                key = ev.get("link") or ev.get("summary") or ""
                if not key or (cid, key) in seen:
                    continue
                seen.add((cid, key))
                f = {"요약": ev.get("summary") or key, "후보": [cid],
                     "출처 유형": ev.get("source_type") or "기타", "찾은 방법": ev.get("found_by") or "Claude"}
                pid = project_id(ev.get("project")) or default_pid
                if pid:
                    f["프로젝트"] = [pid]
                svc = ev.get("services") or c.get("services")
                if svc:
                    f["서비스"] = svc
                if ev.get("link"):
                    f["링크"] = self.url_value(ev["link"], ev.get("link_text"))
                if ev.get("date"):
                    try:
                        f["날짜"] = ms(datetime.fromisoformat(ev["date"]))
                    except ValueError:
                        pass
                ev_rows.append(f)
        if ev_rows:
            self.create(T_EVID, ev_rows)
        stats["evidence"] = len(ev_rows)
        return stats


# ======================================================================= Notion



API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
DATA_SOURCE_VERSION = "2025-09-03"   # GET /databases/{id} → data_sources[].id
VIEWS_VERSION = "2026-12-01"         # /v1/views (보기 API)

# 타입: title, rich_text, number, select, multi_select, date, checkbox, url, relation
SCHEMA = {
    T_CAND: [
        ("이메일", "title", None), ("이름", "rich_text", None), ("기관", "rich_text", None),
        ("국가", "rich_text", None), ("지역", "rich_text", None), ("서비스", "multi_select", SERVICES),
        ("상태", "select", STATES), ("검증 상태", "select", VERIFY_STATES), ("우선순위", "select", PRIORITIES),
        ("담당자", "rich_text", None), ("발견일", "date", None), ("메모", "rich_text", None),
        ("수신거부", "checkbox", None), ("메일 상태", "select", list(MAIL_STATUS.values())),
        ("보낸 횟수", "number", None), ("받은 횟수", "number", None),
        ("마지막 발송", "date", None), ("마지막 수신", "date", None),
        ("미회신 건수", "number", None), ("미회신 최장 대기(일)", "number", None), ("미회신 최근 제목", "rich_text", None),
        ("미회신 최근 대기(일)", "number", None),
        ("메일 갱신 시각", "date", None),
        # 사람이 체크: 답장 안 해도 됨. 새 메일이 오거나 미회신이 0이 되면 자동 해제 (target_logic.skip_cleared)
        ("답장 스킵", "checkbox", None),
        # 메일 원장에서 이 주소와 AMEA 번호로 주고받은 프로젝트 (target_mail_status.py)
        ("고객 프로젝트", "relation", (T_PROJ, "고객 연락처")),
        # 메일 원장에서 이 주소와 주고받은 생산 번호(H 프로젝트·SAM) 수와 그런 메일의 첫 날짜
        ("프로젝트 번호 수", "number", None), ("첫 프로젝트 메일", "date", None),
        # 읽기 전용 수식: 마지막 발송 뒤 지난 날 수 (보낸 적 없으면 빈칸). 매일 저절로 바뀌므로 쓰기 없음
        ("마지막 연락 후(일)", "formula", 'dateBetween(now(), prop("마지막 발송"), "days")'),
    ],
    T_PROJ: [
        ("프로젝트명", "title", None), ("서비스", "multi_select", SERVICES),
        ("결과 요약", "rich_text", None), ("링크", "url", None), ("날짜", "date", None),
        # Feishu Project Progress Board 에서 가져오는 열 (feishu_projects.py)
        ("AMEA", "rich_text", None), ("기관", "rich_text", None), ("고객", "rich_text", None),
        ("서비스 상세", "rich_text", None), ("진행 단계", "rich_text", None), ("진행률", "number", None),
        ("SIF Approved", "checkbox", None), ("Feishu 갱신 시각", "date", None),
    ],
    T_EVID: [
        ("요약", "title", None),
        ("후보", "relation", (T_CAND, "근거")),      # (대상 DB, 대상 DB 쪽에 생길 역방향 속성 이름)
        ("프로젝트", "relation", (T_PROJ, "근거")),
        ("서비스", "multi_select", SERVICES), ("출처 유형", "select", SOURCE_TYPES),
        ("링크", "url", None), ("찾은 방법", "select", FOUND_BY), ("날짜", "date", None),
    ],
}
# 역방향 연결 속성(근거)은 읽기만 하므로 타입표에 따로 둠
BACK_PROPS = {T_CAND: {"근거": "relation"}, T_PROJ: {"근거": "relation", "고객 연락처": "relation"}}


def _state_in(states):
    return {"or": [{"property": "상태", "select": {"equals": s}} for s in states]}


def _service_targets(svc):
    return {"and": [{"property": "서비스", "multi_select": {"contains": svc}}, _state_in(ACTIVE_STATES)]}


def _priority_never_sent(prios):
    return {"and": [{"or": [{"property": "우선순위", "select": {"equals": p}} for p in prios]},
                    {"property": "메일 상태", "select": {"equals": MAIL_STATUS["never_sent"]}},
                    {"property": "상태", "select": {"does_not_equal": "제외"}}]}


# 보기(View): (이름, 필터, 정렬). 같은 이름의 보기가 이미 있으면 건드리지 않음.
VIEWS = {
    T_CAND: [
        ("검토할 후보", {"property": "상태", "select": {"equals": "후보"}},
         [{"property": "발견일", "direction": "descending"}]),
        ("검증 대기", {"and": [{"property": "상태", "select": {"equals": "후보"}},
                               {"property": "검증 상태", "select": {"equals": "검증 대기"}}]},
         [{"property": "지역", "direction": "ascending"}]),
        ("Olink Target", _service_targets("Olink"), [{"property": "마지막 발송", "direction": "ascending"}]),
        ("NGS Target", _service_targets("NGS"), [{"property": "마지막 발송", "direction": "ascending"}]),
        ("LC-MS Target", _service_targets("LC-MS"), [{"property": "마지막 발송", "direction": "ascending"}]),
        ("아직 안 보낸 Target", {"and": [{"property": "메일 상태", "select": {"equals": MAIL_STATUS["never_sent"]}},
                                     _state_in(ACTIVE_STATES)]},
         [{"property": "발견일", "direction": "ascending"}]),
        ("최초 문의", {"property": "메일 상태", "select": {"equals": MAIL_STATUS["first_inquiry"]}},
         [{"property": "마지막 수신", "direction": "descending"}]),
        ("답장 필요", {"property": "메일 상태", "select": {"equals": MAIL_STATUS["reply_needed"]}},
         [{"property": "마지막 수신", "direction": "descending"}]),
        ("미회신 있음", {"property": "미회신 건수", "number": {"greater_than": 0}},
         [{"property": "미회신 최장 대기(일)", "direction": "descending"}]),
        ("우선순위 A · 보낸 적 없음", _priority_never_sent(["A+", "A"]), [{"property": "기관", "direction": "ascending"}]),
        ("우선순위 B · 보낸 적 없음", _priority_never_sent(["B"]), [{"property": "기관", "direction": "ascending"}]),
        ("연락 오래된 순", {"and": [{"property": "마지막 발송", "date": {"is_not_empty": True}},
                                    {"property": "상태", "select": {"does_not_equal": "제외"}}]},
         [{"property": "마지막 발송", "direction": "ascending"}]),
        ("우선순위 A · 연락 이력 있음", {"and": [
            {"or": [{"property": "우선순위", "select": {"equals": p}} for p in ("A+", "A")]},
            {"property": "메일 상태", "select": {"does_not_equal": MAIL_STATUS["never_sent"]}},
            {"property": "메일 상태", "select": {"is_not_empty": True}}]},
         [{"property": "마지막 발송", "direction": "descending"}]),
    ],
    T_PROJ: [
        ("SIF Approved", {"property": "SIF Approved", "checkbox": {"equals": True}},
         [{"property": "Feishu 갱신 시각", "direction": "descending"}]),
    ] + [
        (f"{svc} 프로젝트", {"property": "서비스", "multi_select": {"contains": svc}},
         [{"property": "Feishu 갱신 시각", "direction": "descending"}]) for svc in ("Olink", "NGS", "LC-MS")
    ],
}


def norm_id(s):
    """Notion URL/ID → 32자리 hex id."""
    path = re.split(r"[?#]", s or "")[0]
    # 'Page-0123…' — the title may end in hex letters, so take the LAST 32 hex chars of the run
    m = re.findall(r"[0-9a-fA-F]{32,}", path.replace("-", ""))
    if not m:
        raise StoreError("NOTION_PARENT_PAGE 에서 페이지 ID를 찾지 못했습니다. 페이지 URL을 그대로 넣어 주세요.")
    return m[-1][-32:].lower()


_HEX_ID = re.compile(r"[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}")


def _ms_to_iso(v):
    return datetime.fromtimestamp(int(v) / 1000, tz=timezone.utc).astimezone().isoformat(timespec="minutes")


def _iso_to_ms(s):
    try:
        return ms(datetime.fromisoformat(s.replace("Z", "+00:00")))
    except (ValueError, AttributeError):
        return None


def _rt(text):
    text = str(text or "")
    return [{"type": "text", "text": {"content": text[i:i + 2000]}} for i in range(0, min(len(text), 20000), 2000)]


class Notion(TableBackend):
    name = "Notion"

    def __init__(self, token, parent_page):
        if not token:
            raise StoreError("NOTION_TOKEN 이 필요합니다.")
        self.token, self.parent = token, norm_id(parent_page)
        self._tables, self._last = None, 0.0
        self.types = {t: {n: ty for n, ty, _ in spec} | BACK_PROPS.get(t, {}) for t, spec in SCHEMA.items()}

    # ---------- HTTP (초당 3회 제한에 맞춰 간격 유지)
    def _req(self, method, path, body=None, version=NOTION_VERSION, **params):
        # An upstream timeout can hide a successful create. Re-read by identity on
        # the next sync instead of retrying a non-idempotent POST in this run.
        creating = method == "POST" and path in ("/pages", "/databases", "/views")
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        for attempt in range(5):
            wait = 0.35 - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            r = urllib.request.Request(API + path + (f"?{q}" if q else ""),
                                       data=json.dumps(body).encode() if body is not None else None, method=method)
            r.add_header("Authorization", f"Bearer {self.token}")
            r.add_header("Notion-Version", version)
            r.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(r, timeout=30) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                raw = e.read().decode(errors="replace")
                if (e.code == 429 or (not creating and e.code in (502, 503))) and attempt < 4:
                    time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt)); continue
                try:
                    j = json.loads(raw)
                except Exception:
                    j = {"message": raw[:200]}
                hint = ""
                if e.code in (401, 403, 404):
                    hint = " — 토큰이 맞는지, 부모 페이지 ⋯ > 연결(Connections)에 통합을 추가했는지 확인하세요."
                msg = _HEX_ID.sub("<id>", f"Notion 오류 {e.code} ({path}): {j.get('message')}")  # 공개 로그에 ID 남기지 않음
                raise StoreError(msg + hint)
            except urllib.error.URLError:
                if not creating and attempt < 4:
                    time.sleep(2 ** attempt); continue
                raise

    # ---------- 값 변환
    def _to_prop(self, ty, v):
        if ty == "title":
            return {"title": _rt(v)}
        if ty == "rich_text":
            return {"rich_text": _rt(v)}
        if ty == "number":
            return {"number": v}
        if ty == "select":
            return {"select": {"name": str(v)} if v else None}
        if ty == "multi_select":
            return {"multi_select": [{"name": str(x)} for x in (v or [])]}
        if ty == "date":
            return {"date": {"start": _ms_to_iso(v)} if v else None}
        if ty == "checkbox":
            return {"checkbox": bool(v)}
        if ty == "url":
            return {"url": (v.get("link") if isinstance(v, dict) else v) or None}
        if ty == "relation":
            return {"relation": [{"id": x} for x in (v or [])]}
        if ty == "formula":
            raise StoreError("수식 열은 쓸 수 없습니다")
        raise StoreError(f"지원하지 않는 속성 타입: {ty}")

    @staticmethod
    def _from_prop(p):
        ty = p.get("type")
        v = p.get(ty)
        if ty in ("title", "rich_text"):
            return "".join(x.get("plain_text", "") for x in v or [])
        if ty == "select":
            return (v or {}).get("name", "")
        if ty == "multi_select":
            return [x["name"] for x in v or []]
        if ty == "date":
            return _iso_to_ms((v or {}).get("start"))
        if ty == "relation":
            return [x["id"] for x in v or []]
        if ty == "formula":
            return (v or {}).get((v or {}).get("type"))
        return v  # number, checkbox, url

    def _props(self, table_name, fields):
        types = self.types[table_name]
        out = {}
        for k, v in fields.items():
            if k not in types:
                raise StoreError(f"'{table_name}'에 '{k}' 속성이 없습니다.")
            out[k] = self._to_prop(types[k], v)
        return out

    # ---------- databases
    def _children_dbs(self):
        dbs, cur = {}, None
        while True:
            j = self._req("GET", f"/blocks/{self.parent}/children", page_size=100, start_cursor=cur)
            for b in j.get("results", []):
                if b.get("type") == "child_database":
                    dbs[b["child_database"]["title"]] = b["id"]
            if not j.get("has_more"):
                return dbs
            cur = j.get("next_cursor")

    def tables(self, refresh=False):
        if self._tables is None or refresh:
            self._tables = self._children_dbs()
        return self._tables

    def _prop_schema(self, ty, opt):
        if ty in ("select", "multi_select"):
            return {ty: {"options": [{"name": o} for o in opt]}}
        if ty == "number":
            return {"number": {"format": "number"}}
        if ty == "relation":
            return {"relation": {"database_id": self.tid(opt[0]), "type": "dual_property", "dual_property": {}}}
        if ty == "formula":
            return {"formula": {"expression": opt}}
        return {ty: {}}

    def setup(self, log=print):
        """부모 페이지 아래에 DB 3개 생성. 이미 있는 DB·속성은 건너뜀 (여러 번 실행해도 안전)."""
        for name in (T_PROJ, T_CAND, T_EVID):  # 연결 대상 DB가 먼저
            spec = SCHEMA[name]
            if name not in self.tables(refresh=True):
                props = {n: self._prop_schema(ty, opt) for n, ty, opt in spec}
                self._req("POST", "/databases", {
                    "parent": {"type": "page_id", "page_id": self.parent},
                    "title": [{"type": "text", "text": {"content": name}}],
                    "is_inline": False, "properties": props})
                log(f"DB 생성: {name}")
                self.tables(refresh=True)
            else:
                have = self._req("GET", f"/databases/{self.tid(name)}")["properties"]
                missing = {n: self._prop_schema(ty, opt) for n, ty, opt in spec if n not in have and ty != "title"}
                if missing:
                    self._req("PATCH", f"/databases/{self.tid(name)}", {"properties": missing})
                    log(f"  속성 추가: {name}: {', '.join(missing)}")
                else:
                    log(f"DB 있음: {name}")
        # 연결의 역방향 속성 이름을 맞춤 (Notion이 'Related to …' 로 자동 생성)
        for source, target, back in [(T_EVID, T_CAND, "근거"), (T_EVID, T_PROJ, "근거"),
                                     (T_CAND, T_PROJ, "고객 연락처")]:
            src = self.tid(source).replace("-", "")
            props = self._req("GET", f"/databases/{self.tid(target)}")["properties"]
            if back in props:
                continue
            known = set(BACK_PROPS.get(target, {})) | {n for n, _, _ in SCHEMA[target]}
            for pname, p in props.items():
                if (p.get("type") == "relation" and pname not in known
                        and (p["relation"].get("database_id") or "").replace("-", "") == src):
                    self._req("PATCH", f"/databases/{self.tid(target)}", {"properties": {pname: {"name": back}}})
                    log(f"  역방향 연결 이름 변경: {target}.{pname} → {back}")
                    break
        self.setup_views(log)
        return self.tables(refresh=True)

    # ---------- views (보기). 실패해도 메일 상태 갱신은 계속되도록 기록만 남김
    def _views(self, db):
        out, cur = [], None
        while True:
            j = self._req("GET", "/views", version=VIEWS_VERSION, database_id=db, page_size=100, start_cursor=cur)
            out += [v["id"] for v in j.get("results", [])]
            if not j.get("has_more"):
                return out
            cur = j.get("next_cursor")

    def setup_views(self, log=print):
        for table, specs in VIEWS.items():
            try:
                db = self.tid(table)
                sources = self._req("GET", f"/databases/{db}", version=DATA_SOURCE_VERSION).get("data_sources") or []
                if not sources:
                    raise StoreError("data source 를 찾지 못했습니다")
                ds = sources[0]["id"]
                have = {self._req("GET", f"/views/{v}", version=VIEWS_VERSION).get("name") for v in self._views(db)}
                for name, flt, sorts in specs:
                    if name in have:
                        continue
                    body = {"database_id": db, "data_source_id": ds, "name": name, "type": "table", "filter": flt}
                    if sorts:
                        body["sorts"] = sorts
                    self._req("POST", "/views", body, version=VIEWS_VERSION)
                    log(f"  뷰 생성: {table} / {name}")
            except StoreError as e:
                log(f"  뷰 건너뜀: {table}: {e}")

    # ---------- records
    def records(self, table_name):
        out, cur = [], None
        while True:
            body = {"page_size": 100}
            if cur:
                body["start_cursor"] = cur
            j = self._req("POST", f"/databases/{self.tid(table_name)}/query", body)
            for pg in j.get("results", []):
                if pg.get("archived") or pg.get("in_trash"):
                    continue
                out.append({"record_id": pg["id"],
                            "fields": {k: self._from_prop(p) for k, p in (pg.get("properties") or {}).items()}})
            if not j.get("has_more"):
                return out
            cur = j.get("next_cursor")

    def create(self, table_name, rows):
        out = []
        for f in rows:
            j = self._req("POST", "/pages", {"parent": {"database_id": self.tid(table_name)},
                                             "properties": self._props(table_name, f)})
            out.append({"record_id": j["id"], "fields": dict(f)})
        return out

    def update(self, table_name, updates):
        for rid, f in updates:
            if f:
                self._req("PATCH", f"/pages/{rid}", {"properties": self._props(table_name, f)})
