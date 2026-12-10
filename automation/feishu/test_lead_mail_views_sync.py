#!/usr/bin/env python3
"""Offline safety regressions for isolated Feishu Lead view management."""
import sys
import unittest
import datetime as dt
from unittest import mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import lead_mail_views_sync as v

def row(key, desc, contact="메일 발송 증거 없음"):
    return {
        "Lead ID": key, "고객명": "고객", "Account (고객 입력 원문)": "기관 원문",
        "Email": "test@example.com", "Lead Created": "2026-11-01",
        "Lead Status": "Open", "Description": "문의" if desc == "있음" else "",
        "Description 있음": desc,
        "내 메일 연락 여부": "미확인" if contact == "메일 발송 증거 없음" else "발송 확인",
        "연락 구분": contact, "생성 후 발송 횟수": "0",
        "생성 전 발송 횟수": "0", "최근 발송일": "",
        "메일 증거 Message-ID": "", "메일 수신 유형": "",
        "처리 방향": "검토", "메일 원본 확인시각": "2026-11-20T16:39:00+09:00",
    }

class ViewTests(unittest.TestCase):
    def setUp(self):
        patcher=mock.patch.object(v.age,"today_kst",return_value=dt.date(2026,11,21))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_audit_counts_only_views_with_verified_ids(self):
        import contextlib
        import io
        from collections import Counter
        from contextlib import ExitStack

        fields = {k:k for k in ("연락 구분","Description 있음",v.age.ELIGIBILITY_FIELD)}
        def pages(path, token, params=None):
            if path.endswith("/tables"):
                return [{"name":v.TABLE,"table_id":"t"}]
            if path.endswith("/fields"):
                return [{"field_name":k,"field_id":k,"type":1} for k in fields]
            if path.endswith("/views"):
                return [{"view_name":v.VIEWS[0][0],"view_id":"v0"}]
            return []
        with ExitStack() as stack:
            for target,attr,result in [(v.lead,"sheets_data",{}),(v.lead,"auth","t"),
                                       (v,"check_parity",Counter()),(v.age,"stats",{})]:
                stack.enter_context(mock.patch.object(target,attr,return_value=result))
            stack.enter_context(mock.patch.object(v,"pages",side_effect=pages))
            stack.enter_context(mock.patch.object(v,"get_one_view",return_value={
                "view_name":v.VIEWS[0][0],"view_type":"grid",
                "property":{"filter_info":v.filter_definition(fields,v.VIEWS[0][2])}}))
            writes=stack.enter_context(mock.patch.object(v,"view_call"))
            output=io.StringIO()
            with contextlib.redirect_stdout(output):
                v.main()
                with self.assertRaisesRegex(RuntimeError,"VERIFICATION_INCOMPLETE"):
                    v.main(require_verified=True)
            self.assertIn("LEAD_VIEW_COUNT_VERIFIED=1",output.getvalue())
            self.assertNotIn("LEAD_VIEW_AUDIT_PASS=1",output.getvalue())
            writes.assert_not_called()

    def test_view_http_error_is_bounded_and_redacted(self):
        import contextlib, io, json, urllib.error
        import base_readonly_probe as api
        for operation, method in v.VIEW_OPERATIONS.items():
            with self.subTest(operation=operation):
                body=io.BytesIO(json.dumps({"code":1254001,"msg":"SYNTHETIC_PRIVATE_PAYLOAD"}).encode())
                failure=urllib.error.HTTPError("https://example.invalid/private",400,"private",{},body)
                stderr=io.StringIO()
                with mock.patch.object(api.urllib.request,"urlopen",side_effect=failure) as opened, \
                     contextlib.redirect_stderr(stderr):
                    with self.assertRaisesRegex(RuntimeError,"^LEAD_VIEW_API_REQUEST_FAILED$"):
                        v.view_call(operation,"/private-id","private-token")
                self.assertEqual(opened.call_count,1)
                self.assertEqual(opened.call_args.args[0].get_method(),method)
                self.assertEqual(stderr.getvalue().strip(),
                    "LEAD_VIEW_API_FAILURE operation="+operation+" http=400 code=1254001")
                self.assertTrue(body.closed)

    def test_view_error_unknown_code_does_not_leak_payload(self):
        import contextlib, io, urllib.error
        import base_readonly_probe as api
        for payload in (b'{"code":"private"}',b'{"code":123456789}',b'bad json',b'x'*4097):
            body=io.BytesIO(payload)
            failure=urllib.error.HTTPError("https://example.invalid/private",400,"private",{},body)
            stderr=io.StringIO()
            with mock.patch.object(api.urllib.request,"urlopen",side_effect=failure) as opened, \
                 contextlib.redirect_stderr(stderr):
                with self.assertRaisesRegex(RuntimeError,"LEAD_VIEW_API_REQUEST_FAILED"):
                    v.view_call("GET_VIEW","/private-id","private-token")
            self.assertEqual(opened.call_count,1)
            self.assertEqual(stderr.getvalue().strip(),
                "LEAD_VIEW_API_FAILURE operation=GET_VIEW http=400 code=UNKNOWN")

    def test_view_call_preserves_payload_and_api_failure_boundary(self):
        import contextlib, io
        desired={"property":{"filter_info":{"conjunction":"and"}}}
        with mock.patch.object(v,"request",return_value={"code":0,"data":{"ok":True}}) as request:
            self.assertEqual(v.view_call("PATCH_FILTER","/view","token",desired),{"ok":True})
            request.assert_called_once_with("PATCH","/view",token="token",body=desired,safe_http_errors=True)
        stderr=io.StringIO()
        with mock.patch.object(v,"request",return_value={"code":1254001,"msg":"private"}) as request, \
             contextlib.redirect_stderr(stderr):
            with self.assertRaisesRegex(RuntimeError,"LEAD_VIEW_API_REQUEST_FAILED"):
                v.view_call("PATCH_FILTER","/view","token",desired)
            request.assert_called_once()
        self.assertEqual(stderr.getvalue().strip(),
            "LEAD_VIEW_API_FAILURE operation=PATCH_FILTER http=NONE code=1254001")

    def test_exact_four_email_evidence_views(self):
        self.assertEqual(len(v.VIEWS),4)
        self.assertEqual([x[2] for x in v.VIEWS],["있음","없음",None,None])
        self.assertEqual([x[1] for x in v.VIEWS],
                         [v.MAIL_CLASS,v.MAIL_CLASS,v.AFTER_CLASS,v.BEFORE_CLASS])

    def test_email_only_split(self):
        source={
            "a":row("a","있음"),
            "b":row("b","없음"),
            "c":row("c","있음","발송 확인 (Lead 생성 후)"),
        }
        self.assertEqual(v.expected_ids(source,"있음"),{"a"})
        self.assertEqual(v.expected_ids(source,"없음"),{"b"})

    def test_sent_after_and_before_are_separate_age_filtered_views(self):
        recent_after=row("sent1","있음","발송 확인 (Lead 생성 후)")
        recent_before=row("sent2","없음","Lead 생성 전만 발송")
        recent_after2=row("sent3","없음","발송 확인 (Lead 생성 후)")
        too_old=row("old","있음","발송 확인 (Lead 생성 후)")
        too_old["Lead Created"]="2025-11-20"
        boundary=row("boundary","없음","Lead 생성 전만 발송")
        boundary["Lead Created"]="2025-11-21"
        items={r["Lead ID"]:r for r in
               (recent_after,recent_before,recent_after2,too_old,boundary)}
        self.assertEqual(v.expected_ids(items,None,v.AFTER_CLASS),{"sent1","sent3"})
        self.assertEqual(v.expected_ids(items,None,v.BEFORE_CLASS),{"sent2","boundary"})
        self.assertEqual(v.expected_ids(items,"있음",v.AFTER_CLASS),{"sent1"})
        self.assertEqual(set(items),{"sent1","sent2","sent3","old","boundary"})

    def test_sent_views_do_not_filter_description_and_match_exact_mail_kind(self):
        fields={"연락 구분":"fldMail","Description 있음":"fldDesc",
                v.age.ELIGIBILITY_FIELD:"fldEligible"}
        for kind in (v.AFTER_CLASS,v.BEFORE_CLASS):
            expected=v.filter_definition(fields,None,kind)
            self.assertEqual(len(expected["conditions"]),2)
            self.assertEqual({x["field_id"] for x in expected["conditions"]},
                             {"fldMail","fldEligible"})
            self.assertTrue(v.filter_matches(expected,expected))
            self.assertFalse(v.filter_matches(expected,
                             v.filter_definition(fields,"있음",kind)))
        self.assertFalse(v.filter_matches(v.filter_definition(fields,None,v.AFTER_CLASS),
                         v.filter_definition(fields,None,v.BEFORE_CLASS)))

    def test_filter_requires_all_three_conditions(self):
        fields={"연락 구분":"fldMail","Description 있음":"fldDesc",v.age.ELIGIBILITY_FIELD:"fldEligible"}
        needed=v.filter_definition(fields,"있음")
        self.assertTrue(v.filter_matches(needed,needed))
        self.assertEqual(needed["conjunction"],"and")
        self.assertFalse(v.filter_matches({"conjunction":"or","conditions":needed["conditions"]},needed))
        self.assertFalse(v.filter_matches({"conjunction":"and","conditions":needed["conditions"][:1]},needed))
        self.assertFalse(v.filter_matches({"conjunction":"and","conditions":[
          dict(needed["conditions"][0],value='["발송 확인 (Lead 생성 후)"]'), needed["conditions"][1]]},needed))

    def test_filter_contract_rejects_malformed_or_duplicate_terms(self):
        fields={"연락 구분":"fldMail","Description 있음":"fldDesc",v.age.ELIGIBILITY_FIELD:"fldEligible"}
        needed=v.filter_definition(fields,"있음")
        terms=needed["conditions"]
        self.assertTrue(v.filter_matches({"conjunction":"and","conditions":list(reversed(terms))},needed))
        self.assertTrue(v.filter_matches({"conjunction":"and","conditions":[
            dict(t,value=v.json.loads(t["value"])) for t in terms]},needed))
        for malformed in (
            terms+[terms[0]], [None]+terms[1:], "not a list",
            [dict(terms[0],field_id=[])] + terms[1:],
            [dict(terms[0],value='[{}]')] + terms[1:],
            [dict(terms[0],conditions=[terms[1]])] + terms[1:],
            [dict(terms[0],field_id=terms[1]["field_id"])] + terms[1:],
            [],
        ):
            with self.subTest(malformed=malformed):
                self.assertFalse(v.filter_matches({"conjunction":"and","conditions":malformed},needed))
        self.assertFalse(v.filter_matches(None,None))

    def test_final_acceptance_exact_scope_preservation_and_partition(self):
        names=[x[0] for x in v.VIEWS]
        records={str(i):{"private":i} for i in range(4)}
        expected={n:{str(i)} for i,n in enumerate(names)}
        visible={n:set(x) for n,x in expected.items()}
        flags={n:True for n in names}
        result=v.final_view_acceptance(records,records,expected,visible,flags)
        self.assertEqual((result["records_preserved"],result["views_verified"],result["visible_total"]),(4,4,4))
        self.assertNotIn("private",str(result))
        for bad,reason in [
            ((records,{},expected,visible,flags),"RECORDS_CHANGED"),
            ((records,records,expected,{n:set() for n in names},flags),"MEMBERSHIP"),
            ((records,records,expected,visible,{}),"VIEW_SCOPE"),
            ((records,records,expected,visible,dict(flags,**{names[0]:False})),"MEMBERSHIP"),
            ((records,records,{n:{"0"} for n in names},{n:{"0"} for n in names},flags),"OVERLAP"),
        ]:
            with self.assertRaisesRegex(RuntimeError,reason):
                v.final_view_acceptance(*bad)

    def test_membership_preview_aggregate_only(self):
        d = v.membership_delta({"private_a","private_b"}, {"private_b","private_c"},
                               {"private_a","private_b","private_c"})
        self.assertEqual((d["visible"],d["expected"],d["matched"],d["extra"],d["missing"]),
                         (2,2,1,1,1))
        self.assertFalse(d["filter_verified"])
        self.assertEqual(d["source_writes"]+d["target_writes"],0)
        self.assertNotIn("private_",v.json.dumps(d))
        with self.assertRaisesRegex(RuntimeError,"PREVIEW_OUTSIDE_SOURCE"):
            v.membership_delta({"unmapped"},set(),{"known"})
        self.assertEqual(v.visible_ids([{"fields":{"Lead ID":"private_a"}}]),{"private_a"})
        for rows in ([{"fields":{"Lead ID":"private_a"}}]*2,[{"fields":{}}]):
            with self.assertRaisesRegex(RuntimeError,"DUPLICATE_OR_MISSING_KEY"):
                v.visible_ids(rows)

    def test_filter_diagnostics_safe_reason_counts(self):
        wanted = {"conjunction": "and", "conditions": [
            {"field_id": "private_field_a", "operator": "is", "value": '["private_value_a"]'},
            {"field_id": "private_field_b", "operator": "is", "value": '["private_value_b"]'}]}
        observed = {"conjunction": "and", "conditions": [
            {"field_id": "private_field_a", "operator": "is", "value": '["other_private_value"]'},
            {"field_id": "private_field_c", "operator": "is", "value": '["private_value_c"]'}]}
        d = v.filter_diagnostics(observed, wanted)
        self.assertEqual(d["state"], "CONTRACT_MISMATCH")
        self.assertEqual((d["missing_fields"], d["extra_fields"], d["value_mismatches"]), (1, 1, 1))
        self.assertNotIn("private_", v.json.dumps(d))
        for obs, reason in [(None, "NOT_OBJECT"),
                ({"conjunction":"or"}, "CONJUNCTION"),
                ({"conjunction":"and","conditions":[]}, "CONDITIONS_SHAPE"),
                ({"conjunction":"and","conditions":[None]}, "TERM_SHAPE"),
                ({"conjunction":"and","conditions":[dict(wanted["conditions"][0],operator="contains")]}, "OPERATOR"),
                ({"conjunction":"and","conditions":[dict(wanted["conditions"][0],value="not-json")]}, "VALUE_JSON"),
                ({"conjunction":"and","conditions":[wanted["conditions"][0]]*2}, "DUPLICATE_FIELD")]:
            with self.subTest(reason=reason):
                d = v.filter_diagnostics(obs, wanted)
                self.assertEqual(d["observed_state"], reason)
                self.assertFalse(v.filter_matches(obs, wanted))
                self.assertNotIn("private_", v.json.dumps(d))
        self.assertEqual(v.filter_diagnostics(wanted,wanted)["state"], "MATCH")
        self.assertEqual(v.filter_diagnostics(wanted,None)["state"], "INVALID_EXPECTED")

    def test_parity_requires_exact_keys_and_values(self):
        source={str(i):row(str(i),"있음") for i in range(450)}
        observed={key:dict(value) for key,value in source.items()}
        counts=v.check_parity(source,observed)
        self.assertEqual(counts[("메일 발송 증거 없음","있음")],450)
        observed.pop("1")
        with self.assertRaisesRegex(RuntimeError,"ROW_COUNT"):
            v.check_parity(source,observed)
        observed["1"]=row("1","없음")
        with self.assertRaisesRegex(RuntimeError,"VALUE_MISMATCH"):
            v.check_parity(source,observed)

    def test_old_leads_removed_from_both_desc_views_without_deletion(self):
        old_present=row("old_yes","있음")
        old_present["Lead Created"]="2025-11-20"
        old_missing=row("old_no","없음")
        old_missing["Lead Created"]="2024-11-21"
        boundary=row("boundary","없음")
        boundary["Lead Created"]="2025-11-21"
        source={"old_yes":old_present,"old_no":old_missing,"boundary":boundary}
        self.assertEqual(v.expected_ids(source,"있음"),set())
        self.assertEqual(v.expected_ids(source,"없음"),{"boundary"})
        self.assertEqual(set(source),{"old_yes","old_no","boundary"})

    def test_no_contact_extrapolation(self):
        source={"a":row("a","있음", "Lead 생성 전만 발송")}
        self.assertEqual(v.expected_ids(source,"있음"),set())

if __name__=="__main__":
    unittest.main()
