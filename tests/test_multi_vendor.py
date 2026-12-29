"""Regression tests for the v1.2.2 multi-vendor robustness round (Lite edition)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from fleet_ledger_lite.git_collector import collect_git_events, infer_commit_identity
from fleet_ledger_lite.auditor import run_audit, is_ai_agent

H = ("Jane Dev", "jane@example.com")


class TestVendorAttribution(unittest.TestCase):
    def check(self, name, email, msg, agent_prefix, vendor):
        aid, v, _ = infer_commit_identity(name, email, msg)
        self.assertTrue(aid.startswith(agent_prefix), (aid, agent_prefix))
        self.assertEqual(v, vendor)

    def test_known_trailers_still_attributed(self):
        self.check(*H, "Fix\n\nCo-authored-by: Claude <noreply@anthropic.com>", "claude-code:", "anthropic")
        self.check(*H, "Fix\n\nCo-authored-by: Codex <noreply@openai.com>", "codex:", "openai")
        self.check(*H, "Fix\n\nCo-authored-by: Cursor Agent <cursoragent@cursor.com>", "cursor-agent:", "cursor")
        self.check("copilot-swe-agent[bot]", "198982749+copilot-swe-agent[bot]@users.noreply.github.com", "Fix",
                   "copilot:", "github")
        self.check(*H, "Fix\n\nCo-authored-by: Copilot <198982749+Copilot[bot]@users.noreply.github.com>", "copilot:", "github")
        self.check("devin-ai-integration[bot]", "158243242+devin-ai-integration[bot]@users.noreply.github.com", "Fix",
                   "devin:", "cognition")
        self.check("Jane Dev (aider)", "jane@example.com", "Fix", "aider:", "aider")

    def test_devin_cognition_email(self):
        self.check("Devin AI", "devin@cognition.ai", "Fix", "devin:", "cognition")
        self.check("Devin AI", "devin@cognition-labs.com", "Fix", "devin:", "cognition")

    def test_amp_author_and_coauthor(self):
        self.check("Amp", "amp@ampcode.com", "Fix\n\nCo-authored-by: Jane Dev <jane@example.com>", "amp:", "amp")
        self.check(*H, "Fix\n\nCo-authored-by: Amp <amp@ampcode.com>", "amp:", "amp")
        self.assertTrue(is_ai_agent("amp:git", "amp"))

    def test_gemini_code_assist_and_jules(self):
        self.check(*H, "Fix\n\nCo-authored-by: gemini-code-assist[bot] <176961590+gemini-code-assist[bot]@users.noreply.github.com>",
                   "gemini:", "google")
        self.check("google-labs-jules[bot]", "161369871+google-labs-jules[bot]@users.noreply.github.com", "Fix", "jules:", "google")

    def test_humans_and_ci_bots_not_reclassified(self):
        aid, v, _ = infer_commit_identity(*H, "Fix")
        self.assertEqual((aid, v), ("human:jane@example.com", "human"))
        aid, v, _ = infer_commit_identity("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com", "Bump x")
        self.assertEqual(aid, "bot:dependabot[bot]")
        aid, v, _ = infer_commit_identity("Ampere Dev", "ampere@example.com", "Fix")
        self.assertEqual(v, "human")


if __name__ == "__main__":
    unittest.main()
