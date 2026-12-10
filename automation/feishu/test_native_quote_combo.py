#!/usr/bin/env python3
"""The weekly Quote surface must be a single verified four-week combo."""
import unittest
from native_dashboard_cli import (
    BLOCKS, TREND_BLOCKS, QUOTE_CHART_NAME, LEGACY_REDUNDANT_QUOTE_WIDGETS,
    LEGACY_QUOTE_ALIASES, legacy_dashboard_block,
)

class QuoteComboTests(unittest.TestCase):
    def test_one_recent_four_week_quote_chart(self):
        self.assertFalse([name for name,kind,_ in BLOCKS if kind=="combo"])
        combos=[(name,config) for name,kind,config in TREND_BLOCKS if kind=="combo"]
        self.assertEqual(len(combos),1)
        name,cfg=combos[0]
        self.assertEqual(name,QUOTE_CHART_NAME)
        self.assertIn("계산 K USD",name)
        self.assertIn("이번 주",name)
        self.assertEqual(cfg["table_name"],"Weekly Quote Review")
        self.assertEqual(cfg["series"],[
            {"field_name":"검증 완료 건수","rollup":"SUM"},
            {"field_name":"검증 대기 건수","rollup":"SUM"},
            {"field_name":"참고 금액 K USD","rollup":"SUM"},
        ])
        self.assertEqual(cfg["group_by"][0]["field_name"],"Week Start")
        self.assertEqual(cfg["group_by"][0]["sort"],{"type":"group","order":"asc"})
        self.assertEqual(cfg["filter"]["conditions"],[
            {"field_name":"Chart Window","operator":"is",
             "value":"RECENT_4_PLUS_CURRENT"},
            {"field_name":"합산 제외","operator":"is","value":False},
        ])
        self.assertNotIn(name,LEGACY_REDUNDANT_QUOTE_WIDGETS)
        self.assertEqual(len([x for x in TREND_BLOCKS if x[0]=="Quote 계산 기준" and x[1]=="text"]),1)

    def test_quote_amount_disclaimer_preserved(self):
        advisory=[c["text"] for n,k,c in TREND_BLOCKS if k=="text" and n=="Quote 계산 기준"]
        self.assertEqual(len(advisory),1)
        self.assertIn("추정치",advisory[0])
        self.assertIn("이번 주",advisory[0])
        self.assertIn("Revenue",advisory[0])
        self.assertIn("0원이라고 해석하면 안",advisory[0])

    def test_monthly_revenue_dual_currency_is_preserved(self):
        monthly=next(c for name,kind,c in TREND_BLOCKS
                     if name=="월별 Revenue · VAT 제외 · M KRW (K USD)")
        self.assertEqual(monthly["series"],[
            {"field_name":"Net Revenue M KRW","rollup":"SUM"},
            {"field_name":"Net Revenue K USD","rollup":"SUM"},
        ])
        self.assertTrue(all(
            c["number_format"]=={"formatName":"digital","precision":0}
            for name,kind,c in BLOCKS
            if kind=="statistics" and c.get("count_all")))
        self.assertEqual(len([x for x in TREND_BLOCKS if x[1]=="combo"]),1)

    def test_obsolete_blocks_only_named_and_typed(self):
        self.assertIn("KOREA · Quote Count / Value (K USD)",LEGACY_QUOTE_ALIASES)
        self.assertEqual(LEGACY_REDUNDANT_QUOTE_WIDGETS["Weekly 승인 Quote"],
                         "column")
        self.assertEqual(LEGACY_REDUNDANT_QUOTE_WIDGETS[
            "KOREA · Quote Count / Value (M KRW)"],"combo")
        items={"items":[{"name":"Weekly 승인 Quote",
                         "block_id":"chtOld","type":"column"},
                        {"name":"Monthly Revenue","block_id":"chtKeep",
                         "type":"line"}]}
        self.assertEqual(legacy_dashboard_block(items,"Weekly 승인 Quote",
                                                  "column"),"chtOld")
        self.assertIsNone(legacy_dashboard_block(items,"Unknown","combo"))
        with self.assertRaisesRegex(RuntimeError,"TYPE_MISMATCH"):
            legacy_dashboard_block(items,"Weekly 승인 Quote","combo")

if __name__=="__main__":unittest.main()
