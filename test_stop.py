#!/usr/bin/env python3
"""Cancellation tests: real POSIX child processes plus network-free fixtures.

Xcode, EAS, Gradle and macOS Terminal are NOT run by these tests.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import animemaps_build as ab
import build_control as bc
import build_summary as bs

RID = '20261003-090000-abcdef'
OTHER = '20261003-090001-123abc'


class ControlUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.directory = self.state / 'runs' / RID
        self.directory.mkdir(parents=True)
        self.messages = []

    def tearDown(self):
        self.tmp.cleanup()

    def setup_active(self):
        ctl = bc.prepare(self.directory)
        bc.write(self.directory / 'worker.json', {'run_id': RID, 'pid': os.getpid(),
                  'identity': bc.process_table()[os.getpid()]})
        bc.write(self.state / 'active.json', {'run_id': RID})
        return ctl

    def test_no_history_is_noop(self):
        with patch.object(bc.os, 'kill') as kill:
            self.assertEqual(bc.stop(self.state, emit=self.messages.append), 0)
            kill.assert_not_called()
        self.assertFalse((self.directory / 'stop-request.json').exists())

    def test_finished_noop_preserves_files(self):
        self.setup_active()
        old = self.directory / 'result.ipa'
        old.write_bytes(b'old completed artifact')
        bc.write(self.directory / 'completion.json', {'run_id': RID, 'status': 'succeeded'})
        with patch.object(bc.os, 'kill') as kill:
            self.assertEqual(bc.stop(self.state, RID, emit=self.messages.append), 0)
            kill.assert_not_called()
        self.assertEqual(old.read_bytes(), b'old completed artifact')

    def test_invalid_run_id_rejected(self):
        for rid in ('../bad', '2026', '', '/tmp/run'):
            with self.subTest(rid=rid), self.assertRaises(bc.ControlError):
                bc.directory_for(self.state, rid)

    def test_missing_explicit_run_rejected(self):
        with self.assertRaises(bc.ControlError):
            bc.stop(self.state, OTHER)

    def test_symlink_run_rejected(self):
        target = self.state / 'runs' / OTHER
        target.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(bc.ControlError):
            bc.directory_for(self.state, OTHER)

    def test_prepare_idempotent_and_private(self):
        first = bc.prepare(self.directory)
        self.assertEqual(first, bc.prepare(self.directory))
        self.assertEqual((self.directory / 'control.json').stat().st_mode & 0o777, 0o600)

    def test_bad_control_rejected(self):
        bc.write(self.directory / 'control.json', {'run_id': RID, 'token': 'bad'})
        with self.assertRaises(bc.ControlError):
            bc.prepare(self.directory)

    def test_wrong_token_ignored(self):
        self.setup_active()
        bc.write(self.directory / 'stop-request.json', {'run_id': RID, 'token': 'bad', 'force': True})
        self.assertEqual(bc.requested(self.directory), {})

    def test_wrong_run_ignored(self):
        ctl = self.setup_active()
        bc.write(self.directory / 'stop-request.json', {**ctl, 'run_id': OTHER})
        self.assertEqual(bc.requested(self.directory), {})

    def test_legacy_run_refused_without_signal(self):
        bc.write(self.directory / 'worker.json', {'run_id': RID, 'pid': os.getpid()})
        with patch.object(bc.os, 'kill') as kill, self.assertRaisesRegex(bc.ControlError, '対応'):
            bc.stop(self.state, RID)
        kill.assert_not_called()

    def test_stale_pid_refused(self):
        self.setup_active()
        record = bc.read(self.directory / 'worker.json')
        record['identity']['born'] = 'old birth time'
        bc.write(self.directory / 'worker.json', record)
        with patch.object(bc.os, 'kill') as kill, self.assertRaisesRegex(bc.ControlError, '生存'):
            bc.stop(self.state, RID)
        kill.assert_not_called()
        self.assertFalse((self.directory / 'stop-request.json').exists())

    def test_timeout_preserves_request_without_claiming_completion(self):
        self.setup_active()
        with patch.object(bc.os, 'kill') as kill:
            self.assertEqual(bc.stop(self.state, RID, timeout=0.03, emit=self.messages.append), 1)
        kill.assert_not_called()
        self.assertTrue(bc.requested(self.directory))
        self.assertFalse((self.directory / 'completion.json').exists())
        self.assertIn('まだ確認できません', '\n'.join(self.messages))

    def test_force_is_sticky(self):
        self.setup_active()
        bc.stop(self.state, RID, force=True, timeout=0.01, emit=self.messages.append)
        bc.stop(self.state, RID, force=False, timeout=0.01, emit=self.messages.append)
        self.assertTrue(bc.requested(self.directory)['force'])

    def test_concurrent_stops_do_not_downgrade_force(self):
        self.setup_active()
        threads = [threading.Thread(target=bc.stop, args=(self.state, RID), kwargs={
            'force': value, 'timeout': .01, 'emit': lambda x: None}) for value in (True, False, False)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=4)
        self.assertTrue(bc.requested(self.directory)['force'])

    def test_active_wins_over_rejected_start(self):
        self.setup_active()
        other = self.state / 'runs' / OTHER
        other.mkdir()
        bc.write(other / 'completion.json', {'run_id': OTHER, 'status': 'rejected'})
        bc.write(self.state / 'latest-start.json', {'run_id': OTHER})
        self.assertEqual(bc.choose_run(self.state), self.directory)

    def test_pending_launch_can_be_selected(self):
        bc.prepare(self.directory)
        bc.write(self.directory / 'launch.json', {'run_id': RID, 'pid': os.getpid()})
        bc.write(self.state / 'latest-start.json', {'run_id': RID})
        self.assertEqual(bc.choose_run(self.state), self.directory)

    def test_invalid_timeout(self):
        for value in (0, -1, 601, float('inf'), float('nan')):
            with self.subTest(value=value), self.assertRaises(bc.ControlError):
                bc.stop(self.state, timeout=value)

    def test_same_process_checks_uid_birth_and_zombie(self):
        p = bc.process_table()[os.getpid()]
        self.assertTrue(bc.same_process(p, p))
        self.assertFalse(bc.same_process(p, {**p, 'born': 'different'}))
        self.assertFalse(bc.same_process(p, {**p, 'uid': p['uid'] + 1}))
        self.assertFalse(bc.same_process(p, {**p, 'state': 'Z'}))

    def test_summary_shows_stopping(self):
        ctl = bc.prepare(self.directory)
        bc.write(self.directory / 'stop-request.json', ctl)
        bc.write(self.directory / 'report.json', {'run_id': RID, 'status': 'running', 'target': 'both',
            'platforms': {'ios': {'status': 'succeeded', 'file': '/saved.ipa'}, 'android': {'status': 'building'}}})
        view = bs.snapshot(self.directory)
        self.assertEqual(view['overall'], 'stopping')
        self.assertEqual(view['artifacts'], [('ios', '/saved.ipa')])
        self.assertEqual(bs.snapshot(self.directory, 'cancelled')['overall'], 'cancelled')

    def test_help_has_stop_flags(self):
        out = subprocess.check_output([sys.executable, ab.__file__, 'stop', '--help'], text=True)
        self.assertIn('--force', out)
        self.assertIn('--run-id', out)
        self.assertIn('--timeout', out)


WORKER = r'''
import json, os, sys, time
from pathlib import Path
import animemaps_build as ab
root=Path(sys.argv[1]); mode=sys.argv[2]
ab.STATE_DIR=root/'state'; ab.CONFIG_DIR=root/'config'; ab.CONFIG_PATH=ab.CONFIG_DIR/'config.json'
class Fixture(ab.Builder):
    def execute(self):
        self.output_project=root/'source'
        self.report['project']='fixture'
        self.persist()
        targets=['ios','android'] if self.args.target=='both' else [self.args.target]
        for platform in targets:
            self.progress('build',platform,'building')
            (root/(platform+'-started')).write_text('yes')
            if mode=='both-second' and platform=='ios':
                path=self.output_project/'completed.ipa';path.write_bytes(b'completed-ios')
                self.report['platforms'][platform]={'status':'succeeded','phase':'done','file':str(path)}
                self.persist();continue
            (root/'ready').write_text('yes')
            self.runner.command([sys.executable,'-u',str(root/'child.py'),str(root),mode],
                capture=(mode=='capture'),timeout=60)
            self.report['platforms'][platform]={'status':'succeeded'}
        self.report['status']='succeeded'
    def cleanup(self):
        self.progress('cleanup')
        time.sleep(0.35)
        (root/'cleanup-finished').write_text('yes')
        self.report['finished_at']=ab.now();self.persist()
ab.Builder=Fixture
args=['run','both' if mode.startswith('both') else 'ios']
if mode!='direct':args+=['--run-id','20261003-090000-abcdef']
code=ab.main(args)
raise SystemExit(code)
'''
CHILD = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
root=Path(sys.argv[1]);mode=sys.argv[2]
(root/'parent-pid').write_text(str(os.getpid()))
if mode in ('tree','stubborn','parent-exits'):
    code='import os,signal,time;from pathlib import Path;Path('+repr(str(root/'grandchild-pid'))+').write_text(str(os.getpid()));'
    if mode=='stubborn':code+='signal.signal(signal.SIGTERM,signal.SIG_IGN);'
    code+='time.sleep(60)'
    subprocess.Popen([sys.executable,'-u','-c',code],start_new_session=(mode!='tree'))
if mode=='stubborn': signal.signal(signal.SIGTERM,signal.SIG_IGN)
if mode=='parent-exits': time.sleep(1.3);sys.exit(0)
while True:
    if mode!='capture': print('fixture build is active',flush=True)
    time.sleep(.2)
'''


@unittest.skipUnless(os.name == 'posix', 'process tests require POSIX')
class StopIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / 'state'
        self.directory = self.state / 'runs' / RID
        (self.root/'source').mkdir()
        (self.root/'source/original.js').write_text('original-source')
        (self.root/'source/old.ipa').write_bytes(b'old-ipa')
        (self.root/'config').mkdir()
        (self.root/'config/secrets.env').write_text('secret=do-not-touch')
        (self.root/'worker.py').write_text(WORKER)
        (self.root/'child.py').write_text(CHILD)
        self.proc = None
        self.out = (self.root/'worker.log').open('wb')
        self.unrelated = subprocess.Popen([sys.executable,'-c','import time;time.sleep(90)'],start_new_session=True)

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill();self.proc.wait(timeout=3)
        for name in ('parent-pid', 'grandchild-pid'):
            path=self.root/name
            if path.is_file():
                try: os.kill(int(path.read_text()),signal.SIGKILL)
                except ProcessLookupError: pass
        if self.unrelated.poll() is None:
            self.unrelated.terminate();self.unrelated.wait(timeout=3)
        self.out.close()
        self.tmp.cleanup()

    def wait_file(self,path,timeout=8):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if path.is_file():return
            if self.proc and self.proc.poll() is not None:
                self.fail('worker ended unexpectedly: '+(self.root/'worker.log').read_text())
            time.sleep(.04)
        self.fail('missing '+str(path)+'\n'+(self.root/'worker.log').read_text())

    def launch(self,mode='stream',wait=True):
        env={**os.environ,'PYTHONPATH':str(Path(ab.__file__).parent)}
        self.proc=subprocess.Popen([sys.executable,str(self.root/'worker.py'),str(self.root),mode],
            stdout=self.out,stderr=subprocess.STDOUT,env=env,start_new_session=True)
        if wait:
            self.wait_file(self.root/'parent-pid')
            if mode in ('tree','stubborn','parent-exits'):
                self.wait_file(self.root/'grandchild-pid')
            time.sleep(.7)
        return self.proc

    def stopped(self,force=False,rid=None):
        messages=[]
        rc=bc.stop(self.state,rid=rid,force=force,timeout=15,emit=messages.append)
        self.assertEqual(rc,0,'\n'.join(messages)+'\n'+(self.root/'worker.log').read_text())
        self.assertEqual(self.proc.wait(timeout=4),130,(self.root/'worker.log').read_text())
        latest=bc.read(self.state/'latest.json')
        directory=self.state/'runs'/latest['run_id']
        self.assertEqual(bc.read(directory/'completion.json')['status'],'cancelled')
        self.assertEqual(bc.read(directory/'report.json')['status'],'cancelled')
        self.assertTrue((self.root/'cleanup-finished').exists())
        self.assertIsNone(self.unrelated.poll(),'unrelated process was terminated')
        self.assertEqual((self.root/'source/original.js').read_text(),'original-source')
        self.assertEqual((self.root/'source/old.ipa').read_bytes(),b'old-ipa')
        self.assertEqual((self.root/'config/secrets.env').read_text(),'secret=do-not-touch')
        self.assertTrue(bc._lock_released(self.state))
        for name in ('parent-pid','grandchild-pid'):
            path=self.root/name
            if path.exists():self.assertFalse(bc.pid_alive(int(path.read_text())),name)
        return directory

    def test_stop_streaming_command(self):
        self.launch();self.stopped()

    def test_stop_captured_silent_command(self):
        self.launch('capture');self.stopped()

    def test_stop_parent_and_child(self):
        self.launch('tree');self.stopped()

    def test_force_stubborn_detached_child(self):
        self.launch('stubborn');d=self.stopped(force=True)
        self.assertTrue(bc.requested(d)['force'])

    def test_parent_exits_but_child_must_still_be_stopped(self):
        self.launch('parent-exits');time.sleep(.85);self.stopped(force=True)

    def test_stop_direct_run_without_cli_run_id(self):
        self.launch('direct');self.stopped()

    def test_both_stops_before_second_platform(self):
        self.launch('both-first');d=self.stopped()
        self.assertFalse((self.root/'android-started').exists())
        self.assertEqual(bc.read(d/'report.json')['platforms']['android']['status'],'skipped')

    def test_completed_ios_preserved_when_android_cancelled(self):
        self.launch('both-second');d=self.stopped()
        self.assertEqual((self.root/'source/completed.ipa').read_bytes(),b'completed-ios')
        report=bc.read(d/'report.json')
        self.assertEqual(report['platforms']['ios']['status'],'succeeded')
        self.assertEqual(report['platforms']['android']['status'],'cancelled')

    def test_repeat_stop_after_cancel_is_noop(self):
        self.launch();d=self.stopped()
        before=(d/'report.json').read_bytes()
        self.assertEqual(bc.stop(self.state,emit=lambda x:None),0)
        self.assertEqual((d/'report.json').read_bytes(),before)

    def test_startup_request_before_worker_ready(self):
        self.directory.mkdir(parents=True)
        ctl=bc.prepare(self.directory)
        bc.write(self.directory/'stop-request.json',{**ctl,'force':False})
        self.launch(wait=False)
        self.assertEqual(self.proc.wait(timeout=6),130)
        self.assertFalse((self.root/'ios-started').exists())
        self.assertEqual(bc.read(self.directory/'completion.json')['status'],'cancelled')

    def test_ctrl_c_direct_worker_is_cancelled(self):
        self.launch()
        self.proc.send_signal(signal.SIGINT)
        self.assertEqual(self.proc.wait(timeout=6),130)
        self.assertEqual(bc.read(self.directory/'completion.json')['status'],'cancelled')
        self.assertIsNone(self.unrelated.poll())

    def test_force_upgrade_while_normal_stop_waits(self):
        self.launch('stubborn')
        result=[]
        t=threading.Thread(target=lambda:result.append(bc.stop(self.state,timeout=15,emit=lambda x:None)))
        t.start()
        self.wait_file(self.directory/'stop-request.json')
        time.sleep(.3)
        d=self.stopped(force=True)
        t.join(timeout=4)
        self.assertEqual(result,[0])
        self.assertTrue(bc.requested(d)['force'])

    def test_normal_stop_never_signals_unrelated_pid(self):
        self.launch()
        unrelated_pid = self.unrelated.pid
        with patch.object(bc.os, 'kill', wraps=bc.os.kill) as kill:
            self.assertEqual(bc.stop(self.state, timeout=10, emit=lambda x: None), 0)
            self.assertTrue(all(call.args[0] != unrelated_pid for call in kill.call_args_list))
        self.assertEqual(self.proc.wait(timeout=3),130)
        self.assertIsNone(self.unrelated.poll())

    def test_force_external_escalation_kills_unresponsive_worker_and_child(self):
        directory = self.state / 'runs' / RID
        directory.mkdir(parents=True, exist_ok=True)
        bc.prepare(directory)
        helper = r"""
import fcntl, os, signal, subprocess, sys, time
from pathlib import Path
state=Path(sys.argv[1]); root=Path(sys.argv[2])
lock=(state/'build.lock').open('a+')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
signal.signal(signal.SIGTERM,signal.SIG_IGN)
code='import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(90)'
child=subprocess.Popen([sys.executable,'-c',code],start_new_session=True)
(root/'hard-child-pid').write_text(str(child.pid))
(root/'hard-ready').write_text('yes')
time.sleep(90)
"""
        worker = subprocess.Popen([sys.executable, '-c', helper, str(self.state), str(self.root)],
                                  start_new_session=True)
        try:
            self.wait_file(self.root/'hard-ready')
            identity = bc.process_table()[worker.pid]
            bc.write(directory/'worker.json', {'run_id': RID, 'pid': worker.pid, 'identity': identity})
            bc.write(directory/'launch.json', {'run_id': RID, 'pid': worker.pid, 'identity': identity,
                                               'target': 'both', 'started_at': bc.timestamp()})
            bc.write(directory/'report.json', {'run_id': RID, 'status': 'running', 'target': 'both',
                     'platforms': {'ios': {'status': 'succeeded', 'file': str(self.root/'source/old.ipa')},
                                   'android': {'status': 'building'}}})
            bc.write(self.state/'active.json', {'run_id': RID})
            bc.write(self.state/'latest.json', {'run_id': RID})
            messages=[]
            self.assertEqual(bc.stop(self.state, RID, force=True, timeout=12, emit=messages.append), 0,
                             '\n'.join(messages))
            worker.wait(timeout=4)
            child_pid=int((self.root/'hard-child-pid').read_text())
            self.assertFalse(bc.pid_alive(worker.pid))
            self.assertFalse(bc.pid_alive(child_pid))
            self.assertIsNone(self.unrelated.poll())
            completion=bc.read(directory/'completion.json')
            self.assertEqual(completion['status'],'cancelled')
            self.assertTrue(completion['forced'])
            report=bc.read(directory/'report.json')
            self.assertEqual(report['status'],'cancelled')
            self.assertEqual(report['platforms']['ios']['status'],'succeeded')
            self.assertEqual(report['platforms']['android']['status'],'cancelled')
            result=bc.read(directory/'stop-result.json')
            self.assertEqual(result['mode'],'external_force')
            self.assertFalse(result['remaining_pids'])
            self.assertIn('[強制停止]', '\n'.join(messages))
        finally:
            if worker.poll() is None:
                worker.kill(); worker.wait(timeout=3)
            if (self.root/'hard-child-pid').is_file():
                try: os.kill(int((self.root/'hard-child-pid').read_text()), signal.SIGKILL)
                except ProcessLookupError: pass


    def test_normal_stop_auto_escalates_unresponsive_worker_and_child(self):
        directory = self.state / 'runs' / RID
        directory.mkdir(parents=True, exist_ok=True)
        bc.prepare(directory)
        helper = r"""
import fcntl, os, signal, subprocess, sys, time
from pathlib import Path
state=Path(sys.argv[1]); root=Path(sys.argv[2])
lock=(state/'build.lock').open('a+')
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
signal.signal(signal.SIGTERM,signal.SIG_IGN)
code='import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(90)'
child=subprocess.Popen([sys.executable,'-c',code],start_new_session=True)
(root/'normal-hard-child-pid').write_text(str(child.pid))
(root/'normal-hard-ready').write_text('yes')
time.sleep(90)
"""
        worker = subprocess.Popen([sys.executable, '-c', helper, str(self.state), str(self.root)],
                                  start_new_session=True)
        try:
            self.wait_file(self.root/'normal-hard-ready')
            identity = bc.process_table()[worker.pid]
            child_pid = int((self.root/'normal-hard-child-pid').read_text())
            child_identity = bc.process_table()[child_pid]
            bc.write(directory/'worker.json', {'run_id': RID, 'pid': worker.pid, 'identity': identity})
            bc.write(directory/'launch.json', {'run_id': RID, 'pid': worker.pid, 'identity': identity,
                                               'target': 'both', 'started_at': bc.timestamp()})
            bc.write(directory/'children-fixture.json', {'run_id': RID, 'root_pid': child_pid,
                     'processes': [child_identity], 'updated_at': bc.timestamp()})
            bc.write(directory/'report.json', {'run_id': RID, 'status': 'running', 'target': 'both',
                     'platforms': {'ios': {'status': 'building'}, 'android': {'status': 'pending'}}})
            bc.write(self.state/'active.json', {'run_id': RID})
            bc.write(self.state/'latest.json', {'run_id': RID})
            messages=[]
            self.assertEqual(bc.stop(self.state, RID, force=False, timeout=8, emit=messages.append), 0,
                             '\n'.join(messages))
            worker.wait(timeout=4)
            self.assertFalse(bc.pid_alive(worker.pid))
            self.assertFalse(bc.pid_alive(child_pid))
            self.assertIsNone(self.unrelated.poll())
            self.assertEqual(bc.read(directory/'completion.json')['status'], 'cancelled')
            self.assertIn('[強制停止]', '\n'.join(messages))
        finally:
            if worker.poll() is None:
                worker.kill(); worker.wait(timeout=3)
            if (self.root/'normal-hard-child-pid').is_file():
                try: os.kill(int((self.root/'normal-hard-child-pid').read_text()), signal.SIGKILL)
                except ProcessLookupError: pass

    def test_finished_run_with_lingering_recorded_child_is_cleaned(self):
        directory = self.state / 'runs' / RID
        directory.mkdir(parents=True, exist_ok=True)
        bc.prepare(directory)
        child = subprocess.Popen([sys.executable, '-c',
            'import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(90)'],
            start_new_session=True)
        try:
            identity = bc.process_table()[child.pid]
            bc.write(directory/'children-lingering.json', {'run_id': RID, 'root_pid': child.pid,
                     'processes': [identity], 'updated_at': bc.timestamp()})
            bc.write(directory/'completion.json', {'run_id': RID, 'status': 'cancelled',
                     'exit_code': 130, 'finished_at': bc.timestamp()})
            bc.write(directory/'report.json', {'run_id': RID, 'status': 'cancelled', 'target': 'ios',
                     'platforms': {'ios': {'status': 'cancelled'}}})
            bc.write(self.state/'latest.json', {'run_id': RID})
            messages=[]
            self.assertEqual(bc.stop(self.state, emit=messages.append, timeout=8), 0, '\n'.join(messages))
            child.wait(timeout=4)
            self.assertFalse(bc.pid_alive(child.pid))
            self.assertIsNone(self.unrelated.poll())
            self.assertIn('記録済みのビルド子プロセス', '\n'.join(messages))
        finally:
            if child.poll() is None:
                child.kill(); child.wait(timeout=3)

    def test_force_external_refuses_pid_reuse_identity(self):
        directory = self.state / 'runs' / RID
        directory.mkdir(parents=True, exist_ok=True)
        bc.prepare(directory)
        proc = subprocess.Popen([sys.executable,'-c','import time;time.sleep(90)'], start_new_session=True)
        try:
            identity = bc.process_table()[proc.pid]
            bc.write(directory/'worker.json', {'run_id': RID, 'pid': proc.pid,
                     'identity': {**identity, 'born': 'stale launch time'}})
            bc.write(directory/'launch.json', {'run_id': RID, 'pid': proc.pid,
                     'identity': {**identity, 'born': 'stale launch time'}, 'target': 'ios'})
            bc.write(self.state/'active.json', {'run_id': RID})
            self.assertEqual(bc.stop(self.state, RID, force=True, timeout=2, emit=lambda x: None), 0)
            self.assertIsNone(proc.poll(), 'stale identity must never be signalled')
            self.assertEqual(bc.read(directory/'completion.json')['status'],'cancelled')
        finally:
            proc.terminate(); proc.wait(timeout=3)

    def test_restart_after_cancel(self):
        self.launch();self.stopped()
        # A new unique run must not inherit the old stop request.
        (self.root/'worker.py').write_text(WORKER.replace(RID,OTHER))
        (self.root/'parent-pid').unlink()
        (self.root/'ready').unlink()
        self.launch()
        self.assertEqual(bc.choose_run(self.state).name,OTHER)
        self.stopped()

    def test_requested_run_stays_fixed_if_latest_changes(self):
        self.launch()
        other=self.state/'runs'/OTHER;other.mkdir()
        bc.prepare(other)
        bc.write(self.state/'latest-start.json',{'run_id':OTHER})
        self.stopped(rid=RID)
        self.assertFalse((other/'stop-request.json').exists())


class RunnerUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.runner=ab.Runner(Path(self.tmp.name)/RID)
    def tearDown(self):
        self.runner.close_control();self.runner.log.close();self.tmp.cleanup()

    def test_cancelled_blocks_new_commands(self):
        self.runner.cancelled=True
        with patch.object(ab.subprocess,'Popen') as spawn,self.assertRaises(ab.Cancelled):
            self.runner.command(['do-not-run'])
        spawn.assert_not_called()

    def test_cleanup_commands_allowed(self):
        self.runner.cancelled=True;self.runner.cleaning=True
        out,rc=self.runner.command([sys.executable,'-c','print("cleanup")'],capture=True)
        self.assertEqual(rc,0);self.assertEqual(out.strip(),b'cleanup')

    def test_spawn_deferred_cancel(self):
        self.runner.spawning=True
        self.runner.interrupt(signal.SIGTERM,None)
        self.assertTrue(self.runner.cancelled)
        with self.assertRaises(ab.Cancelled):self.runner.check_cancelled()

    def test_repeated_signal_not_reentrant(self):
        self.runner.cancelled=True
        self.runner.interrupt(signal.SIGTERM,None)

    def test_timeout_becomes_command_error(self):
        with self.assertRaises(ab.CommandError),contextlib.redirect_stdout(io.StringIO()):
            self.runner.command([sys.executable,'-c','import time;time.sleep(5)'],capture=True,timeout=.15)

    def test_closed_stdout_wait_is_bounded(self):
        with self.assertRaises(ab.CommandError),contextlib.redirect_stdout(io.StringIO()):
            self.runner.command([sys.executable,'-c','import os,time;os.close(1);os.close(2);time.sleep(5)'],timeout=.2)


if __name__=='__main__':
    unittest.main(verbosity=2)
