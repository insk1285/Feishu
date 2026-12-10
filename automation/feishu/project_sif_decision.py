#!/usr/bin/env python3
"""Manual project type and SIF work-queue routing; never a payment writer.

User selections describe the expected process, not evidence of bank receipt.
A verified full payment for the current invoice scope permits an operational
SIF exception even when the historical order of payment/start is unknown.
Actual SIF State, payment evidence, workflow lane and production stage are
untouched. Only the two advisory routing fields are returned.
"""
from decimal import Decimal, InvalidOperation
from project_settlement import cell, verified_full_payment, parsed_amount

DECISION="Prepayment 구분"
ROUTE="SIF 관리 구분"
STATUS="SIF 관리 상태"
CHOICES=("Prepayment","일반 SIF","확인 보류")
CHOICE_SPEC={"field_name":DECISION,"type":3,"property":{"options":[{"name":n} for n in CHOICES]}}
SCHEMA=((DECISION,3),(ROUTE,1),(STATUS,1))
VIEW_NAMES=("15 SIF 미제출 · 유형 확인","16 Prepayment · 결제·착수","17 SIF 승인 · 진행 팔로업")
VIEWS=((VIEW_NAMES[0],"Workflow Lane","PRODUCTION_ACTIVE","PM Source Coverage","CURRENT_INPUT",ROUTE,"SIF_REVIEW"),
       (VIEW_NAMES[1],"Workflow Lane","PRODUCTION_ACTIVE","PM Source Coverage","CURRENT_INPUT",ROUTE,"PREPAYMENT_PATH"),
       (VIEW_NAMES[2],"Workflow Lane","PRODUCTION_ACTIVE","PM Source Coverage","CURRENT_INPUT",ROUTE,"SIF_APPROVED_FOLLOWUP"))
SUBMITTED={"SUBMITTED","SUBMITTED_EVIDENCE"}
KNOWN_PREPAY_EVIDENCE={"CSS_PREPAYMENT_FLAG","FEISHU_EXACT_QUOTE","FEISHU_UNIQUE_X"}

def selected(raw):
    if raw is None or raw=="" or raw==[]:
        return ""
    if isinstance(raw,str):
        return raw if raw in CHOICES else "INVALID"
    if isinstance(raw,dict):
        raw=raw.get("name") or raw.get("text") or raw.get("value")
        return raw if isinstance(raw,str) and raw in CHOICES else "INVALID"
    if isinstance(raw,list) and len(raw)==1 and not isinstance(raw[0],list):
        return selected(raw[0])
    return "INVALID"

def invoice_ids(fields):
    values=cell(fields,"Payment Invoice No").split(";")
    return {v.strip() for v in values if v.strip()}

def explicit_zero(value):
    if value is None or isinstance(value,bool):
        return False
    try:
        v=Decimal(str(value).replace(",","").strip())
        return v.is_finite() and v==0
    except (ValueError,InvalidOperation):
        return False

def full_current_payment(evidence,billing):
    """Require current exact invoice set, gross amount, zero balance, receipt.

    The caller passes freshly verified source matches or user-owned receipt
    evidence and the current independently read billing context. Historical
    automatic receipt without a current match is explicitly revoked there.
    """
    if not verified_full_payment(evidence):
        return False
    ids=invoice_ids(billing)
    if not ids or ids!=invoice_ids(evidence):
        return False
    gross=parsed_amount(cell(billing,"Invoice Gross KRW"))
    if gross is None or gross!=parsed_amount(cell(evidence,"Verified Invoice KRW")):
        return False
    return explicit_zero(billing.get("Outstanding Balance KRW"))

def derive(row,original,evidence,billing):
    """The choice is read only from the previously persisted user field."""
    def out(route,status):
        return {ROUTE:route,STATUS:status}
    if cell(row,"PM Source Coverage")!="CURRENT_INPUT":
        return out("OUT_OF_SCOPE","SOURCE_REVIEW")
    if cell(row,"Workflow Lane")!="PRODUCTION_ACTIVE":
        return out("OUT_OF_SCOPE","NON_ACTIVE")
    sif=cell(row,"SIF State")
    # Approval overrides any prepayment hiding rule, including verified paid.
    # Never use mere submission as approval or change payment/production status.
    if sif=="APPROVED":
        return out("SIF_APPROVED_FOLLOWUP","SIF_APPROVED_PRODUCTION_FOLLOWUP")
    if sif in SUBMITTED:
        return out("SIF_CONFIRMED","SIF_SUBMISSION_EVIDENCE")
    choice=selected((original or {}).get(DECISION))
    source_prepay=(cell(row,"Prepayment")=="YES" and
                   cell(row,"Prepayment Evidence") in KNOWN_PREPAY_EVIDENCE)
    paid=full_current_payment(evidence or {},billing or {})
    # A full current receipt permits SIF queue exclusion without claiming
    # that the actual payment preceded the start date.
    if paid:
        return out("PREPAYMENT_PATH","PREPAYMENT_PAID_VERIFIED" if
                   source_prepay or choice=="Prepayment" else "PAID_SIF_EXCEPTION")
    if choice=="INVALID":
        return out("SIF_REVIEW","DECISION_VALUE_REVIEW")
    if choice=="일반 SIF" and source_prepay:
        return out("SIF_REVIEW","TYPE_EVIDENCE_CONFLICT")
    if choice=="Prepayment" or source_prepay:
        return out("PREPAYMENT_PATH","PREPAYMENT_PAYMENT_EVIDENCE_REVIEW" if
                   verified_full_payment(evidence or {}) else "PREPAYMENT_PAYMENT_UNVERIFIED")
    if choice=="일반 SIF":
        return out("SIF_REVIEW","SIF_REQUIRED")
    if choice=="확인 보류":
        return out("SIF_REVIEW","DECISION_DEFERRED")
    return out("SIF_REVIEW","PROJECT_TYPE_UNDECIDED")
