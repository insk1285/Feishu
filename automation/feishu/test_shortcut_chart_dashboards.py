#!/usr/bin/env python3
"""Isolated regression tests for Feishu chart-only dashboard shortcuts."""
import unittest
import tempfile
from pathlib import Path
from unittest import mock
import shortcut_chart_dashboards as s


class ChartShortcutTests(unittest.TestCase):
    def test_charts_match_real_source_configs(self):
        self.assertEqual(len(s.CHARTS),2)
        by_key={key:(kind,source) for key,_,_,_,_,kind,source in s.CHARTS}
        self.assertEqual(by_key,{
            "MONTHLY_TREND":("line","Monthly Tax Invoice"),
            "WEEKLY_TREND":("combo","Weekly Quote Review"),
        })
        for _,_,_,chart,note,kind,source in s.CHARTS:
            components=s.expected_components(chart,note,kind,source)
            self.assertEqual(components[0][1],kind)
            self.assertEqual(components[0][2]["table_name"],source)
            if kind=="line":
                # No long note on the overview; the month list sits under the chart.
                self.assertEqual(len(components),2)
                self.assertEqual(components[1][0],s.MONTHLY_LIST_NAME)
                self.assertEqual(components[1][1],"ranking")
                self.assertEqual(components[1][2]["table_name"],"Monthly Tax Invoice")
                self.assertEqual(components[1][2]["series"][0]["field_name"],"Net Revenue M KRW")
            else:
                self.assertEqual(components[1][1],"text")

    def test_both_charts_live_on_the_overview_page(self):
        self.assertEqual({row[2] for row in s.CHARTS},{s.OVERVIEW_TITLE})

    def test_weekly_link_note_is_short(self):
        url="https://ocnz4cb25scn.feishu.cn/base/IpMkbUD0vaFqtYs93a3csXtdn1b?table=tblReview&view=vewFive"
        note=s.expected_components(s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review",url)[1]
        self.assertIn(url,note[2]["text"])
        self.assertNotIn("추정치",note[2]["text"])

    def test_weekly_scope_does_not_select_monthly(self):
        self.assertEqual([row[0] for row in s.selected_charts("weekly")],["WEEKLY_TREND"])
        self.assertEqual(len(s.selected_charts("all")),2)
        with self.assertRaisesRegex(RuntimeError,"UNSUPPORTED_SCOPE"):
            s.selected_charts("other")

    def test_currency_preview_persisted_exactly(self):
        expected=((s.BLOCK_NAME,"text",{"text":"M KRW (K USD) / 1.5 M KRW (1 K USD)"}),)
        existing={"items":[{"name":s.BLOCK_NAME,"type":"text","block_id":"blk123"}]}
        good={"block":{"data_config":expected[0][2]}}
        with mock.patch.object(s,"cli",side_effect=[existing,{"ok":True},existing,good]):
            self.assertEqual(s.verify_components("blkWeek",expected,True),0)
        stale={"block":{"data_config":{"text":"old"}}}
        with mock.patch.object(s,"cli",side_effect=[existing,{"ok":True},existing]+[stale]*4), \
             mock.patch.object(s.time,"sleep"):
            with self.assertRaisesRegex(RuntimeError,"CURRENCY_PREVIEW_READBACK_FAILED"):
                s.verify_components("blkWeek",expected,True)

    def test_currency_preview_requires_all_exact_week_rows(self):
        header="읽기 전용 · 합산 제외 · M KRW (K USD)"
        rows=["- 2026-11-"+str(day).zfill(2)+" 시작: 승인 2건 / 합산 1건 / 체크 제외 1건 / 1.5 M KRW (1 K USD) / 1 USD=1500 KRW"
              for day in (2,9,16,23,30)]
        text="\n".join([header,*rows])
        normalized="<p>"+header+"</p>"+ "".join("<p>"+row.replace("- ","",1)+"</p>" for row in rows)
        self.assertTrue(s.preview_readback_matches(text,normalized))
        self.assertFalse(s.preview_readback_matches(text,normalized.replace("1.5 M KRW","1.6 M KRW",1)))
        self.assertFalse(s.preview_readback_matches(text,"\n".join([header,*rows[:-1]])))
        self.assertFalse(s.preview_readback_matches(text,text+"\n"+rows[0]))
        self.assertFalse(s.preview_readback_matches(text,text.replace("합산 1건","합산 0건",1)))

    def test_flattened_preview_preserves_all_amounts_and_counts(self):
        rows=["- 2026-11-"+str(day).zfill(2)+" 시작: 승인 2건 / 합산 1건 / 1.5 M KRW (1 K USD)" for day in (2,9,16,23,30)]
        expected="\n".join(["### 읽기 전용 · 합산 제외 · M KRW (K USD)",*rows,"안내"])
        observed=" ".join([ "읽기 전용 · 합산 제외 · M KRW (K USD)",*rows,"안내"])
        self.assertTrue(s.preview_readback_matches(expected,observed))
        self.assertFalse(s.preview_readback_matches(expected,observed.replace("1.5 M KRW","1.6 M KRW",1)))
        self.assertFalse(s.preview_readback_matches(expected,observed+" "+rows[0]))
        shape=s.preview_diagnostics(expected,[observed])
        self.assertEqual(shape["candidate_shapes"][0]["date_anchors"],5)
        self.assertEqual(shape["candidate_shapes"][0]["exact_week_substrings"],5)
        self.assertNotIn("1.5 M KRW",str(shape))

    def test_provider_removes_line_boundaries_without_altering_content(self):
        intro=["## 실제 Quote 검토 · 편집 방법",
               "**이 텍스트는 읽기 전용입니다.**",
               "**수정하려면:** 합산 제외 체크",
               "Native 그래프의 총액 계열은 빈값 표시 검증 전까지 보류합니다.",
               "", "### 최근 5주 M KRW (K USD)"]
        rows=["- 2026-11-"+str(day).zfill(2)+" 시작: 승인 2건 / 합산 1건 / 1.5 M KRW (1 K USD)" for day in (2,9,16,23,30)]
        suffix="그래프는 원본 Quote Review의 합산 제외 체크를 직접 반영합니다."
        expected="\n".join([*intro,*rows,"",suffix])
        stored=expected.replace("\n","")
        self.assertEqual(len(expected)-len(stored),expected.count("\n"))
        self.assertTrue(s.joined_preview_matches(expected,stored))
        self.assertTrue(s.preview_readback_matches(expected,stored))
        rendered=stored.replace("## ","",1).replace("### ","").replace("**","").replace("- 2026","2026")
        self.assertTrue(s.joined_preview_matches(expected,rendered))
        self.assertTrue(s.preview_readback_matches(expected,rendered))
        for wrong in (stored.replace("1.5 M KRW","1.6 M KRW",1),
                      stored.replace("1.5 M KRW","1. 5 M KRW",1),
                      stored.replace("합산 1건","합산 0건",1),
                      stored.replace(rows[0],"",1),
                      stored+rows[0],stored.replace(suffix,"잘못된 안내"),
                      stored.replace("보류합니다.","표시합니다.")):
            self.assertFalse(s.joined_preview_matches(expected,wrong))
            self.assertFalse(s.preview_readback_matches(expected,wrong))
        shape=s.preview_diagnostics(expected,[stored])
        self.assertTrue(shape["candidate_shapes"][0]["joined_full_body_match"])
        self.assertEqual(shape["candidate_shapes"][0]["newline_char_deficit"],0)
        self.assertNotIn("1.5 M KRW",str(shape))

    def test_readback_retries_only_reads_until_content_matches(self):
        text="M KRW (K USD) / 1.5 M KRW (1 K USD)"
        old={"block":{"data_config":{"text":"old"}}}
        new={"block":{"data_config":{"text":text}}}
        with mock.patch.object(s,"cli",side_effect=[old,new]) as cli, \
             mock.patch.object(s.time,"sleep") as sleep:
            s.verify_currency_preview("blkWeek","blkText",text)
        self.assertEqual(cli.call_count,2)
        self.assertTrue(all(call.args[0]=="+dashboard-block-get" for call in cli.call_args_list))
        sleep.assert_called_once_with(2)

    def test_existing_identity_export_does_not_assert_content_success(self):
        dashboards={"items":[{"name":s.OVERVIEW_TITLE,"dashboard_id":"blk0"}]}
        ids=s.existing_dashboard_ids(dashboards,s.CHARTS)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"env"
            with mock.patch.dict(s.os.environ,{"GITHUB_ENV":str(path)}):
                s.export_dashboard_ids(ids)
            self.assertEqual(set(path.read_text().splitlines()),{
                row[1]+"=blk0" for row in s.CHARTS})

    def test_missing_widgets_created_then_verified(self):
        name,kind,config=s.expected_components(
            s.CHARTS[0][3],s.CHARTS[0][4],"line","Monthly Tax Invoice")[0]
        after={"items":[{"name":name,"type":kind,"block_id":"cht123"},
                        {"name":s.MONTHLY_LIST_NAME,"type":"ranking","block_id":"cht789"}]}
        with mock.patch.object(s,"cli",side_effect=[
            {"items":[]},{"ok":True},{"ok":True},after]) as cli:
            count=s.verify_components("blkNew",s.expected_components(
                s.CHARTS[0][3],s.CHARTS[0][4],"line","Monthly Tax Invoice"),True)
        self.assertEqual(count,2)
        self.assertEqual(cli.call_count,4)

    def test_existing_chart_avoids_writes(self):
        comp=s.expected_components(
            s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review")
        existing={"items":[{"name":name,"type":kind,"block_id":"cht"+str(i)}
                          for i,(name,kind,_) in enumerate(comp)]}
        stored={"block":{**existing["items"][0],"data_config":comp[0][2]}}
        with mock.patch.object(s,"cli",side_effect=[existing,stored,{"ok":True},existing]) as cli:
            self.assertEqual(s.verify_components("blkOld",comp,True),0)
            self.assertEqual(cli.call_count,4)
            updates=[c for c in cli.call_args_list if c.args[0]=="+dashboard-block-update"]
            self.assertEqual(len(updates),1)
            self.assertIn("cht1",updates[0].args)

    def test_migrate_same_combo_id_and_preserve_later_style(self):
        name,_,cfg=s.expected_components(s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review")[0]
        old=dict(cfg,series=[{"field_name":"실시간 집계용 건수","rollup":"SUM"},
                            {"field_name":"참고 금액 K USD","rollup":"SUM"}])
        def response(config):
            return {"block":{"name":name,"type":"combo","block_id":"chtKeep","data_config":config}}
        with mock.patch.object(s,"cli",side_effect=[response(old),{},response(cfg)]) as cli:
            s.reconcile_quote_series("blkWeek","chtKeep",name,cfg,True)
            self.assertEqual(cli.call_count,3)
            self.assertIn("chtKeep",cli.call_args_list[1].args)
        styled=dict(cfg,series=[dict(item,style={"ui_owned":True}) for item in cfg["series"]])
        self.assertEqual(s.quote_config_patch(styled,cfg),{})

    def test_single_select_filter_list_readback_is_not_drift(self):
        name,_,cfg=s.expected_components(s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review")[0]
        stored_conditions=[dict(row,value=[row["value"]]) if isinstance(row["value"],str) else dict(row)
                           for row in cfg["filter"]["conditions"]]
        stored=dict(cfg,filter={"conjunction":"and","conditions":list(reversed(stored_conditions))})
        self.assertEqual(s.quote_config_patch(stored,cfg),{})
        widened=dict(cfg,filter={"conjunction":"and","conditions":[
            dict(stored_conditions[0],value=[stored_conditions[0]["value"][0],"ALL"]),*stored_conditions[1:]]})
        self.assertIn("filter",s.quote_config_patch(widened,cfg))
        flipped=dict(cfg,filter={"conjunction":"and","conditions":[
            stored_conditions[0],dict(stored_conditions[1],value=True)]})
        self.assertIn("filter",s.quote_config_patch(flipped,cfg))

    def test_unsafe_partial_total_is_removed_and_readback_retried(self):
        name,_,cfg=s.expected_components(s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review")[0]
        unsafe=dict(cfg,series=[*cfg["series"],{"field_name":"검증 대기 포함 총액 K USD","rollup":"SUM"}])
        self.assertTrue(s.config_diagnostics(unsafe,cfg)["unsafe_total_series_present"])
        def response(config):
            return {"block":{"name":name,"type":"combo","block_id":"chtKeep","data_config":config}}
        with mock.patch.object(s,"cli",side_effect=[response(unsafe),{},response(unsafe),response(cfg)]) as cli, \
             mock.patch.object(s.time,"sleep") as sleep:
            s.reconcile_quote_series("blkWeek","chtKeep",name,cfg,True)
            self.assertEqual(cli.call_count,4)
            self.assertEqual(sum(c.args[0]=="+dashboard-block-update" for c in cli.call_args_list),1)
            sleep.assert_called_once_with(2)

    def test_existing_weekly_editor_link_readback_passes_without_duplicate_widget(self):
        url="https://ocnz4cb25scn.feishu.cn/base/IpMkbUD0vaFqtYs93a3csXtdn1b?table=tblReview&view=vewFive"
        components=s.expected_components(
            s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review",url)
        self.assertEqual(len(components),2)
        existing={"items":[{"name":name,"type":kind,"block_id":"cht"+str(i)}
                           for i,(name,kind,_) in enumerate(components)]}
        stored={"block":{"name":components[1][0],"type":"text",
                         "data_config":components[1][2]}}
        combo={"block":{**existing["items"][0],"data_config":components[0][2]}}
        with mock.patch.object(s,"cli",side_effect=[
                existing,combo,{"ok":True},existing,stored]) as cli:
            self.assertEqual(s.verify_components("blkWeek",components,True),0)
        self.assertEqual(cli.call_count,5)

    def test_existing_weekly_editor_link_wrong_readback_blocks(self):
        url="https://ocnz4cb25scn.feishu.cn/base/IpMkbUD0vaFqtYs93a3csXtdn1b?table=tblReview&view=vewFive"
        components=s.expected_components(
            s.CHARTS[1][3],s.CHARTS[1][4],"combo","Weekly Quote Review",url)
        existing={"items":[{"name":name,"type":kind,"block_id":"cht"+str(i)}
                           for i,(name,kind,_) in enumerate(components)]}
        stored={"block":{"name":components[1][0],"type":"text",
                         "data_config":{"text":"No editor link"}}}
        combo={"block":{**existing["items"][0],"data_config":components[0][2]}}
        with mock.patch.object(s,"cli",side_effect=[
                existing,combo,{"ok":True},existing,stored]):
            with self.assertRaisesRegex(RuntimeError,"EDITABLE_LINK_READBACK_FAILED"):
                s.verify_components("blkWeek",components,True)

    def test_identity_and_types_fail_closed(self):
        with mock.patch.object(s,"cli",return_value={"items":[
            {"name":s.CHARTS[0][3],"type":"table","block_id":"cht001"}]}):
            with self.assertRaisesRegex(RuntimeError,"TYPE_MISMATCH"):
                s.verify_components("blkBad",s.expected_components(
                    s.CHARTS[0][3],s.CHARTS[0][4],"line","Monthly Tax Invoice"),True)

if __name__=="__main__":
    unittest.main()
