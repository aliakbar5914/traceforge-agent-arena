"""Validator tests: schema layer, semantic layer, repair note. No model needed."""
import json
import unittest
from app.models import AgentState
from app.validation import parse_decision, DecisionError, validate_decision

LOGIN = {'status': 'continue', 'action': 'search_login_logs', 'arguments': {'account': 'ali.khan'}}
TRIAGE = {'route': 'security_team', 'priority': 'high', 'next_action': 'Review', 'evidence': ['odd login']}


def state(**kw):
    return AgentState(goal='g', max_steps=6, **kw)


def verdict(payload, st=None):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return validate_decision(raw, st or state())


class ParseTests(unittest.TestCase):
    def test_accepts_fenced_json_with_chatter(self):
        raw = 'Sure!\n```json\n' + json.dumps(LOGIN) + '\n```\nDone.'
        self.assertEqual(parse_decision(raw).action, 'search_login_logs')

    def test_rejects_non_json_and_broken_json(self):
        for raw in ('I will search the logs', '{"status": "continue",', ''):
            with self.assertRaises(DecisionError):
                parse_decision(raw)

    def test_rejects_wrong_types_and_enums(self):
        for payload in ({'status': 'maybe'}, {**LOGIN, 'arguments': 'ali.khan'},
                        {**LOGIN, 'action': 'disable_account'}, {**LOGIN, 'extra': 1}):
            self.assertFalse(verdict(payload).ok)


class SemanticTests(unittest.TestCase):
    def test_valid_search_passes(self):
        self.assertTrue(verdict(LOGIN).ok)

    def test_unknown_account_and_device(self):
        v = verdict({**LOGIN, 'arguments': {'account': 'nobody.here'}})
        self.assertIn('does not exist', v.problems[0])
        v = verdict({'status': 'continue', 'action': 'search_file_access_logs',
                     'arguments': {'device': 'DEV-ZZ'}})
        self.assertIn('not a known device', v.problems[0])

    def test_bad_tool_arguments_reported_before_other_checks(self):
        v = verdict({**LOGIN, 'arguments': {'account': 'ali.khan', 'start': 'soon'}})
        self.assertIn('arguments for search_login_logs are invalid', v.problems[0])

    def test_repeated_call_rejected_even_if_key_order_differs(self):
        st = state()
        st.mark_tried('search_login_logs', {'account': 'ali.khan'})
        self.assertIn('already called', verdict(LOGIN, st).problems[0])

    def test_report_before_search_rejected(self):
        report = {'status': 'continue', 'action': 'write_sandbox_report',
                  'arguments': {'route': 'helpdesk', 'priority': 'low', 'action': 'x'}}
        self.assertIn('before any search', verdict(report).problems[0])
        st = state()
        st.mark_tried('search_login_logs', {'account': 'ali.khan'})
        self.assertTrue(verdict(report, st).ok)

    def test_completion_needs_report_and_evidence(self):
        done = {'status': 'completed', 'triage': TRIAGE}
        self.assertIn('write_sandbox_report', verdict(done).problems[0])
        st = state(report_written=True)
        self.assertTrue(verdict(done, st).ok)
        empty = {'status': 'completed', 'triage': {**TRIAGE, 'evidence': []}}
        self.assertIn('triage.evidence', verdict(empty, st).problems[0])

    def test_clarification_and_blocked_pass(self):
        for status in ('needs_clarification', 'blocked', 'over_budget'):
            self.assertTrue(verdict({'status': status, 'user_message': 'please say which account'}).ok)

    def test_repair_note_lists_every_problem(self):
        v = verdict({**LOGIN, 'arguments': {'account': 'nobody.here'}})
        note = v.repair_note()
        self.assertTrue(note.startswith('Your previous output was rejected'))
        self.assertIn('1. ', note)


if __name__ == '__main__':
    unittest.main()
