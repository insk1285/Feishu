#!/usr/bin/env python3
"""No real sales values; prove exact week gaps and live checkbox membership."""
import unittest
from decimal import Decimal as D
from xml.etree import ElementTree as ET
import weekly_quote_stacked_visual as v
from weekly_quote_live_chart import AMOUNT_FIELD, WINDOW
from weekly_quote_review import TOTAL_AMOUNT, PENDING_AMOUNT

WEEKS=["2026-11-06","2026-11-13","2026-11-20","2026-11-27","2026-12-04"]

def row(week,price,pending=False,exclude=False):
    f={"Chart Window":WINDOW,"Week Start":week,"합산 제외":exclude,
       "Quote Status":"UNKNOWN" if pending else "ACTIVE",
       "Approved AND Active":"UNVERIFIED" if pending else "YES",
       "SFDC IsActive":"UNVERIFIED" if pending else "1",
       AMOUNT_FIELD:None if pending else price,PENDING_AMOUNT:price if pending else None,
       TOTAL_AMOUNT:price}
    return (week,"","",f)

def data():
    rows=[row(w,2) for w in WEEKS]
    rows.append(row(WEEKS[2],None,True))
    rows.append(row(WEEKS[-1],3,True))
    return rows,{w:{"Reporting KRW Per USD":1500} for w in WEEKS}

class GapTests(unittest.TestCase):
    def test_incomplete_week_preserves_verified_but_not_total_point(self):
        rows,kpis=data()
        result=v.aggregate(rows,kpis)
        self.assertEqual(result[2]["verified"],D(2))
        self.assertEqual(result[2]["total_known"],D(2))
        self.assertIsNone(result[2]["total"])
        self.assertEqual(result[2]["total_missing"],1)
        self.assertEqual(result[2]["pending"],1)
        self.assertEqual(result[-1]["total"],D(5))
        svg=ET.fromstring(v.render_svg(result))
        ns={"s":"http://www.w3.org/2000/svg"}
        paths=[p for p in svg.findall("s:path",ns) if p.attrib.get("stroke-dasharray") and p.attrib.get("stroke-width")=="3"]
        self.assertEqual(len(paths),2)
        self.assertTrue(all(p.attrib["d"].count(" L")==1 for p in paths))
        points=[p for p in svg.findall("s:circle",ns) if p.attrib.get("fill")=="#e4a32c"]
        self.assertEqual(len(points),4)
        self.assertNotIn("467.5",[p.attrib["cx"] for p in points])

    def test_checkbox_and_price_resolution_restore_exact_total(self):
        rows,kpis=data()
        rows[-2][3]["합산 제외"]=True
        result=v.aggregate(rows,kpis)
        self.assertEqual(result[2]["total"],D(2))
        self.assertEqual(result[2]["pending"],0)
        rows[-2][3]["합산 제외"]=False
        rows[-2][3][TOTAL_AMOUNT]=4
        rows[-2][3][PENDING_AMOUNT]=4
        result=v.aggregate(rows,kpis)
        self.assertEqual(result[2]["total"],D(6))
        # Defense in depth if inconsistent input reaches the renderer.
        result[2]["total_missing"]=1
        svg=ET.fromstring(v.render_svg(result))
        ns={"s":"http://www.w3.org/2000/svg"}
        self.assertEqual(len([p for p in svg.findall("s:circle",ns) if p.attrib.get("fill")=="#e4a32c"]),4)

if __name__=="__main__":
    unittest.main()
