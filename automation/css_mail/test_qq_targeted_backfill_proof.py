"""Synthetic-only tests of targeted read-only IMAP proof (no credentials or writes)."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from automation.css_mail import qq_targeted_backfill_proof as proof

SCAN = "2026-11-22T08:35:12+00:00"


def qq(num, month="2026-11", uid="410"):
    return {"invoice_number":num,"issued_month":month,"imap_uid":uid}


def css(num):
    return {"invoice_number":num}


def ext(num, uid="410", when="2026-10-29T15:30:00+00:00"):
    return {"invoice_number":num,"amount_krw":"1100","project_id":"AMEA-TEST",
            "h_project_number":"H-TEST","po_reference":"PO-TEST",
            "imap_uid":uid,"validation_status":"FILENAME_PARSED",
            "ingest_key":"KEY-"+num,"extracted_at_utc":when,
            "attachment_filename":"TAX INVOICE-"+num+".PDF"}


def cursor(uid="500", uv="1234"):
    return [{"year":"2026","folder":"INBOX","uidvalidity":uv,"last_uid":uid}]


def audit():
    return [{"year":"2026","status":"SCAN_COMPLETE","last_run_utc":SCAN}]


def ingest(e,uv="1234"):
    return {"ingest_key":e["ingest_key"],"imap_uid":e["imap_uid"],
            "folder":"INBOX","uidvalidity":uv}



class DocumentDateContractTests(unittest.TestCase):
    def test_only_narrow_explicit_fields_match_without_private_output(self):
        document = ("TAX INVOICE\nInvoice No: 209126000001\n"
                    "Total Amount (KRW): 1,100.00\nIssue Date: 2026-11-23\n"
                    "Due Date: 2026-12-31\nPRIVATE CUSTOMER")
        result = proof.classify_invoice_document_text(document, "209126000001", 1100)
        self.assertEqual(result, "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY")
        for private in ("209126000001", "1100", "2026-11-23", "PRIVATE"):
            self.assertNotIn(private, result)

    def test_conflicts_and_non_issue_dates_fail_closed(self):
        base = ("TAX INVOICE\nInvoice No: 209126000001\n"
                "Total (KRW): 1100\nIssue Date: 2026-11-23")
        cases = [
            (base.replace("209126000001","209126000002"), "DOCUMENT_ID_MISMATCH"),
            (base.replace("1100","1000"), "DOCUMENT_AMOUNT_MISMATCH"),
            (base.replace("1100","1,10"), "DOCUMENT_AMOUNT_UNVERIFIED"),
            (base.replace("1100","9"*5000), "DOCUMENT_AMOUNT_UNVERIFIED"),
            (base.replace("Issue Date","Received Date"), "DOCUMENT_FIELDS_UNVERIFIED"),
            (base+"\nInvoice Date: 2026-11-23", "DOCUMENT_FIELDS_UNVERIFIED"),
            (base+"\nInvoice No: 209126000001", "DOCUMENT_FIELDS_UNVERIFIED"),
            (base.replace("2026-11-23","2026-02-30"), "DOCUMENT_DATE_UNVERIFIED"),
            (base.replace("2026-11-23","11/23/2026"), "DOCUMENT_DATE_UNVERIFIED"),
            (base.replace("2026-11-23","2025-11-23"), "DOCUMENT_DATE_OUTSIDE_SCOPE"),
            (base.replace("TAX INVOICE","STATEMENT"), "DOCUMENT_LAYOUT_UNVERIFIED"),
            ("", "DOCUMENT_TEXT_UNAVAILABLE"),
        ]
        for document, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(proof.classify_invoice_document_text(
                    document, "209126000001", 1100), expected)
        self.assertEqual(proof.classify_invoice_document_text(base, "209126000001", True),
                         "DOCUMENT_EXPECTATION_INVALID")




class BodystructurePreflightTests(unittest.TestCase):
    def part(self, filename="synthetic.pdf", size=1024):
        return (f'("APPLICATION" "PDF" ("NAME" "{filename}") NIL NIL "BASE64" '
                f'{size} NIL ("ATTACHMENT" ("FILENAME" "{filename}")))').encode()

    def response(self, structure, uid="410"):
        return [b"1 (UID "+uid.encode()+b" BODYSTRUCTURE "+structure+b")"]

    def test_unique_nested_section_and_size(self):
        text = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1)'
        nested = b"("+text+b" "+self.part()+b' "MIXED")'
        root = b"("+text+b" "+nested+b' "MIXED")'
        self.assertEqual(proof.select_attachment_preflight("OK", self.response(root), "410", "synthetic.pdf"),
                         ("PREFLIGHT_PART_CANDIDATE_ONLY", "2.2", 1024))
        self.assertEqual(proof.select_attachment_preflight("OK", self.response(self.part()), "410", "synthetic.pdf"),
                         ("PREFLIGHT_PART_CANDIDATE_ONLY", "1", 1024))

    def test_duplicate_wrong_uid_and_size_hold(self):
        duplicate = b"("+self.part()+self.part()+b' "MIXED")'
        cases = [
            (self.response(duplicate), "PREFLIGHT_PART_NOT_UNIQUE"),
            (self.response(self.part(size=4194305)), "PREFLIGHT_SIZE_UNVERIFIED"),
            (self.response(self.part(size=0)), "PREFLIGHT_SIZE_UNVERIFIED"),
            (self.response(self.part(), uid="411"), "PREFLIGHT_UID_MISMATCH"),
            (self.response(self.part("other.pdf")), "PREFLIGHT_PART_NOT_UNIQUE"),
            (self.response(self.part().replace(b'"BASE64"', b'"7BIT"')), "PREFLIGHT_STRUCTURE_UNVERIFIED"),
            (self.response(self.part().replace(b'"NAME"', b'"NAME*"')), "PREFLIGHT_STRUCTURE_UNVERIFIED"),
            ([(b"1 (UID 410 BODYSTRUCTURE {5}", b"hello"), b")"], "PREFLIGHT_RESPONSE_UNSUPPORTED"),
        ]
        for rows, state in cases:
            with self.subTest(state=state):
                self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", "synthetic.pdf"),
                                 (state, None, None))


    def test_uid_last_envelope_preserves_uid_binding(self):
        rows = [b"1 (BODYSTRUCTURE " + self.part() + b" UID 410)"]
        self.assertEqual(proof.bodystructure_envelope("OK", rows)[0], "UID_LAST")
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", "synthetic.pdf"),
                         ("PREFLIGHT_PART_CANDIDATE_ONLY", "1", 1024))
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "411", "synthetic.pdf"),
                         ("PREFLIGHT_UID_MISMATCH", None, None))
        for row in (b"1 (BODYSTRUCTURE " + self.part() + b")",
                    b"1 (UID 410 BODYSTRUCTURE " + self.part() + b" UID 411)",
                    b"1 (BODYSTRUCTURE " + self.part() + b" UID 410 FLAGS ())"):
            self.assertEqual(proof.bodystructure_envelope("OK", [row])[0], "FRAME_UNSUPPORTED")
            self.assertEqual(proof.select_attachment_preflight("OK", [row], "410", "synthetic.pdf"),
                             ("PREFLIGHT_RESPONSE_UNSUPPORTED", None, None))

    def test_envelope_diagnostics_are_fixed_categories(self):
        self.assertEqual(proof.bodystructure_envelope("OK", self.response(self.part()))[0], "UID_FIRST")
        self.assertEqual(proof.bodystructure_envelope("OK", [None]),
                         ("RECONSTRUCTION_UNSUPPORTED", None, None))
        self.assertEqual(proof.bodystructure_envelope("OK", [b"unexpected"]),
                         ("FRAME_UNSUPPORTED", None, None))

    def test_fragmented_literal_filename_preserves_section_and_uid(self):
        name = b"synthetic.pdf"
        rows = [(b'1 (UID 410 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" {13}', name),
                (b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" {13}', name),
                b"))))"]
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", "synthetic.pdf"),
                         ("PREFLIGHT_PART_CANDIDATE_ONLY", "1", 1024))
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "411", "synthetic.pdf"),
                         ("PREFLIGHT_UID_MISMATCH", None, None))

    def test_reconstruction_rejection_categories_preserve_strict_contract(self):
        cases = (
            (None, "ROW_CONTAINER"),
            ([], "ROW_COUNT"),
            ([b"x" * 65537], "SINGLE_FRAME_SIZE"),
            ([None], "TERMINATOR_TYPE"),
            ([(b"X {3}", b"abc"), b"OTHER"], "TERMINATOR_PREFIX"),
            ([b"X {3}", b")"], "LITERAL_TUPLE_SHAPE"),
            ([(b"X {3}", b"abc"), (b"OTHER {3}", b"abc"), b")"], "CONTINUATION_PREFIX"),
            ([(b"X" * 65537 + b" {3}", b"abc"), b")"], "FRAME_SIZE"),
            ([(b"X {4097}", b"a" * 4097), b")"], "LITERAL_SIZE"),
            ([(b"X", b"abc"), b")"], "LITERAL_MARKER"),
            ([(b"X {4}", b"abc"), b")"], "LITERAL_LENGTH_MISMATCH"),
            ([(b"X {3}", b"a\nb"), b")"], "LITERAL_CONTROL"),
            ([(b"X {1}", b"\x7f"), b")"], "LITERAL_CONTROL"),
            ([(b"X {2}", b"\xc3\xa9"), b")"], "LITERAL_NONASCII_UTF8"),
            ([(b"X {1}", b"\xff"), b")"], "LITERAL_NONASCII_OTHER"),
            ([(b"X {2}", b"\n\xff"), b")"], "LITERAL_MIXED_CONTROL_NONASCII"),
            ([(b"X {3}", b"abc"), b")" * 65536], "RECONSTRUCTED_SIZE"),
        )
        self.assertEqual({state for _, state in cases} | {"OK"}, set(proof.RECONSTRUCTION_STATES))
        for rows, expected in cases:
            with self.subTest(state=expected):
                self.assertEqual(proof.reconstruct_bodystructure_with_state(rows), (expected, None))
                self.assertIsNone(proof.reconstruct_bodystructure_rows(rows))
        rows = [(b"X {3}", b"abc"), b")"]
        self.assertEqual(proof.reconstruct_bodystructure_with_state(rows), ("OK", b'X "abc")'))
        self.assertEqual(proof.reconstruct_bodystructure_rows(rows), b'X "abc")')

    def test_rejected_control_layout_and_context_preserve_hold(self):
        cases = (
            (b"a\r\n b", "FOLD_ONLY"),
            (b"a\r\n\tb", "FOLD_ONLY"),
            (b"a\tb", "TAB_ONLY"),
            (b"a\r\nb", "CRLF_WITHOUT_WSP"),
            (b"a\nb", "BARE_CR_LF"),
            (b"a\rb", "BARE_CR_LF"),
            (b"a\x00b", "NUL"),
            (b"a\x7fb", "DEL"),
            (b"a\x01b", "OTHER_CONTROL"),
            (b"a\x00\nb", "MIXED"),
            (b"a\r\n b\nc", "MIXED"),
        )
        self.assertEqual({layout for _, layout in cases}, set(proof.CONTROL_LAYOUTS))
        for literal, layout in cases:
            for prefix, context in (
                (b'X ("NAME" ', "NAME_HINT"),
                (b'X ("FILENAME" ', "FILENAME_HINT"),
                (b'X ("OTHER" ', "OTHER_OR_UNKNOWN"),
            ):
                rows = [(prefix + b"{" + str(len(literal)).encode() + b"}", literal), b")"]
                diagnostics = {}
                with self.subTest(layout=layout, context=context):
                    self.assertEqual(proof.reconstruct_bodystructure_with_state(rows, diagnostics),
                                     ("LITERAL_CONTROL", None))
                    self.assertEqual(diagnostics, {"layout": layout, "context": context})
                    self.assertIsNone(proof.reconstruct_bodystructure_rows(rows))
        diagnostics = {}
        self.assertEqual(proof.reconstruct_bodystructure_with_state(
            [(b'X ("NAME" {9}', b"a\nb"), b")"], diagnostics),
            ("LITERAL_LENGTH_MISMATCH", None))
        self.assertEqual(diagnostics, {})

    def test_folded_name_exact_candidate_only_never_fetch_section(self):
        import base64
        expected = "synthetic file.pdf"
        plain = b"synthetic\r\n file.pdf"
        encoded = (b"=?UTF-8?B?" + base64.b64encode(b"synthetic ") + b"?=\r\n "
                   b"=?US-ASCII?B?" + base64.b64encode(b"file.pdf") + b"?=")
        def rows(literal, filename=expected, uid="410", field="NAME", size=1024):
            return [(f'1 (UID {uid} BODYSTRUCTURE ("APPLICATION" "PDF" ("{field}" '.encode()
                     + b"{" + str(len(literal)).encode() + b"}", literal),
                    f') NIL NIL "BASE64" {size} NIL ("ATTACHMENT" ("FILENAME" "{filename}"))))'.encode()]
        for literal in (plain, encoded):
            self.assertEqual(proof.select_attachment_preflight("OK", rows(literal), "410", expected),
                             ("PREFLIGHT_RESPONSE_UNSUPPORTED", None, None))
            self.assertEqual(proof.select_attachment_preflight("OK", rows(literal), "410", expected, True),
                             ("PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY", None, None))
        for malformed in (
            rows(b"synthetic\r\n  file.pdf"), rows(b"synthetic\n file.pdf"),
            rows(b"synthetic\r\n\tfile.pdf"), rows(b"synthetic\r\n file.pdf\x00"),
            rows(plain, filename="other.pdf"), rows(plain, uid="411"),
            rows(plain, field="FILENAME"), rows(plain, size=4194305),
            rows(b"prefix " + plain),
            rows(plain, filename=proof.FOLDED_NAME_MARKER),
            rows(plain) + [b")"],
        ):
            self.assertNotEqual(proof.select_attachment_preflight("OK", malformed, "410", expected, True)[0],
                                "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
        spoof = self.response(self.part(expected).replace(b'"NAME" "'+expected.encode()+b'"',
                              b'"NAME" "'+proof.FOLDED_NAME_MARKER.encode()+b'"'))
        self.assertNotEqual(proof.select_attachment_preflight("OK", spoof, "410", expected, True)[0],
                            "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
        self.assertFalse(proof.exact_folded_name(b"=?UTF-8?B?AAAA?=\r\n =?UTF-8?B?bad?=", expected.encode()))

    def test_fold_fallback_diagnostics_do_not_relax_matching(self):
        expected = b"synthetic file.pdf"
        cases = (
            (b"synthetic\r\n file.pdf", "EXACT_PLAIN"),
            (b"synthetic\r\n  file.pdf", "FOLD_WHITESPACE_VARIANT"),
            (b"synthetic\r\n\tfile.pdf", "FOLD_WHITESPACE_VARIANT"),
            (b"other\r\n file.pdf", "PLAIN_MISMATCH"),
            (b"=?UTF-8?Q?synthetic?=\r\n =?UTF-8?Q?file.pdf?=", "ENCODED_WORD_OTHER_SHAPE"),
            (b"=?UTF-8?B?YQ==?=\r\n =?UTF-8?B?Yg==?=", "EXACT_MISMATCH_ENCODED"),
            (b"synthetic\n file.pdf", "NOT_FOLD_ONLY"),
        )
        for literal, comparison in cases:
            rows = [(b'1 (UID 410 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" {'
                     + str(len(literal)).encode() + b"}", literal),
                     b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" "synthetic file.pdf"))))']
            diag = {}
            result = proof.select_attachment_preflight("OK", rows, "410", expected.decode(), True, diag)
            self.assertEqual(diag["comparison"], comparison)
            self.assertEqual(result[1:], (None, None))
            if comparison == "EXACT_PLAIN":
                self.assertEqual(result[0], "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
                self.assertEqual(diag["reconstruction"], "OK")
            else:
                self.assertEqual(result[0], "PREFLIGHT_RESPONSE_UNSUPPORTED")
                self.assertEqual(diag["block"], "NAME_MISMATCH")
                self.assertEqual(diag["reconstruction"], "LITERAL_CONTROL")
        literal = b"synthetic\r\n file.pdf"
        marker = b"{" + str(len(literal)).encode() + b"}"
        rows = [(b'1 (UID 410 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" '+marker, literal),
                (b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" '+marker, literal),
                b"))))"]
        diag = {}
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", expected.decode(), True, diag),
                         ("PREFLIGHT_RESPONSE_UNSUPPORTED", None, None))
        self.assertEqual(diag["comparison"], "EXACT_PLAIN")
        self.assertEqual(diag["block"], "MULTIPLE_CONTROLS")
        self.assertEqual(diag["reconstruction"], "LITERAL_CONTROL")

    def test_folded_pair_is_exact_same_part_candidate_only(self):
        expected = "synthetic file.pdf"
        literal = b"synthetic\r\n file.pdf"
        def item(prefix, value):
            return (prefix + b"{" + str(len(value)).encode() + b"}", value)
        first = item(b'1 (UID 410 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" ', literal)
        second = item(b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" ', literal)
        rows = [first, second, b"))))"]
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", expected, True),
                         ("PREFLIGHT_RESPONSE_UNSUPPORTED", None, None))
        self.assertEqual(proof.select_attachment_preflight("OK", rows, "410", expected, True, allow_folded_pair=True),
                         ("PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY", None, None))
        for invalid in (
            [first, item(second[0].rsplit(b"{", 1)[0], b"other\r\n file.pdf"), b"))))"],
            [first, item(second[0].rsplit(b"{", 1)[0], b"synthetic\n file.pdf"), b"))))"],
            [first, item(second[0].rsplit(b"{", 1)[0], b"synthetic\r\n  file.pdf"), b"))))"],
            [first, item(b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("NAME" ', literal), b"))))"],
            [first, second, item(b') ("FILENAME" ', literal), b"))))"],
            [first, second, b')))) "' + proof.FOLDED_FILENAME_MARKER.encode() + b'"'],
            [item(b'1 (UID 410 BODYSTRUCTURE (("APPLICATION" "PDF" ("NAME" ', literal),
             item(b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" "synthetic file.pdf"))) ("APPLICATION" "PDF" NIL NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" ', literal),
             b'))) "MIXED"))'],
        ):
            self.assertNotEqual(proof.select_attachment_preflight("OK", invalid, "410", expected, True, allow_folded_pair=True)[0],
                                "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY")
        self.assertNotEqual(proof.select_attachment_preflight("OK", rows, "411", expected, True, allow_folded_pair=True)[0],
                            "PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY")

    def test_literal_length_boundary_and_grammar_injection(self):
        self.assertEqual(proof.reconstruct_bodystructure_rows([(b'X {3}', b'a"b'), b')']),
                         b'X "a\\"b")')
        for rows in (
            [(b'X {4}', b'abc'), b')'],
            [(b'X {3}', b'a\nb'), b')'],
            [(b'X {4097}', b'a'*4097), b')'],
            [(b'X {3}', b'abc'), b'OTHER'],
            [(b'X {3}', b'abc'), (b'OTHER {3}', b'abc'), b')'],
            [(b'X {3}', b'abc')] * 33 + [b')'],
        ):
            with self.subTest(shape=len(rows)):
                self.assertIsNone(proof.reconstruct_bodystructure_rows(rows))


class AttachmentFrameContractTests(unittest.TestCase):
    def replies(self, uid="410", section="2", filename="synthetic.pdf", content=b"%PDF-1.7\nsynthetic"):
        import base64
        def frame(part, payload):
            return ("OK", [(f"1 (UID {uid} BODY[{part}] {{{len(payload)}}}".encode(),
                            payload), b")"])
        mime = (f"Content-Type: application/pdf\r\n"
                f"Content-Disposition: attachment; filename=\"{filename}\"\r\n"
                "Content-Transfer-Encoding: base64\r\n\r\n").encode()
        return frame(section+".MIME", mime), frame(section, base64.b64encode(content))

    def test_exact_uid_and_section_candidate_only(self):
        mime, body = self.replies()
        self.assertEqual(proof.classify_attachment_candidate("410", "2", "synthetic.pdf", mime, body),
                         "ATTACHMENT_FIELDS_MATCH_CANDIDATE_ONLY")
        self.assertEqual(proof.classify_attachment_candidate("411", "2", "synthetic.pdf", mime, body),
                         "ATTACHMENT_UID_MISMATCH")
        self.assertEqual(proof.classify_attachment_candidate("410", "3", "synthetic.pdf", mime, body),
                         "ATTACHMENT_FRAME_UNVERIFIED")
        self.assertEqual(proof.classify_attachment_candidate("410", "2", "other.pdf", mime, body),
                         "ATTACHMENT_FILENAME_MISMATCH")

    def test_literal_size_frame_and_invalid_pdf_fail_closed(self):
        mime, body = self.replies(content=b"not a PDF")
        self.assertEqual(proof.classify_attachment_candidate("410", "2", "synthetic.pdf", mime, body),
                         "ATTACHMENT_PDF_SIGNATURE_UNVERIFIED")
        status, rows = body
        self.assertEqual(proof.bound_attachment_literal(status, rows, "410", "2", 1)[0],
                         "ATTACHMENT_SIZE_UNVERIFIED")
        self.assertEqual(proof.bound_attachment_literal(status, rows+[b")"], "410", "2", 1024)[0],
                         "ATTACHMENT_FRAME_UNVERIFIED")
        wrong = [(rows[0][0].split(b"{")[0]+b"{0}", rows[0][1]), b")"]
        self.assertEqual(proof.bound_attachment_literal(status, wrong, "410", "2", 1024)[0],
                         "ATTACHMENT_FRAME_UNVERIFIED")

    def test_duplicate_mime_and_non_base64_are_rejected(self):
        mime, body = self.replies()
        for replacement in (
            b"Content-Type: application/pdf\r\nContent-Type: application/pdf",
            b"Content-Type: text/plain",
        ):
            payload = mime[1][0][1].replace(b"Content-Type: application/pdf", replacement)
            changed = ("OK", [(f"1 (UID 410 BODY[2.MIME] {{{len(payload)}}}".encode(), payload), b")"])
            self.assertEqual(proof.classify_attachment_candidate("410", "2", "synthetic.pdf", changed, body),
                             "ATTACHMENT_MIME_UNVERIFIED")
        corrupt = ("OK", [(b"1 (UID 410 BODY[2] {3}", b"!!!"), b")"])
        self.assertEqual(proof.classify_attachment_candidate("410", "2", "synthetic.pdf", mime, corrupt),
                         "ATTACHMENT_DECODE_UNVERIFIED")


class FoldedMimeHeaderProbeTests(unittest.TestCase):
    def fixture(self, filename="TAX INVOICE-209126000001 file.PDF"):
        folded = filename.replace(" file", "\r\n file")
        raw = folded.encode("ascii")
        marker = b"{" + str(len(raw)).encode() + b"}"
        rows = [
            (b'1 (UID 410 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" '+marker, raw),
            (b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" '+marker, raw),
            b"))))",
        ]
        expected = ext("209126000001")
        expected["attachment_filename"] = folded
        im = mock.Mock()
        def reply(name=filename, uid="410", media="application/pdf"):
            literal = (
                f'Content-Type: {media}; name="{name}"\r\n'
                f'Content-Disposition: attachment; filename="{name}"\r\n'
                'Content-Transfer-Encoding: base64\r\n\r\n'
            ).encode()
            return "OK", [(f"1 (UID {uid} BODY[1.MIME] {{{len(literal)}}}".encode(),
                           literal), b")"]
        im.uid.return_value = reply()
        return im, rows, expected, reply

    def test_opt_in_section_only_and_exact_header(self):
        im, rows, expected, _ = self.fixture()
        self.assertEqual(proof.probe_folded_mime_header(im, "OK", rows, "410", expected, parser),
                         "MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY")
        im.uid.assert_called_once_with("FETCH", "410", "(UID BODY.PEEK[1.MIME])")
        normalized = expected["attachment_filename"].replace("\r\n", "")
        self.assertEqual(proof.select_attachment_preflight(
            "OK", rows, "410", normalized, True, allow_folded_pair=True),
            ("PREFLIGHT_FOLDED_PAIR_CANDIDATE_ONLY", None, None))

    def test_wrong_header_name_type_uid_or_frame_stops(self):
        for variant, expected_state in (
            ({"name": "other.pdf"}, "MIME_HEADER_FILENAME_MISMATCH"),
            ({"media": "text/plain"}, "MIME_HEADER_FORMAT_UNVERIFIED"),
            ({"uid": "411"}, "MIME_HEADER_LITERAL_UNVERIFIED"),
        ):
            with self.subTest(variant=variant):
                im, rows, expected, reply = self.fixture()
                im.uid.return_value = reply(**variant)
                self.assertEqual(proof.probe_folded_mime_header(im, "OK", rows, "410", expected, parser),
                                 expected_state)
                self.assertEqual(im.uid.call_count, 1)
        im, rows, expected, _ = self.fixture()
        im.uid.return_value = ("OK", [])
        self.assertEqual(proof.probe_folded_mime_header(im, "OK", rows, "410", expected, parser),
                         "MIME_HEADER_LITERAL_UNVERIFIED")

    def test_preflight_mismatch_never_fetches(self):
        im, rows, expected, _ = self.fixture()
        self.assertEqual(proof.probe_folded_mime_header(im, "OK", rows, "411", expected, parser),
                         "MIME_HEADER_SECTION_UNVERIFIED")
        im.uid.assert_not_called()
        expected["attachment_filename"] = expected["attachment_filename"].replace("\r\n", "")
        self.assertEqual(proof.probe_folded_mime_header(im, "OK", rows, "410", expected, parser),
                         "MIME_HEADER_EXPECTATION_UNVERIFIED")
        im.uid.assert_not_called()


class BoundedPdfDocumentProbeTests(unittest.TestCase):
    def fixture(self):
        import base64
        payload = base64.b64encode(b"%PDF-1.7\nsynthetic")
        im = mock.Mock()
        im.uid.return_value = ("OK", [
            (f"1 (UID 410 BODY[2]<0> {{{len(payload)}}}".encode(), payload), b")"])
        binding = ("MIME_HEADER_EXACT_MATCH_CANDIDATE_ONLY", "2", len(payload))
        return im, binding, ext("209126000001"), payload

    def test_exact_partial_fetch_and_no_raw_output(self):
        im, binding, expected, payload = self.fixture()
        with mock.patch.object(proof, "isolated_pdf_candidate",
                               return_value="DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY") as worker:
            result = proof.probe_pdf_document(im, "410", binding, expected)
        self.assertEqual(result, "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY")
        im.uid.assert_called_once_with("FETCH", "410",
            f"(UID BODY.PEEK[2]<0.{len(payload)+1}>)")
        worker.assert_called_once_with(b"%PDF-1.7\nsynthetic", "209126000001", 1100)

    def test_wrong_uid_offset_length_and_binding_never_parse(self):
        for frame_change in (b"UID 411", b"BODY[3]", b"<1>"):
            with self.subTest(frame_change=frame_change):
                im, binding, expected, payload = self.fixture()
                status, rows = im.uid.return_value
                frame = rows[0][0]
                old = {b"UID 411":b"UID 410", b"BODY[3]":b"BODY[2]", b"<1>":b"<0>"}[frame_change]
                im.uid.return_value = (status, [(frame.replace(old, frame_change), payload), b")"])
                with mock.patch.object(proof, "isolated_pdf_candidate") as worker:
                    self.assertEqual(proof.probe_pdf_document(im, "410", binding, expected),
                                     "PDF_LITERAL_UNVERIFIED")
                    worker.assert_not_called()
        im, binding, expected, payload = self.fixture()
        status, rows = im.uid.return_value
        im.uid.return_value = (status, [(rows[0][0], payload[:-1]), b")"])
        self.assertEqual(proof.probe_pdf_document(im, "410", binding, expected),
                         "PDF_LITERAL_SIZE_UNVERIFIED")
        im.reset_mock()
        self.assertEqual(proof.probe_pdf_document(im, "410", ("wrong", "2", 8), expected),
                         "PDF_HEADER_BINDING_UNVERIFIED")
        im.uid.assert_not_called()

    def test_worker_timeout_and_unrecognized_output_are_not_proof(self):
        import subprocess
        for outcome in (subprocess.TimeoutExpired("worker", 12),
                        subprocess.CompletedProcess([], 0, b"private raw text\n", b""),
                        subprocess.CompletedProcess([], 1, b"DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY\n", b"")):
            with self.subTest(outcome=type(outcome).__name__):
                with mock.patch.object(proof.subprocess, "run") as run:
                    if isinstance(outcome, Exception):
                        run.side_effect = outcome
                    else:
                        run.return_value = outcome
                    self.assertEqual(proof.isolated_pdf_candidate(b"%PDF-1.7\nsynthetic", "209126000001", 1100),
                                     "PDF_WORKER_UNAVAILABLE")
                    self.assertNotIn("CSS_QQ_MAIL_AUTH_CODE", run.call_args.kwargs["env"])
                    self.assertNotIn("CKD_DRIVE_SA_JSON", run.call_args.kwargs["env"])

    @staticmethod
    def synthetic_pdf():
        # Minimal generated PDF with explicit xref, built without external files.
        stream = (b"BT /F1 12 Tf 72 700 Td (TAX INVOICE) Tj "
                  b"0 -20 Td (Invoice Number: 209126000001) Tj "
                  b"0 -20 Td (Total Amount \\(KRW\\): 1,100) Tj "
                  b"0 -20 Td (Invoice Issue Date: 2026-11-02) Tj ET")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        ]
        pdf = b"%PDF-1.4\n"
        offsets = [0]
        for i, obj in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref = len(pdf)
        pdf += b"xref\n0 6\n0000000000 65535 f \n"
        pdf += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets[1:])
        pdf += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return pdf

    @unittest.skipUnless(sys.platform.startswith("linux"), "resource-limited worker runs on Linux CI")
    def test_real_pdf_worker_matches_only_document_fields(self):
        pdf = self.synthetic_pdf()
        self.assertEqual(proof.isolated_pdf_candidate(pdf, "209126000001", 1100),
                         "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY")
        self.assertEqual(proof.isolated_pdf_candidate(pdf, "209126000001", 1200),
                         "DOCUMENT_AMOUNT_MISMATCH")
        self.assertEqual(proof.isolated_pdf_candidate(pdf, "209126000002", 1100),
                         "DOCUMENT_ID_MISMATCH")


class PdfLayoutDiagnosticTests(unittest.TestCase):
    def test_fixed_categories_and_no_document_values(self):
        number = "209126000001"
        cases = [
            (" \n\t", "NO_VISIBLE_TEXT"),
            ("123", "LOW_TEXT"),
            ("전자 세금 계산서\n공급받는자 및 공급자 등록 정보", "KOREAN_TAX_TITLE"),
            ("T A X   I N V O I C E\nsynthetic invoice layout", "ENGLISH_TAX_TITLE_VARIANT"),
            ("Commercial Invoice synthetic layout", "OTHER_INVOICE_TITLE"),
            ("공급받는자 등록 정보와 공급자 사업자 등록 정보", "KOREAN_TEXT"),
            ("synthetic record " + number, "EXPECTED_ID_VISIBLE"),
            ("synthetic unidentified document layout", "OTHER_TEXT"),
        ]
        for text, suffix in cases:
            with self.subTest(suffix=suffix):
                result = proof.classify_pdf_layout_diagnostic(text, number)
                self.assertEqual(result, "DOCUMENT_LAYOUT_UNVERIFIED_" + suffix)
                self.assertIn(result, proof.PDF_DOCUMENT_STATES)
                self.assertNotIn(number, result)
                self.assertNotEqual(result, "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY")

    def test_title_variant_does_not_relax_existing_proof(self):
        document = ("T A X I N V O I C E\nInvoice Number: 209126000001\n"
                    "Total Amount (KRW): 1,100\nInvoice Issue Date: 2026-11-02")
        self.assertEqual(proof.classify_invoice_document_text(document, "209126000001", 1100),
                         "DOCUMENT_LAYOUT_UNVERIFIED")
        self.assertEqual(proof.classify_pdf_layout_diagnostic(document, "209126000001"),
                         "DOCUMENT_LAYOUT_UNVERIFIED_ENGLISH_TAX_TITLE_VARIANT")


class LayoutFailureDiagnosticsTests(unittest.TestCase):
    def test_fixed_layout_failure_reasons(self):
        for exc, reason in ((MemoryError, "LAYOUT_MEMORY_ERROR"),
                            (TypeError, "LAYOUT_TYPE_ERROR"),
                            (NotImplementedError, "LAYOUT_NOT_IMPLEMENTED"),
                            (ValueError, "LAYOUT_VALUE_ERROR"),
                            (RuntimeError, "LAYOUT_OTHER_EXCEPTION")):
            page = mock.Mock()
            page.extract_text.side_effect = exc("synthetic-private-data")
            reader = mock.Mock(pages=[page])
            self.assertEqual(proof.korean_layout_shape(reader, "209126000001", 1100),
                             (None, reason))
        for value, reason in ((None, "LAYOUT_INVALID_TYPE"),
                              ("", "LAYOUT_EMPTY_OUTPUT"),
                              ("x"*100001, "LAYOUT_SIZE_LIMIT")):
            page = mock.Mock()
            page.extract_text.return_value = value
            self.assertEqual(proof.korean_layout_shape(mock.Mock(pages=[page]), "209126000001", 1100),
                             (None, reason))

    def test_layout_success_keeps_original_mask(self):
        page = mock.Mock()
        page.extract_text.return_value = "발급일자 2026-11-02"
        mask, reason = proof.korean_layout_shape(mock.Mock(pages=[page]), "209126000001", 1100)
        self.assertIsNone(reason)
        self.assertEqual(mask, proof.korean_pdf_shape(page.extract_text.return_value, "209126000001", 1100))

    def test_layout_protocol_conservation_and_nonpromotion(self):
        from collections import Counter
        for reason in proof.KOREAN_LAYOUT_FAILURES:
            code = proof.korean_pdf_diagnostic_code(254, None, "VALUE_UNBOUND_PREFIX_OTHER", reason)
            self.assertEqual(proof.decode_korean_pdf_diagnostic(code), (254, None))
            totals = Counter()
            self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code), proof.KOREAN_PDF_PREFIX)
            self.assertEqual(totals["pdf_korean_layout_unavailable"], 1)
            self.assertEqual(totals["pdf_korean_binding_value_unbound"], 1)
            self.assertEqual(totals["pdf_korean_" + reason.lower()], 1)
            self.assertIsNone(proof.decode_korean_pdf_diagnostic(code + ":PRIVATE"))
        self.assertIsNone(proof.decode_korean_pdf_diagnostic(proof.KOREAN_PDF_PREFIX + ":1:2:LAYOUT_MEMORY_ERROR"))
        self.assertIsNone(proof.decode_korean_pdf_diagnostic(proof.KOREAN_PDF_PREFIX + ":1:NA:LAYOUT_UNKNOWN"))


class KoreanPdfShapeTests(unittest.TestCase):
    def test_labels_and_values_are_only_independent_signals(self):
        text = ("전자 세금 계산서\n승인번호 209126000001\n작성일자 2026년 11월 2일\n"
                "발급일자 2026-11-03\n합계금액 1,100")
        mask = proof.korean_pdf_shape(text, "209126000001", 1100)
        self.assertEqual(mask, 255)
        code = proof.korean_pdf_diagnostic_code(mask, 0)
        self.assertEqual(proof.decode_korean_pdf_diagnostic(code), (255, 0))
        from collections import Counter
        totals = Counter()
        self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code),
                         proof.KOREAN_PDF_PREFIX)
        self.assertEqual(totals["pdf_korean_plain_expected_id_token"], 1)
        self.assertEqual(totals["pdf_korean_plain_written_date_label"], 1)
        self.assertEqual(totals["pdf_korean_layout_expected_id_token"], 0)
        self.assertNotIn("209126000001", code)
        self.assertNotIn("2026", code)
        self.assertNotIn("1100", code)
        self.assertNotEqual(code, "DOCUMENT_FIELDS_MATCH_CANDIDATE_ONLY")

    def test_invalid_dates_and_partial_amount_or_id_not_counted(self):
        text = "작성일자 2026-02-30 합계금액 11,100 승인번호 92091260000019"
        mask = proof.korean_pdf_shape(text, "209126000001", 1100)
        self.assertEqual(mask, (1 << 1) | (1 << 2) | (1 << 4))
        for bad in (proof.KOREAN_PDF_PREFIX+":256:0",
                    proof.KOREAN_PDF_PREFIX+":00:1",
                    proof.KOREAN_PDF_PREFIX+":1:2026-11-02",
                    proof.KOREAN_PDF_PREFIX+":1:2:3"):
            self.assertIsNone(proof.decode_korean_pdf_diagnostic(bad))
        self.assertIsNone(proof.korean_pdf_shape("", "209126000001", 1100))

    def test_unavailable_layout_does_not_become_negative_evidence(self):
        from collections import Counter
        totals = Counter()
        code = proof.korean_pdf_diagnostic_code(0, None)
        self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code),
                         proof.KOREAN_PDF_PREFIX)
        self.assertEqual(totals["pdf_korean_plain_available"], 1)
        self.assertEqual(totals["pdf_korean_layout_unavailable"], 1)
        self.assertEqual(totals["pdf_korean_layout_available"], 0)

    def test_isolated_worker_accepts_only_closed_diagnostic_protocol(self):
        import subprocess
        for code, expected in (
            (proof.korean_pdf_diagnostic_code(12, 34), proof.korean_pdf_diagnostic_code(12, 34)),
            (proof.KOREAN_PDF_PREFIX+":1:999", "PDF_WORKER_UNAVAILABLE"),
            (proof.KOREAN_PDF_PREFIX+":1:2\nprivate", "PDF_WORKER_UNAVAILABLE"),
        ):
            result = subprocess.CompletedProcess([], 0, code.encode("ascii"), b"")
            with mock.patch.object(proof.subprocess, "run", return_value=result):
                self.assertEqual(proof.isolated_pdf_candidate(b"%PDF-1.7\nsynthetic", "209126000001", 1100),
                                 expected)


class KoreanPdfLabelBindingTests(unittest.TestCase):
    number = "209126000001"
    amount = 1100

    def classify(self, pages):
        return proof.classify_korean_label_binding(pages, self.number, self.amount)

    def test_unique_direct_labels_candidate_only(self):
        for page in (
            "승인번호: 209126000001\n합계금액: 1,100원\n발급일자: 2026-11-02",
            "계산서번호\n209126000001\n총금액\n1100\n발행일\n2026년 11월 2일",
            "승 인 번 호 209126000001\n합 계 금 액 1100\n발 급 일 자 2026.11.02.",
        ):
            with self.subTest(page=page):
                self.assertEqual(self.classify([page]), "BOUND_FIELDS_CANDIDATE_ONLY")

    def test_ambiguous_missing_cross_page_and_unbound_rejected(self):
        base = "승인번호: 209126000001\n합계금액: 1100\n발급일자: 2026-11-02"
        self.assertEqual(self.classify([base+"\n발급일: 2026-11-03"]), "LABEL_AMBIGUOUS")
        self.assertEqual(self.classify([base.replace("발급일자","작성일자")]), "LABEL_MISSING")
        self.assertEqual(self.classify(["승인번호: 209126000001\n합계금액: 1100","발급일자: 2026-11-02"]), "LABEL_SCOPE_UNVERIFIED")
        self.assertEqual(self.classify([base.replace("합계금액: 1100","합계금액: 1100 2200")]), "VALUE_UNBOUND")
        self.assertEqual(self.classify([base.replace("합계금액: 1100","자료 합계금액: 1100")]), "VALUE_UNBOUND")

    def test_mismatch_and_invalid_issue_date(self):
        base = "승인번호: 209126000001\n합계금액: 1100\n발급일자: 2026-11-02"
        self.assertEqual(self.classify([base.replace(self.number,"209126000002")]), "ID_MISMATCH")
        self.assertEqual(self.classify([base.replace("1100","1200")]), "AMOUNT_MISMATCH")
        for value in ("2026-02-30","2025-11-02","2026-11/02","2026-11-02 2026-11-03"):
            self.assertEqual(self.classify([base.replace("2026-11-02",value)]), "ISSUE_DATE_INVALID")

    def test_unbound_subtypes_preserve_strict_legacy_decision(self):
        base = "승인번호: 209126000001\n합계금액: 1100\n발급일자: 2026-11-02"
        for page, reason in (
            (base.replace("합계금액", "자료 합계금액"), "PREFIX"),
            (base.replace("발급일자: 2026-11-02", "발급일자"), "NEXT_LINE_MISSING"),
            (base.replace("합계금액: 1100", "합계금액=1100"), "SEPARATOR"),
            (base.replace("합계금액: 1100", "합계금액\n\n1100"), "EMPTY_OR_LONG"),
            (base.replace(self.number, "209126000001 209126000002"), "ID_FORMAT"),
            (base.replace("1100", "1100 2200"), "GROSS_FORMAT"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.classify([page]), "VALUE_UNBOUND")
                self.assertEqual(proof.classify_korean_label_binding(
                    [page], self.number, self.amount, detailed=True),
                    "VALUE_UNBOUND_" + reason)

    def test_unbound_subtype_protocol_parent_conservation(self):
        from collections import Counter
        totals = Counter()
        for state in proof.KOREAN_UNBOUND_STATES:
            code = proof.korean_pdf_diagnostic_code(254, None, state)
            self.assertEqual(proof.decode_korean_pdf_diagnostic(code), (254, None))
            self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code), proof.KOREAN_PDF_PREFIX)
            self.assertEqual(totals["pdf_korean_binding_" + state.lower()], 1)
            self.assertNotIn(self.number, code)
        self.assertEqual(totals["pdf_korean_binding_value_unbound"], len(proof.KOREAN_UNBOUND_STATES))
        self.assertEqual(totals["original_invoice_issue_date_proved"], 0)
        self.assertIsNone(proof.decode_korean_pdf_diagnostic(
            proof.KOREAN_PDF_PREFIX + ":254:NA:VALUE_UNBOUND_PRIVATE"))

    def test_explicit_pipe_boundary_candidate_never_promotes(self):
        page = "기타 | 승인번호: 209126000001 | 합계금액: 1100 | 발급일자: 2026-11-02"
        self.assertEqual(self.classify([page]), "VALUE_UNBOUND")
        state = proof.classify_korean_prefix_boundary([page], self.number, self.amount)
        self.assertEqual(state, "VALUE_UNBOUND_PREFIX_PIPE_CANDIDATE")
        from collections import Counter
        totals = Counter()
        code = proof.korean_pdf_diagnostic_code(254, None, state)
        self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code), proof.KOREAN_PDF_PREFIX)
        self.assertEqual(totals["pdf_korean_binding_value_unbound"], 1)
        self.assertEqual(totals["pdf_korean_binding_value_unbound_prefix"], 1)
        self.assertEqual(totals["pdf_korean_binding_bound_fields_candidate_only"], 0)
        self.assertEqual(totals["original_invoice_issue_date_proved"], 0)
        self.assertNotIn(self.number, code)

    def test_pipe_boundary_rejects_conflicts_and_incomplete_fields(self):
        base = "기타 | 승인번호: 209126000001 | 합계금액: 1100 | 발급일자: 2026-11-02"
        for page in (
            base.replace(self.number, "209126000002"),
            base.replace("1100", "1200"),
            base.replace("2026-11-02", "2026-02-30"),
            base.replace("합계금액: 1100", "합계금액: | 1100"),
            base.replace("합계금액: 1100", "합계금액 1100"),
            base.replace("합계금액: 1100", "합계금액: 1100 기타"),
        ):
            self.assertEqual(proof.classify_korean_prefix_boundary(
                [page], self.number, self.amount), "VALUE_UNBOUND_PREFIX_PIPE_HOLD")
        for pages, expected in (
            ([base + "\n발급일: 2026-11-03"], "LABEL_AMBIGUOUS"),
            ([base.replace("발급일자", "작성일자")], "LABEL_MISSING"),
            ([base.rsplit("|", 1)[0], "발급일자: 2026-11-02"], "LABEL_SCOPE_UNVERIFIED"),
        ):
            self.assertEqual(proof.classify_korean_prefix_boundary(
                pages, self.number, self.amount), expected)

    def test_non_pipe_prefix_is_diagnostic_only(self):
        for page, suffix in (
            ("기타 승인번호: 209126000001 합계금액: 1100 발급일자: 2026-11-02", "MULTI_LABEL"),
            ("기타 승인번호: 209126000001\n합계금액: 1100\n발급일자: 2026-11-02", "OTHER"),
        ):
            self.assertEqual(proof.classify_korean_prefix_boundary(
                [page], self.number, self.amount), "VALUE_UNBOUND_PREFIX_" + suffix)

    def test_candidate_only_protocol_does_not_promote_legacy_result(self):
        from collections import Counter
        code = proof.korean_pdf_diagnostic_code(254, None, "BOUND_FIELDS_CANDIDATE_ONLY")
        self.assertEqual(proof.decode_korean_pdf_diagnostic(code), (254, None))
        totals = Counter()
        self.assertEqual(proof.accumulate_korean_pdf_shape(totals, code), proof.KOREAN_PDF_PREFIX)
        self.assertEqual(totals["pdf_korean_binding_bound_fields_candidate_only"], 1)
        self.assertEqual(totals["original_invoice_issue_date_proved"], 0)
        self.assertIsNone(proof.decode_korean_pdf_diagnostic(code+":RAW"))
        self.assertIsNone(proof.decode_korean_pdf_diagnostic(proof.KOREAN_PDF_PREFIX+":1:NA:UNKNOWN"))
        self.assertNotIn(self.number, code)


class EpochBindingTests(unittest.TestCase):
    def test_exact_and_mailbox_bound_epoch(self):
        for selected, rows, expected in (
            ([b"1234"], [], "1234"),
            ([None], [b'INBOX (MESSAGES 20 UIDVALIDITY 1234)'], "1234"),
            ([None], [b'"inbox" (UIDVALIDITY 4294967295)'], "4294967295"),
        ):
            im=mock.Mock()
            im.response.return_value=("UIDVALIDITY", selected)
            im.status.return_value=("OK", rows)
            self.assertEqual(proof.resolve_epoch(im), expected)

    def test_ambiguous_or_unbound_epoch_never_proves_source(self):
        for selected, rows in (
            ([b"unrelated 1234"], [b"INBOX (UIDVALIDITY 1234)"]),
            ([b"1234", b"4567"], []),
            ([b"0"], []),
            ([b"4294967296"], []),
            ([None], [b"OTHER (UIDVALIDITY 1234)"]),
            ([None], [b'"OTHER UIDVALIDITY 1234" (MESSAGES 20)']),
            ([None], [b"INBOX (UIDVALIDITY 1234 UIDVALIDITY 1234)"]),
            ([None], [b"INBOX (UIDVALIDITY 1234)", b"INBOX (UIDVALIDITY 4567)"]),
            ([None], [b"INBOX (UIDVALIDITY 1234)", b"OTHER (UIDVALIDITY 1234)"]),
            ([None], [b"INBOX (MESSAGES 1234)"]),
        ):
            im=mock.Mock()
            im.response.return_value=("UIDVALIDITY", selected)
            im.status.return_value=("OK", rows)
            with self.assertRaisesRegex(ValueError,"IMAP_EPOCH_UNAVAILABLE"):
                proof.resolve_epoch(im)

    def test_invalid_cursor_epoch(self):
        for epoch in ("0","01234","4294967296"):
            with self.assertRaisesRegex(ValueError,"QQ_CURSOR_EPOCH_MISSING"):
                proof.pick_targets([qq("209126000001")],[css("209126000002")],
                                   [ext("209126000003")],cursor(uv=epoch),audit())


class FakeIMAP:
    entries = {}
    search_uids = None
    closed = False

    def __init__(self, host, port, timeout):
        self.selected_readonly = False
        self.calls = []
        self.epoch = "1234"

    def __enter__(self): return self
    def __exit__(self, *args): return False
    def login(self,*args): return "OK",[]
    def select(self,folder,readonly=False):
        self.selected_readonly = readonly
        assert folder == "INBOX" and readonly
        return "OK",[]
    def response(self,name):
        assert name == "UIDVALIDITY"
        return "OK",[self.epoch.encode()]
    def status(self,*args):
        return "OK",[b'INBOX (UIDVALIDITY 1234)']
    def uid(self,action,uid,query,*rest):
        assert self.selected_readonly
        if action == "SEARCH":
            assert uid is None and query == "SINCE"
            assert rest == ("01-Jan-2026", "BEFORE", "01-Jan-2027",
                            "SUBJECT", '"Invoice Issued"') or rest == (
                            "01-Jan-2026", "BEFORE", "01-Jan-2027",
                            "SUBJECT", '"TAX INVOICE"')
            selected = (self.search_uids if self.search_uids is not None
                        else self.entries.keys())
            return "OK", [" ".join(selected).encode("ascii")]
        assert action == "FETCH"
        assert query in ("(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO)])",
                         "(BODYSTRUCTURE)","(INTERNALDATE)","(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        self.calls.append((uid,query))
        entry=self.entries[uid]
        if query=="(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])":
            literal=("Message-ID: <"+uid+"@example.invalid>\r\n\r\n").encode()
            frame=("1 (UID "+uid+" BODY[HEADER.FIELDS (MESSAGE-ID)] {"+str(len(literal))+"}").encode()
            return "OK",[(frame,literal),b")"]
        if "HEADER" in query:
            who=entry.get("sender","css@novogene-amea.com")
            header=("From: CSS <"+who+">\r\n"+
                    "Subject: Notice: Invoice Issued & Statement Confirmed\r\n\r\n")
            return "OK",[(b"H",header.encode())]
        if query=="(INTERNALDATE)":
            return "OK",[b'1 (INTERNALDATE "22-Nov-2026 10:00:00 +0900")']
        n=entry["number"]
        if entry.get("split"):
            return "OK",[(b"x",('"TAX INVOICE-'+n[:6]).encode()),
                         (b"y",(n[6:]+'.PDF"').encode())]
        return "OK",[(b"x",('"TAX INVOICE-'+n+'.PDF"').encode())]
    def logout(self):
        self.closed=True


def filenames(blob):
    text=blob.decode()
    return re.findall(r'TAX INVOICE-209126\d{6}\.PDF',text)


def parser(name):
    m=re.search(r'209126\d{6}',name)
    return (m.group(),"H-TEST","PO-TEST","AMEA-TEST",1100,"FILENAME_PARSED") if m else None


class ProofTests(unittest.TestCase):
    def test_entrypoint_and_package_imports_both_resolve(self):
        # No mail account or Sheets credentials: test module loading only.
        self.assertTrue(callable(proof.summarize_replay))
        entrypoint_dir=Path(proof.__file__).resolve().parent
        completed=subprocess.run(
            [sys.executable,"-c",
             "from qq_targeted_backfill_proof import summarize_replay; assert callable(summarize_replay)"],
            cwd=entrypoint_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=15)
        self.assertEqual(completed.returncode,0,"Direct-script import failed")

    def setUp(self):
        FakeIMAP.entries={}
        FakeIMAP.search_uids=None

    def test_picks_precursor_blank_and_postcursor_exactly(self):
        n0="209126000001";n1="209126000002";n2="209126000003"
        q=[qq(n1,month="",uid="420")]
        records=[ext(n0,uid="410"),ext(n1,uid="420"),
                 ext(n2,uid="700",when="2026-11-22T11:20:36+00:00")]
        targets,c,stamp=proof.pick_targets(q,[css("209126000099")],
                                            records,cursor(),audit())
        by={x["number"]:x["category"] for x in targets}
        self.assertEqual(by[n0],"PRE_CURSOR_MISSING")
        self.assertEqual(by[n1],"BLANK_ISSUED_MONTH")
        self.assertEqual(by[n2],"POST_CURSOR_PENDING")
        self.assertEqual(c["last_uid"],"500")

    def test_reassembles_split_mime_and_never_writes(self):
        n="209126000001"; e=ext(n,uid="410")
        targets,c,_=proof.pick_targets([qq("209126000009")],
                     [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"410":{"number":n,"split":True}}
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    FakeIMAP,filenames,parser)
        self.assertEqual(result["PRE_CURSOR_MISSING"],1)
        self.assertEqual(result["original_mime_verified"],1)
        self.assertEqual(result["fragmented_mime_legacy_parser_gap"],1)
        self.assertEqual(result["historical_single_chunk_parser_would_match"],0)
        self.assertEqual(result["qq_cursor_writes"],0)
        self.assertEqual(result["business_writes"],0)
        dump=json.dumps(result)
        self.assertNotIn(n,dump)
        self.assertNotIn("1100",dump)
        self.assertNotIn("test@example.com",dump)

    def test_blank_month_internaldate_is_not_invoice_issue_date(self):
        n="209126000002"; e=ext(n,uid="420")
        targets,c,_=proof.pick_targets([qq(n,month="",uid="420")],
                      [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"420":{"number":n}}
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    FakeIMAP,filenames,parser)
        self.assertEqual(result["original_mime_verified"],1)
        self.assertEqual(result["imap_arrival_metadata_available"],1)
        self.assertEqual(result["original_invoice_issue_date_proved"],0)
        self.assertNotIn("invoice_month",result)
        self.assertEqual(result["blank_month_metadata_preflight_attempted"], 1)
        self.assertEqual(result["blank_month_metadata_preflight_response_unsupported"], 1)

    def test_blank_month_uid_bound_metadata_candidate_is_not_date_proof(self):
        n = "209126000002"
        e = ext(n, uid="420")
        targets, c, _ = proof.pick_targets([qq(n, month="", uid="420")],
                          [css("209126000010")], [e], cursor(), audit())
        FakeIMAP.entries = {"420": {"number": n}}

        class BoundMetadataIMAP(FakeIMAP):
            def uid(self, action, uid, query, *rest):
                if action == "FETCH" and query == "(BODYSTRUCTURE)":
                    assert self.selected_readonly
                    name = ("TAX INVOICE-" + n + ".PDF").encode()
                    return "OK", [b'1 (UID 420 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" ' + b'"' + name + b'") NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" "' + name + b'"))))']
                return super().uid(action, uid, query, *rest)

        with mock.patch.dict(os.environ, {"CSS_QQ_MAIL_ADDRESS": "test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE": "offline-test"}):
            result = proof.check_imap(targets, c, {e["ingest_key"]: ingest(e)},
                                      BoundMetadataIMAP, filenames, parser)
        self.assertEqual(result["blank_month_metadata_preflight_attempted"], 1)
        self.assertEqual(result["blank_month_metadata_preflight_part_candidate_only"], 1)
        self.assertEqual(result["blank_month_metadata_envelope_uid_first"], 1)
        self.assertEqual(result["blank_month_metadata_reconstruction_ok"], 1)
        self.assertEqual(sum(result["blank_month_metadata_reconstruction_" + reason.lower()]
                             for reason in proof.RECONSTRUCTION_STATES), 1)
        self.assertEqual(result["original_invoice_issue_date_proved"], 0)
        self.assertEqual(result["business_writes"], 0)
        self.assertEqual(result["qq_cursor_writes"], 0)
        self.assertNotIn(n, json.dumps(result))
        self.assertNotIn("1024", json.dumps(result))

    def test_exact_extract_filename_not_legacy_candidate_cardinality(self):
        n = "209126000002"
        expected = ext(n, uid="420")
        name = expected["attachment_filename"]
        raw = (b'1 (UID 420 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" "' +
               name.encode() + b'") NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" "' +
               name.encode() + b'"))))')
        self.assertEqual(proof.attachment_metadata_state("OK", [raw], "420",
                         expected, parser), "PREFLIGHT_PART_CANDIDATE_ONLY")
        for bad in ("", " " + name, "prefix-" + name, "TAX INVOICE-209126000003.PDF"):
            with self.subTest(case=len(bad)):
                state = proof.attachment_metadata_state("OK", [raw], "420",
                            dict(expected, attachment_filename=bad), parser)
                self.assertNotEqual(state, "PREFLIGHT_PART_CANDIDATE_ONLY")
        self.assertEqual(proof.attachment_metadata_state("OK", [raw], "421",
                         expected, parser), "PREFLIGHT_UID_MISMATCH")

    def test_stored_folded_name_is_unfolded_only_for_candidate_comparison(self):
        n = "209126000002"
        e = ext(n, uid="420")
        plain = "TAX INVOICE-" + n + ".PDF"
        folded = plain.replace(" ", "\r\n ", 1)
        e["attachment_filename"] = folded
        def rows(literal, filename=plain):
            literal = literal.encode("ascii")
            return [(b'1 (UID 420 BODYSTRUCTURE ("APPLICATION" "PDF" ("NAME" {'
                     + str(len(literal)).encode() + b"}", literal),
                     b') NIL NIL "BASE64" 1024 NIL ("ATTACHMENT" ("FILENAME" "'
                     + filename.encode("ascii") + b'"))))']
        diag = {}
        self.assertEqual(proof.attachment_metadata_state("OK", rows(folded), "420", e, parser, diag),
                         "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
        self.assertEqual(diag["stored_expectation"], "FOLD_UNFOLDED")
        self.assertEqual(e["attachment_filename"], folded)
        for bad in (folded.replace("\r\n ", "\n "), folded.replace("\r\n ", "\r\n\t"),
                    folded.replace("\r\n ", "\r\n  "), folded + "\x00",
                    folded.replace(n, "209126000003")):
            self.assertNotEqual(proof.attachment_metadata_state("OK", rows(folded), "420",
                                dict(e, attachment_filename=bad), parser),
                                "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
        self.assertNotEqual(proof.attachment_metadata_state("OK", rows(folded, "wrong.pdf"), "420", e, parser),
                            "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")
        self.assertNotEqual(proof.attachment_metadata_state("OK", rows(folded), "421", e, parser),
                            "PREFLIGHT_FOLDED_NAME_CANDIDATE_ONLY")

    def test_mismatched_qq_uid_is_held_without_source_mutation(self):
        n="209126000002"; e=ext(n,uid="420")
        targets,c,_=proof.pick_targets([qq(n,month="",uid="404")],
                      [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"420":{"number":n}}
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    FakeIMAP,filenames,parser)
        self.assertEqual(result["blank_month_qq_extract_uid_conflict"],1)
        self.assertEqual(result["business_writes"],0)

    def test_legacy_conflict_current_epoch_comparison_is_diagnostic(self):
        n="209126000002"; e=ext(n,uid="420")
        q=qq(n,month="",uid="404")
        q["imap_folder"]="INBOX"
        targets,c,_=proof.pick_targets([q],[css("209126000010")],[e],cursor(),audit())
        for old_entry, expected in (
            (None,"not_in_current_search"),
            ({"number":n},"current_identity_match"),
            ({"number":"209126000003"},"current_identity_unverified"),
            ({"number":n,"sender":"unknown@example.invalid"},"header_sender_unverified"),
        ):
            FakeIMAP.entries={"420":{"number":n}}
            if old_entry is not None:
                FakeIMAP.entries["404"]=old_entry
            with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                              "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
                result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                        FakeIMAP,filenames,parser)
            self.assertEqual(result["legacy_uid_comparison_"+expected],1)
            self.assertEqual(result["legacy_uid_message_id_"+("search_unbound" if old_entry is None else "current_message_id_different")],1)
            self.assertEqual(result["blank_month_qq_extract_uid_conflict"],1)
            self.assertEqual(result["approved_canonical_promotions"],0)
            self.assertEqual(result["original_invoice_issue_date_proved"],0)
            self.assertEqual(result["qq_cursor_writes"],0)
            self.assertNotIn(n,json.dumps(result))

    def test_bound_message_id_requires_exact_fetch_frame(self):
        literal=b"Message-ID: <private@example.invalid>\r\n\r\n"
        frame=b"1 (UID 404 BODY[HEADER.FIELDS (MESSAGE-ID)] {%d}" % len(literal)
        for rows,expected in (
            ([(frame,literal),b")"],"BOUND"),
            ([(frame.replace(b"UID 404",b"UID 405"),literal),b")"],"UID_MISMATCH"),
            ([(frame,literal+b"x"),b")"],"FRAME_UNVERIFIED"),
            ([(frame,literal),b")",b"extra"],"FRAME_UNVERIFIED"),
            ([(b"1 (BODY[HEADER.FIELDS (MESSAGE-ID)] {42}",literal),b")"],"FRAME_UNVERIFIED"),
        ):
            im=mock.Mock()
            im.uid.return_value=("OK",rows)
            state,value=proof.bound_message_id(im,"404")
            self.assertEqual(state,expected)
            self.assertEqual(value,"<private@example.invalid>" if expected=="BOUND" else None)

    def test_conflict_message_id_comparison_is_diagnostic_and_scope_bound(self):
        q={"imap_folder":"INBOX","imap_uid":"404"}
        e={"imap_uid":"420"}
        im=mock.Mock()
        for states,expected in (
            ([("BOUND","<private@example.invalid>"),("BOUND","<private@example.invalid>")],"CURRENT_MESSAGE_ID_EQUAL"),
            ([("BOUND","<private@example.invalid>"),("BOUND","<other@example.invalid>")],"CURRENT_MESSAGE_ID_DIFFERENT"),
            ([("UID_MISMATCH",None),("BOUND","<private@example.invalid>")],"LEGACY_UID_MISMATCH"),
            ([("BOUND","<private@example.invalid>"),("MESSAGE_ID_UNVERIFIED",None)],"EXTRACT_MESSAGE_ID_UNVERIFIED"),
        ):
            with mock.patch.object(proof,"bound_message_id",side_effect=states) as fetch:
                result=proof.compare_conflicting_message_ids(im,q,e,{"404","420"})
                self.assertEqual(result,expected)
                self.assertNotIn("private",result)
                self.assertEqual(fetch.call_count,2)
        with mock.patch.object(proof,"bound_message_id") as fetch:
            self.assertEqual(proof.compare_conflicting_message_ids(im,q,e,{"420"}),"SEARCH_UNBOUND")
            self.assertEqual(proof.compare_conflicting_message_ids(im,dict(q,imap_folder="Archive"),e,{"404","420"}),"FOLDER_UNBOUND")
            fetch.assert_not_called()

    def test_legacy_header_rejection_categories_do_not_expose_metadata(self):
        def response(sender="css@novogene-amea.com",
                     subject="Notice: Invoice Issued & Statement Confirmed",
                     reply=""):
            raw=("From: "+sender+"\r\nSubject: "+subject+"\r\n"+
                 ("In-Reply-To: "+reply+"\r\n" if reply else "")+"\r\n").encode()
            return [(b"header",raw)]
        cases=[
            ("NO", [], "HEADER_FETCH_UNAVAILABLE"),
            ("OK", [], "HEADER_PAYLOAD_MISSING"),
            ("OK", response(sender="private@example.invalid"), "HEADER_SENDER_UNVERIFIED"),
            ("OK", response(subject="Private subject 123"), "HEADER_SUBJECT_UNVERIFIED"),
            ("OK", response(subject="Re: Notice: Invoice Issued & Statement Confirmed"), "HEADER_REPLY_OR_FORWARD"),
            ("OK", response(reply="<private-id@example.invalid>"), "HEADER_REPLY_OR_FORWARD"),
        ]
        for status, payload, expected in cases:
            im=mock.Mock()
            im.uid.return_value=(status,payload)
            q={"imap_folder":"INBOX","imap_uid":"404"}
            result=proof.compare_legacy_uid(im,q,{},{"404"},filenames,parser)
            self.assertEqual(result,expected)
            self.assertEqual(im.uid.call_count,1)
            self.assertNotIn("private",result.lower())

    def test_unbound_legacy_folder_is_not_fetched(self):
        im=mock.Mock()
        for folder in ("","Archive"):
            q={"imap_folder":folder,"imap_uid":"404"}
            self.assertEqual(proof.compare_legacy_uid(im,q,{},{"404"},filenames,parser),
                             "FOLDER_UNBOUND")
        im.uid.assert_not_called()

    def test_wrong_original_sender_never_counts_as_proved(self):
        n="209126000001";e=ext(n)
        targets,c,_=proof.pick_targets([qq("209126000009")],
                      [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"410":{"number":n,"sender":"unknown@example.com"}}
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    FakeIMAP,filenames,parser)
        self.assertEqual(result.get("original_mime_verified",0),0)
        self.assertEqual(result["non_official_or_missing_header"],1)

    def test_uidvalidity_change_blocks_no_best_effort_fallback(self):
        n="209126000001";e=ext(n)
        targets,c,_=proof.pick_targets([qq("209126000009")],
                      [css("209126000010")],[e],cursor(uv="9999"),audit())
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            with self.assertRaisesRegex(ValueError,"IMAP_UIDVALIDITY_CHANGED"):
                proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                 FakeIMAP,filenames,parser)

    def test_final_epoch_recheck_rejects_changed_or_unavailable_snapshot(self):
        n="209126000001"; e=ext(n)
        targets,c,_=proof.pick_targets([qq("209126000009")],
                      [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"410":{"number":n}}
        for mode, expected in (
            ("stable", None),
            ("changed", "IMAP_UIDVALIDITY_CHANGED"),
            ("unavailable", "IMAP_EPOCH_UNAVAILABLE"),
            ("select_failed", "IMAP_FINAL_READONLY_SELECT_FAILED"),
        ):
            class FinalIMAP(FakeIMAP):
                selects=0
                def select(self,folder,readonly=False):
                    self.selects += 1
                    result=super().select(folder,readonly)
                    if self.selects == 2:
                        if mode == "changed":
                            self.epoch="5678"
                        elif mode == "unavailable":
                            self.epoch="invalid"
                        elif mode == "select_failed":
                            return "NO",[]
                    return result
            with self.subTest(mode=mode), mock.patch.dict(os.environ,{
                    "CSS_QQ_MAIL_ADDRESS":"test@example.com",
                    "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
                args=(targets,c,{e["ingest_key"]:ingest(e)},FinalIMAP,filenames,parser)
                if expected:
                    with self.assertRaisesRegex(ValueError,expected):
                        proof.check_imap(*args)
                else:
                    result=proof.check_imap(*args)
                    self.assertEqual(result["final_epoch_revalidated"],1)
                    self.assertEqual(result["business_writes"],0)
                    self.assertEqual(result["qq_cursor_writes"],0)

    def test_original_search_flags_absent_uid_without_guessing(self):
        n="209126000001"; e=ext(n,uid="410")
        targets,c,_=proof.pick_targets([qq("209126000009")],
                      [css("209126000010")],[e],cursor(),audit())
        FakeIMAP.entries={"410":{"number":n}}
        FakeIMAP.search_uids=[]
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    FakeIMAP,filenames,parser)
        self.assertEqual(result["search_absent_pre_cursor_missing"],1)
        self.assertEqual(result["original_mime_verified"],1)
        self.assertEqual(result["historical_search_verified"],1)
        self.assertEqual(result["business_writes"],0)

    def test_date_fetch_response_shape_classified_without_date_output(self):
        self.assertEqual(proof.classify_internaldate_response(
            "OK", [b'2 (INTERNALDATE "22-Nov-2026 10:00:00 +0900")']),
            "VALID_ARRIVAL_DATE")
        self.assertEqual(proof.classify_internaldate_response(
            "OK", [b'2 (INTERNALDATE NIL)']),"DATE_NIL")
        self.assertEqual(proof.classify_internaldate_response(
            "OK", [b'2 (UID 401)']),"DATE_TOKEN_ABSENT")
        self.assertEqual(proof.classify_internaldate_response(
            "NO", []),"FETCH_STATUS_ERROR")
        self.assertEqual(proof.classify_internaldate_response(
            "OK", []),"EMPTY_RESPONSE")
        self.assertEqual(proof.classify_internaldate_response(
            "OK", [(123,)]),"NO_BYTE_PAYLOAD")

    def test_private_date_shape_variants_have_distinct_counters(self):
        cases = [
            (b'1 (INTERNALDATE NIL)', "DATE_NIL"),
            (b'1 (INTERNALDATE 22-Nov-2026 10:00:00 +0900)', "DATE_UNQUOTED"),
            (b'1 (INTERNALDATE "2-Nov-2026 10:00:00 +0900")', "VALID_ARRIVAL_DATE"),
            (b'1 (INTERNALDATE " 2-Nov-2026 10:00:00 +0900")', "VALID_ARRIVAL_DATE"),
            (b'1 (INTERNALDATE "2-Foo-2026 10:00:00 +0900")', "DATE_INVALID"),
            (b'1 (INTERNALDATE "22-Nov-2026 10:00:00 +09:00")', "DATE_COLON_TIMEZONE"),
            (b'1 (INTERNALDATE {12}', "DATE_IMAP_LITERAL"),
            (b'1 (INTERNALDATE BADDATE)', "DATE_FORMAT_OTHER"),
            (b'1 (INTERNALDATE "40-Nov-2026 10:00:00 +0900")', "DATE_INVALID"),
        ]
        for payload, expected in cases:
            with self.subTest(shape=expected):
                actual = proof.classify_internaldate_response("OK", [payload])
                self.assertEqual(actual, expected)

    def test_detailed_date_state_is_counter_only(self):
        n="209126000002"; e=ext(n,uid="420")
        targets,c,_=proof.pick_targets([qq(n,month="",uid="420")],
                      [css("209126000010")],[e],cursor(),audit())
        class NilIMAP(FakeIMAP):
            def uid(self,action,uid,query,*args):
                if action=="FETCH" and query=="(INTERNALDATE)":
                    return "OK",[b'1 (INTERNALDATE NIL)']
                return super().uid(action,uid,query,*args)
        FakeIMAP.entries={"420":{"number":n}}
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            result=proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                    NilIMAP,filenames,parser)
        self.assertEqual(result["internaldate_date_nil"],1)
        self.assertEqual(result["original_invoice_issue_date_proved"],0)
        self.assertEqual(result["business_writes"],0)

    def test_original_search_rejects_failed_search_not_guess(self):
        class BadSearch(FakeIMAP):
            def uid(self,action,uid,query,*rest):
                if action=="SEARCH":return "NO",[]
                return super().uid(action,uid,query,*rest)
        n="209126000001"; e=ext(n,uid="410")
        targets,c,_=proof.pick_targets([qq("209126000009")],
                      [css("209126000010")],[e],cursor(),audit())
        with mock.patch.dict(os.environ,{"CSS_QQ_MAIL_ADDRESS":"test@example.com",
                                          "CSS_QQ_MAIL_AUTH_CODE":"offline-test"}):
            with self.assertRaisesRegex(ValueError,"BACKFILL_ORIGINAL_SEARCH_UNAVAILABLE"):
                proof.check_imap(targets,c,{e["ingest_key"]:ingest(e)},
                                 BadSearch,filenames,parser)

    def test_parser_never_accepts_wrong_amount(self):
        e=ext("209126000001")
        self.assertFalse(proof.parsed_matches(
            (e["invoice_number"],"H-TEST","PO-TEST","AMEA-TEST",1099,"FILENAME_PARSED"),e))
        self.assertFalse(proof.parsed_matches(
            (e["invoice_number"],"H-TEST","PO-TEST","AMEA-TEST",1100,"FALLBACK"),e))

    def test_internaldate_absent_or_invalid_is_not_proof(self):
        self.assertFalse(proof.extract_date_metadata([b"1 (FLAGS (\\Seen))"]))
        self.assertFalse(proof.extract_date_metadata([
            b'1 (INTERNALDATE "40-Nov-2026 10:00:00 +0900")']))
        self.assertTrue(proof.extract_date_metadata([
            b'1 (INTERNALDATE "22-Nov-2026 10:00:00 +0900")']))
        self.assertTrue(proof.extract_date_metadata([
            b'1 (INTERNALDATE "2-Nov-2026 10:00:00 +0900")']))
        self.assertTrue(proof.extract_date_metadata([
            b'1 (INTERNALDATE " 2-Nov-2026 10:00:00 +0900")']))
        self.assertFalse(proof.extract_date_metadata([
            b'1 (INTERNALDATE "2-Foo-2026 10:00:00 +0900")']))
        self.assertFalse(proof.extract_date_metadata([
            b'1 (INTERNALDATE "2-Nov-2026 10:00:00 +09:00")']))

    def test_growing_backlog_retains_all_categories_without_truncation(self):
        q = [qq("209126"+str(i).zfill(6), month="") for i in range(14)]
        blank = [ext(x["invoice_number"]) for x in q]
        pre = [ext("209127"+str(i).zfill(6), uid=str(100+i)) for i in range(7)]
        post = [ext("209128"+str(i).zfill(6), uid=str(600+i),
                    when="2026-11-29T10:00:00+00:00") for i in range(22)]
        targets, _, _ = proof.pick_targets(q, [css("209126999998")],
                                          blank+pre+post, cursor(), audit())
        from collections import Counter
        self.assertEqual(Counter(x["category"] for x in targets),
                         {"BLANK_ISSUED_MONTH":14,"PRE_CURSOR_MISSING":7,
                          "POST_CURSOR_PENDING":22})
        self.assertEqual(len(targets),43)

    def test_caps_excessive_target_volume(self):
        self.assertEqual(proof.MAX_TARGETS,64)
        cases=[ext("209126"+str(i).zfill(6),uid=str(100+i))
               for i in range(proof.MAX_TARGETS+1)]
        selected, _, _ = proof.pick_targets(
            [qq("209126999999")],[css("209126999998")],
            cases[:-1],cursor(),audit())
        self.assertEqual(len(selected),64)
        with self.assertRaisesRegex(proof.TargetScopeTooLarge,"TARGET_SCOPE_TOO_LARGE") as caught:
            proof.pick_targets([qq("209126999999")],[css("209126999998")],
                               cases,cursor(),audit())
        self.assertEqual(caught.exception.count,65)

    def test_cannot_infer_scanned_complete_when_status_partial(self):
        with self.assertRaisesRegex(ValueError,"QQ_SCAN_NOT_COMPLETE"):
            proof.pick_targets([qq("209126000001")],[css("209126000002")],
                               [ext("209126000003")],cursor(),
                               [{"year":"2026","status":"PARTIAL_SCAN",
                                 "last_run_utc":SCAN}])


if __name__=="__main__":
    unittest.main()
