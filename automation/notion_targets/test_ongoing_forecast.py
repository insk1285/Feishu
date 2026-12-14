"""Synthetic owner, contract, pagination and non-destructive update cases."""
from contextlib import redirect_stdout
import io
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import ongoing_forecast as forecast
from ongoing_plan import plan
from test_ongoing_plan import KEY, board, page

URL = "https://ocnz4cb25scn.jp.feishu.cn/sheets/TestBook?table=tblTest&view=vewTest"
ROW = {"Sales": "Taehoon Kim", "Project Name": "Study-" + KEY + " (resend)", "Contract No.": "H209SC123456"}
LINK = {"Contract No": ROW["Contract No."], "AMEA": KEY, "Source Key": "PROJECT:" + KEY}


class ForecastTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_explicit_amea_or_consistent_contract(self):
        for row in [ROW, ROW | {"Project Name": ""}, ROW | {"Contract No.": "", "Sales": ["Taehoon Kim"]}]:
            self.assertEqual(forecast.forecast_keys([row, row], [LINK], {KEY}), {KEY})

    def test_foreign_sales_ambiguous_or_different_version(self):
        rows = [ROW | {"Sales": "Other", "Collected Person": "Taehoon Kim"},
                ROW | {"Project Name": KEY[:-2]}, ROW | {"Project Name": KEY + " AMEA1234567"},
                ROW | {"Contract No.": "", "Project Name": "Study"}]
        self.assertFalse(forecast.forecast_keys(rows, [LINK], {KEY}))
        other = LINK | {"AMEA": "AMEA0000002", "Source Key": "PROJECT:AMEA0000002"}
        self.assertFalse(forecast.forecast_keys([ROW], [LINK, other], {KEY}))

    @patch("ongoing_forecast.request")
    def test_view_and_pagination_required(self, request):
        sheet = {"blockInfo": {"blockType": "BITABLE_BLOCK", "blockToken": "TestBase_tblTest"}}
        meta = {"sheets": [{"sheetId": "other"}, sheet]}
        first = {"items": [{"fields": ROW}], "has_more": True, "page_token": "next"}
        last = {"items": [], "has_more": False}
        request.side_effect = [meta, first, last]
        self.assertEqual(forecast.read_forecast("test", URL, [], {KEY}), {KEY})
        self.assertIn("TestBook/metainfo", request.call_args_list[0].args[0])
        for call in request.call_args_list[1:]:
            path, = call.args
            self.assertNotIn("body", call.kwargs)
            self.assertIn("apps/TestBase/tables/tblTest/records", path)
            self.assertEqual(parse_qs(urlsplit(path).query)["view_id"], ["vewTest"])
        request.side_effect = [meta, first, RuntimeError("HTTP_STATUS_400_FEISHU_CODE_91403")]
        self.assertFalse(forecast.read_forecast("test", URL, [], {KEY}))
        request.side_effect = [{"sheets": [sheet, sheet]}]
        self.assertFalse(forecast.read_forecast("test", URL, [], {KEY}))
        self.assertEqual(forecast.error_code(RuntimeError("secret")), "RuntimeError")

    def test_one_way_checkbox_and_pause(self):
        evidence = {KEY: {"Forecast": True}}
        created = plan([board()], [], evidence)[0][0]
        self.assertIs(created["Forecast"], True)
        old = page(**created)
        self.assertEqual(plan([board()], [old], {})[1], [])
        old["fields"]["Forecast"] = False
        self.assertEqual(plan([board()], [old], evidence)[1], [("row", {"Forecast": True})])
        old["fields"]["Sync"] = False
        self.assertEqual(plan([board()], [old], evidence)[1], [])
