import unittest

from streamlit.testing.v1 import AppTest

from src.models import Clause, Finding, PipelineResult


def review_app(decisions, proposal="", verified=None):
    clauses = []
    findings = []
    for i, decision in enumerate(decisions, 1):
        clause = Clause(f"c{i}", str(i), f"Term {i}", f"{i}. Term {i}. Payment amount {i}.")
        clauses.append(clause)
        findings.append(Finding(
            finding_id=f"F{i}", clause_number=str(i), clause_title=clause.title,
            clause_text=clause.text, rule_id="R6_PAYMENT_TERMS", rule_title="Payment",
            exact_quote=clause.text, quote_verified=True, decision=decision,
            severity="negotiate", reason=f"Reason {i}",
            proposed_redline=proposal, verification_passed=verified,
        ))
    app = AppTest.from_file("../app.py", default_timeout=15)
    app.session_state["pipeline_result"] = PipelineResult("test", "", clauses, findings)
    return app.run()


class ReviewFiltersTest(unittest.TestCase):
    def test_category_buttons_show_matching_findings(self):
        app = review_app(["HUMAN_REVIEW"] * 2 + ["AUTO_SUGGEST"] * 4 + ["NO_RULE"] * 2)
        for key, ids in [
            ("review", [1, 2]), ("review", [1, 2]), ("suggest", [3, 4, 5, 6]),
            ("norule", [7, 8]), ("compliant", []), ("all", list(range(1, 9))),
        ]:
            with self.subTest(key=key):
                app.button(key=f"flt_{key}").click().run()
                self.assertFalse(app.exception)
                self.assertEqual(
                    [b.key for b in app.button if b.key.startswith("acc_")],
                    [f"acc_F{i}" for i in ids],
                )
                if not ids:
                    self.assertIn("No compliant findings", app.info[0].value)

    def test_compliant_category_opens_text_and_preserves_actions(self):
        app = review_app(["COMPLIANT", "HUMAN_REVIEW"])
        app.button(key="flt_compliant").click().run()
        self.assertFalse(any(e.label.startswith("Clause ") for e in app.expander))
        self.assertTrue(any("Payment amount 1." in m.value for m in app.markdown))
        app.button(key="acc_F1").click().run()
        app.button(key="flt_review").click().run()
        app.button(key="flt_all").click().run()
        self.assertEqual(app.session_state["pipeline_result"].findings[0].user_action, "accepted")

    def test_decisions_move_to_reviewed_and_can_be_reopened(self):
        app = review_app(["AUTO_SUGGEST", "HUMAN_REVIEW", "AUTO_SUGGEST"], "Net 30")
        app.button(key="acc_F1").click().run()
        app.button(key="rej_F2").click().run()
        app.text_area(key="edit_box_F3").input("Net 45")
        app.button(key="edt_F3").click().run()
        self.assertFalse(app.exception)
        items = app.session_state["pipeline_result"].findings
        self.assertEqual([f.user_action for f in items], ["accepted", "rejected", "edited"])
        self.assertEqual(items[2].edited_redline, "Net 45")
        self.assertFalse(any(b.key.startswith("acc_") for b in app.button))
        app.button(key="reopen_F3").click().run()
        self.assertEqual(app.text_area(key="edit_box_F3").value, "Net 45")
        self.assertEqual(app.session_state["pipeline_result"].findings[2].user_action, "pending")

    def test_invalid_edit_keeps_failed_verification_pending(self):
        app = review_app(["HUMAN_REVIEW"], "Net 30", verified=False)
        self.assertTrue(app.button(key="acc_F1").disabled)
        for draft in ("Net 30", "  "):
            app.text_area(key="edit_box_F1").input(draft)
            app.button(key="edt_F1").click().run()
            self.assertEqual(app.session_state["pipeline_result"].findings[0].user_action, "pending")
        app.text_area(key="edit_box_F1").input("Net 60")
        app.button(key="edt_F1").click().run()
        self.assertEqual(app.session_state["pipeline_result"].findings[0].edited_redline, "Net 60")

    def test_jurisdiction_required_after_accepting_last_finding(self):
        app = review_app(["HUMAN_REVIEW"], "Law of [CHOOSE_JURISDICTION].", True)
        app.button(key="acc_F1").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.success)
        self.assertTrue(any("Enter the jurisdiction" in t.value for t in app.text))
        self.assertTrue(app.get("download_button")[1].proto.disabled)
        app.text_input(key="jurisdiction_choice").input("Delaware").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.get("download_button")[1].proto.disabled)
        self.assertIn("PDF is ready", app.success[0].value)
        self.assertTrue(any("Law of Delaware" in m.value for m in app.markdown))

    def test_other_filter_can_block_export(self):
        app = review_app(["HUMAN_REVIEW", "AUTO_SUGGEST"], "Net 30")
        app.button(key="flt_review").click().run()
        app.button(key="rej_F1").click().run()
        self.assertFalse(app.success)
        next(b for b in app.button if b.label == "Show all pending decisions").click().run()
        app.button(key="rej_F2").click().run()
        self.assertFalse(app.get("download_button")[1].proto.disabled)

    def test_unmatched_edit_can_be_reopened_from_requirements(self):
        app = review_app(["AUTO_SUGGEST"], "Net 30", True)
        app.session_state["pipeline_result"].findings[0].original_excerpt = "Missing source"
        app.button(key="acc_F1").click().run()
        self.assertFalse(app.success)
        app.button(key="resolve_F1").click().run()
        app.button(key="rej_F1").click().run()
        self.assertFalse(app.get("download_button")[1].proto.disabled)
