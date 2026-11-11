#!/usr/bin/env python3
"""macOS window calls are mocked; no GUI/Apple account needed."""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import animemaps_build as ab
import diff_window as dw
import git_diff as gd
import log_window as lw
import test_log_window as tl

RID='20261005-010203-aabbcc'

class DiffViewerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.directory=self.root/'runs'/RID;self.directory.mkdir(parents=True)
        self.report=self.directory/gd.TEXT_NAME;self.report.write_text('AnimeMaps\n+new\n-old\n')
        self.p=patch.object(lw,'RUNS_DIR',self.root/'runs');self.p.start()
    def tearDown(self):self.p.stop();self.tmp.cleanup()
    def test_opens_new_window_not_current_tab(self):
        result=SimpleNamespace(returncode=0,stdout='123\n/dev/ttys005\n',stderr='')
        with patch.object(dw.sys,'platform','darwin'),patch.object(dw.subprocess,'run',return_value=result) as run,contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(dw.open_window(self.directory))
        args=run.call_args.args[0];self.assertEqual(args[:2],['/usr/bin/osascript','-'])
        self.assertIn('AnimeMaps Git diff',args[3]);self.assertIn('do script viewerCommand',run.call_args.kwargs['input'])
        m=json.loads(next(self.directory.glob('diff-window-*.json')).read_text());self.assertIs(m['auto_close'],False)
        self.assertFalse(list(self.directory.glob('log-window-*.json')))
    def test_viewer_command_only_fixed_argv(self):
        args=shlex.split(dw.viewer_shell_command(self.directory))
        self.assertEqual(args[-1],'--pager');self.assertEqual(args[-2],str(self.directory))
        self.assertNotIn('git',args);self.assertNotIn('build',args)
    def test_read_rejects_outside_run(self):
        with self.assertRaises(ValueError):dw.report_path(self.root)
    def test_symlink_report_rejected(self):
        self.report.unlink();target=self.root/'private';target.write_text('secret');self.report.symlink_to(target)
        with self.assertRaises(ValueError):dw.report_path(self.directory)
    def test_missing_report_explained(self):
        self.report.unlink()
        with self.assertRaisesRegex(ValueError,'--local'):dw.report_path(self.directory)
    def test_oversize_report_rejected(self):
        with patch.object(dw,'MAX_VIEW_BYTES',1):
            with self.assertRaises(ValueError):dw.report_path(self.directory)
    def test_permission_denied_fallback(self):
        r=SimpleNamespace(returncode=1,stdout='',stderr='denied')
        with patch.object(dw.sys,'platform','darwin'),patch.object(dw.subprocess,'run',return_value=r),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(dw.open_window(self.directory))
        self.assertIn('ビルドは継続',out.getvalue());self.assertIn('diff-window --run-id',out.getvalue())
    def test_timeout_fallback(self):
        with patch.object(dw.sys,'platform','darwin'),patch.object(dw.subprocess,'run',side_effect=subprocess.TimeoutExpired('osascript',20)),contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(dw.open_window(self.directory))
    def test_non_mac_no_osascript(self):
        with patch.object(dw.sys,'platform','linux'),patch.object(dw.subprocess,'run') as run,contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(dw.open_window(self.directory))
        run.assert_not_called()
    def test_show_sanitizes_control_codes(self):
        self.report.write_text('hello\x1b]52;evil\x07\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(dw.show(self.directory),0)
        self.assertNotIn('\x1b',out.getvalue());self.assertIn('\\u001b',out.getvalue())
    def test_show_does_not_signal_or_close_log_window(self):
        with patch.object(os,'kill') as kill,patch.object(lw,'launch_closer') as close,contextlib.redirect_stdout(io.StringIO()):dw.show(self.directory)
        kill.assert_not_called();close.assert_not_called()
    def test_pager_disables_shell_preprocessing(self):
        with patch.dict(os.environ,{'LESSOPEN':'|evil %s','LESS':'-R','LESSSECURE':'0','PAGER':'evil','EDITOR':'evil'}):
            env=dw.pager_environment()
        self.assertEqual(env['LESSSECURE'],'1')
        for k in ['LESSOPEN','LESS','PAGER','EDITOR']:self.assertNotIn(k,env)
    def test_interrupt_is_viewer_only(self):
        with patch.object(dw,'show',side_effect=KeyboardInterrupt),patch.object(os,'kill') as kill,contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(dw.main(['show','--run-dir',str(self.directory)]),0)
        kill.assert_not_called()
    def test_other_run_log_closer_cannot_close_diff(self):
        token='a'*32
        lw.write_json(self.directory/('diff-window-'+token+'.json'),{'auto_close':False})
        lw.write_json(self.directory/'completion.json',{'run_id':RID,'status':'succeeded'})
        self.assertFalse(lw.should_close(self.directory,token))

class DiffCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.state=self.root/'state'
        self.directory=self.state/'runs'/RID;self.directory.mkdir(parents=True)
        self.patches=[patch.object(ab,'STATE_DIR',self.state),patch.object(ab,'CONFIG_DIR',self.root/'config'),
                      patch.object(ab,'CONFIG_PATH',self.root/'config/config.json'),patch.object(lw,'RUNS_DIR',self.state/'runs')]
        for p in self.patches:p.start()
        ab.write_json(self.state/'latest.json',{'run_id':RID})
        ab.write_json(self.directory/'completion.json',{'run_id':RID,'status':'succeeded'})
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    def test_diff_text_command(self):
        (self.directory/gd.TEXT_NAME).write_text('read only changes\n')
        with contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(ab.main(['diff']),0)
        self.assertIn('read only changes',out.getvalue())
    def test_diff_window_command_specific_id(self):
        (self.directory/gd.TEXT_NAME).write_text('changes\n')
        with patch.object(dw,'open_window',return_value=True) as win:
            self.assertEqual(ab.main(['diff-window','--run-id',RID]),0)
        win.assert_called_once_with(self.directory)
    def test_no_report_local_mode_no_false_old_report(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:self.assertEqual(ab.main(['diff']),1)
        self.assertIn('--local',out.getvalue())
    def test_invalid_id(self):
        with self.assertRaises(ab.BuildError):ab.main(['diff','--run-id','../../outside'])
    def test_config_defaults_enabled(self):
        self.assertIs(ab.config()['open_git_diff_window'],True)
        ab.write_json(ab.CONFIG_PATH,{'open_git_diff_window':False})
        self.assertIs(ab.config()['open_git_diff_window'],False)
    def test_help_includes_new_commands(self):
        p=subprocess.run(['python3',ab.__file__,'--help'],capture_output=True,text=True)
        self.assertIn('diff-window',p.stdout);self.assertEqual(p.returncode,0)
    def test_start_forwards_suppress_flag(self):
        rid='20261005-040506-aabbcc'
        with patch.object(ab.sys,'platform','darwin'),patch.object(ab,'run_id',return_value=rid),\
             patch.object(ab.subprocess,'Popen',return_value=SimpleNamespace(pid=333)) as proc,\
             patch.object(ab.log_window,'open_window'),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ab.main(['start','both','--no-diff-window','--no-summary']),0)
        self.assertIn('--no-diff-window',proc.call_args.args[0])

if __name__=='__main__':unittest.main()
