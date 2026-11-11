#!/usr/bin/env python3
"""Read-only foreground summary and integration tests; no Apple/EAS calls."""
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import signal
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import animemaps_build as ab
import build_summary as bs
import log_window as lw
import test_automation as fixtures

RID='20261002-160000-abc123'

class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.runs=self.root/'runs'
        self.d=self.runs/RID
        self.d.mkdir(parents=True)
        self.patch=patch.object(lw,'RUNS_DIR',self.runs)
        self.patch.start()
        self.put('launch.json',{'run_id':RID,'target':'both','pid':4567,'started_at':'2026-10-02T16:00:00+09:00'})
        self.put('worker.json',{'run_id':RID,'pid':4568})

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def put(self,name,obj):
        lw.write_json(self.d/name,obj)

    def report(self,ps=None,**kw):
        d={'run_id':RID,'target':'both','status':'running','phase':'preparing','platforms':ps or {}}
        d.update(kw); self.put('report.json',d)

    def done(self,result='succeeded'):
        self.put('completion.json',{'run_id':RID,'status':result})

    def test_startup_shows_waiting_not_running_twice(self):
        v=bs.snapshot(self.d)
        self.assertEqual(v['platforms'],{'ios':'waiting','android':'waiting'})

    def test_only_ios_running_android_waiting(self):
        self.report({'ios':{'status':'building','phase':'build'},'android':{'status':'checks_passed','phase':'ready'}})
        v=bs.snapshot(self.d)
        self.assertEqual(v['platforms']['ios'],'running [EAS local build]')
        self.assertEqual(v['platforms']['android'],'waiting (ready) [ready]')

    def test_android_running_ios_succeeded(self):
        self.report({'ios':{'status':'succeeded'},'android':{'status':'building'}})
        v=bs.snapshot(self.d)
        self.assertEqual(v['platforms']['ios'],'succeeded')
        self.assertEqual(v['platforms']['android'],'running')

    def test_ios_only_android_not_selected(self):
        self.report({'ios':{'status':'building'}},target='ios')
        self.assertEqual(bs.snapshot(self.d)['platforms']['android'],'not selected')

    def test_android_only_ios_not_selected(self):
        self.report({'android':{'status':'checking'}},target='android')
        self.assertEqual(bs.snapshot(self.d)['platforms']['ios'],'not selected')

    def test_validating_is_not_success(self):
        self.report({'ios':{'status':'validating'}})
        self.assertEqual(bs.snapshot(self.d)['platforms']['ios'],'verifying')

    def test_saving_is_not_success(self):
        self.report({'ios':{'status':'saving'}})
        self.assertEqual(bs.snapshot(self.d)['platforms']['ios'],'saving')

    def test_check_mode_never_claims_built(self):
        self.report({'ios':{'status':'checks_passed'}},target='ios',action='check')
        self.assertEqual(bs.snapshot(self.d,'checks_passed')['platforms']['ios'],'checked (not built)')

    def test_failed_ios_skips_android(self):
        self.report({'ios':{'status':'building'},'android':{'status':'checks_passed'}})
        v=bs.snapshot(self.d,'failed')
        self.assertEqual(v['platforms'],{'ios':'failed','android':'skipped'})

    def test_android_failed_keeps_completed_ios(self):
        self.report({'ios':{'status':'succeeded','file':'/tmp/AnimeMaps.ipa'},'android':{'status':'building'}})
        v=bs.snapshot(self.d,'failed')
        self.assertEqual(v['platforms'],{'ios':'succeeded','android':'failed'})
        self.assertEqual(v['artifacts'],[('ios','/tmp/AnimeMaps.ipa')])

    def test_shared_setup_failure_does_not_blame_both_builds(self):
        self.report({'ios':{'status':'pending'},'android':{'status':'pending'}})
        self.assertEqual(bs.snapshot(self.d,'failed')['platforms'],{'ios':'skipped','android':'skipped'})

    def test_cancelled_marks_active_only(self):
        self.report({'ios':{'status':'checking'},'android':{'status':'pending'}})
        self.assertEqual(bs.snapshot(self.d,'cancelled')['platforms'],{'ios':'cancelled','android':'skipped'})

    def test_rejected_run_never_follows_other_run(self):
        self.put('latest.json',{'run_id':'another-run','status':'succeeded'})
        self.done('rejected')
        out=io.StringIO()
        self.assertEqual(bs.watch(self.d,stream=out),2)
        self.assertIn('Overall: rejected',out.getvalue())

    def test_terminal_marker_required_even_if_report_success(self):
        self.report({'ios':{'status':'succeeded'},'android':{'status':'succeeded'}},status='succeeded',phase='cleanup')
        self.assertIsNone(lw.run_result(self.d))
        self.assertEqual(bs.snapshot(self.d)['overall'],'finishing')
        def finish(_): self.done()
        out=io.StringIO()
        with patch.object(lw,'pid_alive',return_value=True),patch.object(bs.time,'sleep',side_effect=finish):
            self.assertEqual(bs.watch(self.d,stream=out),0)
        self.assertIn('Overall: finishing',out.getvalue()); self.assertIn('Overall: succeeded',out.getvalue())

    def test_no_invented_platform_success_for_bad_report(self):
        self.report()
        self.assertEqual(bs.snapshot(self.d,'succeeded')['platforms']['ios'],'unknown')

    def test_completion_for_other_run_is_ignored(self):
        self.put('completion.json',{'run_id':'wrong-run','status':'succeeded'})
        self.assertIsNone(lw.run_result(self.d))

    def test_report_for_other_run_is_ignored(self):
        self.report({'ios':{'status':'succeeded'}},run_id='wrong-run')
        self.assertEqual(bs.snapshot(self.d)['platforms']['ios'],'waiting')

    def test_dead_worker_fails_not_hangs(self):
        self.report({'ios':{'status':'building'},'android':{'status':'pending'}})
        out=io.StringIO()
        with patch.object(lw,'pid_alive',return_value=False):
            self.assertEqual(bs.watch(self.d,stream=out,dead_grace=0),1)
        self.assertIn('Overall: failed',out.getvalue())
        self.assertFalse((self.d/'completion.json').exists())

    def test_absent_worker_times_out(self):
        (self.d/'worker.json').unlink(); (self.d/'launch.json').unlink()
        with patch.object(bs.time,'sleep'),patch.object(bs.time,'monotonic',side_effect=[0,40]):
            self.assertEqual(bs.watch(self.d,stream=io.StringIO(),startup_timeout=30),1)

    def test_ctrl_c_only_detaches_and_preserves_signals(self):
        before={sig:signal.getsignal(sig) for sig in (signal.SIGINT,signal.SIGHUP,signal.SIGTERM)}
        out=io.StringIO()
        with patch.object(lw,'run_result',side_effect=KeyboardInterrupt),patch.object(os,'kill') as kill,patch.object(os,'killpg') as killpg:
            self.assertEqual(bs.watch(self.d,stream=out),0)
            kill.assert_not_called(); killpg.assert_not_called()
        self.assertIn('要約表示を終了',out.getvalue())
        self.assertEqual(before,{sig:signal.getsignal(sig) for sig in before})
        self.assertFalse((self.d/'completion.json').exists())

    def test_hup_handler_detaches_only(self):
        def disconnect(_): signal.getsignal(signal.SIGHUP)(signal.SIGHUP,None)
        with patch.object(lw,'pid_alive',return_value=True),patch.object(bs.time,'sleep',side_effect=disconnect),patch.object(os,'kill') as kill:
            self.assertEqual(bs.watch(self.d,stream=io.StringIO()),0); kill.assert_not_called()

    def test_broken_output_does_not_stop_worker(self):
        class Broken(io.StringIO):
            def write(self,*args): raise BrokenPipeError()
        self.done()
        with patch.object(os,'kill') as kill,patch.object(os,'killpg') as killpg:
            self.assertEqual(bs.watch(self.d,stream=Broken()),0)
            kill.assert_not_called(); killpg.assert_not_called()

    def test_failure_and_secrets_not_reprinted(self):
        self.report({'ios':{'status':'failed'}},error='EXPO_TOKEN=do-not-print-secret',environment={'PASSWORD':'also-secret'})
        self.done('failed'); out=io.StringIO()
        self.assertEqual(bs.watch(self.d,stream=out),1)
        self.assertNotIn('do-not-print-secret',out.getvalue()); self.assertNotIn('also-secret',out.getvalue())

    def test_ansi_in_project_path_sanitized(self):
        self.report({'ios':{'status':'succeeded','file':'/tmp/\x1b[31mevil\nfile.ipa'}},project='demo\x1b[2J\r\n')
        self.done(); out=io.StringIO(); bs.watch(self.d,stream=out)
        self.assertNotIn('\x1b',out.getvalue()); self.assertNotIn('\r',out.getvalue())

    def test_invalid_run_path_rejected(self):
        with self.assertRaises(ValueError): bs.watch(self.root,stream=io.StringIO())

    def test_redirected_stream_only_emits_changes(self):
        v=bs.snapshot(self.d); out=io.StringIO(); r=bs.Renderer(out,tty=False)
        r.render(v,'00:00:00'); initial=out.getvalue(); r.render(v,'00:00:01')
        self.assertEqual(out.getvalue(),initial)
        v['platforms']['ios']='running'; r.render(v,'00:00:02')
        self.assertIn('iOS build situation: running',out.getvalue())

    def test_tty_redraw_does_not_clear_entire_screen(self):
        v=bs.snapshot(self.d); out=io.StringIO(); r=bs.Renderer(out,tty=True)
        r.render(v,'00:00:01'); r.render(v,'00:00:02')
        self.assertIn('\x1b[7A',out.getvalue()); self.assertNotIn('\x1b[2J',out.getvalue())
        self.assertNotIn('\x1b[?1049',out.getvalue())

    def test_resize_avoids_cursor_up_through_rewrapped_lines(self):
        out=io.StringIO(); r=bs.Renderer(out,tty=True); v=bs.snapshot(self.d)
        with patch.object(bs.shutil,'get_terminal_size',side_effect=[os.terminal_size((100,24)),os.terminal_size((45,24))]):
            r.render(v,'00:00:01'); r.render(v,'00:00:02')
        self.assertNotIn('\x1b[7A',out.getvalue())

    def test_clip_accounts_for_japanese_columns(self):
        self.assertEqual(bs.clip('日本語abc',9),'日本語abc')
        self.assertEqual(bs.clip('日本語abc',8),'日本...')

    def test_elapsed_timezone_and_invalid_values(self):
        current=dt.datetime(2026,10,2,7,1,5,tzinfo=dt.timezone.utc)
        self.assertEqual(bs.elapsed('2026-10-02T16:00:00+09:00',current),'00:01:05')
        self.assertEqual(bs.elapsed('invalid'),'--:--:--')
        self.assertEqual(bs.elapsed(None),'--:--:--')

    def test_progression_follows_one_run_and_keeps_final_result(self):
        changes=[
            {'ios':{'status':'building'},'android':{'status':'checks_passed'}},
            {'ios':{'status':'succeeded','file':'/tmp/i.ipa'},'android':{'status':'building'}},
            {'ios':{'status':'succeeded','file':'/tmp/i.ipa'},'android':{'status':'succeeded','file':'/tmp/a.aab'}},
        ]
        def tick(_):
            if changes: self.report(changes.pop(0))
            else: self.done()
        out=io.StringIO()
        with patch.object(lw,'pid_alive',return_value=True),patch.object(bs.time,'sleep',side_effect=tick):
            self.assertEqual(bs.watch(self.d,stream=out),0)
        text=out.getvalue()
        self.assertIn('iOS build situation: running',text); self.assertIn('Android build situation: running',text)
        self.assertIn('ios 保存先: /tmp/i.ipa',text); self.assertIn('android 保存先: /tmp/a.aab',text)

class StartSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.patches=[patch.object(ab,'CONFIG_DIR',self.root/'config'),patch.object(ab,'CONFIG_PATH',self.root/'config/config.json'),
                      patch.object(ab,'STATE_DIR',self.root/'state'),patch.object(ab,'run_id',return_value=RID),patch.object(ab.sys,'platform','darwin')]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def start(self,args,rc=0):
        with patch.object(ab.subprocess,'Popen',return_value=SimpleNamespace(pid=555)),patch.object(ab.log_window,'open_window',return_value=True) as w,patch.object(ab.build_summary,'watch',return_value=rc) as watch,contextlib.redirect_stdout(io.StringIO()):
            result=ab.main(['start']+args)
        return result,w,watch
    def test_start_defaults_to_summary_and_window(self):
        rc,w,s=self.start(['both']); self.assertEqual(rc,0); w.assert_called_once(); s.assert_called_once_with(ab.STATE_DIR/'runs'/RID)
    def test_no_summary_keeps_window(self):
        rc,w,s=self.start(['ios','--no-summary']); w.assert_called_once(); s.assert_not_called()
    def test_no_window_keeps_summary(self):
        rc,w,s=self.start(['android','--no-log-window']); w.assert_not_called(); s.assert_called_once()
    def test_old_config_enables_summary_without_rewriting(self):
        ab.write_json(ab.CONFIG_PATH,{'open_log_window':False}); old=ab.CONFIG_PATH.read_bytes()
        rc,w,s=self.start(['both']); s.assert_called_once(); self.assertEqual(ab.CONFIG_PATH.read_bytes(),old)
    def test_config_can_disable_summary(self):
        ab.write_json(ab.CONFIG_PATH,{'show_build_summary':False})
        rc,w,s=self.start(['both']); s.assert_not_called(); w.assert_called_once()
    def test_start_propagates_failed_result(self):
        self.assertEqual(self.start(['both'],rc=1)[0],1)
    def test_follow_pins_latest_run(self):
        ab.write_json(ab.STATE_DIR/'latest.json',{'run_id':RID})
        with patch.object(ab.build_summary,'watch',return_value=0) as watch:
            self.assertEqual(ab.main(['status','--follow']),0)
            watch.assert_called_once_with(ab.STATE_DIR/'runs'/RID)
    def test_follow_explicit_run_does_not_read_latest(self):
        with patch.object(ab.build_summary,'watch',return_value=0) as watch:
            self.assertEqual(ab.main(['status','--follow','--run-id',RID]),0)
            watch.assert_called_once_with(ab.STATE_DIR/'runs'/RID)
    def test_follow_invalid_id_rejected(self):
        with self.assertRaises(ab.BuildError):ab.main(['status','--follow','--run-id','../bad'])
    def test_follow_without_history_is_clear(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(ab.main(['status','--follow']),0)
        self.assertIn('まだ実行履歴',out.getvalue())
    def test_plain_status_does_not_start_watcher(self):
        with patch.object(ab,'status') as status,patch.object(ab.build_summary,'watch') as watch:
            self.assertEqual(ab.main(['status']),0); status.assert_called_once(); watch.assert_not_called()

class ProgressIntegrationTests(unittest.TestCase):
    setUp=fixtures.Tests.setUp
    tearDown=fixtures.Tests.tearDown
    make_project=fixtures.Tests.make_project
    builder=fixtures.Tests.builder
    run_builder=fixtures.Tests.run_builder
    def test_worker_reports_real_stage_sequence(self):
        b=self.builder(no_update=True); states=[]; real=b.persist
        def record():
            states.append(json.loads(json.dumps(b.report)));real()
        b.persist=record; self.run_builder(b)
        for phase in ('git_sync','node','environment','toolchain','dependencies','expo_config','preflight','build','validate','save','cleanup'):
            self.assertTrue(any(s.get('phase')==phase for s in states),phase)
        ios_running=next(s for s in states if s['platforms']['ios']['status']=='building')
        self.assertEqual(ios_running['platforms']['android']['status'],'checks_passed')
        android_running=next(s for s in states if s['platforms']['android']['status']=='building')
        self.assertEqual(android_running['platforms']['ios']['status'],'succeeded')
    def test_check_reports_checked_not_built(self):
        b=self.builder(action='check',no_update=True); self.run_builder(b)
        self.assertEqual(b.report['status'],'checks_passed')
        self.assertTrue(all(d['status']=='checks_passed' for d in b.report['platforms'].values()))
    def test_check_failure_exposes_the_checking_platform(self):
        self.runner.bad_preflight=True; b=self.builder(no_update=True)
        with self.assertRaises(ab.CommandError):self.run_builder(b)
        self.assertEqual(b.report['platforms']['ios']['status'],'checking')
        self.assertEqual(b.report['platforms']['android']['status'],'pending')


# Deliberately use main() error handling, not a reimplementation of status mapping.
class WorkerFailureTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=Path(self.tmp.name)
        self.patches=[patch.object(ab,'CONFIG_DIR',self.root/'config'),patch.object(ab,'CONFIG_PATH',self.root/'config/config.json'),
                      patch.object(ab,'STATE_DIR',self.root/'state'),patch.object(ab.sys,'platform','linux'),patch.object(ab.signal,'signal')]
        for p in self.patches:p.start()
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def run_failure(self,platforms,error):
        def factory2(args,cfg,runner):
            obj=SimpleNamespace(report={'status':'running','platforms':platforms})
            def execute():raise error
            obj.execute=execute
            obj.cleanup=lambda: ab.write_json(runner.directory/'report.json',obj.report)
            return obj
        with patch.object(ab,'Builder',side_effect=factory2),contextlib.redirect_stdout(io.StringIO()):
            ab.main(['run','both','--run-id',RID])
        return ab.load_json(ab.STATE_DIR/'runs'/RID/'report.json')
    def test_preflight_failure_preserves_waiting_as_skipped(self):
        r=self.run_failure({'ios':{'status':'checking'},'android':{'status':'pending'}},ab.BuildError('fixture'))
        self.assertEqual(r['platforms']['ios']['status'],'failed'); self.assertEqual(r['platforms']['android']['status'],'skipped')
    def test_android_failure_preserves_ios_success(self):
        r=self.run_failure({'ios':{'status':'succeeded','file':'/tmp/i.ipa'},'android':{'status':'building'}},ab.BuildError('fixture'))
        self.assertEqual(r['platforms']['ios']['status'],'succeeded'); self.assertEqual(r['platforms']['android']['status'],'failed')
    def test_cancelled_validating_never_shows_success(self):
        r=self.run_failure({'ios':{'status':'validating'},'android':{'status':'checks_passed'}},ab.Cancelled('fixture'))
        self.assertEqual(r['platforms']['ios']['status'],'cancelled'); self.assertEqual(r['platforms']['android']['status'],'skipped')

if __name__=='__main__':unittest.main(verbosity=2)
