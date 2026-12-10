#!/usr/bin/env python3
"""X project widget specs, shared by the project-management page owner and the
X registry workflow. All values come from the X Registry tables in the Sales Base.
No AMEA-level progress is projected onto X, and no ranking.
"""
CURRENT={"field_name":"Record State","operator":"is","value":"CURRENT"}
MINE={"field_name":"Owner Scope","operator":"is","value":"MY_VERIFIED"}
def scope(*conditions):
    return {"conjunction":"and","conditions":list(conditions)}
# No explanation text widget: the project-management page keeps notes minimal.
WIDGETS=[
  ("내 X 프로젝트 건수","statistics",{
      "table_name":"X Project Registry","count_all":True,
      "filter":scope(CURRENT,MINE)}),
  ("정확 연결된 내 X","statistics",{
      "table_name":"X Project Registry","count_all":True,
      "filter":scope(CURRENT,MINE,
                     {"field_name":"AMEA Link State","operator":"is",
                      "value":"EXACT_LIFECYCLE"})}),
  ("내 X 프로젝트 상태별 현황","bar",{
      "table_name":"X Project Registry","count_all":True,
      "group_by":[{"field_name":"Project Status","mode":"integrated"}],
      "filter":scope(CURRENT,MINE)}),
  ("확인된 SAM 연결 건수","statistics",{
      "table_name":"X Project Registry",
      "series":[{"field_name":"SAM Linked","rollup":"SUM"}],
      "filter":scope(CURRENT,MINE)}),
  ("내 X Invoice 건수","statistics",{
      "table_name":"X Invoice Ledger","count_all":True,
      "filter":scope(CURRENT,MINE)}),
  ("내 X 연결 상태","pie",{
      "table_name":"X Project Registry","count_all":True,
      "group_by":[{"field_name":"AMEA Link State","mode":"integrated"}],
      "filter":scope(CURRENT,MINE)}),
  ("내 즉시 확인 X","statistics",{
      "table_name":"X Project Registry","count_all":True,
      "filter":scope(CURRENT,MINE,
          {"field_name":"Exception Priority","operator":"is",
           "value":"P0_URGENT"})}),
  ("내 후속 확인 X","statistics",{
      "table_name":"X Project Registry","count_all":True,
      "filter":scope(CURRENT,MINE,
          {"field_name":"Attention State","operator":"is",
           "value":"REVIEW_REQUIRED"})}),
  ("내 30일 이상 날짜 메모 X","statistics",{
      "table_name":"X Project Registry","count_all":True,
      "filter":scope(CURRENT,MINE,
          {"field_name":"Dated Note Age Flag","operator":"is",
           "value":"DATED_NOTE_30D_PLUS"})}),
  ("내 X 예외 원인별 현황","bar",{
      "table_name":"X Project Registry","count_all":True,
      "group_by":[{"field_name":"Primary Reason","mode":"integrated"}],
      "filter":scope(CURRENT,MINE,
          {"field_name":"Attention State","operator":"is",
           "value":"REVIEW_REQUIRED"})}),

]

# All source counts (X projects, SAM, invoices) are integer quantities.
# Only statistics type accepts the official CLI number_format property.
for _name,_kind,_config in WIDGETS:
    if _kind=="statistics":
        _config["number_format"]={"formatName":"digital","precision":0}
