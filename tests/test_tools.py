"""Tool and gateway tests. No model, no network, no cost."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from app.tools import ToolContext, call_tool


def run(name, args, fault='none', retries=2, timeout=0.2, run_id='t1', root=None):
    ctx = ToolContext(run_id=run_id, fault=fault, sandbox_root=Path(root or tempfile.mkdtemp()))
    return asyncio.run(call_tool(name, args, ctx, step=1, retries=retries, timeout=timeout)), ctx


class ToolTests(unittest.TestCase):
    def test_login_search_and_time_filter(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan'})
        self.assertEqual(result.output['summary'], '3 login record(s) for ali.khan')
        result, _ = run('search_login_logs', {'account': 'ali.khan', 'start': '2026-10-01', 'end': '2026-10-01'})
        self.assertEqual(len(result.output['records']), 2)      # whole end day included

    def test_timezone_aware_times_do_not_crash(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan', 'start': '2026-10-01T00:00:00Z',
                                              'end': '2026-10-01T23:59:59+00:00'})
        self.assertTrue(result.ok)
        self.assertEqual(len(result.output['records']), 2)

    def test_file_search_by_device(self):
        result, _ = run('search_file_access_logs', {'device': 'DEV-X9'})
        self.assertEqual(len(result.output['records']), 2)

    def test_duplicate_detection_uses_overlap_not_exact_text(self):
        result, _ = run('check_duplicate_tickets',
                        {'account': 'ali.khan', 'summary': 'odd night login that looks suspicious'})
        self.assertEqual(result.output['records'][0]['id'], 'T-100')

    def test_bad_arguments_are_rejected_without_retry(self):
        for name, args in [('search_login_logs', {'account': 'nobody'}),
                           ('search_login_logs', {'account': 'ali.khan', 'start': 'yesterday'}),
                           ('search_file_access_logs', {}),
                           ('disable_account', {'account': 'ali.khan'})]:
            result, _ = run(name, args)
            self.assertFalse(result.ok)
            self.assertEqual([t.outcome for t in result.traces], ['rejected'])

    def test_report_is_written_inside_sandbox_even_with_hostile_run_id(self):
        root = tempfile.mkdtemp()
        args = {'route': 'security_team', 'priority': 'high', 'action': 'Review logins'}
        result, ctx = run('write_sandbox_report', args, run_id='../../etc/evil', root=root)
        self.assertTrue(result.ok)
        self.assertEqual(ctx.sandbox_dir.parent, Path(root))
        self.assertEqual(json.loads((ctx.sandbox_dir / 'report.json').read_text())['priority'], 'high')

    def test_timeout_fault_retries_then_succeeds(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan'}, fault='tool_timeout')
        self.assertTrue(result.ok)
        self.assertEqual([t.outcome for t in result.traces], ['timeout', 'success'])

    def test_malformed_fault_retries_then_succeeds(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan'}, fault='malformed_tool_output')
        self.assertEqual([t.outcome for t in result.traces], ['malformed_output', 'success'])

    def test_fault_with_no_retries_returns_typed_failure(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan'}, fault='tool_timeout', retries=0)
        self.assertFalse(result.ok)
        self.assertIn('timed out', result.error)

    def test_invalid_agent_decision_fault_does_not_touch_tools(self):
        result, _ = run('search_login_logs', {'account': 'ali.khan'}, fault='invalid_agent_decision')
        self.assertEqual([t.outcome for t in result.traces], ['success'])


if __name__ == '__main__':
    unittest.main()
