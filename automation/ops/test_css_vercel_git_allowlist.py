"""Offline CSS Vercel manual-only deployment policy tests.

This is configuration validation, not live Vercel readback.
"""
import json
from pathlib import Path
import unittest

CONFIG = Path(__file__).resolve().parents[2] / "apps" / "css-sales-workspace" / "vercel.json"

class CssGitDeploymentTests(unittest.TestCase):
    def test_all_git_branches_disabled(self):
        doc = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.assertIs(doc["git"]["deploymentEnabled"], False)

    def test_no_deployment_bypass_or_sso_changes(self):
        doc = json.loads(CONFIG.read_text(encoding="utf-8"))
        for key in ("ignoreCommand", "passwordProtection", "ssoProtection", "deploymentPolicy"):
            self.assertNotIn(key, doc)

if __name__ == "__main__":
    unittest.main()
