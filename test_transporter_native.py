"""Native reader 1.0.10 tests. Synthetic AX trees; no macOS APIs on Linux.
Tests target selection, fail-closed conditions, graph traversal and privacy.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import transporter as t
import transporter_native as n
import test_transporter as fixtures
from test_transporter import node, card, snap, prefs, TARGET, FakeMac

class FakeAPI:
    def __init__(self):
        self.data={};self.scalar_reads=[];self.presses=[]
        self.data['app']={'AXWindows':[]}
    def add(self,key,role='AXStaticText',text='',children=(),**attrs):
        self.data[key]={'AXRole':role,'AXTitle':text,'AXChildren':list(children),**attrs};return key
    def scalar(self,e,k):
        self.scalar_reads.append((e,k));a=self.data[e]
        v=a.get(k)
        if isinstance(v,tuple) and len(v)==2 and isinstance(v[0],int):return v
        return (0,v) if k in a else (-25205,None)
    def array(self,e,k):
        a=self.data[e]
        if k not in a:return -25205,[]
        v=a[k]
        if isinstance(v,tuple):return v
        return 0,v
    def attr(self,e,k):return (0,self.data[e][k]) if k in self.data[e] else (-25205,None)
    def hash(self,e):return hash(e)
    def equal(self,a,b):return a==b
    def pid(self,e):return 0,self.data[e].get('pid',123)
    def press(self,e):self.presses.append(e)

def sample():
    api=FakeAPI()
    api.add('main','AXWindow',children=['add','scroll'],AXSubrole='AXStandardWindow')
    api.add('add','AXButton',AXDescription='パッケージを追加',AXEnabled=True)
    api.add('scroll','AXScrollArea',children=['table'],AXContents=['table'])
    api.add('table','AXTable',children=['row'],AXRows=['row'])
    api.add('row','AXRow',children=['cell'])
    api.add('cell','AXCell',children=['name','version','log'])
    api.add('name',text='AnimeMaps');api.add('version',text='0.96.6 (321)')
    api.add('log','AXButton','ログ…',AXEnabled=True)
    api.add('settings','AXWindow','設定',children=['package','history','popup','historypopup','close'])
    api.add('package',text='パッケージ追加時：');api.add('history',text='デリバリ履歴：')
    api.add('popup','AXPopUpButton',AXValue='選択を待機',AXEnabled=True)
    api.add('historypopup','AXPopUpButton',AXValue='すべてのデリバリを表示',AXEnabled=True)
    api.add('close','AXButton',AXSubrole='AXCloseButton',AXEnabled=True)
    api.data['app']['AXWindows']=['main','settings']
    return api

def get_snapshot(api,**kwargs):
    scanner=n.Scanner(api,123,**kwargs);return scanner,scanner.snapshot('app')

class NativeScannerTests(unittest.TestCase):
    def test_reads_both_windows_and_table(self):
        _,s=get_snapshot(sample());self.assertEqual(len(s['windows']),2);self.assertTrue(s['complete'])
        self.assertIn('AXTable',[x['role'] for _,x in t.nodes(s)]);self.assertTrue(t.manual_preference(s))
    def test_untitled_settings_semantic_labels(self):
        a=sample();a.data['settings']['AXTitle']='';_,s=get_snapshot(a)
        self.assertTrue(t.manual_preference(s))
    def test_empty_main_alone_cannot_confirm_settings(self):
        a=sample();a.data['app']['AXWindows']=['main'];_,s=get_snapshot(a)
        self.assertFalse(t.manual_preference(s))
    def test_cell_is_supported(self):
        a=sample();a.data['app']['AXWindows']=['main'];a.data['log']['AXTitle']='デリバリ'
        _,s=get_snapshot(a);self.assertTrue(t.assess(s,TARGET,True)['ready'])
    def test_empty_windows_incomplete(self):
        a=sample();a.data['app']['AXWindows']=[];_,s=get_snapshot(a);self.assertFalse(s['complete'])
    def test_no_window_attribute_incomplete(self):
        a=sample();a.data['app'].pop('AXWindows');_,s=get_snapshot(a);self.assertFalse(s['complete'])
    def test_required_role_failure_incomplete(self):
        a=sample();a.data['popup']['AXRole']=(-25204,None);_,s=get_snapshot(a)
        self.assertFalse(s['complete']);self.assertFalse(t.manual_preference(s))
    def test_missing_optional_value_allowed(self):
        a=sample();a.data['popup'].pop('AXValue');a.data['popup']['AXTitle']='選択を待機'
        _,s=get_snapshot(a);self.assertTrue(t.manual_preference(s))
    def test_value_ipc_failure_not_masked(self):
        a=sample();a.data['popup']['AXValue']=(-25204,None);_,s=get_snapshot(a)
        self.assertFalse(s['complete']);self.assertFalse(t.manual_preference(s))
    def test_unsupported_and_no_value_are_not_errors(self):
        a=sample();a.data['main']['AXDescription']=(-25212,None);_,s=get_snapshot(a);self.assertTrue(s['complete'])
    def test_children_ipc_failure_incomplete(self):
        a=sample();a.data['settings']['AXChildren']=(-25204,[]);_,s=get_snapshot(a);self.assertFalse(s['complete'])
    def test_contents_fallback(self):
        a=sample();a.data['scroll']['AXChildren']=[];_,s=get_snapshot(a)
        self.assertIn('AXTable',[x['role'] for _,x in t.nodes(s)]);self.assertTrue(s['complete'])
    def test_duplicate_edges_not_duplicate_rows(self):
        a=sample();a.data['table']['AXContents']=['row'];_,s=get_snapshot(a)
        self.assertEqual(sum(x['role']=='AXCell' for _,x in t.nodes(s)),1)
    def test_cycles_do_not_loop(self):
        a=sample();a.data['cell']['AXChildren'].append('table');_,s=get_snapshot(a)
        self.assertTrue(s['complete']);self.assertLess(s['count'],30)
    def test_nodes_limit_marks_incomplete(self):
        _,s=get_snapshot(sample(),max_nodes=3);self.assertFalse(s['complete'])
    def test_depth_limit_marks_incomplete(self):
        _,s=get_snapshot(sample(),max_depth=2);self.assertFalse(s['complete'])
    def test_time_limit_raises(self):
        a=sample();scanner=n.Scanner(a,123,clock=lambda:0);scanner.clock=lambda:100
        with self.assertRaises(n.AXError):scanner.snapshot('app')
    def test_foreign_pid_refused(self):
        a=sample();a.data['settings']['pid']=999;_,s=get_snapshot(a);self.assertFalse(s['complete'])
    def test_input_values_not_read(self):
        a=sample();a.data['settings']['AXChildren']+=['input'];a.add('input','AXTextField',text='PRIVATE',AXValue='SECRET',children=['secret_child'])
        a.add('secret_child',text='PRIVATE_CHILD');_,s=get_snapshot(a)
        self.assertFalse(any(e=='input' and k in ('AXValue','AXTitle','AXDescription') for e,k in a.scalar_reads))
        self.assertFalse(any(e=='secret_child' for e,k in a.scalar_reads));self.assertNotIn('SECRET',json.dumps(s))
    def test_visible_children_sets_hidden(self):
        a=sample();a.data['table']['AXVisibleChildren']=[];a.data['log']['AXTitle']='デリバリ'
        _,s=get_snapshot(a);self.assertFalse(t.assess(s,TARGET,True)['ready'])
    def test_window_list_changed_incomplete(self):
        a=sample();base=a.array;calls=[0]
        def changing(e,k):
            if e=='app' and k=='AXWindows':
                calls[0]+=1
                if calls[0]>1:return 0,['main']
            return base(e,k)
        a.array=changing;_,s=get_snapshot(a);self.assertFalse(s['complete'])

class NativePreferenceTests(unittest.TestCase):
    def test_selected_menu_child_never_used(self):
        a=sample();a.data['popup']['AXValue']='検証してデリバリ';a.data['popup']['AXChildren']=['choice'];a.add('choice','AXMenuItem','選択を待機')
        _,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_unknown_selected_value_false(self):
        a=sample();a.data['popup']['AXValue']='Unknown';_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_conflicting_popup_selections_false(self):
        a=sample();a.data['historypopup']['AXValue']='検証してデリバリ';_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_disabled_false(self):
        a=sample();a.data['popup']['AXEnabled']=False;_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_unknown_enabled_false(self):
        a=sample();a.data['popup'].pop('AXEnabled');_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_window_hidden_false(self):
        a=sample();a.data['settings']['AXHidden']=True;_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_window_minimized_false(self):
        a=sample();a.data['settings']['AXMinimized']=True;_,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_two_settings_windows_refuse(self):
        a=sample();a.data['other']=dict(a.data['settings']);a.data['app']['AXWindows'].append('other')
        _,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_missing_title_only_one_label_false(self):
        a=sample();a.data['settings']['AXTitle']='';a.data['history']['AXTitle']='anything'
        _,s=get_snapshot(a);self.assertFalse(t.manual_preference(s))
    def test_close_only_settings_close(self):
        a=sample();sc,s=get_snapshot(a);self.assertEqual(n.close_settings_ref(s,sc),'close');self.assertFalse(a.presses)
    def test_close_refused_if_selection_changed(self):
        a=sample();a.data['popup']['AXValue']='検証してデリバリ';sc,s=get_snapshot(a)
        with self.assertRaises(n.AXError):n.close_settings_ref(s,sc)
    def test_close_wrong_button_not_clicked(self):
        a=sample();a.data['close']['AXSubrole']='';sc,s=get_snapshot(a)
        with self.assertRaises(n.AXError):n.close_settings_ref(s,sc)
    def test_settings_menu_strict(self):
        a=sample();a.data['app']['AXMenuBar']='bar';a.add('bar','AXMenuBar',children=['top'])
        a.add('top','AXMenuBarItem','Transporter',children=['menu']);a.add('menu','AXMenu',children=['pref','deliver'])
        a.add('pref','AXMenuItem','設定…',AXEnabled=True);a.add('deliver','AXMenuItem','デリバリ',AXEnabled=True)
        self.assertEqual(n.settings_menu_ref(a,'app',123),'pref');self.assertFalse(a.presses)
    def test_other_app_settings_menu_not_used(self):
        a=sample();a.data['app']['AXMenuBar']='bar';a.add('bar','AXMenuBar',children=['top'])
        a.add('top','AXMenuBarItem','Other',children=['pref']);a.add('pref','AXMenuItem','設定…',AXEnabled=True)
        with self.assertRaises(n.AXError):n.settings_menu_ref(a,'app',123)

class DiagnosticTests(unittest.TestCase):
    def test_private_strings_hidden(self):
        a=sample();a.data['name']['AXTitle']='PRIVATE_ACCOUNT';a.data['historypopup']['AXValue']='PASSWORD'
        _,s=get_snapshot(a);out=json.dumps(n.diagnostic(s),ensure_ascii=False)
        self.assertNotIn('PRIVATE_ACCOUNT',out);self.assertNotIn('PASSWORD',out)
        self.assertNotIn('0.96.6',out);self.assertIn('選択を待機',out)
    def test_snapshot_does_not_call_actions(self):
        a=sample();_,s=get_snapshot(a);n.diagnostic(s);self.assertFalse(a.presses)
    def test_nonmac_terminates_without_writes(self):
        with patch.object(n.sys,'platform','linux'):
            with self.assertRaises(n.AXError):n.run('diagnose')
    def test_native_script_has_no_upload_or_input(self):
        code=Path(n.__file__).read_text()
        for forbidden in ['AXUIElementSetAttributeValue(', 'CGEventPost(', 'CopyElementAtPosition(', 'requests.', 'urllib.']:
            self.assertNotIn(forbidden,code)
    def test_bundle_discovery_has_no_user_data_code(self):
        self.assertIn(n.BUNDLE,n.PID_SCRIPT);self.assertNotIn('System Events',n.PID_SCRIPT)
    def test_safe_label_allowlist(self):
        self.assertEqual(n.safe_label('private@example.com'),'（他の文字列は非表示）')
        self.assertEqual(n.safe_label('選択を待機'),'選択を待機')
    def test_native_adapter_subprocess_uses_argv(self):
        a=t.MacAdapter()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'{"windows": [], "complete": false}')) as f:
            a.snapshot()
        self.assertEqual(f.call_args.args[0][-1],'snapshot');self.assertNotIn('shell',f.call_args.kwargs)
    def test_native_adapter_no_system_events_fallback(self):
        a=t.MacAdapter()
        with patch.object(a,'check_gui'),patch.object(t.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'{"error":"test error"}')),patch.object(a,'call') as fallback:
            with self.assertRaises(t.TransporterError):a.snapshot()
        fallback.assert_not_called()
    def test_diagnose_no_build_history_required(self):
        import animemaps_build as ab
        with tempfile.TemporaryDirectory() as td,patch.object(ab,'STATE_DIR',Path(td)/'state'),patch.object(ab,'CONFIG_DIR',Path(td)/'config'),patch.object(t.MacAdapter,'diagnose',return_value={'選択を待機の確認':True}),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ab.main(['transporter-diagnose']),0)

class NativeMonitorTests(fixtures.MonitorTests):
    def test_delivered_existing_row_prevents_add(self):
        cell=node('AXCell',children=[node(text='AnimeMaps'),node(text='0.96.6 (321)'),node('AXButton','ログ…',enabled=True)])
        a=FakeMac([snap([node('AXRow',children=[cell])])])
        self.run_monitor(a);self.assertFalse(a.added);self.assertFalse(a.notices)
        self.assertIn('既存項目',t.read(self.d/t.STATUS)['detail'])
    def test_native_reader_frozen_in_run(self):
        self.assertTrue((self.d/('transporter-native-'+self.token+'.py')).is_file())
        self.assertEqual((self.d/('transporter-native-'+self.token+'.py')).read_bytes(),Path(n.__file__).read_bytes())
    def test_new_native_cell_notifies_once_with_provenance(self):
        c=card(filename=False);c['role']='AXCell'
        a=FakeMac([snap(),snap([node('AXRow',children=[c])])]);self.run_monitor(a)
        self.assertEqual(len(a.added),1);self.assertEqual(len(a.notices),1)

# Do not re-run inherited tests under another name/count.
for key in vars(fixtures.MonitorTests):
    if key.startswith('test_'):setattr(NativeMonitorTests,key,None)

if __name__=='__main__':unittest.main(verbosity=2)
