#!/usr/bin/env python3
"""Pipeline ownership and source publication regression tests."""
import pathlib
import unittest

ROOT=pathlib.Path(__file__).resolve().parents[2]
W=ROOT/".github/workflows"

class UnifiedPipelineContracts(unittest.TestCase):
    def test_two_independent_main_workflows(self):
        s=(W/"sfdc-three-report-email-digestion.yml").read_text(encoding="utf-8")
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        self.assertIn("on:",s)
        self.assertIn("on:",f)
        self.assertNotIn("  workflow_run:",s.split("permissions:")[0])
        self.assertNotIn("  workflow_run:",f.split("permissions:")[0])
        self.assertIn("python automation/sfdc/three_report_email_ingest.py",s)
        self.assertIn("python automation/sfdc/source_freshness_guard.py",s)
        self.assertIn("FEISHU_METRIC_SCOPE: quote",s)
        self.assertIn("FEISHU_METRIC_SCOPE: operations",f)
        self.assertIn("python3 automation/feishu/project_status_sync.py",f)
        self.assertIn("python3 automation/feishu/online_project_tat_forecast.py",f)
        self.assertIn("python3 automation/feishu/payment_reconciliation_qc.py",f)
        self.assertIn("PAYMENT_QC_PREVIEW: 'false'",f)
        self.assertIn("python3 automation/feishu/monthly_revenue_actual_sync.py",f)
        self.assertNotIn("three_report_email_ingest.py",f)
        self.assertNotIn("run: python3 automation/sfdc/source_freshness_guard.py",f.split("  weekly-quote:",1)[0])
        self.assertNotIn("set -e",s.lower()+" "+f.lower())
    def test_main_weekly_quote_is_independent_guarded_and_scoped(self):
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        weekly=f.split("  weekly-quote:",1)[1].split("  trends:",1)[0]
        self.assertIn("needs: tests",weekly)
        self.assertIn("github.ref == 'refs/heads/main'",weekly)
        self.assertIn("inputs.apply == true && inputs.receipt_archive_only == false",weekly)
        self.assertIn("inputs.flat_source == 'off' && inputs.flat_mode == 'off'",weekly)
        self.assertIn("group: sales-weekly-writer",weekly)
        self.assertIn("FEISHU_METRIC_SCOPE: quote",weekly)
        self.assertIn("FEISHU_SHORTCUT_CHART_SCOPE: weekly",weekly)
        guard="python3 automation/sfdc/source_freshness_guard.py"
        writer="python3 automation/feishu/sales_metrics_sync.py"
        self.assertLess(weekly.index(guard),weekly.index(writer))
        self.assertNotIn("monthly_revenue_actual_sync.py",weekly)
        self.assertNotIn("payment_reconciliation_qc.py",weekly)
        trends=f.split("  trends:",1)[1]
        self.assertIn("needs: [monthly, weekly-quote]",trends)
        self.assertIn("always() && (needs.monthly.result == 'success' || needs.weekly-quote.result == 'success')",trends)
        self.assertIn("FEISHU_TREND_SCOPE:",trends)
        self.assertIn("group: feishu-native-sales-trends",trends)

    def test_receipt_archive_is_explicit_main_only_and_excludes_operational_ingest(self):
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        header=f.split("permissions:")[0]
        self.assertIn("receipt_archive_only:",header)
        self.assertIn("default: false",header.split("receipt_archive_only:",1)[1])
        archive=f.split("  receipt-archive:",1)[1].split("  # Stage source files",1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'",archive)
        self.assertIn("github.ref == 'refs/heads/main'",archive)
        self.assertIn("inputs.receipt_archive_only == true && inputs.apply == false",archive)
        self.assertIn("python3 automation/feishu/receipt_archive_storage.py",archive)
        self.assertNotIn("project_status_sync.py",archive)
        ingest=f.split("  ingest:",1)[1].split("  payment:",1)[0]
        self.assertIn("inputs.apply == true && inputs.receipt_archive_only == false",ingest)
        self.assertIn("needs: ingest",f.split("  payment:",1)[1])
        self.assertIn("needs: [ingest, lifecycle]",f.split("  monthly:",1)[1])

    def test_receipt_recovery_modes_are_mutually_exclusive(self):
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        r=f.split("  receipt-recovery:",1)[1].split("  # Stage source files",1)[0]
        self.assertIn("github.ref == 'refs/heads/main'",r)
        self.assertIn("inputs.receipt_archive_only == false && inputs.apply == false",r)
        self.assertIn("inputs.receipt_recovery_mode == 'preview' || inputs.receipt_recovery_mode == 'apply'",r)
        self.assertIn("receipt_recovery_writer.py",r)
        self.assertIn("inputs.apply == true && inputs.receipt_archive_only == false && inputs.receipt_recovery_mode == 'off'",f)

    def test_dispatch_off_choice_is_literal_string(self):
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        head=f.split("  schedule:",1)[0]
        self.assertEqual(head.count("default: 'off'"),3)
        self.assertEqual(head.count("options: ['off',"),3)
        self.assertNotIn("default: off",head)
        self.assertNotIn("options: [off,",head)

    def test_flat_recovery_is_mutually_exclusive(self):
        f=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        flat=f.split("  flat-recovery:",1)[1].split("  # Stage source files",1)[0]
        self.assertIn("github.ref == 'refs/heads/main'",flat)
        self.assertIn("inputs.apply == false && inputs.receipt_archive_only == false && inputs.receipt_recovery_mode == 'off'",flat)
        self.assertIn("flat_source_recovery.py",flat)
        for part in ("receipt-archive","receipt-recovery","ingest"):
            line=next(l for l in f.split("  "+part+":",1)[1].splitlines() if "if:" in l)
            self.assertIn("inputs.flat_source == 'off' && inputs.flat_mode == 'off'",line)

    def test_legacy_autoruns_are_disabled(self):
        for name in (
            "feishu-sales-metrics.yml",
            "feishu-canonical-monthly-revenue.yml",
            "feishu-online-project-tat.yml",
            "feishu-project-sync.yml",
            "sales-payment-reconciliation.yml",
            "feishu-native-sales-trends.yml",
            "feishu-native-payment-dashboard.yml",
        ):
            text=(W/name).read_text(encoding="utf-8")
            header=text.split("permissions:")[0]
            self.assertNotIn("  schedule:",header,name)
            self.assertNotIn("  workflow_run:",header,name)
    def test_payment_monthly_and_lifecycle_are_independent_jobs(self):
        s=(W/"feishu-sources-unified.yml").read_text(encoding="utf-8")
        self.assertIn("  ingest:\n    needs: tests",s)
        self.assertIn("  payment:\n    needs: ingest",s)
        self.assertIn("  monthly:",s)
        self.assertIn("    needs: [ingest, lifecycle]",s)
        self.assertIn("  lifecycle:\n    needs: ingest",s)
        self.assertNotIn("    needs: lifecycle",s)
        self.assertIn("LIFECYCLE_SOURCE_SHRINK_HOLD",
            (ROOT/"automation/css_mail/project_lifecycle_refresh.py").read_text(encoding="utf-8"))

    def test_mail_monthly_chain_success_only_and_shared_writer_group(self):
        net=(W/"css-revenue-net-vat.yml").read_text(encoding="utf-8")
        self.assertIn("workflows: ['CSS QQ Mail Read-only Probe']",net)
        self.assertIn("github.event.workflow_run.conclusion == 'success'",net)
        self.assertIn("github.event.workflow_run.head_branch == 'main'",net)
        self.assertIn("github.ref == 'refs/heads/main'",net)
        self.assertIn("needs.verify.result == 'success'",net)
        self.assertIn("default: false",net)
        self.assertIn("inputs.publish_feishu == true",net)
        steps=["python automation/css_mail/revenue_net_vat_publish.py",
               "python automation/css_mail/revenue_source_authority.py",
               "python automation/feishu/monthly_revenue_actual_sync.py"]
        self.assertEqual([net.index(s) for s in steps],
                         sorted(net.index(s) for s in steps))
        self.assertEqual(net.count("if: github.event_name == 'workflow_dispatch'"),2)
        for name in ("css-revenue-net-vat.yml","css-revenue-authority.yml",
                     "feishu-canonical-monthly-revenue.yml","feishu-sources-unified.yml"):
            workflow=(W/name).read_text(encoding="utf-8")
            self.assertIn("group: sales-issued-monthly-publish",workflow,name)
            self.assertIn("cancel-in-progress: false",workflow,name)

    def test_scope_writes_are_disjoint(self):
        src=(ROOT/"automation/feishu/sales_metrics_sync.py").read_text(encoding="utf-8")
        self.assertIn('"quote":("Weekly Quote KPI",)',src)
        self.assertIn('"operations":("Project SIF Monitor",)',src)
        self.assertIn('if scope!="quote":',src)
        self.assertIn('if scope!="operations":',src)
        self.assertIn('"METRIC_SCOPE="+scope',src)

if __name__=="__main__":
    unittest.main()
