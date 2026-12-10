#!/usr/bin/env python3
"""Dashboard ordering is deterministic and never touches Base customer records."""
import unittest
from unittest import mock
import native_dashboard_cli as m

class LayoutTests(unittest.TestCase):
    def _items(self):
        return {"items":[{"name":name,
                          "type":kind,
                          "block_id":"cht"+str(i+101),
                          "position":dict(m.BLOCK_POSITIONS[name])}
                         for i,(name,kind,_) in enumerate(m.MAIN_BLOCKS)]}

    def test_every_block_is_in_the_grid_without_overlap(self):
        self.assertTrue(m.validate_dashboard_layout())
        self.assertEqual(len(m.BLOCK_POSITIONS),len(m.MAIN_BLOCKS))
        used=set()
        for item in m.BLOCK_POSITIONS.values():
            for x in range(item["x"],item["x"]+item["w"]):
                for y in range(item["y"],item["y"]+item["h"]):
                    self.assertNotIn((x,y),used)
                    used.add((x,y))

    def test_overview_reads_asof_counts_money_revenue_quote(self):
        names=sorted(m.BLOCK_POSITIONS,
                     key=lambda name:(m.BLOCK_POSITIONS[name]["y"],
                                      m.BLOCK_POSITIONS[name]["x"]))
        self.assertEqual(names[0],"운영 안내")
        order=["전체 프로젝트","미결제 프로젝트",
               "월별 Revenue · VAT 제외 · M KRW (K USD)",m.QUOTE_CHART_NAME]
        self.assertEqual(order,sorted(order,key=names.index))
        for name in m.PROJECT_PAGE_NAMES:
            self.assertNotIn(name,m.BLOCK_POSITIONS)

    def test_project_page_holds_lists_and_x_widgets(self):
        self.assertTrue(m.validate_dashboard_layout(m.PROJECT_PAGE_BLOCKS,m.PROJECT_PAGE_POSITIONS))
        names=[n for n,_,_ in m.PROJECT_PAGE_BLOCKS]
        self.assertEqual(names[:4],list(m.PROJECT_PAGE_NAMES))
        self.assertFalse([k for _,k,_ in m.PROJECT_PAGE_BLOCKS if k=="text"])
        self.assertFalse(set(names)&{n for n,_,_ in m.MAIN_BLOCKS})
        self.assertEqual(set(m.MOVED_OFF_OVERVIEW),set(m.PROJECT_PAGE_NAMES))

    def test_text_widgets_are_asof_line_and_quote_list_only(self):
        texts=[n for n,k,_ in [*m.MAIN_BLOCKS,*m.PROJECT_PAGE_BLOCKS] if k=="text"]
        self.assertEqual(texts,["운영 안내",m.QUOTE_NOTE_NAME,m.QUOTE_PREVIEW_NAME])

    def test_quote_preview_name_matches_its_writer(self):
        # Text check: importing the writer pulls network clients.
        import pathlib
        src=(pathlib.Path(__file__).parent/"quote_dashboard_preview.py").read_text(encoding="utf-8")
        self.assertIn('BLOCK_NAME="'+m.QUOTE_PREVIEW_NAME+'"',src)

    def test_unmanaged_trend_widgets_left_on_page_are_ignored(self):
        data=self._items()
        data["items"].append({"name":"SIF 상태","type":"pie",
                              "block_id":"chtOld1","position":{"x":8,"y":13,"w":4,"h":7}})
        with mock.patch.object(m,"cli") as call:
            m.apply_dashboard_layout("blkTest",data)
        call.assert_not_called()

    def test_exact_existing_layout_makes_no_mutating_calls(self):
        with mock.patch.object(m,"cli") as call:
            m.apply_dashboard_layout("blkTest",self._items())
        call.assert_not_called()

    def test_missing_block_fails_closed_before_reposition(self):
        data=self._items()
        data["items"].pop()
        with mock.patch.object(m,"cli") as call:
            with self.assertRaisesRegex(RuntimeError,"BLOCKS_MISSING"):
                m.apply_dashboard_layout("blkTest",data)
        call.assert_not_called()

    def test_reposition_moves_known_blocks_only_no_deletions(self):
        data=self._items()
        data["items"][0]["position"]["y"]=50
        with mock.patch.object(m,"cli",return_value=self._items()) as call:
            m.apply_dashboard_layout("blkTest",data)
        self.assertEqual(call.call_count,2*len(m.MAIN_BLOCKS)+1)
        calls=[p.args for p in call.call_args_list]
        self.assertTrue(all(p[0] in {"+dashboard-block-update",
                                     "+dashboard-block-list"} for p in calls))
        self.assertNotIn("+dashboard-block-delete",str(calls))
        self.assertNotIn("+record-update",str(calls))

    def test_duplicate_and_overlap_are_rejected(self):
        positions={name:dict(pos) for name,pos in m.PROJECT_PAGE_POSITIONS.items()}
        positions[m.SIF_MISSING_CARD]=dict(positions["프로젝트 공정별 현황"])
        with self.assertRaisesRegex(RuntimeError,"OVERLAP"):
            m.validate_dashboard_layout(m.PROJECT_PAGE_BLOCKS,positions)

if __name__=="__main__":
    unittest.main()
