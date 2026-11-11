#!/usr/bin/env python3
"""Network-free log viewer tests. macOS Apple Events are mocked, not executed."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import animemaps_build as ab
import log_window as lw

RID = '20261002-153000-aabbcc'
TOKEN = 'a' * 32


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runs = self.root / 'runs'
        self.directory = self.runs / RID
        self.directory.mkdir(parents=True)
        self.state_patch = patch.object(lw, 'RUNS_DIR', self.runs)
        self.state_patch.start()

    def tearDown(self):
        self.state_patch.stop()
        self.tmp.cleanup()

    def complete(self, result='succeeded', rid=RID):
        lw.write_json(self.directory / 'completion.json', {'run_id': rid, 'status': result})
        lw.write_json(self.directory / 'report.json', {'status': result, 'platforms': {
            'ios': {'status': result, 'file': '/output/AnimeMaps.ipa'},
            'android': {'status': result, 'file': '/output/AnimeMaps.aab'}
        }})

    def authorize(self):
        self.complete()
        metadata, viewer = lw.window_paths(self.directory, TOKEN)
        lw.write_json(metadata, {'run_id': RID, 'token': TOKEN, 'window_id': 123,
                                'title': 'unique title', 'tty': '/dev/ttys002'})
        lw.write_json(viewer, {'run_id': RID, 'token': TOKEN, 'status': 'succeeded', 'auto_close': True})

    def test_path_traversal_rejected(self):
        with self.assertRaises(ValueError):
            lw.checked_run_dir(self.runs.parent)

    def test_run_id_rejected(self):
        d = self.runs / 'bad-name'
        d.mkdir()
        with self.assertRaises(ValueError):
            lw.checked_run_dir(d)

    def test_token_rejected(self):
        with self.assertRaises(ValueError):
            lw.window_paths(self.directory, '../file')

    def test_new_window_metadata_stored_private(self):
        result = SimpleNamespace(returncode=0, stdout='123\n/dev/ttys002\n', stderr='')
        with patch.object(lw.sys, 'platform', 'darwin'), patch.object(lw.subprocess, 'run', return_value=result) as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(lw.open_window(self.directory))
        saved = list(self.directory.glob('log-window-*.json'))
        self.assertEqual(len(saved), 1)
        data = lw.read_json(saved[0])
        self.assertEqual(data['window_id'], 123)
        self.assertEqual(data['tty'], '/dev/ttys002')
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ['/usr/bin/osascript', '-'])
        self.assertEqual(run.call_args.kwargs['input'], lw.OPEN_SCRIPT)
        self.assertNotIn('--local', args[2])
        self.assertNotIn('EXPO_TOKEN', args[2])

    def test_shell_quotes_paths_with_spaces(self):
        d = Path('/tmp/path with space/$(touch evil)/' + RID)
        command = lw.viewer_shell_command(d, TOKEN, True)
        args = shlex.split(command)
        self.assertEqual(args[args.index('--run-dir') + 1], str(d))
        self.assertIn('--auto-close', args)
        self.assertFalse(command.startswith('exec '))

    def test_permission_denied_is_not_build_failure(self):
        result = SimpleNamespace(returncode=1, stdout='', stderr='Not authorized (-1743)')
        out = io.StringIO()
        with patch.object(lw.sys, 'platform', 'darwin'), patch.object(lw.subprocess, 'run', return_value=result), contextlib.redirect_stdout(out):
            self.assertFalse(lw.open_window(self.directory))
        self.assertIn('ビルド本体は継続', out.getvalue())

    def test_window_timeout_has_safe_fallback(self):
        with patch.object(lw.sys, 'platform', 'darwin'), patch.object(lw.subprocess, 'run', side_effect=subprocess.TimeoutExpired('osascript', 30)), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lw.open_window(self.directory))

    def test_invalid_window_identity_is_not_saved(self):
        result = SimpleNamespace(returncode=0, stdout='bad\ndata', stderr='')
        with patch.object(lw.sys, 'platform', 'darwin'), patch.object(lw.subprocess, 'run', return_value=result), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lw.open_window(self.directory))
        self.assertFalse(list(self.directory.glob('log-window-*.json')))

    def test_non_mac_falls_back_without_apple_events(self):
        with patch.object(lw.sys, 'platform', 'linux'), patch.object(lw.subprocess, 'run') as run, contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(lw.open_window(self.directory))
        run.assert_not_called()

    def test_success_streams_then_schedules_close(self):
        self.complete()
        (self.directory / 'run.log').write_text('ログ開始\nBuild successful\n')
        out = io.StringIO()
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(out):
            self.assertEqual(lw.watch(self.directory, TOKEN), 0)
        closer.assert_called_once_with(self.directory, TOKEN)
        self.assertIn('ログ開始', out.getvalue())
        self.assertIn('/output/AnimeMaps.aab', out.getvalue())
        self.assertTrue((self.directory / 'run.log').exists())

    def test_failure_keeps_window_and_logs(self):
        self.complete('failed')
        (self.directory / 'run.log').write_text('失敗: Kotlin compiler\n')
        out = io.StringIO()
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(out):
            self.assertEqual(lw.watch(self.directory, TOKEN), 1)
        closer.assert_not_called()
        self.assertIn('自動で閉じません', out.getvalue())
        self.assertTrue((self.directory / 'run.log').exists())

    def test_cancelled_keeps_window(self):
        self.complete('cancelled')
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lw.watch(self.directory, TOKEN), 1)
        closer.assert_not_called()

    def test_check_does_not_auto_close(self):
        self.complete('checks_passed')
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lw.watch(self.directory, TOKEN), 0)
        closer.assert_not_called()

    def test_interrupt_viewer_never_signals_build(self):
        with patch.object(lw, 'run_result', side_effect=KeyboardInterrupt), patch.object(lw, 'launch_closer') as closer, patch.object(lw.os, 'kill') as kill, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lw.watch(self.directory, TOKEN), 0)
        closer.assert_not_called()
        kill.assert_not_called()

    def test_explicit_no_auto_close(self):
        self.complete()
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(lw.watch(self.directory, TOKEN, auto_close=False), 0)
        closer.assert_not_called()

    def test_waits_for_final_completion_not_ios_success(self):
        lw.write_json(self.directory / 'worker.json', {'run_id': RID, 'pid': os.getpid()})
        lw.write_json(self.directory / 'report.json', {'status': 'running', 'platforms': {
            'ios': {'status': 'succeeded'}, 'android': {'status': 'building'}}})
        self.assertIsNone(lw.run_result(self.directory))
        lw.write_json(self.directory / 'report.json', {'status': 'succeeded', 'finished_at': 'now'})
        self.assertIsNone(lw.run_result(self.directory))
        self.complete()
        self.assertEqual(lw.run_result(self.directory), 'succeeded')

    def test_ignores_other_run_and_latest(self):
        self.complete('succeeded', '20261002-111111-123456')
        lw.write_json(self.root / 'latest.json', {'status': 'succeeded', 'run_id': 'another'})
        self.assertIsNone(lw.run_result(self.directory))

    def test_old_finished_report_supported(self):
        lw.write_json(self.directory / 'report.json', {'status': 'succeeded', 'finished_at': 'now'})
        self.assertEqual(lw.run_result(self.directory), 'succeeded')

    def test_worker_preferred_over_caffeinate_pid(self):
        lw.write_json(self.directory / 'launch.json', {'run_id': RID, 'pid': 44})
        lw.write_json(self.directory / 'worker.json', {'run_id': RID, 'pid': 45})
        self.assertEqual(lw.running_pid(self.directory), 45)

    def test_live_log_and_utf8_chunks(self):
        lw.write_json(self.directory / 'worker.json', {'run_id': RID, 'pid': os.getpid()})
        (self.directory / 'run.log').write_bytes(b'')
        def writer():
            time.sleep(0.025)
            with (self.directory / 'run.log').open('ab', buffering=0) as f:
                raw = '日本語ログ\n'.encode()
                f.write(raw[:2])
                time.sleep(0.025)
                f.write(raw[2:])
            self.complete()
        worker = threading.Thread(target=writer)
        worker.start()
        out = io.StringIO()
        with patch.object(lw, 'launch_closer') as closer, contextlib.redirect_stdout(out):
            self.assertEqual(lw.watch(self.directory, TOKEN, poll=0.005), 0)
        worker.join()
        self.assertIn('日本語ログ', out.getvalue())
        closer.assert_called_once()

    def test_closer_only_runs_on_success_and_matching_token(self):
        self.authorize()
        self.assertTrue(lw.should_close(self.directory, TOKEN))
        self.complete('failed')
        self.assertFalse(lw.should_close(self.directory, TOKEN))

    def test_closer_waits_for_idle(self):
        self.authorize()
        with patch.object(lw.time, 'sleep'), patch.object(lw, 'close_once', side_effect=['busy', 'closed']) as close:
            self.assertEqual(lw.close_when_idle(self.directory, TOKEN), 0)
        self.assertEqual(close.call_count, 2)

    def test_closer_never_retries_unowned_window(self):
        self.authorize()
        with patch.object(lw.time, 'sleep'), patch.object(lw, 'close_once', return_value='not-owned') as close:
            self.assertEqual(lw.close_when_idle(self.directory, TOKEN), 1)
        self.assertEqual(close.call_count, 1)

    def test_closer_does_not_touch_failed_build_window(self):
        self.authorize()
        self.complete('failed')
        with patch.object(lw.time, 'sleep'), patch.object(lw, 'close_once') as close:
            self.assertEqual(lw.close_when_idle(self.directory, TOKEN), 1)
        close.assert_not_called()

    def test_closed_manually_is_safe(self):
        self.authorize()
        with patch.object(lw.time, 'sleep'), patch.object(lw, 'close_once', return_value='gone'):
            self.assertEqual(lw.close_when_idle(self.directory, TOKEN), 0)

    def test_close_apple_script_contains_all_identity_guards(self):
        for required in ('wantedID', 'wantedTitle', 'wantedTTY', 'count of tabs', 'busy of candidateTab'):
            self.assertIn(required, lw.CLOSE_SCRIPT)
        self.assertNotIn('front window', lw.CLOSE_SCRIPT)
        self.assertNotIn('quit', lw.CLOSE_SCRIPT)
        self.assertIn('previousIDs', lw.OPEN_SCRIPT)

    def test_close_helper_is_independent_and_read_only(self):
        with patch.object(lw.subprocess, 'Popen') as popen:
            lw.launch_closer(self.directory, TOKEN)
        call = popen.call_args
        self.assertTrue(call.kwargs['start_new_session'])
        self.assertEqual(call.kwargs['stdin'], subprocess.DEVNULL)
        self.assertIn('close', call.args[0])
        self.assertNotIn('build', call.args[0])

    def test_pid_validation(self):
        self.assertFalse(lw.pid_alive(None))
        self.assertFalse(lw.pid_alive(-1))
        self.assertTrue(lw.pid_alive(os.getpid()))

    def test_invalid_completion_status_not_final(self):
        self.complete('running')
        self.assertIsNone(lw.run_result(self.directory))


class StartCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = [patch.object(ab, 'CONFIG_DIR', self.root / 'config'),
                        patch.object(ab, 'CONFIG_PATH', self.root / 'config/config.json'),
                        patch.object(ab, 'STATE_DIR', self.root / 'state'),
                        patch.object(ab, 'run_id', return_value=RID),
                        patch.object(ab.sys, 'platform', 'darwin')]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def call_start(self, args):
        with patch.object(ab.subprocess, 'Popen', return_value=SimpleNamespace(pid=333)) as process, patch.object(ab.log_window, 'open_window', return_value=True) as window, patch.object(ab.build_summary, 'watch', return_value=0), contextlib.redirect_stdout(io.StringIO()):
            rc = ab.main(['start'] + args)
        return rc, process, window

    def test_start_opens_window_and_preserves_flags(self):
        rc, process, window = self.call_start(['both', '--no-update', '--project', 'animemaps-mobile-0.96.2v2'])
        self.assertEqual(rc, 0)
        window.assert_called_once_with(ab.STATE_DIR / 'runs' / RID)
        command = process.call_args.args[0]
        for item in ('--no-update', '--project', 'both', RID): self.assertIn(item, command)
        self.assertTrue(process.call_args.kwargs['start_new_session'])

    def test_start_no_log_window_flag(self):
        rc, process, window = self.call_start(['ios', '--no-log-window'])
        self.assertEqual(rc, 0)
        window.assert_not_called()
        process.assert_called_once()

    def test_config_disables_window_without_affecting_build(self):
        ab.write_json(ab.CONFIG_PATH, {'open_log_window': False})
        rc, process, window = self.call_start(['android'])
        window.assert_not_called()
        self.assertEqual(rc, 0)
        process.assert_called_once()

    def test_launch_record_stored_for_this_run(self):
        self.call_start(['both'])
        record = ab.load_json(ab.STATE_DIR / 'runs' / RID / 'launch.json')
        self.assertEqual(record['pid'], 333)
        self.assertEqual(record['run_id'], RID)

    def test_config_without_new_key_defaults_to_automatic_window(self):
        ab.write_json(ab.CONFIG_PATH, {'repo': '/unchanged'})
        rc, process, window = self.call_start(['ios'])
        window.assert_called_once()

    def test_reopen_specific_run_avoids_latest(self):
        with patch.object(ab.log_window, 'open_window', return_value=True) as window:
            self.assertEqual(ab.main(['log-window', '--run-id', RID]), 0)
        window.assert_called_once_with(ab.STATE_DIR / 'runs' / RID)

    def test_invalid_reopen_id_rejected(self):
        with self.assertRaises(ab.BuildError):
            ab.main(['log-window', '--run-id', '../latest'])



class CompletionMarkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = [patch.object(ab, 'CONFIG_DIR', self.root / 'config'),
                        patch.object(ab, 'CONFIG_PATH', self.root / 'config/config.json'),
                        patch.object(ab, 'STATE_DIR', self.root / 'state'),
                        patch.object(ab.sys, 'platform', 'linux'),
                        patch.object(ab.signal, 'signal')]
        for p in self.patches: p.start()
        self.directory = ab.STATE_DIR / 'runs' / RID

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def fake_builder(self, args, cfg, runner):
        obj = SimpleNamespace(report={'status': 'running', 'platforms': {}}, runner=runner)
        def execute():
            obj.report['status'] = 'succeeded'
            runner.say('BOTH ARTIFACTS SAVED')
        def cleanup():
            self.assertFalse((self.directory / 'completion.json').exists())
            runner.say('CLEANUP COMPLETE')
            obj.report['finished_at'] = 'now'
        obj.execute = execute
        obj.cleanup = cleanup
        self.obj = obj
        return obj

    def test_final_marker_created_after_cleanup(self):
        with patch.object(ab, 'Builder', side_effect=self.fake_builder), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ab.main(['run', 'both', '--run-id', RID]), 0)
        done = ab.load_json(self.directory / 'completion.json')
        self.assertEqual(done['status'], 'succeeded')
        self.assertEqual(done['exit_code'], 0)
        self.assertIn('CLEANUP COMPLETE', (self.directory / 'run.log').read_text())

    def test_error_marker_failure(self):
        def create(args, cfg, runner):
            obj = self.fake_builder(args, cfg, runner)
            def fail():
                raise ab.BuildError('mock failure')
            obj.execute = fail
            return obj
        with patch.object(ab, 'Builder', side_effect=create), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ab.main(['run', 'both', '--run-id', RID]), 1)
        self.assertEqual(ab.load_json(self.directory / 'completion.json')['status'], 'failed')

    def test_cleanup_error_never_closes_as_success(self):
        def create(args, cfg, runner):
            obj = self.fake_builder(args, cfg, runner)
            def fail():
                raise OSError('cleanup failure')
            obj.cleanup = fail
            return obj
        with patch.object(ab, 'Builder', side_effect=create), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(OSError):
            ab.main(['run', 'both', '--run-id', RID])
        self.assertEqual(ab.load_json(self.directory / 'completion.json')['status'], 'failed')

    def test_duplicate_start_is_recorded_separately(self):
        ab.ensure_private(ab.STATE_DIR)
        with (ab.STATE_DIR / 'build.lock').open('a+') as held:
            ab.fcntl.flock(held, ab.fcntl.LOCK_EX | ab.fcntl.LOCK_NB)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(ab.main(['run', 'ios', '--run-id', RID]), 2)
        self.assertEqual(ab.load_json(self.directory / 'completion.json')['status'], 'rejected')


if __name__ == '__main__':
    unittest.main(verbosity=2)
