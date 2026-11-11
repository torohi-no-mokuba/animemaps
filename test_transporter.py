"""Transporter 1.0.9 tests: synthetic AX trees, real IPA fixtures; no Mac GUI."""
import copy
import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import transporter as t
import animemaps_build as ab
import build_control as bc
import test_automation as fx

RID='20261005-120000-abcdef'
TARGET={'filename':'AnimeMaps-current.ipa','version':'0.96.6','build':'321','bundle_id':'com.animemaps.app','names':['AnimeMaps']}
def node(role='AXStaticText',text='',children=None,**extra):
    return {'role':role,'name':text,'description':'','value':'','children':children or [],**extra}
def card(target=None,filename=True,bundle=False,enabled=True,name=True):
    x=target or TARGET
    ns=[node(text=x['version']+' ('+x['build']+')')]
    if filename:ns.append(node(text=x['filename']))
    if bundle:ns.append(node(text=x['bundle_id']))
    if name:ns.append(node(text=x['names'][0]))
    ns.append(node('AXButton','デリバリ',enabled=enabled))
    return node('AXGroup',children=ns)
def snap(cards=None,**kw):return {'bundle_id':t.BUNDLE,'complete':True,'windows':[node('AXWindow','Transporter',cards or [])],**kw}
def prefs(value='選択を待機'):
    return snap([]) | {'windows':[node('AXWindow','設定',[node('AXPopUpButton',value,enabled=True,value=value)])]}

class UITests(unittest.TestCase):
    def test_exact_file_pair(self):self.assertTrue(t.assess(snap([card()]),TARGET)['ready'])
    def test_name_only_needs_handoff_provenance(self):
        s=snap([card(filename=False)]);self.assertFalse(t.assess(s,TARGET)['ready']);self.assertTrue(t.assess(s,TARGET,True)['ready'])
    def test_bundle_pair(self):self.assertTrue(t.assess(snap([card(filename=False,bundle=True)]),TARGET)['ready'])
    def test_wrong_version(self):
        self.assertFalse(t.assess(snap([card({**TARGET,'version':'0.96.66'})]),TARGET)['ready'])
    def test_wrong_build(self):self.assertFalse(t.assess(snap([card({**TARGET,'build':'3210'})]),TARGET)['ready'])
    def test_missing_pair(self):
        c=card();c['children'].pop(0);self.assertFalse(t.assess(snap([c]),TARGET)['ready'])
    def test_disabled(self):self.assertFalse(t.assess(snap([card(enabled=False)]),TARGET)['ready'])
    def test_unknown_enabled(self):self.assertFalse(t.assess(snap([card(enabled=None)]),TARGET)['ready'])
    def test_string_enabled_is_not_boolean(self):self.assertFalse(t.assess(snap([card(enabled='true')]),TARGET)['ready'])
    def test_duplicate_cards(self):self.assertFalse(t.assess(snap([card(),card()]),TARGET)['ready'])
    def test_wrong_app(self):
        x={**TARGET,'filename':'Other.ipa','bundle_id':'com.other','names':['Other']}
        self.assertFalse(t.assess(snap([card(x)]),TARGET,True)['ready'])
    def test_no_borrowed_button(self):
        done=card();done['children'][-1]=node('AXButton','Log',enabled=True)
        other=card({**TARGET,'filename':'Other.ipa','names':['Other'],'build':'999'})
        s=snap([node('AXGroup',children=[done,other])])
        self.assertFalse(t.assess(s,TARGET,True)['ready'])
    def test_no_borrowed_button_same_build(self):
        done=card();done['children'][-1]=node('AXButton','Log',enabled=True)
        other=card({**TARGET,'filename':'Other.ipa','names':['Other']})
        self.assertFalse(t.assess(snap([node('AXGroup',children=[done,other])]),TARGET,True)['ready'])
    def test_other_build_does_not_block_target(self):
        other=card({**TARGET,'filename':'Other.ipa','names':['Other'],'build':'999'})
        self.assertTrue(t.assess(snap([card(),other]),TARGET)['ready'])
    def test_nested_groups_one_match(self):
        self.assertTrue(t.assess(snap([node('AXGroup',children=[card()])]),TARGET)['ready'])
    def test_warning(self):
        c=card();c['children'].append(node(text='Warning: check app'))
        self.assertFalse(t.assess(snap([c]),TARGET)['ready'])
    def test_progress(self):
        c=card();c['children'].append(node('AXProgressIndicator'))
        self.assertFalse(t.assess(snap([c]),TARGET)['ready'])
    def test_modal_any_window(self):
        s=snap([card()]);s['windows'].append(node('AXWindow','Login',modal=True))
        self.assertFalse(t.assess(s,TARGET)['ready'])
    def test_secure_subrole(self):
        self.assertFalse(t.assess(snap([card(),node('AXTextField',subrole='AXSecureTextField')]),TARGET)['ready'])
    def test_contradictory_preference_value_rejected(self):
        s=prefs();s['windows'][0]['children'][0]['value']='Verify and Deliver'
        self.assertFalse(t.manual_preference(s))
    def test_malformed_snapshot(self):self.assertFalse(t.assess([],TARGET)['ready'])
    def test_sheet(self):
        s=snap([card(),node('AXSheet')]);self.assertFalse(t.assess(s,TARGET)['ready'])
    def test_secure_field(self):self.assertFalse(t.assess(snap([card(),node('AXSecureTextField')]),TARGET)['ready'])
    def test_hidden(self):
        c=card();c['children'][-1]['hidden']=True;self.assertFalse(t.assess(snap([c]),TARGET)['ready'])
    def test_minimized(self):
        s=snap([card()]);s['windows'][0]['minimized']=True;self.assertFalse(t.assess(s,TARGET)['ready'])
    def test_incomplete(self):self.assertFalse(t.assess(snap([card()],complete=False),TARGET)['ready'])
    def test_other_process(self):self.assertFalse(t.assess(snap([card()],bundle_id='evil'),TARGET)['ready'])
    def test_whole_window_not_card(self):
        s=snap(card()['children']);self.assertFalse(t.assess(s,TARGET)['ready'])
    def test_delivered_not_deliver(self):
        c=card();c['children'][-1]['name']='Delivered';self.assertFalse(t.assess(snap([c]),TARGET)['ready'])
    def test_english_deliver(self):
        c=card();c['children'][-1]['name']='Deliver';self.assertTrue(t.assess(snap([c]),TARGET)['ready'])
    def test_labelled_pairs(self):
        c=card();c['children'][0]=node(text='Version: 0.96.6');c['children'].insert(1,node(text='Build: 321'))
        self.assertTrue(t.assess(snap([c]),TARGET)['ready'])
    def test_preference_selection(self):self.assertTrue(t.manual_preference(prefs()))
    def test_auto_delivery_rejected(self):self.assertFalse(t.manual_preference(prefs('検証してデリバリ')))
    def test_menu_choice_not_selection(self):
        s=prefs('Verify and Deliver');s['windows'][0]['children'][0]['children']=[node('AXMenuItem','Wait for Selection')]
        self.assertFalse(t.manual_preference(s))
    def test_duplicate_preference_rejected(self):
        s=prefs();s['windows'][0]['children']*=2;self.assertFalse(t.manual_preference(s))
    def test_preferences_modal_rejected(self):
        s=prefs();s['windows'].append(node('AXSheet'));self.assertFalse(t.manual_preference(s))
    def test_generic_name_not_window_confirmation(self):self.assertFalse(t.manual_preference(snap([node('AXPopUpButton','選択を待機',enabled=True)])))

class FakeMac:
    def __init__(self,frames):self.frames=frames;self.i=0;self.added=[];self.notices=[];self.fail_prefs=False;self.fail_ui=False;self.on_snapshot=None
    def ensure_started(self,**kwargs):return {"ready":True,"pid":123}
    def manual_check(self,**kwargs):
        if self.fail_prefs:raise t.TransporterError('preference unavailable')
    def snapshot(self):
        if self.fail_ui:raise t.TransporterError('AX unavailable')
        if self.on_snapshot:self.on_snapshot(self.i)
        r=self.frames[min(self.i,len(self.frames)-1)];self.i+=1;return copy.deepcopy(r)
    def add(self,p):self.added.append(p)
    def notify(self,v):self.notices.append(v);return {'notification_requested':True}
    def test(self):return {'notification_requested':True}

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.state=self.root/'state';self.d=self.state/'runs'/RID;self.d.mkdir(parents=True)
        self.out=self.root/'source';self.out.mkdir();self.ipa=self.out/TARGET['filename']
        self.make_ipa()
        self.report={'run_id':RID,'action':'run','status':'running','output_directory':str(self.out),
          'platforms':{'ios':{'status':'succeeded','file':str(self.ipa),'sha256':t.digest(self.ipa),'app_version':'0.96.6','build_number':'321'}}}
        t.write(self.d/'report.json',self.report)
        self.q=t.enqueue(self.d,self.state,'com.animemaps.app',spawn=False);self.token=self.q['token']
        r=t.read(self.d/t.REQUEST);r.update(max_wait_seconds=2,poll_seconds=0.5);t.write(self.d/t.REQUEST,r)
        self.t=0
    def make_ipa(self):
        with zipfile.ZipFile(self.ipa,'w') as z:
            z.writestr('Payload/AnimeMaps.app/Info.plist',plistlib.dumps({'CFBundleIdentifier':'com.animemaps.app','CFBundleShortVersionString':'0.96.6','CFBundleVersion':'321','CFBundleName':'AnimeMaps'}))
    def tearDown(self):self.temp.cleanup()
    def run_monitor(self,a):
        def sleep(n):self.t+=n
        with contextlib.redirect_stdout(io.StringIO()):return t.monitor(self.d,self.state,self.token,a,sleep,lambda:self.t)
    def test_ready_stable(self):
        a=FakeMac([snap(),snap([card(filename=False)])]);self.assertEqual(self.run_monitor(a),0)
        self.assertEqual(len(a.added),1);self.assertEqual(len(a.notices),1);self.assertGreaterEqual(a.i,3)
        self.assertEqual(t.read(self.d/t.STATUS)['status'],'ready_notification_requested')
    def test_no_notify_for_disabled(self):
        a=FakeMac([snap(),snap([card(enabled=False)])]);self.assertEqual(self.run_monitor(a),1);self.assertFalse(a.notices)
    def test_transient_ready_no_notify(self):
        a=FakeMac([snap(),snap([card()]),snap([card(enabled=False)])]);self.run_monitor(a);self.assertFalse(a.notices)
    def test_preferences_must_be_readable(self):
        a=FakeMac([snap()]);a.fail_prefs=True;self.run_monitor(a);self.assertFalse(a.added);self.assertFalse(a.notices)
    def test_accessibility_failure_no_notify(self):
        a=FakeMac([snap()]);a.fail_ui=True;self.run_monitor(a);self.assertFalse(a.notices)
    def test_same_pair_preexisting_ambiguous(self):
        a=FakeMac([snap([card(filename=False)])]);self.run_monitor(a);self.assertFalse(a.added);self.assertFalse(a.notices)
    def test_existing_exact_file_no_duplicate_add(self):
        a=FakeMac([snap([card()])]);self.assertEqual(self.run_monitor(a),0);self.assertFalse(a.added);self.assertEqual(len(a.notices),1)
    def test_already_notified_no_duplicate(self):
        a=FakeMac([snap([card()])]);self.run_monitor(a);self.run_monitor(a);self.assertEqual(len(a.notices),1)
    def test_cancel_before_add(self):
        t.write(self.d/('transporter-stop-'+self.token+'.json'),{});a=FakeMac([snap()]);self.run_monitor(a);self.assertFalse(a.added);self.assertFalse(a.notices)
    def test_run_stop_suppresses_notification(self):
        ctl=bc.prepare(self.d);bc.write(self.d/'stop-request.json',{'run_id':RID,'token':ctl['token']})
        a=FakeMac([snap()]);self.run_monitor(a);self.assertFalse(a.added)
    def test_cancel_between_samples(self):
        a=FakeMac([snap(),snap([card()])])
        a.on_snapshot=lambda i: t.write(self.d/('transporter-stop-'+self.token+'.json'),{}) if i==1 else None
        self.run_monitor(a);self.assertFalse(a.notices)
    def test_superseded_run(self):
        t.write(self.state/t.CURRENT,{'run_id':RID,'token':'a'*32});a=FakeMac([snap()]);self.run_monitor(a);self.assertFalse(a.added)
    def test_file_changed_before_handoff(self):
        self.ipa.write_bytes(b'tampered');a=FakeMac([snap()]);self.run_monitor(a);self.assertFalse(a.added)
    def test_file_changed_during_monitor(self):
        a=FakeMac([snap(),snap([card()])]);a.on_snapshot=lambda i:self.ipa.write_bytes(b'tampered') if i==2 else None
        self.run_monitor(a);self.assertFalse(a.notices)
    def test_android_failure_does_not_invalidate_saved_ios(self):
        t.write(self.d/'completion.json',{'status':'failed'});a=FakeMac([snap(),snap([card()])]);self.run_monitor(a);self.assertEqual(len(a.notices),1)
    def test_cancelled_build_stops(self):
        t.write(self.d/'completion.json',{'status':'cancelled'});a=FakeMac([snap()]);self.run_monitor(a);self.assertFalse(a.added)
    def test_sha_mismatch_rejected(self):
        self.ipa.write_bytes(b'x')
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.animemaps.app')
    def test_wrong_bundle_rejected(self):
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.other')
    def test_only_saved_success_accepted(self):
        self.report['platforms']['ios']['status']='saving';t.write(self.d/'report.json',self.report)
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.animemaps.app')
    def test_check_run_not_accepted(self):
        self.report['action']='check';t.write(self.d/'report.json',self.report)
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.animemaps.app')
    def test_metadata_mismatch_rejected(self):
        self.report['platforms']['ios']['build_number']='999';t.write(self.d/'report.json',self.report)
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.animemaps.app')
    def test_symlink_rejected(self):
        other=self.ipa.with_suffix('.real');self.ipa.rename(other);self.ipa.symlink_to(other)
        with self.assertRaises(t.TransporterError):t.target_from_report(self.d,'com.animemaps.app')
    def test_default_disabled(self):self.assertFalse(t.enabled(self.root/'config'))
    def test_enable_after_verified_preferences(self):
        with contextlib.redirect_stdout(io.StringIO()):t.configure(self.root/'config',True,FakeMac([snap()]))
        self.assertTrue(t.enabled(self.root/'config'))
    def test_enable_failure_does_not_write(self):
        a=FakeMac([snap()]);a.fail_prefs=True
        with self.assertRaises(t.TransporterError):t.configure(self.root/'config',True,a)
        self.assertFalse(t.enabled(self.root/'config'))
    def test_pause_stop_leaves_ipa(self):
        with contextlib.redirect_stdout(io.StringIO()):t.stop(self.state)
        self.assertTrue(self.ipa.exists());self.assertTrue(t.is_cancelled(self.d,self.state,self.token))

class AdapterTests(unittest.TestCase):
    def test_open_uses_argv_not_shell(self):
        a=t.MacAdapter();p='/tmp/$(touch sentinel); x.ipa'
        with patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],0)) as f:
            a.add(p)
        self.assertEqual(f.call_args.args[0],['/usr/bin/open','-b',t.BUNDLE,p]);self.assertNotIn('shell',f.call_args.kwargs)
    def test_notify_argument_data(self):
        a=t.MacAdapter()
        with patch.object(a,'call',return_value={'notification_requested':True}) as f:a.notify(TARGET)
        self.assertEqual(f.call_args.args[0],'notify');self.assertIn('321',f.call_args.args[2])
    def test_ui_script_syntax(self):
        r=subprocess.run(['node','--check',str(Path(t.__file__).with_name('transporter_ui.js'))],capture_output=True)
        self.assertEqual(r.returncode,0,r.stderr)
    def test_ui_only_two_allowlisted_clicks(self):
        s=Path(t.__file__).with_name('transporter_ui.js').read_text()
        self.assertEqual(s.count('.click()'),2)
        self.assertIn('found[0].click()',s);self.assertIn('buttons[0].click()',s)
        self.assertNotIn('keystroke',s);self.assertNotIn('eval(',s)
    def test_nonmac_rejected(self):
        with patch.object(t.sys,'platform','linux'):
            with self.assertRaises(t.TransporterError):t.MacAdapter().check_gui()

class IntegrationTests(fx.Tests):
    # Use fixture setup only, not every inherited test a second time.
    def test_transporter_optin_only(self):
        b=self.builder()
        with patch.object(t,'enabled',return_value=False),patch.object(t,'enqueue') as q:self.run_builder(b)
        q.assert_not_called()
    def test_ios_success_handoff_then_android_continues(self):
        b=self.builder()
        def enqueue(*args):
            r=t.read(self.runner.directory/'report.json');self.assertEqual(r['platforms']['ios']['status'],'succeeded')
            self.assertEqual(r['platforms']['android']['status'],'checks_passed')
            self.assertTrue(Path(r['platforms']['ios']['file']).is_file());return {'status':'queued'}
        with patch.object(t,'enabled',return_value=True),patch.object(t,'enqueue',side_effect=enqueue) as q:self.run_builder(b)
        self.assertEqual(q.call_count,1);self.assertEqual(b.report['platforms']['android']['status'],'succeeded')
    def test_check_never_handoff(self):
        b=self.builder(action='check')
        with patch.object(t,'enabled',return_value=True),patch.object(t,'enqueue') as q:self.run_builder(b)
        q.assert_not_called()
    def test_bad_ipa_never_handoff(self):
        self.runner.missing_motion=True;b=self.builder()
        with patch.object(t,'enabled',return_value=True),patch.object(t,'enqueue') as q:
            with self.assertRaises(ab.BuildError):self.run_builder(b)
        q.assert_not_called()
    def test_handoff_failure_not_build_failure(self):
        b=self.builder()
        with patch.object(t,'enabled',return_value=True),patch.object(t,'enqueue',side_effect=t.TransporterError('mock')):self.run_builder(b)
        self.assertEqual(b.report['status'],'succeeded');self.assertEqual(b.report['transporter']['status'],'unavailable')
    def test_no_transporter_flag(self):
        b=self.builder();b.args.no_transporter=True
        with patch.object(t,'enabled',return_value=True),patch.object(t,'enqueue') as q:self.run_builder(b)
        q.assert_not_called()
# Avoid duplicate inherited tests in suite count.
for _name in list(vars(fx.Tests)):
    if _name.startswith('test_'):setattr(IntegrationTests,_name,None)

if __name__=='__main__':unittest.main(verbosity=2)
