# Feishu · CSS · Salesforce Work 인덱스

직전 인계 커밋이 있으면 `python automation/ops/feishu_work_index.py --since <commit> --changed-only`로 시작한다. 등록 경로나 해당 업무의 인계 문단이 바뀐 항목만 한 줄씩 나온다. Git 변경 없이 실행된 운영 작업은 Actions와 원본 재조회에서 확인한다.

다음 세션에서는 저장소 루트에서 `python automation/ops/feishu_work_index.py`로 업무 목록을 확인한다. 예를 들어 `python automation/ops/feishu_work_index.py P0.3`은 Weekly Quote에 필요한 경로만 출력한다. `--since <직전에 검증한 커밋>`을 추가하면 해당 업무의 경로 중 변경된 파일을 표시한다. `--check`는 경로와 분류를 검증한다.

12월 6일 KST에 QQ·Lead·Invoice 항목을 재검증했다. 다른 항목은 각 근거의 실행일을 사용한다. `python automation/ops/feishu_work_index.py --brief`는 10개 업무의 확인 결과와 다음 점검을 한 줄씩 출력한다. 업무 번호와 함께 쓰면 한 줄만 조회한다. PR 번호와 Actions 실행 번호는 과거 기록의 조회 키다. 현재 상태는 PR head·main SHA와 해당 워크플로의 최신 운영 실행, 원본·대상 readback에서 확인한다. 경로 변경 검사는 아래에 등재된 파일을 기준으로 한다. 신규 모듈을 추가하는 PR에서 해당 업무의 인덱스도 갱신한다.

## P0.1 QQ 수집

검색어 QQ Mail, CSS, General, IMAP, freshness

인계 주간 INBOX 헤더 144/144 확인, 제목 일치 0. 과거 양성 대조 3/3. 과거 UID 34,552개는 epoch 증빙 필요.

12월 6일 [헤더 실조회](https://github.com/kimtk94/Codex/actions/runs/47625320012)에서 이번 주 후보 144개 모두 제목이 달랐고, 과거 대조 메시지 3개는 대상 제목이지만 해당 주차 밖이었다. 주간 서버 검색은 존재하지 않는 제목에도 같은 144개를 반환했다. 이 검사는 주간 승인 원장의 총건수를 인증하지 않는다.

CSS 원본 수집은 07·37분, General → Feishu는 13·43분에 예약된다. CSS Git Ingest가 Lifecycle의 6시간 게이트에 공급된다. 두 실행에서 마지막 schedule, 실제 추가 수, General의 mail_audit를 따로 조회한다. General schedule 46865181123은 인증 이후 IMAP abort로 실패했다. 일반 sync는 IMAP 사전 인증, Base 인덱스 조회, 새 읽기 전용 IMAP 수집, 저장을 분리하여 연결 유휴 시간을 줄이며 단계별 집계 로그를 출력한다. 일반 sync 복구는 #46928667017과 #47035526838에서 수집·독립 재조회를 확인했다. 12월 2일 감사에서 원본 Inventory 조회는 성공했으나 Canonical 비교의 안전 중단이 발생했다. #1282가 조회 속도 제한과 단계별 진단을 보강했다.

TH의 예약 작업명은 `TH QQ Schedule Recovery`다. 30분 간격으로 CSS와 General을 각각 검사하고, 90분 이상 공백이 생기면 실행 중인 같은 워크플로와 관련 writer를 확인한 뒤 기존 main 워크플로만 요청한다. 같은 기준 실행에 대한 요청은 한 번이다. 최근 실행 실패나 응답 불명은 독립 확인이 필요하다. 점검 결과는 TH 사용자 LocalAppData의 `FeishuQQRecovery/state/latest.json`에 저장한다.

12월 5일 TH 작업 상태를 직접 읽었다. 설치된 점검 주기는 10분, 복구 공백은 CSS 45분·General 90분이다. 16:57 KST 예약 점검은 종료 코드 0, CSS 최근 실행 확인, General 실행 중으로 추가 요청이 없었다. CSS 수집은 2건 추가, General 예약 수집은 0건 추가였다.

12월 6일 [전체 UID 관측](https://github.com/kimtk94/Codex/actions/runs/47624364778)에서 현재 epoch 일치 13,854개, 과거 UID 번호만 일치 34,552개, 두 목록 모두에 없는 UID 0개였다. 이번 주 IMAP 제목 검색은 음성 대조에도 144개를 반환했다. 서버 검색 결과만으로 승인 건수를 정하지 않는다. 주간 후보가 101~512개이면 한 번에 최대 25개 UID의 Date·Subject만 원본에서 읽고 요청/응답 UID 집합을 검증한다. 집계에서 승인·수금 상태는 생성하지 않는다.

- 추가 경로 `automation/css_mail/full_mailbox_coverage_audit.py`, `automation/css_mail/test_full_mailbox_coverage_audit.py`, `.github/workflows/qq-full-mailbox-coverage.yml`

- Workflow `.github/workflows/css-mail-readonly.yml`, `.github/workflows/qq-mail-feishu-sync.yml`, `.github/workflows/css-recurring-sources-watchdog.yml`, `.github/workflows/css-mail-migration-inventory.yml`
- 구현 `automation/ops/th_qq_schedule_recovery.py`, `automation/ops/install_th_qq_schedule_recovery.ps1`, `automation/css_mail/incremental_sync.py`, `automation/feishu/qq_mail_ingest.py`, `automation/feishu/qq_mail_audit.py`, `automation/ops/css_writer_schedule_watchdog.py`, `automation/css_mail/mail_keyed_read.py`, `automation/css_mail/mail_migration_inventory.py`, `automation/css_mail/canonical_reader_live_audit.py`, `automation/css_mail/canonical_thread_recovery_contract.py`
- 테스트 `automation/ops/test_th_qq_schedule_recovery.py`, `automation/feishu/test_qq_mail_ingest.py`, `automation/ops/test_css_writer_schedule_watchdog.py`, `automation/css_mail/test_canonical_mail_reader.py`, `automation/css_mail/test_canonical_thread_recovery_contract.py`
- 근거 [PR #1245](https://github.com/kimtk94/Codex/pull/1245) · [PR #1235](https://github.com/kimtk94/Codex/pull/1235) · [PR #1282](https://github.com/kimtk94/Codex/pull/1282) · [run 46863508610](https://github.com/kimtk94/Codex/actions/runs/46863508610) · [run 46867012522](https://github.com/kimtk94/Codex/actions/runs/46867012522) · [run 46869298179](https://github.com/kimtk94/Codex/actions/runs/46869298179) · [run 46851450611](https://github.com/kimtk94/Codex/actions/runs/46851450611) · [run 46856644398](https://github.com/kimtk94/Codex/actions/runs/46856644398) · [PR #1293](https://github.com/kimtk94/Codex/pull/1293) · [PR #1296](https://github.com/kimtk94/Codex/pull/1296) · [run 47035471596](https://github.com/kimtk94/Codex/actions/runs/47035471596) · [run 47035526838](https://github.com/kimtk94/Codex/actions/runs/47035526838) · [run 47050222403](https://github.com/kimtk94/Codex/actions/runs/47050222403) · [run 47050276489](https://github.com/kimtk94/Codex/actions/runs/47050276489) · [run 47251767352](https://github.com/kimtk94/Codex/actions/runs/47251767352) · [run 47259391431](https://github.com/kimtk94/Codex/actions/runs/47259391431) · [run 47492463987](https://github.com/kimtk94/Codex/actions/runs/47492463987) · [run 47495051717](https://github.com/kimtk94/Codex/actions/runs/47495051717)

## P0.2 Feishu Unified

검색어 원본, 동기화, readback, lifecycle

인계 12월 6일 Unified 예약 실행에서 5개 정규 job 통과. Payment 327, Lifecycle 115, 월 3개 재조회·기존 11개월 보존.

[12월 6일 예약 실행](https://github.com/kimtk94/Codex/actions/runs/47625446461)에서 Payment 원본 날짜는 11월 30일이었다. 프로젝트 보드 재조회 405개, 변경 0개. Lifecycle에서 발행 대기 Statement 3건, 5,373,500원을 확인했다. 월별 실제 매출과 별도 집계한다.

원본 5종의 일자·행 수, 4종의 독립 투영 대조, Payment·Lifecycle·Monthly의 실제 job과 마지막 재조회 결과를 확인한다. 복구 전용 job은 별도 실행 조건이 있다.

- Workflow `.github/workflows/feishu-sources-unified.yml`
- 구현 `automation/feishu/latest_source_sync.py`, `automation/ops/css_feishu_post_sync_verify.py`, `automation/css_mail/project_lifecycle_refresh.py`, `automation/feishu/monthly_revenue_actual_sync.py`
- 테스트 `automation/ops/test_css_feishu_post_sync_verify.py`, `automation/css_mail/test_project_lifecycle_chain.py`
- 근거 [PR #1233](https://github.com/kimtk94/Codex/pull/1233) · [PR #1234](https://github.com/kimtk94/Codex/pull/1234) · [run 46853124813](https://github.com/kimtk94/Codex/actions/runs/46853124813) · [run 47022904253](https://github.com/kimtk94/Codex/actions/runs/47022904253) · [run 47259924463](https://github.com/kimtk94/Codex/actions/runs/47259924463) · [run 47440078541](https://github.com/kimtk94/Codex/actions/runs/47440078541) · [run 47470216019](https://github.com/kimtk94/Codex/actions/runs/47470216019)

2026-12-09 프로젝트 관리 전용 후속: `automation/feishu/project_view_coverage_readonly.py`의 진행 중 업무 triage와 `automation/feishu/project_owner_review_view.py`, `.github/workflows/feishu-project-owner-evidence-view.yml`은 현재 원장 범위를 확인하는 별도 metadata/read-only 경로다. 담당 근거 미확인 View는 결제 상태나 담당 값을 변경하지 않는다. 현행 실행 근거는 main의 dispatch 결과를 확인한다.

## P0.3 Weekly Quote

검색어 주간, 승인, 주차, G:H, Active Quote

인계 99주 중 승인 근거 88주·643건. 7/31~8/6 H=4, 상세 원본=5. 11개 견적 중 생성일이 다른 1건은 SF 원본 확인.

금~목 승인 주차·SFDC 견적 ID로 G를 집계한다. H는 승인된 견적 중 같은 주에 생성된 건수다. 집계 교정 전 두 writer와 Active O:Q를 확인한다. #1240에 #1238의 변경이 포함되어 병합됐고 #1238은 별도 병합 없이 종료됐다. 12월 2일 G·H 교정 후 예약 감사에서 98주 중 근거가 있는 88주의 승인 합계가 일치했다. 최신 주차 검증에는 생성일을 독립 대조한다.

Weekly parity reads the allocated Weekly Overview and Quote Approval Dedup grids instead of fixed 1500/1600-row ranges. Grid identity and extent are rechecked; over-limit or changed metadata holds. This is a read-only coverage check, not an atomic snapshot or proof of historical mail completeness. Historical blank weeks remain unknown. Independent G:H preview remains separate.

2026-12-03 full allocated parity 47061878350: 98 weeks, 88 covered, 643 approvals, zero conflicts. Detailed report mirror 46988432146 re-read 4,229 current lines unchanged, retained 46 historical lines; earlier bridge ValueError 46980338180 not localized. New optional detail_creation_audit reads the full bound grids twice, verifies the QQ report receipt hash, matches exact unique Quote object/QID, and compares H only for fully covered weeks. No Created Date inferred from QID, no approvals or zero imputed, no live CRM attestation or writes. Implementation: `automation/feishu/quote_weekly_creation_evidence.py`; tests: `automation/feishu/test_quote_weekly_creation_evidence.py`.

2026-12-03 detail audit 47066214947: receipt hash and repeated read passed; 530/643 date-covered approvals (405 same week, 125 earlier), 86 header missing, 27 approval date review. 61 complete weeks match H, one mismatch, 26 incomplete, 10 no approval evidence. Hold all corrections. New bounded mismatch week and approval-date reason diagnostics preserve the strict parser and verify explicit QID column consistency.

12월 5일 원본 재대조에서 승인 원장과 상세 보고서의 생성일은 11건 중 10건 일치했다. 나머지 한 건의 날짜는 7월 30일·31일로 주차 경계를 가른다. G:H 미리보기 변경 0셀, Active 보호 255셀. H 단독 대입 전에 Salesforce 견적 헤더의 생성 시각·시간대를 확인한다.

- Workflow `.github/workflows/unified-sales-followup.yml`, `.github/workflows/sfdc_api_free_followup.yml`, `.github/workflows/sfdc-quotation-email-import.yml`, `.github/workflows/quote-weekly-source-parity.yml`
- 구현 `automation/sfdc/weekly_quote_counts.py`, `automation/sfdc/weekly_quote_repair_preview.py`, `automation/sfdc/weekly_overview.py`, `automation/css_mail/unified_followup_sync.py`, `automation/css_mail/sfdc_quote_validation.py`, `automation/feishu/quote_weekly_source_parity.py`
- 테스트 `automation/sfdc/test_weekly_quote_counts.py`, `automation/feishu/test_quote_weekly_source_parity.py`
- 근거 [PR #1238](https://github.com/kimtk94/Codex/pull/1238) · [PR #1240](https://github.com/kimtk94/Codex/pull/1240) · [run 46887689566](https://github.com/kimtk94/Codex/actions/runs/46887689566) · [run 47061232733](https://github.com/kimtk94/Codex/actions/runs/47061232733) · [run 47160259684](https://github.com/kimtk94/Codex/actions/runs/47160259684) · [상세 생성일](https://github.com/kimtk94/Codex/actions/runs/47066214947) · [run 47495876669](https://github.com/kimtk94/Codex/actions/runs/47495876669)

## P0.4 Payment · Receipt

검색어 입금, outstanding, prepayments, eTax, QC

인계 CSS·Revenue Base 329, Quotation Invoice Match·Quote Ledger·Payment·QC 각 327. 누락 2건은 기존 매출에 각각 1회 포함. 입금 미확정.

12월 6일 [읽기 전용 송장 연결 대조](https://github.com/kimtk94/Codex/actions/runs/47658803395)에서 329건을 기존 견적 참조 302건, 공란 후보 21건, 참조 검토 4건, 파생 누락 후보 2건으로 분류했다. 누락 2건 모두 관계·보고서 참조 및 기존 매출 금액·VAT 대조를 통과했다. 독립 Sheets 조회에서도 두 키는 Revenue Base에 각각 1회, 파생 표 4개에는 0회였다. 파생 참조 복구는 승인 검토 가능. 공식 매출 추가와 입금 확인 건수는 0이다.

Unified payment가 원본을 토대로 QC를 갱신한다. 별도 Receipt Evidence 실행이 파생 큐 전체를 재조회한다. 재실행 전 원본 manifest와 QC, Invoice 키를 대조한다. 송금·수금 확정에는 독립 증빙이 필요하다.

12월 5일 날짜가 있는 원본은 대상 월과 달랐고, 날짜 없는 74행에는 발행일 필드가 없었다. 두 원본 간 비교도 오류로 끝났다. 이 실행으로 발행·입금을 확정한 건수는 0이다.

12월 6일 CSS 원본과 통합 시트의 송장 키 차이·중복은 각각 0. Payment와 QC 상세는 327개 키가 일치했다. 누락 2건 모두 Outstanding에서 CMS Invoice 키로 각각 한 행에 연결됐다. 원본·미러의 KRW 금액과 Outstanding 송장 금액이 일치했고 관측 잔액이 양수였다. 12월 5일 [Receipt 검사](https://github.com/kimtk94/Codex/actions/runs/47499324805)는 연결 176/327, 참조 없음 151. 실제 입금 증빙과 구분한다.

- 관련 Draft [#1335](https://github.com/kimtk94/Codex/pull/1335) · [#1340](https://github.com/kimtk94/Codex/pull/1340). 원본 미러를 재작성해도 파생 원장의 누락은 해결되지 않는다.

- Workflow `.github/workflows/feishu-sources-unified.yml`, `.github/workflows/payment-receipt-evidence-review.yml`, `.github/workflows/sales-payment-reconciliation.yml`
- 구현 `automation/feishu/payment_reconciliation_qc.py`, `automation/feishu/payment_receipt_evidence_queue.py`
- 테스트 `automation/feishu/test_payment_reconciliation_qc.py`, `automation/feishu/test_payment_receipt_evidence_queue.py`
- 근거 [PR #1233](https://github.com/kimtk94/Codex/pull/1233) · [PR #1234](https://github.com/kimtk94/Codex/pull/1234) · [run 46853124813](https://github.com/kimtk94/Codex/actions/runs/46853124813) · [run 46853075333](https://github.com/kimtk94/Codex/actions/runs/46853075333) · [run 46981274943](https://github.com/kimtk94/Codex/actions/runs/46981274943) · [run 46975774937](https://github.com/kimtk94/Codex/actions/runs/46975774937) · [run 47243999714](https://github.com/kimtk94/Codex/actions/runs/47243999714) · [run 47240497442](https://github.com/kimtk94/Codex/actions/runs/47240497442) · [run 47495784868](https://github.com/kimtk94/Codex/actions/runs/47495784868)

## P1.5 Global Search · 식별자 연결

검색어 AMEA, Opportunity, QID, H, X, SAM, Invoice, Statement, CMS, Account, Contact, canonical

인계 메일 단독 H·SAM 230개 분류, 연결 확정 0. 견적 AMEA 공란 259행과 Receipt 9행은 별도 원본 대조.

전체 검색과 프로젝트 검색의 원본 범위가 다르다. 검색 모드는 실제 인덱싱 대상인 QQ/CRM 두 Feishu Mail 테이블만 읽고, 별도 관계 감사 모드는 Identity/PO/SIF까지 읽는다. 유형별 식별자·posting 수와 누락 사유를 확인한다. 동일 문자열만으로 객체 유형 간 관계를 만들 수 없다. 12월 2일 전체 검색 인덱스의 포함 행과 posting을 대조했다. 관계 커버리지와 사용자 권한은 별도 검증한다.

Read-only project audit 47041272281 (2026-12-03): 20 source specs, 919 observed AMEA, 405 CSS/SIF baseline, 605 multiple-source and 314 single-source. 259 blank Portfolio AMEA rows are not automatically errors. The new GLOBAL_BLANK_QUOTE_AMEA_V1 summary partitions them by exact unique Quote Object/QID/Opportunity agreement and explicit registry/payment AMEA references; all candidates remain unapproved. GLOBAL_PROJECT_COHORT_V1 and GLOBAL_MAIL_POPULATION_V1 / GLOBAL_MAIL_ONLY_V1 emit bounded aggregate counts before the detailed audit log. No original/customer/finance writes. Run project and mail scopes sequentially to avoid shared quota pressure. Reference observations do not certify approval, relationship, delivery or payment. The production check 47042198813 classified all 259 blank rows as identity review; this is not proof of missing approvals. Use GLOBAL_BLANK_QUOTE_IDENTITY_REASONS_V1 for overlapping reasons, GLOBAL_BLANK_QUOTE_IDENTITY_PRIMARY_V1 for mutually exclusive first reasons, and GLOBAL_BLANK_QUOTE_ACTIVITY_V1 for observed labels (not approval). Opportunity format accepts mixed case as in the existing registry audit; joins still require exact case-sensitive identity. Mail audit 47041412326: 2,295 unique AMEA observations, 797 common, 1,376 mail-only, 122 nonmail-only; no new verified relationships are inferred.

Mail-only H/SAM review refines the previous 231 both-reference projects into six mutually exclusive same-row, separated-row, shared parent, ambiguous and multiple-literal states. Exact QQ tuple dedup is not independent evidence. GLOBAL_MAIL_H_SAM_REVIEW_V1 emits counts only; no H-to-SAM pairing, approval or project writes. Refresh with scope=mail.

2026-12-03 mail audit 47062762718: union 2295, nonmail 920, mail 2173, overlap 798, mail-only 1375. H/SAM 230 = 70 multiple same-row keys, 26 one same-row key, 109 ambiguous, 15 multiple literals, 8 shared typed/root, 2 separate rows. Prioritize 70 then 26; no relationships or independence certified.

- Workflow `.github/workflows/feishu-global-relationship-coverage.yml`
- 구현 `automation/feishu/unified_reference_search.py`, `automation/feishu/global_relationship_coverage.py`, `automation/feishu/global_mail_relationship_coverage.py`, `automation/css_mail/canonical_mail_reader.py`, `automation/feishu/UNIFIED_REFERENCE_SEARCH.md`, `automation/feishu/GLOBAL_RELATIONSHIP_CONTRACT.md`
- 테스트 `automation/feishu/test_unified_reference_search.py`, `automation/feishu/test_global_relationship_coverage.py`, `automation/feishu/test_global_mail_relationship_coverage.py`
- 근거 [PR #1081](https://github.com/kimtk94/Codex/pull/1081) · [PR #1266](https://github.com/kimtk94/Codex/pull/1266) · [PR #1235](https://github.com/kimtk94/Codex/pull/1235) · [run 45604126517](https://github.com/kimtk94/Codex/actions/runs/45604126517) · [PR #1289](https://github.com/kimtk94/Codex/pull/1289) · [run 46864045234](https://github.com/kimtk94/Codex/actions/runs/46864045234) · [run 47053882152](https://github.com/kimtk94/Codex/actions/runs/47053882152) · [run 47062762718](https://github.com/kimtk94/Codex/actions/runs/47062762718)

## P1.6 운영 모니터링

검색어 Workflow, console, health, 최신성, 마지막 성공

인계 Sheets 보기 8/8, NBA Lead 495/495개 원본 ID 일치. Feishu 고유 보기 4개의 필터·표시 ID 대조는 별도 과제.

12월 6일 저녁 Salesforce 미러와 메일 감사의 Lead 1,097개가 양방향 일치했다. [적용 전 검사](https://github.com/kimtk94/Codex/actions/runs/47659103616)에서 예상 911행을 확인하고 승인된 [NBA Writer를 1회 실행](https://github.com/kimtk94/Codex/actions/runs/47659189917)했다. 독립 Sheets 조회에서 전체 풀 894→911개, 추가 41개(Lead 2·QQ 39), 제외 24개(QQ)였다. 첫 연락 457→459, 이전 연락 36개. 기존 체크박스 키 1,223개의 수동 결정과 Lead 결정 원장 478행 및 회신 화면 86개 키의 수동 결정이 보존됐다. 신규 체크박스 41개 모두 미선택이었다.

풀·원본 ID 일치 후 두 Contact 보기 A2의 기존 수식을 각각 한 번 교체했다. 365일·현재 메일 상태·제외 결정·워크북 시간대를 반영했다. First Contact 451→459, Prior Contact 36→36. 두 결과의 누락·초과·중복·계산 오류는 각각 0개. 앞서 수정한 6개도 원본 ID 일치가 유지됐다. [원본 및 생성 보기](https://docs.google.com/spreadsheets/d/1Fo0Tc6PQ3Ek0-33lmegScM_z8ST-ShUYQ0K3kD4PqnI/edit#gid=2036102964)

Automation Workflow Runs에서 실제 job 범위와 데이터 최신성을 확인한다. #1245가 General 행을 추가한다. #1263은 소비자의 18행 제한과 상태 인식을 수정한다. CSS QQ Source도 General과 별개로 schedule 및 수집·Canonical append·heartbeat step 실행을 검증한다. 예약 상태·링크는 예약 실행을 가리킨다. 같은 행의 DATA_READBACK은 최근 성공 후보 3회 안에서 실제 수집 출력과 독립 재조회가 함께 확인된 실행의 시각·건수를 표시한다. TH의 별도 복구 작업은 P0.1에서 확인한다.

12월 6일 Google Sheets의 생성된 보기 A2 수식 6개를 수정했다. 미발송 전체 452→772, 설명 있음 두 보기 각각 97→127, 설명 없음 두 보기 각각 355→645, Qualified 제외 1→3. 원본 Lead ID 집합과 독립 대조해 누락·초과·중복 0을 확인했다. [NBA](https://github.com/kimtk94/Codex/actions/runs/47624362374)는 1,097/1,097 원본 일치, 기대 495/실제 493. First/Prior Contact 두 보기는 최신 NBA·사용자 제외/완료 결정 대조 후 적용한다. [Feishu 보기](https://github.com/kimtk94/Codex/actions/runs/47624618866) 4개는 필터 차이로 모두 ID 검증 전 건너뛰었다. 기존 로그의 검증 4건 표기는 잘못이었다.

- 추가 경로 `automation/feishu/lead_mail_views_sync.py`, `automation/feishu/test_lead_mail_views_sync.py`, `.github/workflows/feishu-lead-priority-views.yml`

- Workflow `.github/workflows/css-central-workflow-health.yml`, `.github/workflows/css-recurring-sources-watchdog.yml`, `.github/workflows/css-central-operations-console-tests.yml`
- 구현 `automation/ops/css_operational_acceptance.py`, `automation/ops/publish_central_workflow_health.py`, `automation/ops/css_writer_schedule_watchdog.py`, `apps/css-sales-workspace/lib/automation-console.js`, `apps/css-sales-workspace/test/automation-console.test.js`
- 테스트 `automation/ops/test_css_operational_acceptance.py`, `automation/ops/test_central_workflow_health.py`
- 근거 [PR #1245](https://github.com/kimtk94/Codex/pull/1245) · [PR #1263](https://github.com/kimtk94/Codex/pull/1263) · [run 46855881910](https://github.com/kimtk94/Codex/actions/runs/46855881910) · [PR #1284](https://github.com/kimtk94/Codex/pull/1284) · [run 47038786920](https://github.com/kimtk94/Codex/actions/runs/47038786920) · [run 47040365385](https://github.com/kimtk94/Codex/actions/runs/47040365385) · [run 47261773515](https://github.com/kimtk94/Codex/actions/runs/47261773515) · [run 47495509055](https://github.com/kimtk94/Codex/actions/runs/47495509055)

## P1.7 Statement · Forecast

검색어 발행 예정, Confirmation, 취소, VAT, 세금계산서

인계 12월 3일 발행 근거 키 172개. 발행 증빙 166개와 확정 금액이 있는 발행 대기 2개를 구분. VAT 근거 추적.

확인서·발행 대기·실제 Invoice·취소를 구분해 같은 문서 키와 세액 기준을 대조한다. 경과일은 발행 증빙을 대신할 수 없다.

- Workflow `.github/workflows/feishu-statement-issuance-forecast.yml`, `.github/workflows/feishu-sources-unified.yml`
- 구현 `automation/feishu/statement_issuance_forecast.py`, `automation/feishu/tax_invoice_forecast_reconcile.py`, `automation/css_mail/revenue_lifecycle_monthly.py`
- 테스트 `automation/feishu/test_statement_issuance_forecast.py`, `automation/css_mail/test_revenue_lifecycle_monthly.py`
- 근거 [run 46853124813](https://github.com/kimtk94/Codex/actions/runs/46853124813) · [run 46929002016](https://github.com/kimtk94/Codex/actions/runs/46929002016) · [run 47064298280](https://github.com/kimtk94/Codex/actions/runs/47064298280)

## P2.8 Revenue 분석 화면

검색어 drilldown, 제외, 복원, 매출, 차트

인계 공식 Invoice 105건 후보 확인. 현재 Base 고급 권한 꺼짐. 별도 staging의 사용자 접근권 확인 후 클릭·제외·복원 검증.

공식 Invoice 집계와 분석 멤버·사용자 제외·의견의 저장 위치를 먼저 비교한다. 기존 파일럿 검증일은 11월 25일이다. 새 수동 refresh-plan 모드는 현재 공식 월별 원본과 기존 리뷰 테이블을 대조하고 추가·갱신·보류 건수 및 Digest만 출력한다. 12월 2일 run 46867669510에서 90→105건 및 15건 추가 후보를 실제 검증했다. 별도 generation 후보와 2회 readback 계약을 오프라인에서 검증했다. 다음 단계는 실사용 화면의 그래프 클릭, 제외·복원 및 의견 보존 검증이다.

2026-12-03 read-only run 47054109550: 90 to 105 members (48+57), 15 creates, zero held months. ui-audit verifies five existing chart configs, rehearses single/multiple exclusions and restoration, and rereads official and frozen records. Browser clicks, permission attestation and publication remain separate.

2026-12-03 ui-audit 47058142836: five chart blocks and eight in-memory selection scenarios passed. Private-stage create-only transaction tested separately; real destination adapter remains disabled pending ACL verification. staging-preflight reads existing advanced role inventory, never grants access or certifies new-table permissions.

2026-12-03 preflight 47060308820: 105 members reverified; role inventory HTTP 400, permissions not attested. Metadata-first diagnosis distinguishes disabled/version/availability, with read-only v2 role lookup only for observed enabled v2. No ACL changes or publication.

2026-12-03 metadata preflight 47060976249: 105 members, advanced permissions disabled on existing Base; no ACL changes. Live separate staging destination and independent access verification are still required.

- Workflow `.github/workflows/feishu-revenue-review-pilot.yml`, `.github/workflows/feishu-sources-unified.yml`
- 구현 `automation/feishu/native_revenue_review_pilot.py`, `automation/feishu/dashboard_drilldown_plan.py`, `automation/feishu/monthly_revenue_actual_sync.py`, `automation/feishu/CHART_DRILLDOWN.md`
- 테스트 `automation/feishu/test_native_revenue_review_pilot.py`, `automation/feishu/test_dashboard_drilldown_plan.py`
- 근거 [PR #1251](https://github.com/kimtk94/Codex/pull/1251) · [run 45607250860](https://github.com/kimtk94/Codex/actions/runs/45607250860) · [PR #1283](https://github.com/kimtk94/Codex/pull/1283) · [PR #1290](https://github.com/kimtk94/Codex/pull/1290) · [run 46867669510](https://github.com/kimtk94/Codex/actions/runs/46867669510) · [run 47060976249](https://github.com/kimtk94/Codex/actions/runs/47060976249)

## P2.9 Project Explorer

검색어 프로젝트 관리, 검색, 보드, triage, permission

인계 21개 중 설정 일치 20개. 미수금 실집계 1그룹으로 정렬 판별 불가. TH 화면 결제 관리 101건·원본 확인 2건.

Project Center와 Project Progress Board의 기존 화면·필드부터 확인한다. 일반 사용자 계정으로 검색 후 연결된 견적·메일·계약·샘플·결제의 도달 여부를 검증한다.

운영 plan에서 미수금 합계·원본·필터가 일치하고 group_by 정렬 속성만 누락됐다. view-order는 검토된 페이지 ID에서 실제 차트 계산 순서를 읽는다. 설정 일치 여부와 표시 순서를 별도로 보고하며 원본과 위젯을 변경하지 않는다.

12월 5일 view-order 실조회는 Payment State별 Outstanding Balance M KRW 합계 1그룹을 반환했다. 두 금액의 순서를 비교할 수 없고 정렬 설정도 재조회에서 누락됐다. 서로 다른 합계가 2개 이상 생기면 같은 읽기 전용 검사를 재실행한다.

- Workflow `.github/workflows/feishu-project-center.yml`, `.github/workflows/feishu-project-management-setup.yml`, `.github/workflows/feishu-global-relationship-coverage.yml`
- 구현 `automation/feishu/native_project_center.py`, `automation/feishu/project_data_checks.py`, `automation/feishu/project_center_rules.py`, `automation/feishu/unified_reference_search.py`, `automation/feishu/project_explorer_scope.py`, `automation/feishu/PROJECT_CENTER.md`, `automation/feishu/PROJECT_DATA_CONTRACT.md`
- 테스트 `automation/feishu/test_project_center.py`, `automation/feishu/test_project_data_checks.py`, `automation/feishu/test_project_explorer_scope.py`
- 근거 [PR #1051](https://github.com/kimtk94/Codex/pull/1051) · [PR #1052](https://github.com/kimtk94/Codex/pull/1052) · [PR #1053](https://github.com/kimtk94/Codex/pull/1053) · [run 45539376078](https://github.com/kimtk94/Codex/actions/runs/45539376078) · [PR #1286](https://github.com/kimtk94/Codex/pull/1286) · [run 46928991593](https://github.com/kimtk94/Codex/actions/runs/46928991593) · [생성 전 plan](https://github.com/kimtk94/Codex/actions/runs/47063884619) · [run 47065599988](https://github.com/kimtk94/Codex/actions/runs/47065599988) · [run 47266827227](https://github.com/kimtk94/Codex/actions/runs/47266827227) · [정렬 검증](https://github.com/kimtk94/Codex/actions/runs/47267709170) · [run 47495773956](https://github.com/kimtk94/Codex/actions/runs/47495773956) · [run 47496005015](https://github.com/kimtk94/Codex/actions/runs/47496005015) · [run 47496592106](https://github.com/kimtk94/Codex/actions/runs/47496592106)

## P2.10 Git · Writer 정리

검색어 중복, PR, owner, concurrency, workflow inventory

인계 통합 PR 2건에 포함된 중복 PR 총 10건 종료. 개별 writer 폐기 전 실행 주체와 쓰기 대상 대조.

#1081과 파일 9개의 Git 객체가 동일했고 의존 중인 열린 PR은 0건이었다. #1076·#1079·#1080은 12월 3일 중복으로 닫았다. 통합 릴리스 #1054에 포함된 #825·#1043·#1044·#1047·#1051·#1052·#1053도 종료했다. 59개 고유 경로 중 51개는 통합 초기 트리와 Git 객체가 같았다. 나머지 8개는 PR별 실행 분리, main 배포 조건, 테스트와 배포 문서 차이를 검토했다. Writer마다 실행 이벤트·동시 실행 그룹·쓰기 대상을 확인한다.

- Workflow `.github/workflows/audit-indirect-git-writes.yml`, `.github/workflows/unified-sales-followup.yml`, `.github/workflows/sfdc_api_free_followup.yml`
- 구현 `automation/ops/audit_indirect_git_writes.py`, `docs/automation-architecture-20261026/WORKFLOW_DEPENDENCIES.md`
- 테스트 `automation/ops/test_audit_indirect_git_writes.py`
- 근거 [통합 릴리스 #1054](https://github.com/kimtk94/Codex/pull/1054) · [PR #1081](https://github.com/kimtk94/Codex/pull/1081) · [PR #1076](https://github.com/kimtk94/Codex/pull/1076) · [PR #1079](https://github.com/kimtk94/Codex/pull/1079) · [PR #1080](https://github.com/kimtk94/Codex/pull/1080)

2026-12-09 Weekly Quote business identity: the approval mail **Quotation ID (AMEA, including exact suffix)** is the grouping key; Quotation Name (QID) and Salesforce record ID identify the selected version and its own price/Active proof. Latest KST approval only, same-time different versions held. Older different-ID rows retained as SUPERSEDED outside current graph and current Quote lists, manual checkboxes preserved. Canonical historical approval mail/Sheets are not deleted or changed by the Feishu projection. An old week that loses all its evidenced approvals is zero, not legacy fallback. Recent approved versions of an already-known AMEA can be pending until new report evidence arrives. 

2026-12-09 fourth subscription: `Quotation Header` is one record per QID and SFDC record ID, independently staged in `SFDC Email Quotation Header Raw`; it does not replace `SFDC Email Quotation Raw` process rows. Use report's literal `Quotation Name` description in Weekly Quote Review, retaining mail QID in `Quote Name` and exact AMEA in `Quotation ID (AMEA)`. Direct tax-exclusive discounted USD/Active only with current exact two-ID match, owner/hash/freshness and received time after approval; zero is explicit, unmatched/stale remains on prior verified process policy, conflicting identities held. Existing three source slots remain required; fourth logged separately until first valid receipt. Historical one-digit KST hour normalized, no original mail changes. Feishu native drill-down uses its source table; visible columns configured on review grids, popup rendering still requires UI readback.

User-uploaded quotation header snapshots: the separate `SFDC Quotation Header Upload` and `SFDC Quotation Header Upload Audit` tabs are read-only inputs, not QQ ingest records. Verify one manifest, file-name time, explicit USER_UPLOAD state, count/unique keys and exact content SHA, and the existing authenticated opportunity/process evidence. Newest snapshot time wins as a whole (QQ wins ties); never merge old rows into a new report. User-upload provenance stays distinct in the Active and amount evidence fields. No manual tab is written by the automation. Source parity audit supports both origins.

## 2026-12-16 갱신 멈춘 표 정리
- 삭제 대상(정확한 ID+이름 허용 목록): Revenue Invoice Review, 프로젝트 운영 · 진행 중/완료·결제 (Quote), Automation Run History, 옛 그래프 대시보드, "[삭제 예정] SIF 상태" 차트.
- 실행: `.github/workflows/feishu-retire-stale-tables.yml` (plan → apply), 구현 `automation/feishu/retire_stale_tables.py`.
- 함께 중단: feishu-project-quote-operations, feishu-automation-run-history, feishu-revenue-review-pilot 워크플로와 전용 스크립트. 영업 홈 바로가기는 5개.
- Weekly Quote 그래프는 "Novogene 전체 현황" 대시보드에 유지.
