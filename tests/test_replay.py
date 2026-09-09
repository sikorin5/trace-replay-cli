import json
import tempfile
import unittest
from pathlib import Path

from tracereplay.replay import Ledger, Trace, TraceError, load_traces, parse_trace, replay_trace


def fake_transport(statuses):
    calls = []

    def transport(method, url, headers, body):
        calls.append((method, url, dict(headers), body))
        return statuses[len(calls) - 1]

    return transport, calls


class ParseTraceTest(unittest.TestCase):
    def test_defaults_method_and_body(self):
        trace = parse_trace({'url': 'https://api.test/items'})
        self.assertEqual(trace.method, 'GET')
        self.assertEqual(trace.body, '')
        self.assertEqual(trace.headers, {})

    def test_rejects_non_http_url(self):
        with self.assertRaises(TraceError):
            parse_trace({'url': 'ftp://api.test/items'})

    def test_rejects_non_string_header_values(self):
        with self.assertRaises(TraceError):
            parse_trace({'url': 'https://api.test/items', 'headers': {'X-Count': 2}})


class LoadTracesTest(unittest.TestCase):
    def test_skips_blank_lines_and_parses_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'failures.jsonl'
            rows = [
                json.dumps({'url': 'https://api.test/a'}),
                '',
                json.dumps({'method': 'POST', 'url': 'https://api.test/b', 'body': '{}'}),
            ]
            path.write_text('\n'.join(rows) + '\n', encoding='utf-8')
            traces = list(load_traces(path))
        self.assertEqual([trace.method for trace in traces], ['GET', 'POST'])

    def test_reports_line_number_for_bad_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'failures.jsonl'
            path.write_text('{bad}\n', encoding='utf-8')
            with self.assertRaises(TraceError) as caught:
                list(load_traces(path))
        self.assertIn('line 1', str(caught.exception))


class ReplayTraceTest(unittest.TestCase):
    def test_stops_after_first_successful_retry(self):
        transport, calls = fake_transport([500, 204])
        trace = Trace(method='GET', url='https://api.test/a', headers={}, body='')
        result = replay_trace(trace, max_retries=2, transport=transport)
        self.assertTrue(result.ok)
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(len(calls), 2)

    def test_exhausts_retry_budget(self):
        transport, calls = fake_transport([500, 503, 500])
        trace = Trace(method='GET', url='https://api.test/a', headers={}, body='')
        result = replay_trace(trace, max_retries=2, transport=transport)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.attempts), 3)
        self.assertEqual([attempt.status for attempt in result.attempts], [500, 503, 500])
        self.assertEqual(len(calls), 3)

    def test_records_transport_errors(self):
        def transport(method, url, headers, body):
            raise OSError('connection reset')

        trace = Trace(method='GET', url='https://api.test/a', headers={}, body='')
        result = replay_trace(trace, max_retries=1, transport=transport)
        self.assertFalse(result.ok)
        self.assertEqual(result.attempts[0].error, 'OSError')

    def test_rejects_negative_retry_budget(self):
        trace = Trace(method='GET', url='https://api.test/a', headers={}, body='')
        with self.assertRaises(ValueError):
            replay_trace(trace, max_retries=-1, transport=lambda *args: 200)


class LedgerTest(unittest.TestCase):
    def test_records_latest_attempt_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'attempts.db'
            trace = Trace(method='GET', url='https://api.test/a', headers={}, body='')
            transport, _ = fake_transport([500, 204])
            result = replay_trace(trace, max_retries=2, transport=transport)
            with Ledger(path) as ledger:
                ledger.record(result)
            import sqlite3
            connection = sqlite3.connect(path)
            row = connection.execute('SELECT attempts, last_status, ok FROM replay_attempts').fetchone()
            connection.close()
        self.assertEqual(row, (2, 204, 1))
