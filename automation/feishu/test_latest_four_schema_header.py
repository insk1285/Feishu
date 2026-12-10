"""Safe Feishu header diagnostics; no Feishu API access or values."""
import pathlib
import sys
import unittest
sys.path.insert(0,str(pathlib.Path(__file__).parent))
from latest_four_schema_audit import header_fingerprint, nontext_header_positions, array_header_evidence, previous_etax_sheet

class HeaderDiagnosticTests(unittest.TestCase):
    def test_duplicates_report_positions_without_values(self):
        fingerprint,width,pairs=header_fingerprint(["Invoice","Balance","Invoice",""])
        self.assertEqual(width,4)
        self.assertEqual(pairs,[(1,3)])
        self.assertEqual(len(fingerprint),16)
        self.assertNotIn("Invoice",fingerprint)
    def test_casefold_and_spaces_are_duplicate(self):
        _,_,pairs=header_fingerprint([" amount ","AMOUNT","Unique"])
        self.assertEqual(pairs,[(1,2)])
    def test_payment_trailing_duplicates_review_only(self):
        from latest_four_schema_audit import validate_header_scope
        header=["canonical_"+str(i) for i in range(1,18)]+["Formula"]*35
        _,_,pairs=header_fingerprint(header)
        self.assertEqual(len(pairs),34)
        self.assertEqual(validate_header_scope("Payment Outstanding",header,pairs),
                         "REVIEW_NONCANONICAL_TRAILING_DUPLICATES")
    def test_prepayment_tail_safe_review(self):
        from latest_four_schema_audit import validate_header_scope
        header=["Prepay"+str(i) for i in range(1,20)]+["Formula"]*33
        _,_,pairs=header_fingerprint(header)
        self.assertEqual(pairs[0],(20,21))
        self.assertEqual(validate_header_scope("Prepayments",header,pairs),
                         "REVIEW_NONCANONICAL_TRAILING_DUPLICATES")
    def test_prepayment_core_duplicate_still_blocked(self):
        from latest_four_schema_audit import validate_header_scope
        header=["Prepay"+str(i) for i in range(1,20)]+["Formula"]*33
        header[10]=header[9]
        _,_,pairs=header_fingerprint(header)
        with self.assertRaisesRegex(RuntimeError,"Duplicate nonempty header"):
            validate_header_scope("Prepayments",header,pairs)

    def test_payment_duplicate_in_core_still_fails(self):
        from latest_four_schema_audit import validate_header_scope
        header=["canonical_"+str(i) for i in range(1,18)]+["Formula"]*35
        header[4]=header[3]
        _,_,pairs=header_fingerprint(header)
        with self.assertRaisesRegex(RuntimeError,"Duplicate nonempty header"):
            validate_header_scope("Payment Outstanding",header,pairs)
    def test_payment_missing_core_header_still_fails(self):
        from latest_four_schema_audit import validate_header_scope
        header=["canonical_"+str(i) for i in range(1,18)]+["Formula"]*35
        header[16]=""
        _,_,pairs=header_fingerprint(header)
        with self.assertRaisesRegex(RuntimeError,"Missing canonical header"):
            validate_header_scope("Payment Outstanding",header,pairs)
    def test_all_four_formats_reported_even_if_receipt_blocked(self):
        import contextlib
        import io
        import os
        from unittest.mock import patch
        import latest_four_schema_audit as mod
        selections={fmt:{"sheet_id":slug} for fmt,slug in (
            ("Payment Outstanding","po"),("Payment Receipt","pr"),
            ("eTax Invoice","et"),("Prepayments","pp"))}
        headers={
            "po":["Pay"+str(i) for i in range(1,18)]+["Formula"]*35,
            "pr":["Deposit Date"]+["Repeat"]*51,
            "et":["eTax"]*34+[{"private_key":"private_value"}]+[None]*17,
            "pp":["Prepay"+str(i) for i in range(1,53)],
        }
        def fake_api(path,bearer=None,payload=None):
            if payload is not None:
                return {"tenant_access_token":"dummy"}
            if "sheets/query" in path:
                return {"sheets":[]}
            for slug,rows in headers.items():
                if slug+"!A1:AZ1" in path or slug+"!A2:AZ2" in path:
                    return {"valueRange":{"values":[rows]}}
            raise AssertionError("Unexpected mocked Feishu route")
        stream=io.StringIO()
        with patch.object(mod,"api",side_effect=fake_api), patch.object(
            mod,"select",return_value=(selections,0)), patch.dict(os.environ,{
            "FEISHU_APP_ID":"dummy","FEISHU_APP_SECRET":"dummy"}):
            with contextlib.redirect_stdout(stream):
                with self.assertRaisesRegex(RuntimeError,"HEADER_VALIDATION_BLOCKED_FORMATS=Payment Receipt,eTax Invoice"):
                    mod.main()
        output=stream.getvalue()
        self.assertIn("SCHEMA_HEADER_BLOCKED: Payment Receipt",output)
        self.assertIn("FORMAT: Prepayments",output)
        self.assertIn("FORMAT: eTax Invoice",output)
        self.assertIn("SCHEMA_AUDIT: REVIEW_REQUIRED",output)
        self.assertNotIn("Deposit Date",output)
        self.assertIn('HEADER_NON_TEXT_STRUCTURE: eTax Invoice {"cells": [{"position": 35, "type": "OBJECT"}], "row": 2}',output)
        self.assertNotIn("private",output)

    def test_other_formats_duplicate_always_fail(self):
        from latest_four_schema_audit import validate_header_scope
        header=["Deposit Date","Deposit Date","Amount (KRW)","CMS No.","","Date","CMS No.","Amount","","Date","Customer Name","Amount","CMS No."]
        _,_,pairs=header_fingerprint(header)
        with self.assertRaisesRegex(RuntimeError,"Duplicate within Receipt panel"):
            validate_header_scope("Payment Receipt",header,pairs)

    def test_empty_header_still_fails(self):
        with self.assertRaisesRegex(RuntimeError,"Empty header"):
            header_fingerprint([""," ",""])
    def test_blank_columns_not_duplicates(self):
        _,n,pairs=header_fingerprint(["A","","","B"])
        self.assertEqual(n,4)
        self.assertEqual(pairs,[])

    def test_feishu_json_null_is_not_a_literal_duplicate_label(self):
        from latest_four_schema_audit import validate_header_scope
        _,width,pairs=header_fingerprint(["Deposit Date",None,None,None])
        self.assertEqual(width,4)
        self.assertEqual(pairs,[])
        with self.assertRaisesRegex(RuntimeError,"Missing canonical header"):
            validate_header_scope("Payment Receipt",["Deposit Date"]+[None]*51,pairs)

    def test_no_duplicate_still_requires_canonical_core(self):
        from latest_four_schema_audit import validate_header_scope
        header=["Unique"+str(i) for i in range(1,17)]+[""]+["Tail"]*35
        with self.assertRaisesRegex(RuntimeError,"Missing canonical header"):
            validate_header_scope("Payment Outstanding",header,[])

    def test_receipt_panels_need_all_three_identity_groups(self):
        from latest_four_schema_audit import validate_header_scope
        header=["A","B","C","D","","F","G","H","","J","","L","M"]
        with self.assertRaisesRegex(RuntimeError,"column_positions=11"):
            validate_header_scope("Payment Receipt",header,[])

    def test_etax_paid_and_issued_columns_cannot_be_missing(self):
        from latest_four_schema_audit import validate_header_scope
        header=["Core"+str(i) for i in range(1,36)]
        header[32]=None
        with self.assertRaisesRegex(RuntimeError,"column_positions=33"):
            validate_header_scope("eTax Invoice",header,[])

    def test_nontext_positions_use_only_allowlisted_types(self):
        import json
        row=["label",None,{"private_key":"private_value"},["private_array"],True,987654,1.25]
        result=nontext_header_positions(row)
        self.assertEqual(result,[{"position":3,"type":"OBJECT"},{"position":4,"type":"ARRAY"},
                                 {"position":5,"type":"BOOLEAN"},{"position":6,"type":"NUMBER"},
                                 {"position":7,"type":"NUMBER"}])
        self.assertNotIn("private",json.dumps(result))
        self.assertNotIn("987654",json.dumps(result))
        with self.assertRaisesRegex(RuntimeError,"HEADER_CELL_NON_TEXT_TYPE"):
            header_fingerprint(row)

    def test_array_shape_comparison_redacted_and_not_certified(self):
        import json
        for value in (["private", " label"], [{"type":"text","text":"private label"}]):
            report=array_header_evidence(value,"private label")
            self.assertTrue(report["previous_label_match"])
            self.assertEqual(report["status"],"DIAGNOSTIC_ONLY")
            self.assertNotIn("private",json.dumps(report))
            with self.assertRaisesRegex(RuntimeError,"HEADER_CELL_NON_TEXT_TYPE"):
                header_fingerprint([value])
        for value in ([{"type":"link","text":"private label"}],
                      [{"type":"text","text":"private label","url":"private"}],
                      [["private label"]],[],["different"]):
            self.assertFalse(array_header_evidence(value,"private label")["previous_label_match"])

    def test_critical_etax_evidence_runs_despite_unrelated_nontext(self):
        import json
        from latest_four_schema_audit import etax_critical_field_evidence
        header = [None] * 35
        header[27] = [{"private_key": "private_value"}]
        header[29] = "Paid? Yes ?"
        header[30] = "private_changed_label"
        header[31] = "Status"
        header[32] = "e-Tax issued?"
        header[34] = "Status"
        result = etax_critical_field_evidence(header)
        self.assertEqual(result, {"status": "DIAGNOSTIC_ONLY", "fields": [
            {"position": 31, "cell_state": "DIFFERENT_TEXT", "expected_label_positions": [30]},
            {"position": 32, "cell_state": "EXPECTED_LABEL", "expected_label_positions": [32, 35]},
            {"position": 33, "cell_state": "EXPECTED_LABEL", "expected_label_positions": [33]},
        ]})
        self.assertNotIn("private", json.dumps(result))
        with self.assertRaisesRegex(RuntimeError, "HEADER_CELL_NON_TEXT_TYPE"):
            header_fingerprint(header)

    def test_critical_etax_evidence_does_not_coerce_nontext_or_missing(self):
        from latest_four_schema_audit import etax_critical_field_evidence
        header = [None] * 31
        header[30] = {"text": "Paid? Yes ?"}
        result = etax_critical_field_evidence(header)
        self.assertEqual([f["cell_state"] for f in result["fields"]],
                         ["NON_TEXT", "EMPTY_OR_MISSING", "EMPTY_OR_MISSING"])
        self.assertTrue(all(not f["expected_label_positions"] for f in result["fields"]))

    def test_etax_dated_crosswalk_tracks_removed_and_shifted_fields_without_values(self):
        import json
        from latest_four_schema_audit import etax_dated_crosswalk
        old=["Field"+str(i) for i in range(1,36)]
        for pos,v in {5:"ERP Invoice Number",6:"CMS Invoice Num",28:"PRIVATE_HEADER",31:"Paid? Yes ?",32:"Status",33:"e-Tax issued?",34:"Remark"}.items():old[pos-1]=v
        new=list(old);new[27]=[{"type":"link","text":"PRIVATE_HEADER"}];new.pop(30)
        a=[""]*35;a[4]="12345678901";a[5]="98765432101";a[31]="PRIVATE_STATUS";a[32]="PRIVATE_ISSUE"
        b=list(a);b.pop(30)
        result=etax_dated_crosswalk([[],old,a],[[],new,b])
        self.assertEqual(result["status"],"DIAGNOSTIC_ONLY")
        self.assertFalse(result["mapping_approved"])
        self.assertEqual(result["row_overlap"]["shared_unique_keys"],1)
        fields={x["previous_position"]:x for x in result["changed_or_ambiguous_previous_positions"]}
        self.assertEqual(fields[31]["latest_exact_label_positions"],[])
        self.assertEqual(fields[32]["latest_exact_label_positions"],[31])
        self.assertEqual(fields[33]["latest_exact_label_positions"],[32])
        self.assertEqual(result["row_overlap"]["field_comparisons"][0]["exact_nonempty_scalar_equal"],1)
        for sentinel in ("PRIVATE_","12345678901","98765432101"):
            self.assertNotIn(sentinel,json.dumps(result))
    def test_etax_dated_crosswalk_ambiguous_keys_and_nontext_not_inferred(self):
        from latest_four_schema_audit import etax_dated_crosswalk
        h=["ERP Invoice Number","CMS Invoice Num"]
        a=["12345678901","98765432101"]
        result=etax_dated_crosswalk([[],h,a,a],[[],h,a])
        self.assertEqual(result["row_overlap"]["shared_unique_keys"],0)
        self.assertEqual(result["row_overlap"]["previous_duplicate_key_groups"],1)
        result=etax_dated_crosswalk([[],h,a],[[],[{"text":h[0]},h[1]],a])
        self.assertEqual(result["row_overlap"]["status"],"HOLD")
        self.assertFalse(result["mapping_approved"])
        self.assertEqual(etax_dated_crosswalk([[],h,a],[[],h,[0]*53])["status"],"HOLD")
    def test_etax_identifier_preserves_exact_digits_and_rejects_unsafe_types(self):
        from latest_four_schema_audit import etax_identifier
        for v in ("12345678901",12345678901,12345678901.0):
            self.assertEqual(etax_identifier(v)[0],"12345678901")
        self.assertEqual(etax_identifier("01234567890")[0],"01234567890")
        for v in (True,12345678901.5,float("inf"),float("nan"),10**16,"1.2345678901e10",{"text":"12345678901"},["12345678901"],None):
            self.assertIsNone(etax_identifier(v)[0])
    def test_etax_independent_identifier_overlap_without_imputing_missing_key(self):
        import json
        from latest_four_schema_audit import etax_dated_crosswalk
        h=["ERP Invoice Number","CMS Invoice Num"]
        old=[[12345678901,98765432101],[None,"98765432102"],[12345678903,"98765432103"]]
        new=[["12345678901","98765432101"],[None,98765432102],[12345678904,"98765432103"]]
        result=etax_dated_crosswalk([[],h]+old,[[],h]+new)
        self.assertEqual(result["row_overlap"]["shared_unique_keys"],1)
        erp,cms=result["identifier_evidence"]["independent_keys"]
        self.assertEqual(erp["shared_unique_keys"],1)
        self.assertEqual(cms["shared_unique_keys"],3)
        self.assertEqual(erp["previous_types"]["EMPTY"],1)
        self.assertEqual(cms["latest_types"]["SAFE_INTEGER"],1)
        self.assertFalse(result["mapping_approved"])
        self.assertNotIn("98765432102",json.dumps(result))
    def test_previous_etax_unique_selection_excludes_current(self):
        import datetime as dt
        sheets=[{"title":"eTax - Korea Invoice 11.30","sheet_id":"current"},
                {"title":"eTax - Korea Invoice 11.23","sheet_id":"prior"},
                {"title":"eTax - Korea Invoice 11.16","sheet_id":"old"}]
        today=dt.date(2026,11,30)
        self.assertEqual(previous_etax_sheet(sheets,today,"2026-11-30"),"prior")
        self.assertIsNone(previous_etax_sheet(sheets+[dict(sheets[1],sheet_id="duplicate")],
                                             today,"2026-11-30"))

    def test_object_cell_is_not_converted_to_duplicate_repr(self):
        with self.assertRaisesRegex(RuntimeError,"HEADER_CELL_NON_TEXT_TYPE"):
            header_fingerprint(["A",{"text":"B"}])

    def test_source_real_header_row_is_second_for_receipt_and_etax(self):
        from latest_four_schema_audit import PANEL_HEADER_ROW
        self.assertEqual(PANEL_HEADER_ROW,{"Payment Receipt":2,"eTax Invoice":2})
    def test_receipt_known_three_panels_are_valid_but_not_payment_verified(self):
        from latest_four_schema_audit import validate_header_scope
        h=["Deposit Date","Customer Name","Amount (KRW)","CMS No.",None,
           "Date","CMS No.","Amount",None,
           "Date","Customer Name","Amount","CMS No."]+[None]*39
        _,_,pairs=header_fingerprint(h)
        self.assertEqual(validate_header_scope("Payment Receipt",h,pairs),
                         "PASS_PANELLED_RAW_SCHEMA_ONLY")
    def test_receipt_cross_panel_duplicate_extra_column_is_blocked(self):
        from latest_four_schema_audit import validate_header_scope
        h=["Deposit Date","Customer Name","Amount (KRW)","CMS No.",None,
           "Date","CMS No.","Amount",None,
           "Date","Customer Name","Amount","CMS No."]+["Unexpected"]+[None]*38
        _,_,pairs=header_fingerprint(h)
        with self.assertRaisesRegex(RuntimeError,"Additional unapproved"):
            validate_header_scope("Payment Receipt",h,pairs)
    def test_etax_duplicate_comments_remark_only_exact_positions(self):
        from latest_four_schema_audit import validate_header_scope
        h=["Field"+str(i) for i in range(1,36)]+[None]*17
        for col,label in {1:"Comments",5:"ERP Invoice Number",10:"Project Number",
          16:"Amount",25:"Comments",26:"Sales",29:"Remark",
          31:"Paid? Yes ?",32:"Status",33:"e-Tax issued?",34:"Remark"}.items():
            h[col-1]=label
        _,_,pairs=header_fingerprint(h)
        self.assertEqual(set(pairs),{(1,25),(29,34)})
        self.assertEqual(validate_header_scope("eTax Invoice",h,pairs),
                         "PASS_PANELLED_RAW_SCHEMA_ONLY")
        h[20]=h[19]
        _,_,bad=header_fingerprint(h)
        with self.assertRaisesRegex(RuntimeError,"Unapproved duplicate"):
            validate_header_scope("eTax Invoice",h,bad)
    def test_raw_etax_paid_field_not_inferred_from_issue_status(self):
        from latest_four_schema_audit import validate_header_scope
        h=["Field"+str(i) for i in range(1,36)]
        for pos,label in {1:"Comments",5:"ERP Invoice Number",10:"Project Number",
          16:"Amount",25:"Comments",26:"Sales",29:"Remark",
          31:"Paid? Yes ?",32:"Status",33:"e-Tax issued?",34:"Remark"}.items():
            h[pos-1]=label
        h[30]="Paid by bank"
        _,_,pairs=header_fingerprint(h)
        with self.assertRaisesRegex(RuntimeError,"Header label mismatch at canonical position 31"):
            validate_header_scope("eTax Invoice",h,pairs)

if __name__=="__main__":
    unittest.main()
