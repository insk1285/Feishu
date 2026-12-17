import unittest
import sys
import types
from unittest.mock import patch

with patch.dict(sys.modules, {n:types.ModuleType(n) for n in ("incremental_sync","unanswered_auto")}):
    import unanswered_preview as v


class PreviewTests(unittest.TestCase):
    def test_limit(self):
        for n in (999,1000,1001,60000):
            s = v.preview("한"*n)
            self.assertEqual(len(s),min(n,1000))
            self.assertEqual(s.endswith("…"),n>1000)

    def test_attachment(self):
        raw = (b'Message-ID: <x>\r\nContent-Type: multipart/mixed; boundary=a\r\n\r\n'
               b'--a\r\nContent-Type: text/plain\r\n\r\nHello\r\n'
               b'--a\r\nContent-Type: text/plain\r\nContent-Disposition: attachment\r\n\r\n'+b'z'*600000)
        self.assertEqual(v.partial_body(raw, ["","<x>"]), "Hello")
        self.assertEqual(v.partial_body(raw, ["","<other>"]), "")
