"""Offline tests for feishu_projects (no network)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import feishu_projects as F  # noqa: E402
import notion_store as N  # noqa: E402
from test_notion_store import FakeNotion  # noqa: E402


def board(amea, **kw):
    f = {"Source Key": f"PROJECT:{amea}", "Project": kw.get("project", "P"), "Service": kw.get("service", "mRNASeq"),
         "Institution": [{"text": "Inst", "type": "text"}], "Customer": "Kim", "Current Stage": kw.get("stage", "QC"),
         "Progress %": kw.get("progress", 40)}
    return f


class FeishuProjectsTests(unittest.TestCase):
    def test_approved_view(self):
        f = board("AMEA-1") | {"Workflow Lane": "PRODUCTION_ACTIVE", "SIF State": "APPROVED",
                               "PM Source Coverage": "CURRENT_INPUT"}
        self.assertIs(F.to_project(f)["SIF Approved"], True)
        for change in ({"Workflow Lane": "ARCHIVE"}, {"PM Data Check": "CONFLICT"},
                       {"SIF State": "SUBMITTED"}, {"PM Source Coverage": "OLD"}):
            self.assertIs(F.to_project(f | change)["SIF Approved"], False)
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        self.assertTrue({"최초 문의", "SIF Approved"} <= {v["name"] for v in n.views.values()})

    def test_services_mapping(self):
        self.assertEqual(F.services_of("mRNASeq"), ["NGS"])
        self.assertEqual(F.services_of("Olink Target 96"), ["Olink"])
        self.assertEqual(F.services_of("Untargeted Metabolomics"), ["LC-MS"])
        self.assertEqual(F.services_of("WGS + Proteomics"), ["NGS", "LC-MS"])
        self.assertEqual(F.services_of("Consulting"), ["기타"])
        self.assertEqual(F.services_of(""), [])

    def test_plan_creates_then_only_updates_changes(self):
        rows = [board("AMEA-1"), board("AMEA-2", service="Olink Explore"), {"Project": "no key"}, board("AMEA-1")]
        c, u, st = F.plan(rows, [])
        self.assertEqual((len(c), len(u), st["no_key"], st["duplicate"]), (2, 0, 1, 1))
        self.assertEqual(c[0]["기관"], "Inst")
        existing = [{"record_id": "r1", "fields": c[0] | {"서비스": ["NGS", "Olink"], "결과 요약": "manual"}},
                    {"record_id": "r2", "fields": c[1]}]
        c2, u2, st2 = F.plan([board("AMEA-1", progress=40.0), board("AMEA-2", service="Olink Explore", stage="Report")],
                             existing)
        self.assertEqual((c2, st2["unchanged"]), ([], 1))
        self.assertEqual(u2[0][0], "r2")
        self.assertEqual(set(u2[0][1]), {"진행 단계", "Feishu 갱신 시각"})  # 사람이 붙인 Olink 태그는 유지

    def test_sync_into_fake_notion(self):
        n = FakeNotion()
        n.setup(log=lambda *_: None)
        c, u, _ = F.plan([board("AMEA-9")], n.records(N.T_PROJ))
        n.create(N.T_PROJ, c)
        c2, u2, st = F.plan([board("AMEA-9")], n.records(N.T_PROJ))
        self.assertEqual((c2, u2, st["unchanged"]), ([], [], 1))
        self.assertIn("NGS 프로젝트", [v["name"] for v in n.views.values()])


if __name__ == "__main__":
    unittest.main()
