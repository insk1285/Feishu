# Notion Target mail status

Keeps a Notion candidate/Target list up to date with the QQ (Tencent Exmail) mail history that
`automation/css_mail` already collects. No new mail credentials: it reads the private Google Sheet
written by `css-mail-readonly.yml`.

```
QQ Exmail ──css-mail-readonly.yml──▶ Sheet: Canonical Mail Ledger, Unanswered Emails Auto
                                              │ (read only)
                     notion-target-mail-status.yml (after each successful mail sync)
                                              ▼
                      Notion: 후보 Candidates ← 근거 Evidence → 프로젝트 Projects
```

## Notion databases (created automatically under one parent page)

- **후보 Candidates**: one row per email address or `@domain`.
  - Edited by people (or `push_candidates.py`): 서비스 (Olink / NGS / LC-MS / 기타), 상태 (후보 → Target → 연락함 → 회신함 → 고객 / 제외), 이름, 기관, 담당자, 메모, 수신거부.
  - Written by the workflow: 메일 상태 (보낸 적 없음 / 보낸 적 있음 / 답장 필요), 보낸·받은 횟수, 마지막 발송·수신, 미회신 건수, 미회신 최장 대기(일), 미회신 최근 제목, 메일 갱신 시각.
- **근거 Evidence**: why someone is a candidate (paper, project result, …), related to the candidate and the project.
- **프로젝트 Projects**: the project results the candidates were found from.

## How the workflow decides

- **보낸 적 있음**: any OUTBOUND ledger mail with the target in To/Cc (legacy history included, de-duplicated by Message-ID). Mail from `NOTION_TARGET_DELEGATES` colleagues to external recipients also counts, as in `unanswered_auto.py`.
- **답장 필요**: the target's latest INBOUND mail is newer than our latest OUTBOUND mail.
- **미회신**: rows of the existing `Unanswered Emails Auto` tab (same exclusions), summarised per address/domain. If that tab cannot be read, these columns are left unchanged.
- **상태 step-up**: Target → 연락함 once mail was sent; Target/연락함 → 회신함 once they wrote after our first mail. Never downgrades; 후보 / 고객 / 제외 are not touched. Set `NOTION_TARGET_AUTO_STATE=false` to disable.
- Rows marked 제외 are skipped. Only changed rows are written.

## Setup

1. Create a Notion internal integration (https://www.notion.so/my-integrations) with read, update and insert content capabilities.
2. Create a parent page in Notion and add the integration under `⋯ → Connections`.
3. Add two secrets to the `TaehoonServer` environment: `NOTION_TOKEN` (integration secret) and `NOTION_PARENT_PAGE` (the page URL).
4. Run **Notion Target Mail Status** once from the Actions tab. The databases are created on the first run. Until the secrets exist, the job exits green with `NOTION_TARGET_STATUS_SKIPPED`.

## Adding candidates (local)

Candidate files hold personal contact data. Keep them **outside this public repository**.

```
python automation/notion_targets/push_candidates.py C:\work\olink.json --env C:\work\notion.env --dry-run
python automation/notion_targets/push_candidates.py C:\work\olink.json --env C:\work\notion.env
```

The same email merges into one row (services merged, evidence de-duplicated). New people start as 후보.

## Privacy and limits

- Logs and job summaries contain aggregate counts only.
- Coverage equals the ledger's coverage. A missing reply outside the collected window is not proof of no reply.
- Do not rename Notion properties or select options; adding properties and views is fine.

## Tests

`python -m unittest discover -s automation/notion_targets -p "test_*.py"`. Offline only: a fake Notion API and synthetic mail.

## 보기(View)

`setup()` 이 Notion 보기 API(`/v1/views`, Notion-Version 2026-12-01)로 표 보기를 만든다. 같은 이름의 보기가 있으면 건너뛴다. 보기 API가 실패해도 메일 상태 갱신은 계속되며, 로그에 `NOTION_VIEWS_SKIPPED` 가 남는다.

- 후보: 검토할 후보, Olink/NGS/LC-MS Target, 아직 안 보낸 Target, 답장 필요, 미회신 있음
- 프로젝트: Olink/NGS/LC-MS 프로젝트

## Feishu 프로젝트 → Notion 프로젝트 (`feishu_projects.py`)

Feishu Project Progress Board 를 읽기 전용으로 읽어, AMEA 하나당 Notion 프로젝트 행 하나로 맞춘다.

- 쓰는 열: 프로젝트명, AMEA, 기관, 고객, 서비스(키워드로 Olink/NGS/LC-MS/기타 분류), 서비스 상세, 진행 단계, 진행률, Feishu 갱신 시각
- 결과 요약·링크·날짜·근거 연결과 사람이 붙인 서비스 태그는 건드리지 않는다.
- 결제·금액 필드는 가져오지 않는다. 이름만으로 후보와 연결하지 않는다(PROJECT_DATA_CONTRACT).
- 보드에서 사라진 행은 지우지 않는다.
- 로그에는 건수만 남긴다: `FEISHU_PROJECTS_PASS board= create= update= unchanged=`

## 1. On-going Projects

**Notion On-going Projects**는 기존 `TaehoonServer` 환경의 `NOTION_TOKEN`, `NOTION_PARENT_PAGE`,
`FEISHU_APP_ID`, `FEISHU_APP_SECRET`을 사용한다. 부모 페이지 바로 아래에 같은 이름의 전체 페이지
DB 한 개를 관리한다. 기존 후보·근거·프로젝트 DB와 Feishu 원본은 이 작업에서 수정하지 않는다.
공개 예시에서는 양식만 가져왔다. 고객 정보는 Notion에서만 확인하며 로그에는 건수만 남긴다.

- **표**는 시작, AMEA No., 프로젝트명, 진행 상태, Service, 소속 기관, 고객명, USD, PO received,
  PO sent, Sync, Forecast, 진행 상황을 표시한다. 시작·소속 기관·PO received·Service·진행 상태·Forecast로
  빠르게 필터링할 수 있다. 원본의 Forecast 뒤 공백은 제거했다.
- **캘린더**는 표에서 숨긴 `Sample Pickup` 기준으로 앞으로 한 주를 표시한다.
  프로젝트 페이지에서 픽업 날짜를 입력한다. 표 하단 집계가 필요하면 Notion에서 프로젝트명은 개수,
  USD는 합계, PO received는 날짜 범위를 선택한다. 보기 API는 표 하단 계산 설정을 지원하지 않는다.
- **신규 등록**은 Project Progress Board의 `CURRENT_INPUT` 중 `PRODUCTION_ACTIVE`만 대상으로 한다.
  AMEA와 `PROJECT:<AMEA>`가 일치해야 한다. 중복, 키 오류, 연결 충돌, 이전 원본 보존 행은 건너뛴다.
  조직 선택지는 Feishu 값으로 채우며 서비스는 양식의 옵션과 명확히 일치할 때만 채운다.
- **진행 상태**: Contract 생성·SIF requested·SIF received는 `Quot Issued`, 같은 AMEA에 PO 근거가
  있으면 `PO received`. Sample QC·Library preparation·Sequencing 등 실험 단계는 보드가 단일 단계로 보고할 때만
  `Sample Sent`. Statement confirmation은 `State Confirm`. 이미 있는 값은 Quot Issued → PO received →
  Sample Sent → Date release → State Confirm → Payment completed 순서로 **앞 단계로만** 올린다.
  되돌리지 않으며, 이 목록 밖의 값(Hold, CSS만료 등)은 바꾸지 않는다.
- **갱신**은 `Sync`가 켜진 행에 한한다. 새 행에는 자동으로 켠다. 프로젝트명·소속 기관·고객명·Service·
  진행 상태는 빈칸만 채운다. 발송 또는 입고가 명시되거나 Sample QC가 단일 공정으로 보고되면
  Sample Sent를 표시한다. 보고서 준비만으로 결과 전달을 판단하지 않는다. 결제 완료는 담당 및 수납
  검증까지 마친 보관 건에만 적용한다. `진행 상황`의 첫 줄 `[Feishu]`에는 현재 단계와 진행률을 표시한다.
  아래 메모는 보존하며 서식·링크가 있거나 긴 메모는 자동 편집하지 않는다. 기존 행이 결제 확인·보관으로
  이동하면 첫 줄에 표시하며, 원본에서 사라져도 삭제하지 않는다.
- **시작·PO·픽업**은 진행 중인 AMEA별로 본인 QQ 수신함의 첫 원본 `Contract Ready` 알림을
  기준으로 한다. 날짜는 한국 시간으로 기록한다. 계약 이후 명시된 첫 PO 수신 알림은
  `PO received`에 기록한다. `PO sent`는 Jiin의 CRM 수신함에서 같은 AMEA의 PO 업로드를
  알리는 시스템 메일이 확인되면 체크한다. 업로드 요청·미수신 안내는 건너뛴다.
  Jiin CRM 템플릿(PO Mail Review · Jiin)에서 `New PO has been recorded`(A)와
  `PO allocated to subproject`(B)는 PO가 CMS에 등록된 것으로 보고 `PO sent`를 체크하며,
  계약 이후 가장 이른 A·B 날짜를 `PO received`에 넣는다. `Payment/PO Reminder`(C)는 미수신이라 건너뛴다. 픽업은 본인 수신함의
  원본 알림 제목에 명시된 날짜가 하나일 때만 채운다.
- **USD**는 Weekly Quote Review에서 해당 AMEA의 최신 승인본이 유일하고 활성 상태이며
  담당자 검증을 거친 견적의 할인 후 세전 USD 원액을 사용한다. 승인 이후 수집된 최근 48시간 자료를
  확인하며 합산 제외, 공정별 추정액, 이전 버전은 건너뛴다. 기존 날짜와 금액은 빈칸만 채운다.
- **Forecast**는 `FEISHU_KR_FORECAST_URL`에 지정한 KR Monthly Forecast의
  `2026_sample collection schedule` 보기에서 Sales가 Taehoon Kim인 행으로 확인한다.
  Project Name의 AMEA 또는 Project SIF Monitor의 계약 번호로 한 프로젝트에 일치하면 체크한다.
  목록에서 사라져도 기존 체크는 유지한다. 체크를 수동으로 해제해 유지하려면 해당 행의 `Sync`를 끈다.

`main`에서 **Feishu Sources Payment Online Monthly Unified**, **Notion Target Mail Status**,
**Jiin CRM Sender-Only Feishu Import** 중 하나가 성공하면 자동 실행된다.
저장소 변수 `JIIN_CRM_READY=import-only`는 6시간마다 Jiin의 CRM 알림을 수집하고, SIF Evidence·Contract PO 트래커도 실행한다.
Actions → **Notion On-going Projects** → Run workflow에서
`plan`으로 변경 예정 건수만 보거나 `apply`로 반영하고 재조회할 수 있다. 같은 이름의 DB가 여러 개이거나
공개 DB, 속성 타입 불일치가 발견되면 쓰기를 중단한다. 생성 요청의 응답이 유실되면 다음 실행에서
AMEA를 다시 대조한다. 저장 직후 조회 결과가 늦게 반영되면 쓰기 없이 조회만 최대 세 번 재시도한다. 정상 반영 후 `ONGOING_READBACK`의 `pending=0`을 확인한다.

## 고객 자동 판별 (후보 ↔ 프로젝트)

`target_mail_status.py`가 메일 상태와 함께 계산한다. 메일 원장의 `amea_numbers`와 제목에 있는 AMEA 번호로
그 메일을 주고받은 **정확한 이메일 주소**(도메인 단위는 쓰지 않음)를 프로젝트와 잇는다.

- 보낸 메일은 받는 사람·참조, 받은 메일은 보낸 사람만 본다. 우리 쪽 도메인 주소는 뺀다.
- AMEA 번호가 4개 이상인 메일(명세서·요약)과 외부 주소가 11명 이상인 메일은 쓰지 않는다.
- 메일에 하위 번호 없이 `AMEAxxxxxxx`만 있으면 같은 번호의 하위 프로젝트(`-1`, `-2` …) 모두와 잇는다.
- Notion `프로젝트 Projects`(Feishu에서 가져온 AMEA 행)에 있는 번호만 연결하며, 후보의 `고객 프로젝트`에
  추가만 한다(직접 넣은 연결은 지우지 않음). 프로젝트 쪽에는 `고객 연락처`로 보인다.
- 연결이 생긴 후보는 `상태`를 `고객`으로 올린다. `제외`는 건드리지 않는다.
  `NOTION_TARGET_AUTO_STATE=false`면 연결만 하고 상태는 바꾸지 않는다.
- 로그에는 `linked=` 건수만 남긴다.

## 오늘 할 일 (매일 아침 요약)

`daily_digest.py`가 매일 08:00 KST(`notion-daily-digest.yml`)에 부모 페이지 아래의 비공개 페이지
**오늘 할 일**을 새로 쓴다. 각 줄은 Notion 행으로 바로 가는 링크이고, 섹션마다 15줄까지 보인다.

1. 고객 · 답장 필요 — `상태=고객`이면서 `메일 상태=답장 필요` (최근 수신 순)
2. 답장 필요 — 고객이 아닌 후보
3. 미회신 메일 — 위에 없는 사람 중 `미회신 건수`가 있는 사람 (오래 기다린 순)
4. Priority A · 연락 180일 넘음 — `우선순위` A+/A, 마지막 발송이 180일 전보다 오래됨
5. 최근 7일 PO — `1. On-going Projects`의 `PO received`가 7일 이내

`제외`와 `수신거부` 후보는 넣지 않는다. 페이지에 직접 쓴 내용은 다음 실행 때 지워진다.
수동 실행: Actions → Notion Daily Digest → Run workflow (`dry_run`이면 건수만 출력).

## 답장 필요 / 오래된 수신

- `답장 필요`: 그 사람의 마지막 메일이 우리 마지막 발송보다 나중이고, **30일 이내**에 받은 경우
  (Unanswered Emails Auto의 처리 기간과 같음).
- `오래된 수신`: 같은 조건인데 마지막 수신이 30일보다 오래된 경우. 대개 감사 인사로 끝난 대화라
  `답장 필요` 보기와 오늘 할 일 요약에는 넣지 않는다.
- Jiin 등 동료가 고객에게 보내고 이 메일함에 참조로 들어온 메일은 우리 발송으로 센다
  (`tl.DEFAULT_DELEGATES`, unanswered_auto.py와 같은 주소. `NOTION_TARGET_DELEGATES`로 바꿀 수 있음).

## On-going 빈칸 규칙 (추가)

- `Service`: 보드의 Service가 목록에 없으면 견적 이름(`Korea-…-PMP-6Gb-…`)의 서비스 단어로 정한다.
  새 옵션 `scRNA-seq`, `Special Shipment`는 apply 때 Notion 표에 추가한다(기존 옵션은 그대로).
- `진행 상태`: Library preparation·Sequencing 같은 실험 단계는 하위 프로젝트 단계가 섞여 있어도
  `Sample Sent`로 본다. 이름만 `Sample QC`인 단계는 지금처럼 단일 단계일 때만 쓴다.
- `mail-samples` 모드: 진행 중 프로젝트의 본인 메일 제목 유형을 비공개 페이지 **On-going Mail Review**에
  모은다(번호·주소는 가리고 날짜는 남김). Sample Pickup 같은 규칙을 배울 때 쓴다.

### 예전 고객 (보드에 없는 프로젝트)

견적 번호(AMEA)만 오간 사람은 고객이 아니므로, 실제 생산 번호로 예전 고객을 찾는다.
메일 원장의 `h_project_numbers`·`sam_numbers`와 제목의 H 프로젝트 번호(`H209SC…`)·SAM 번호를
위와 같은 규칙(정확한 주소, 우리 도메인 제외, 번호 4개 이상·외부 11명 이상 메일 제외)으로 주소에 붙인다.

- `프로젝트 번호 수`: 서로 다른 H 번호 수(H 번호가 없으면 SAM 번호 수)
- `첫 프로젝트 메일`: 그런 메일의 첫 날짜
- 번호가 하나라도 있으면 `상태`를 `고객`으로 올린다(`제외`는 그대로).

## 지역 자동 채우기

메일 상태 동기화가 `지역`이 빈 후보에 한해 `기관`의 첫 단어로 지역을 넣는다(`tl.REGION`).
196명 명단과 같은 표기를 쓰고(경북대 → 대구·경북), 원주·WISE·세종·ERICA 같은 캠퍼스 이름이 있으면
그 지역을 우선한다. 표에 없는 기관은 비워 두며, 이미 들어간 지역은 바꾸지 않는다. 로그는 `region_filled=` 건수만.
