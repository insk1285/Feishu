#!/usr/bin/env python3
"""Feishu-hosted X Project Dashboard; all values sourced from X Registry Base.

No AMEA-level progress percentages are projected onto X, and no ranking.
"""
import json
import os
import sys
from native_dashboard_cli import BASE,PROJECT_PAGE_TITLE,cli,find_named,ident,collect
from x_dashboard_specs import WIDGETS,CURRENT,MINE,scope

# X widgets live on the shared project-management page (two-page layout).
# The page owner (native_dashboard_cli) positions them; this keeps configs fresh.
NAME=PROJECT_PAGE_TITLE
def bid(block):
    for field in ("block_id","id"):
        v=block.get(field)
        if isinstance(v,str) and v.startswith(("cht","blk")):return v
    return ""

def find_block(root,name):
    found={bid(b):b for b in collect(root) if b.get("name")==name and bid(b)}
    if len(found)>1:raise RuntimeError("X_DASHBOARD_DUPLICATE_BLOCK")
    return next(iter(found.values())) if found else None

def main():
    if os.environ.get("FEISHU_BASE_APP_TOKEN")!=BASE:
        raise RuntimeError("REFUSE_OTHER_BASE")
    mode=os.environ.get("FEISHU_X_DASHBOARD_MODE","plan")
    if mode not in {"plan","apply"}:raise RuntimeError("X_DASHBOARD_BAD_MODE")
    listing=cli("+dashboard-list","--base-token",BASE)
    dashboard=find_named(listing,NAME)
    if mode=="plan":
        print("X_DASHBOARD_PLAN_PASS existing="+str(bool(dashboard))+
              " widgets="+str(len(WIDGETS))+" writes=0")
        return
    if not dashboard:
        # The page owner (native_dashboard_cli) creates the shared page; never
        # race it with a second create, which would leave two same-named pages.
        print("X_DASHBOARD_PAGE_NOT_READY writes=0 owner=native_dashboard_cli")
        return
    existing=cli("+dashboard-block-list","--base-token",BASE,"--dashboard-id",dashboard)
    created_count=updated_count=0
    for title,typ,config in WIDGETS:
        prior=find_block(existing,title)
        if prior:
            if typ=="text":
                # Keep warning copy current after rule/schema revisions.
                cli("+dashboard-block-update","--base-token",BASE,
                    "--dashboard-id",dashboard,"--block-id",bid(prior),
                    "--data-config",json.dumps(config,ensure_ascii=False,
                                               separators=(",",":")))
                updated_count+=1
                continue
            cli("+dashboard-block-update","--base-token",BASE,
                "--dashboard-id",dashboard,"--block-id",bid(prior),
                "--data-config",json.dumps(config,ensure_ascii=False,
                                           separators=(",",":")))
            updated_count+=1
            continue
        # The page owner (native_dashboard_cli) creates missing widgets and
        # places them; a second creator here raced it once and left copies.
        print("X_DASHBOARD_WIDGET_PENDING_OWNER name="+title)
    final=cli("+dashboard-block-list","--base-token",BASE,"--dashboard-id",dashboard)
    missing=[title for title,_,_ in WIDGETS if not find_block(final,title)]
    if missing:
        print("X_DASHBOARD_WIDGETS_PENDING_OWNER count="+str(len(missing))+" writes=config_only")
    print("X_DASHBOARD_APPLY_PASS id="+dashboard+
          " widgets="+str(len(WIDGETS))+
          " created="+str(created_count)+" updated="+str(updated_count)+
          " original_project_rows_written=0 VERCEL_REQUIRED=FALSE")
    print("X_DASHBOARD_URL=https://ocnz4cb25scn.feishu.cn/base/"+BASE)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("X_DASHBOARD_FAILED="+(
            str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),
            file=sys.stderr)
        sys.exit(1)
