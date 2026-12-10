#!/usr/bin/env python3
"""Numbered names for the Project Progress Board's source-owned views.

The six views that had no number now continue the 00-07 sequence. Renames keep
each view's Feishu ID, so links, charts and shortcuts that use IDs are
unaffected. Writers and link checks that look views up by name accept either
the new or the previous name, so a deploy never needs a coordinated rename and
never creates a duplicate view.
"""

TABLE = "Project Progress Board"

# new name -> previous name
RENAMES = {
    "08 프로젝트별 진행률": "프로젝트별 진행률",
    "09 진행 중 프로젝트": "진행 중 프로젝트",
    "10 완료 · 결제 관리": "완료 · 결제 관리",
    "11 결제 완료 · 보관": "결제 완료 · 보관",
    "12 Prepayment · SIF 면제": "Prepayment · SIF 면제",
    "13 Quote 원문 검토": "Quote 원문 검토",
}
LEGACY = {old: new for new, old in RENAMES.items()}


def previous_name(name):
    """Previous name of a renamed view, or None."""
    return RENAMES.get(name)


def lookup(mapping, name):
    """View id by current name, falling back to the previous name."""
    return mapping.get(name) or mapping.get(RENAMES.get(name) or "")
