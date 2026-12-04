import json
import subprocess
import sys
import unittest
import tracemalloc
from pathlib import Path
from logbrief import clean, render, summarize


class LogBriefTests(unittest.TestCase):
    def test_large_context_with_tiny_budget_avoids_candidate_explosion(self):
        text = '\n'.join(['error: failed'] * 256)
        tracemalloc.start()
        try:
            result = summarize(text, 1, 2048)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertEqual(result['selected_lines'], 1)
        self.assertLess(peak, 2_000_000)

    def test_custom_match_keeps_project_specific_failure(self):
        result = summarize('BUILD STOPPED: missing SDK\n' + '\n'.join(['cleanup'] * 20), 1, 0, matches=['build stopped'])
        self.assertEqual(result['entries'][0]['text'], 'BUILD STOPPED: missing SDK')

    def test_custom_match_is_literal(self):
        result = summarize('axb\na.b\ndone', 1, 0, matches=['a.b'])
        self.assertEqual(result['entries'][0]['text'], 'a.b')

    def test_cli_custom_match(self):
        process = subprocess.run([sys.executable, str(Path(__file__).with_name('logbrief.py')), '--max-lines', '1', '--match', 'SDK MISSING', '--json'], input='sdk missing\ncleanup\n', text=True, capture_output=True)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(json.loads(process.stdout)['entries'][0]['text'], 'sdk missing')

    def test_complete_traceback_retained_when_budget_fits(self):
        traceback = ['Traceback (most recent call last):', '  File "demo.py", line 4, in main', '    int("x")', 'ValueError: invalid literal']
        result = summarize('\n'.join(['noise'] * 10 + traceback + ['done'] * 10), 4, 0)
        self.assertEqual([entry['text'] for entry in result['entries']], traceback)

    def test_traceback_does_not_exceed_budget(self):
        result = summarize('Traceback (most recent call last):\n  frame\nValueError: broken\ndone', 1, 0)
        self.assertEqual(result['selected_lines'], 1)
        self.assertEqual(result['entries'][0]['text'], 'ValueError: broken')

    def test_json_secret_keys_are_redacted(self):
        for key in ['token', 'api_key', 'password', 'secret']:
            with self.subTest(key=key):
                payload = json.dumps({key: 'private value', 'message': 'keep this'})
                result = clean(payload)
                self.assertNotIn('private value', result)
                self.assertIn('keep this', result)

    def test_single_quoted_secret_key(self):
        self.assertNotIn('private value', clean("{'token': 'private value'}"))

    def test_json_escaped_secret_is_fully_redacted(self):
        payload = json.dumps({'token': 'prefix "hidden" suffix'})
        result = clean(payload)
        self.assertNotIn('hidden', result)
        self.assertNotIn('suffix', result)


    def test_python_exception_survives_long_traceback(self):
        for exception in ['ValueError', 'TypeError', 'RuntimeError', 'custom.ParseError', 'custom.ServiceException']:
            with self.subTest(exception=exception):
                text = '\n'.join(['Traceback (most recent call last):'] + ['  frame details'] * 10 + [exception + ': broken'] + ['cleanup complete'] * 10)
                result = summarize(text, 1, 0)
                self.assertEqual(result['entries'][0]['text'], exception + ': broken')

    def test_exception_words_in_prose_are_not_error_headers(self):
        result = summarize('Documentation for ValueError\nall done', 1, 0)
        self.assertEqual(result['error_lines'], 0)

    def test_failure_survives_noise(self):
        data = '\n'.join(['noise'] * 200 + ['fatal: compile failed', 'source.c:12'] + ['noise'] * 200)
        result = summarize(data, 5, 1)
        self.assertIn('fatal: compile failed', render(result))
        self.assertIn('source.c:12', render(result))
        self.assertEqual(result['selected_lines'], 5)

    def test_recent_errors_win_small_budget(self):
        result = summarize('error: old\nnoise\nerror: new', 1)
        self.assertEqual(result['entries'][0]['text'], 'error: new')

    def test_repeated_lines_and_positions(self):
        result = summarize('ok\nok\nok')
        self.assertEqual(result['entries'][0]['repeat'], 3)
        self.assertIn('[1-3 x3]', render(result))

    def test_redaction(self):
        value = clean('token="two words" password=abc Bearer abcdef https://me:pass@example.com \x1b[31mERROR\x1b[0m')
        for secret in ['two words', 'abc', 'abcdef', 'me:pass', '\x1b']:
            self.assertNotIn(secret, value)
        self.assertIn('ERROR', value)

    def test_empty(self):
        self.assertEqual(summarize('')['selected_lines'], 0)

    def test_invalid_budget(self):
        with self.assertRaises(ValueError):
            summarize('x', 0)

    def test_stdin_json(self):
        process = subprocess.run([sys.executable, str(Path(__file__).with_name('logbrief.py')), '--json'], input='error: broken\n', text=True, capture_output=True)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(json.loads(process.stdout)['error_lines'], 1)

    def test_cli_fail_on_match_is_opt_in_and_prints_report(self):
        command = [sys.executable, str(Path(__file__).with_name('logbrief.py')),
                   '--json', '--match', 'BUILD STOPPED']
        for log, enabled, exit_code, matches in [
            ('BUILD STOPPED', False, 0, 1),
            ('BUILD STOPPED', True, 1, 1),
            ('error: compiler halted', True, 1, 1),
            ('build finished', True, 0, 0),
        ]:
            with self.subTest(log=log, enabled=enabled):
                arguments = command + (['--fail-on-match'] if enabled else [])
                process = subprocess.run(arguments, input=log, capture_output=True, text=True)
                self.assertEqual(process.returncode, exit_code, process.stderr)
                self.assertEqual(json.loads(process.stdout)['error_lines'], matches)

    def test_cli_bad_budget(self):
        process = subprocess.run([sys.executable, str(Path(__file__).with_name('logbrief.py')), '--max-lines', '0'], capture_output=True)
        self.assertEqual(process.returncode, 2)


    def test_focus_cli_reads_utf8_pipe_and_excludes_unrelated_output(self):
        command = [sys.executable, str(Path(__file__).with_name('logbrief.py')),
                   '--json', '--focus', '--context', '1', '--fail-on-match']
        text = 'noise\nprevious\nerror: \u4e2d\u6587\nnext\nunrelated\n'
        process = subprocess.run(command, input=text.encode('utf-8'), capture_output=True)
        self.assertEqual(process.returncode, 1, process.stderr)
        report = json.loads(process.stdout)
        self.assertEqual(report['selected_lines'], 3)
        self.assertEqual([entry['start'] for entry in report['entries']], [2, 3, 4])
        self.assertEqual(report['entries'][1]['text'], 'error: \u4e2d\u6587')
        quiet = subprocess.run(command, input=b'unrelated\n', capture_output=True)
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        self.assertEqual(json.loads(quiet.stdout)['entries'], [])


if __name__ == '__main__':
    unittest.main()
