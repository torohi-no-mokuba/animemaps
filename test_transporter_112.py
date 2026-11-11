"""1.0.12 regression tests. Synthetic GUI data, real temporary IPA / state files.
No Transporter/Xcode/Gradle/macOS notification service is available on Linux.
"""
import contextlib
import copy
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import transporter as t
import transporter_native as n
import test_transporter as f
import test_transporter_native as nf

class Clock:
    def __init__(self):self.value=0
    def __call__(self):return self.value
    def sleep(self,value):self.value+=value

class LaunchTests(unittest.TestCase):
    def run_start(self,probes,**kwargs):
        a=t.MacAdapter();c=Clock()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as op,patch.object(a,'native',side_effect=probes) as native:
            result=a.ensure_started(clock=c,sleep=c.sleep,timeout=3,**kwargs)
        return result,op,native,c
    def test_launch_without_ipa_argument(self):
        r,op,_,_=self.run_start([{'ready':True,'pid':123}]*2)
        self.assertEqual(op.call_args.args[0],['/usr/bin/open','-b',t.BUNDLE]);self.assertTrue(r['ready'])
    def test_wait_for_actual_window_not_open_return(self):
        r,_,p,c=self.run_start([{'running':False},{'ready':False},{'ready':True,'pid':123},{'ready':True,'pid':123}])
        self.assertEqual(p.call_count,4);self.assertGreaterEqual(c.value,1.5)
    def test_two_stable_pids_required(self):
        _,_,p,_=self.run_start([{'ready':True,'pid':123},{'ready':True,'pid':456},{'ready':True,'pid':456}])
        self.assertEqual(p.call_count,3)
    def test_transient_error_waited(self):
        _,_,p,_=self.run_start([t.TransientUIError('warming up'),{'ready':True,'pid':123},{'ready':True,'pid':123}])
        self.assertEqual(p.call_count,3)
    def test_startup_timeout_waited(self):
        _,_,p,_=self.run_start([subprocess.TimeoutExpired('native',2),{'ready':True,'pid':123},{'ready':True,'pid':123}])
        self.assertEqual(p.call_count,3)
    def test_cancel_before_open(self):
        a=t.MacAdapter()
        with patch.object(t.subprocess,'run') as op:
            with self.assertRaises(t.WatchCancelled):a.ensure_started(cancel=lambda:True)
            op.assert_not_called()
    def test_cancel_during_wait(self):
        a=t.MacAdapter();c=Clock()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],0)),patch.object(a,'native',return_value={'ready':False}):
            with self.assertRaises(t.WatchCancelled):a.ensure_started(clock=c,sleep=c.sleep,cancel=lambda:c()>0.2)
    def test_unready_times_out_no_prefs(self):
        a=t.MacAdapter();c=Clock()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],0)),patch.object(a,'native',return_value={'ready':False}) as p:
            with self.assertRaises(t.TransporterError):a.ensure_started(clock=c,sleep=c.sleep,timeout=1)
            self.assertTrue(all(call.args[0]=='startup' for call in p.call_args_list))
    def test_permission_failure_not_looped(self):
        with self.assertRaises(t.TransporterError):self.run_start([t.TransporterError('permission')])
    def test_open_failure_no_probe(self):
        a=t.MacAdapter()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],1)),patch.object(a,'native') as p:
            with self.assertRaises(t.TransporterError):a.ensure_started()
            p.assert_not_called()
    def test_manual_check_starts_first(self):
        a=t.MacAdapter();sequence=[]
        def native(action):
            sequence.append(action)
            return f.prefs() if action=='preferences' else {'closed':True}
        with patch.object(a,'ensure_started',side_effect=lambda **kw:sequence.append('start')),patch.object(a,'native',side_effect=native):a.manual_check()
        self.assertEqual(sequence,['start','preferences','close-preferences'])
    def test_monitor_prepared_not_relaunched(self):
        a=t.MacAdapter()
        with patch.object(a,'ensure_started') as op,patch.object(a,'native',side_effect=[f.prefs(),{'closed':True}]):a.manual_check(prepared=True)
        op.assert_not_called()
    def test_unknown_pref_no_close_or_handoff(self):
        a=t.MacAdapter()
        with patch.object(a,'ensure_started'),patch.object(a,'native',return_value=f.prefs('Verify and Deliver')) as p:
            with self.assertRaises(t.TransporterError):a.manual_check()
            self.assertEqual(p.call_count,1)

class NativeReadyTests(unittest.TestCase):
    def test_empty_window_not_ready(self):self.assertFalse(n.startup_ready(f.snap()))
    def test_readable_add_button_is_ready(self):self.assertTrue(n.startup_ready(f.snap([f.node('AXButton',text='パッケージを追加',enabled=True)])))
    def test_incomplete_not_ready(self):self.assertFalse(n.startup_ready({**f.prefs(),'complete':False}))
    def test_settings_ready_but_does_not_mean_wait(self):self.assertTrue(n.startup_ready(f.prefs('Verify and Deliver')));self.assertFalse(n.manual_preference(f.prefs('Verify and Deliver')))
    def test_dialog_not_ready(self):self.assertFalse(n.startup_ready(f.snap([f.node('AXSheet')])))
    def test_settings_minimized_not_ready(self):
        s=f.prefs();s['windows'][0]['minimized']=True;self.assertFalse(n.startup_ready(s))
    def test_process_absent_startup_pending(self):
        with patch.object(n.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'[]')):self.assertIsNone(n.discover_pid(allow_absent=True))
    def test_multiple_pids_error_not_pending(self):
        with patch.object(n.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'[123,456]')):
            with self.assertRaises(n.AXError):n.discover_pid(allow_absent=True)
    def test_settings_poll_not_fixed_sleep(self):
        c=Clock()
        with patch.object(n.Scanner,'snapshot',side_effect=[f.snap(),f.prefs()]) as sc:
            r=n.wait_snapshot(None,None,123,lambda s:bool(n.preference_windows(s)),clock=c,sleep=c.sleep)
        self.assertTrue(n.manual_preference(r));self.assertEqual(sc.call_count,2)
    def test_settings_close_poll(self):
        c=Clock()
        with patch.object(n.Scanner,'snapshot',side_effect=[f.prefs(),f.snap()]) as sc:
            n.wait_snapshot(None,None,123,lambda s:not n.preference_windows(s),clock=c,sleep=c.sleep)
        self.assertEqual(sc.call_count,2)
    def test_settings_wait_does_not_click(self):
        c=Clock()
        with patch.object(n.Scanner,'snapshot',return_value=f.snap()):
            with self.assertRaises(n.AXError):n.wait_snapshot(None,None,123,lambda s:False,seconds=1,clock=c,sleep=c.sleep)

class VisibilityAndIdentityTests(unittest.TestCase):
    def test_table_rows_not_first_order_children(self):
        a=nf.sample();a.data['app']['AXWindows']=['main'];a.add('column','AXColumn',children=['cell'])
        a.data['table'].update(AXChildren=['column'],AXVisibleChildren=['column'],AXVisibleRows=['row'])
        a.data['log']['AXTitle']='デリバリ'
        _,s=nf.get_snapshot(a)
        self.assertTrue(s['complete']);self.assertTrue(t.assess(s,f.TARGET,True)['ready'])
    def test_rows_not_direct_children_no_false_hidden(self):
        a=nf.sample();a.data['app']['AXWindows']=['main'];a.add('column','AXColumn',children=['cell'])
        a.data['table'].update(AXChildren=['column'],AXVisibleChildren=['column'])
        a.data['log']['AXTitle']='デリバリ';_,s=nf.get_snapshot(a)
        self.assertTrue(t.assess(s,f.TARGET,True)['ready'])
    def test_visible_rows_empty_still_hides_rows(self):
        a=nf.sample();a.data['app']['AXWindows']=['main'];a.data['table']['AXVisibleRows']=[]
        a.data['log']['AXTitle']='デリバリ';_,s=nf.get_snapshot(a)
        self.assertFalse(t.assess(s,f.TARGET,True)['ready'])
    def test_contents_not_direct_children_not_falsely_hidden(self):
        a=nf.sample();a.data['app']['AXWindows']=['main'];a.add('bar','AXScrollBar')
        a.data['scroll'].update(AXChildren=['bar'],AXContents=['table'],AXVisibleChildren=['bar'])
        a.data['log']['AXTitle']='デリバリ';_,s=nf.get_snapshot(a)
        self.assertTrue(t.assess(s,f.TARGET,True)['ready'])
    def test_ellipsis_label_supported(self):
        c=f.card();c['children'][-1]['name']='デリバリ…';self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_button_axlabel_supported(self):
        c=f.card();b=c['children'][-1];b['label']='Deliver';b['name']=''
        self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_repeated_image_metadata_not_second_app(self):
        c=f.card();c['children'].append(f.node('AXImage','0.96.6 (321)'))
        self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_different_image_metadata_remains_ambiguous(self):
        c=f.card();c['children'].append(f.node('AXImage','0.96.6 (999)'))
        self.assertFalse(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_hidden_sibling_not_hide_deliver_button(self):
        c=f.card();c['children'].append(f.node('AXMenu',hidden=True))
        self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_hidden_progress_not_block_visible_deliver(self):
        c=f.card();c['children'].append(f.node('AXProgressIndicator',hidden=True))
        self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_delivered_label_blocks_even_if_old_button_remains(self):
        c=f.card();c['children'].append(f.node(text='デリバリ済み'))
        self.assertFalse(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_split_version_build_supported(self):
        c=f.card();c['children'][0]['name']='0.96.6';c['children'].insert(1,f.node(text='(321)'))
        self.assertTrue(t.assess(f.snap([c]),f.TARGET)['ready'])
    def test_two_split_cards_not_combined(self):
        c=f.card();c['children'][0]['name']='0.96.6';c['children'].insert(1,f.node(text='(321)'))
        d=copy.deepcopy(c);d['children'][-1]['name']='ログ'
        self.assertFalse(t.assess(f.snap([f.node('AXGroup',children=[d,c])]),f.TARGET)['ready'])

class Monitor112Tests(f.MonitorTests):
    def extend(self):
        r=t.read(self.d/t.REQUEST);r['max_wait_seconds']=8;t.write(self.d/t.REQUEST,r)
    def test_launch_stage_before_preferences(self):
        a=f.FakeMac([f.snap(),f.snap([f.card()])]);events=[]
        a.ensure_started=lambda **kw:events.append(t.read(self.d/t.STATUS)['status'])
        original=a.manual_check
        a.manual_check=lambda **kw:(events.append(t.read(self.d/t.STATUS)['status']),original(**kw))
        self.run_monitor(a);self.assertEqual(events,['launching','checking_preferences'])
    def test_start_failure_no_add_no_notification(self):
        a=f.FakeMac([f.snap()]);a.ensure_started=lambda **kw:(_ for _ in ()).throw(t.TransporterError('not started'))
        self.run_monitor(a);self.assertFalse(a.added);self.assertFalse(a.notices)
        self.assertEqual(t.read(self.d/t.STATUS)['status'],'unavailable')
    def test_cancelled_start_preserves_ipa(self):
        a=f.FakeMac([f.snap()]);a.ensure_started=lambda **kw:(_ for _ in ()).throw(t.WatchCancelled('cancelled'))
        self.run_monitor(a);self.assertEqual(t.read(self.d/t.STATUS)['status'],'cancelled');self.assertTrue(self.ipa.exists())
    def test_failed_legacy_claim_can_retry(self):
        t.write(self.d/t.NOTICE,{'sha256':t.digest(self.ipa),'notification_requested':False})
        q=t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False);self.assertEqual(q['status'],'queued');self.token=q['token']
        a=f.FakeMac([f.snap(),f.snap([f.card()])]);self.run_monitor(a)
        self.assertEqual(len(a.notices),1);self.assertTrue(t.read(self.d/t.NOTICE)['notification_requested'])
    def test_successful_notice_not_requeued(self):
        t.write(self.d/t.NOTICE,{'sha256':t.digest(self.ipa),'notification_requested':True})
        self.assertEqual(t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False)['status'],'notification_already_attempted')
    def test_notification_retry_after_failure(self):
        self.extend();a=f.FakeMac([f.snap(),f.snap([f.card()])]);tries=[]
        def notify(target):
            tries.append(target)
            if len(tries)==1:raise t.TransporterError('fixture notification failure')
            return {'notification_requested':True}
        a.notify=notify;self.run_monitor(a)
        self.assertEqual(len(tries),2);self.assertEqual(t.read(self.d/t.STATUS)['status'],'ready_notification_requested')
    def test_notification_failures_bounded_and_ipa_retained(self):
        self.extend();a=f.FakeMac([f.snap(),f.snap([f.card()])]);tries=[]
        def notify(target):tries.append(target);raise t.TransporterError('fixture')
        a.notify=notify;self.run_monitor(a)
        self.assertEqual(len(tries),3);self.assertEqual(t.read(self.d/t.STATUS)['status'],'notification_failed');self.assertTrue(self.ipa.exists())
    def test_timeout_ambiguous_not_automatically_resent(self):
        a=f.FakeMac([f.snap(),f.snap([f.card()])]);a.notify=lambda x:(_ for _ in ()).throw(subprocess.TimeoutExpired('notify',25))
        self.run_monitor(a);self.assertEqual(t.read(self.d/t.STATUS)['status'],'notification_uncertain')
        self.assertFalse(t.read(self.d/t.NOTICE)['notification_requested'])
    def test_retry_checks_not_delivered_in_meantime(self):
        self.extend();a=f.FakeMac([f.snap(),f.snap([f.card()])]);tries=[]
        def notify(target):
            tries.append(target);done=f.card();done['children'][-1]['name']='ログ'
            a.frames=[f.snap([done])];raise t.TransporterError('fixture')
        a.notify=notify;self.run_monitor(a);self.assertEqual(len(tries),1)
    def test_provenance_saved_only_after_open(self):
        a=f.FakeMac([f.snap(),f.snap([f.card(filename=False)])])
        def add(path):
            self.assertFalse(t.read(self.d/t.HANDOFF)['open_requested']);a.added.append(path)
        a.add=add;self.run_monitor(a)
        self.assertTrue(t.handoff_provenance(self.d,t.target_from_report(self.d,'com.animemaps.app')))
    def test_resume_after_prior_handoff_no_duplicate_open(self):
        target=t.target_from_report(self.d,'com.animemaps.app')
        t.write(self.d/t.HANDOFF,{'run_id':self.d.name,'target':target,'baseline_absent':True,'open_requested':True})
        a=f.FakeMac([f.snap([f.card(filename=False)])]);self.run_monitor(a)
        self.assertFalse(a.added);self.assertEqual(len(a.notices),1)
    def test_wrong_provenance_remains_blocked(self):
        target=t.target_from_report(self.d,'com.animemaps.app');target['sha256']='0'*64
        t.write(self.d/t.HANDOFF,{'run_id':self.d.name,'target':target,'baseline_absent':True,'open_requested':True})
        a=f.FakeMac([f.snap([f.card(filename=False)])]);self.run_monitor(a);self.assertFalse(a.notices)
    def test_transient_screen_error_then_ready(self):
        self.extend();a=f.FakeMac([f.snap(),f.snap([f.card()])]);original=a.snapshot;calls=[]
        def snapshot():
            calls.append(1)
            if len(calls)==2:raise t.TransientUIError('transition')
            return original()
        a.snapshot=snapshot;self.run_monitor(a);self.assertEqual(len(a.notices),1)
    def test_button_path_change_still_stably_same_target(self):
        c=f.card();a=f.FakeMac([f.snap(),f.snap([c]),f.snap([f.node('AXGroup'),c])]);self.run_monitor(a)
        self.assertEqual(len(a.notices),1)
    def test_explicit_retry_after_old_success(self):
        t.write(self.d/t.NOTICE,{'sha256':t.digest(self.ipa),'notification_requested':True})
        q=t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False,retry_notification=True)
        self.assertEqual(q['status'],'queued');self.token=q['token']
        a=f.FakeMac([f.snap([f.card()])]);self.run_monitor(a)
        self.assertEqual(len(a.notices),1)
        self.run_monitor(a);self.assertEqual(len(a.notices),1)
    def test_explicit_retry_still_requires_enabled_button(self):
        t.write(self.d/t.NOTICE,{'sha256':t.digest(self.ipa),'notification_requested':True})
        q=t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False,retry_notification=True);self.token=q['token']
        r=t.read(self.d/t.REQUEST);r['max_wait_seconds']=1;t.write(self.d/t.REQUEST,r)
        a=f.FakeMac([f.snap([f.card(enabled=False)])]);self.run_monitor(a);self.assertFalse(a.notices)
    def test_explicit_retry_delivered_target_no_notice(self):
        q=t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False,retry_notification=True);self.token=q['token']
        c=f.card();c['children'][-1]['name']='ログ'
        a=f.FakeMac([f.snap([c])]);self.run_monitor(a);self.assertFalse(a.notices);self.assertFalse(a.added)
    def test_no_forced_volume_code(self):
        text=Path(t.__file__).read_text()+Path(t.__file__).with_name('transporter_ui.js').read_text()
        for forbidden in ('afplay','set volume','output volume','force_sound'):
            self.assertNotIn(forbidden,text)

# Use setup helpers but do not duplicate inherited test counts.
for key in vars(f.MonitorTests):
    if key.startswith('test_'):setattr(Monitor112Tests,key,None)

if __name__=='__main__':unittest.main(verbosity=2)
