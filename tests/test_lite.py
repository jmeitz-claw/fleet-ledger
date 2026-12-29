import importlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fleet_ledger_lite.cli import main
from common_checks import LiteChecks, PaidSymbolChecks, run


class TestFleetLedgerLite(PaidSymbolChecks, LiteChecks, unittest.TestCase):
    main = staticmethod(main)
    gum = "https://meitzcraft7.gumroad.com/l/aaqvbw"
    paid = [["mcp"], ["audit", "--format", "sarif"], ["audit", "-f", "pr-comment"], ["audit", "--format=sarif"]]
    package = "fleet_ledger_lite"
    allowed_modules = {
        "__init__.py", "auditor.py", "blame.py", "cli.py", "demo.py", "git_collector.py", "ignore.py",
        "models.py", "recall.py", "reporters.py", "store.py",
        "adapters/__init__.py", "adapters/base.py", "adapters/claude_code.py", "adapters/codex.py",
        "adapters/generic_trace.py", "adapters/registry.py",
    }

    def test_demo_reports_only_lite_rules(self):
        code, out, err = run(main, ["demo"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("FL001", out)
        self.assertIn("FL007", out)
        for paid_rule in ("FL003", "FL004", "FL006"):
            self.assertNotIn("**" + paid_rule + "**", out)
        self.assertNotIn("SARIF", out)

    def test_paid_rule_detectors_not_importable(self):
        aud = importlib.import_module("fleet_ledger_lite.auditor")
        for name in ("_detect_fl003_duplicate_work", "_detect_fl004_stale_basis", "_detect_fl006_contradiction",
                     "is_prompt_or_template_file", "_extract_directive"):
            self.assertFalse(hasattr(aud, name), name)
        rep = importlib.import_module("fleet_ledger_lite.reporters")
        for name in ("format_sarif", "format_pr_comment"):
            self.assertFalse(hasattr(rep, name), name)
        with self.assertRaises(ImportError):
            importlib.import_module("fleet_ledger_lite.mcp_server")

    def test_collect_audit_blame_json(self):
        with tempfile.TemporaryDirectory() as d:
            keep = os.path.join(d, "demo")
            code, out, err = run(main, ["demo", "--dir", keep])
            self.assertEqual(code, 0, out + err)
            repo = os.path.join(keep, "demo-repo")
            run(main, ["collect", "--repo", repo, "--transcripts", os.path.join(keep, "transcripts")])
            code, out, err = run(main, ["audit", "--repo", repo, "--format", "json", "--fail-on", "none"])
            self.assertEqual(code, 0, out + err)
            data = json.loads(out)
            rules = {f["rule_id"] for f in data["findings"]}
            self.assertTrue(rules <= {"FL001", "FL002", "FL005", "FL007"}, rules)
            self.assertIn("FL001", rules)
            code, out, err = run(main, ["blame", "CLAUDE.md", "--repo", repo, "--format", "json"])
            self.assertEqual(code, 0, out + err)
            self.assertTrue(json.loads(out))
            code, out, err = run(main, ["stats", "--repo", repo])
            self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()
