#!/usr/bin/env python3
"""Git-diff report and integration tests using real temporary repositories."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import unittest
from unittest.mock import patch

import animemaps_build as ab
import git_diff as gd
import test_automation as fx
import test_safe_git_update as sf


class DiffUnitTests(unittest.TestCase):
    def test_control_sequences_are_escaped(self):
        s=gd.terminal_safe('text\x1b]52;c;clipboard\x07\r\x00\u202eend\n\t')
        for c in ('\x1b','\x07','\r','\x00','\u202e'): self.assertNotIn(c,s)
        self.assertIn('\\u001b',s); self.assertIn('\n\t',s)
    def test_filenames_cannot_forge_rows(self):
        self.assertEqual(gd.display_path('a\nb\tc'),'a\\nb\\tc')
    def test_sensitive_filenames(self):
        for p in ('.env','app/.env.local','x.p12','AuthKey_abc.p8','x.jks','x.keystore',
                  '.ssh/id_ed25519','.npmrc','google-services.json','GoogleService-Info.plist',
                  'secret-config.json','a/credentials/other.txt','my-service-account.json'):
            with self.subTest(p=p): self.assertTrue(gd.sensitive_path(p))
    def test_regular_files_visible(self):
        for p in ('App.tsx','README.md','app.json','package-lock.json','secretion.js'):
            self.assertFalse(gd.sensitive_path(p))
    def test_known_env_secret_redacted(self):
        r=ab.Redactor();r.add({'MY_TOKEN':'TOKEN_VALUE_FOR_TEST_123'})
        self.assertNotIn('TOKEN_VALUE_FOR_TEST_123',gd.masked_text('+abc TOKEN_VALUE_FOR_TEST_123 xyz',r))
    def test_private_key_masked(self):
        s=gd.masked_text('+-----BEGIN PRIVATE KEY-----\n+ABCDEF\n+-----END PRIVATE KEY-----\n')
        self.assertNotIn('ABCDEF',s)
    def test_assignment_line_redacted(self):
        for t in ('+  "password": "test-pass-123"','+const API_KEY="secret-string"',"-EXPO_TOKEN=abc"):
            self.assertIn('REDACTED',gd.masked_text(t))
    def test_github_google_url_masked(self):
        self.assertNotIn('ghp_abcXYZ123',gd.masked_text('+ghp_abcXYZ123'))
        self.assertNotIn('user:pass',gd.masked_text('https://user:pass@example.test/a'))
    def test_raw_parse_deletion_and_addition(self):
        zero=b'0'*40;one=b'1'*40
        data=b':100644 000000 '+one+b' '+zero+b' D\0a.js\0:000000 100644 '+zero+b' '+one+b' A\0b.js\0'
        r=gd.parse_raw(data);self.assertEqual([x['change'] for x in r],['D','A'])
    def test_raw_parse_invalid_fails_closed(self):
        with self.assertRaises(ValueError):gd.parse_raw(b':not a raw record\0x\0')
    def test_render_has_scope_and_state(self):
        text=gd.render({'run_id':'x','status':'failed','sections':[],'repo':'r'})
        self.assertIn('正常完了していません',text); self.assertIn('未追跡/無視',text)
        self.assertIn('承認待ちにはならず',text)


class GitDiffIntegrationTests(unittest.TestCase):
    setUp=fx.Tests.setUp
    tearDown=fx.Tests.tearDown
    make_project=fx.Tests.make_project
    builder=fx.Tests.builder
    remote_commit=fx.Tests.remote_commit
    run_builder=fx.Tests.run_builder
    base=sf.SafeGitUpdateTests.base
    simple_changes=sf.SafeGitUpdateTests.simple_changes

    def metadata(self):return json.loads((self.runner.directory/gd.JSON_NAME).read_text())
    def text(self):return (self.runner.directory/gd.TEXT_NAME).read_text()
    def sections(self):return {s['key']:s for s in self.metadata()['sections']}
    def disable_ui(self):self.cfg['open_git_diff_window']=False

    def test_fast_forward_reports_added_and_modified(self):
        self.disable_ui();self.remote_commit('new.txt','new source\n')
        old=fx.git(self.repo,'rev-parse','HEAD');b=self.builder();b.sync()
        d=self.metadata();self.assertEqual(d['from'],old)
        self.assertEqual(d['to'],fx.git(self.repo,'rev-parse','HEAD'))
        self.assertEqual(d['status'],'updated');self.assertIn('+new source',self.text())
        self.assertEqual(self.sections()['incoming']['total_files'],1)
        self.assertEqual(b.report['git_diff']['status'],'updated')
    def test_unchanged_explicit_diff_none(self):
        self.disable_ui();self.builder().sync()
        self.assertEqual(self.metadata()['status'],'up_to_date');self.assertIn('差分なし',self.text())
    def test_local_before_and_after_separate(self):
        self.disable_ui();self.simple_changes();self.builder().sync();s=self.sections()
        before=''.join(i.get('patch','') for i in s['local_before']['files'])
        after=''.join(i.get('patch','') for i in s['local_after']['files'])
        incoming=''.join(i.get('patch','') for i in s['incoming']['files'])
        self.assertIn('ITSAppUsesNonExemptEncryption',before)
        self.assertIn('ITSAppUsesNonExemptEncryption',after)
        self.assertNotIn('ITSAppUsesNonExemptEncryption',incoming)
        self.assertIn('0.96.3',incoming);self.assertEqual(self.metadata()['status'],'updated')
    def test_true_conflict_shows_not_applied_and_preserves_sources(self):
        self.disable_ui();p,base,rel=self.base();p.write_text(base.replace('"0.96.2"','"0.96.8"'))
        head=fx.git(self.repo,'rev-parse','HEAD');content=p.read_bytes()
        self.remote_commit(rel,base.replace('"0.96.2"','"0.96.3"'))
        with self.assertRaises(ab.BuildError):self.builder().sync()
        self.assertEqual(self.metadata()['status'],'failed');self.assertNotIn('local_after',self.sections())
        self.assertEqual(head,fx.git(self.repo,'rev-parse','HEAD'));self.assertEqual(content,p.read_bytes())
    def test_divergence_still_has_incoming_diff(self):
        self.disable_ui();self.remote_commit('remote.txt','remote\n')
        (self.repo/'local.txt').write_text('local\n');fx.git(self.repo,'add','local.txt');fx.git(self.repo,'commit','-m','own')
        with self.assertRaises(ab.BuildError):self.builder().sync()
        self.assertEqual(self.metadata()['status'],'failed');self.assertIn('remote.txt',self.text())
    def test_no_update_does_not_open_or_report(self):
        with patch.object(ab.diff_window,'open_window') as window:
            self.builder(no_update=True).sync()
        window.assert_not_called();self.assertFalse((self.runner.directory/gd.TEXT_NAME).exists())
    def test_config_disables_window_not_report(self):
        self.disable_ui()
        with patch.object(ab.diff_window,'open_window') as window:self.builder().sync()
        window.assert_not_called();self.assertTrue((self.runner.directory/gd.TEXT_NAME).is_file())
    def test_flag_disables_window_not_report(self):
        b=self.builder();b.args.no_diff_window=True
        with patch.object(ab.diff_window,'open_window') as window:b.sync()
        window.assert_not_called();self.assertTrue((self.runner.directory/gd.TEXT_NAME).exists())
    def test_default_opens_once_after_sync(self):
        with patch.object(ab.diff_window,'open_window',return_value=True) as window:self.builder().sync()
        window.assert_called_once_with(self.runner.directory)
    def test_window_failure_does_not_fail_sync(self):
        with patch.object(ab.diff_window,'open_window',side_effect=OSError('mock no GUI')):self.builder().sync()
        self.assertEqual(self.metadata()['status'],'up_to_date')
    def test_report_failure_does_not_change_git_update(self):
        self.disable_ui();self.remote_commit('new.txt','new\n')
        with patch.object(gd.GitDiffReport,'begin',side_effect=OSError('disk report error')):
            b=self.builder();b.sync()
        self.assertEqual(b.report['git_diff']['status'],'unavailable')
        self.assertEqual(fx.git(self.repo,'rev-parse','HEAD'),fx.git(self.repo,'rev-parse','origin/main'))
    def test_cancel_during_report_is_not_swallowed(self):
        head=fx.git(self.repo,'rev-parse','HEAD')
        with patch.object(gd.GitDiffReport,'begin',side_effect=ab.Cancelled('stop')),patch.object(ab.diff_window,'open_window') as window:
            with self.assertRaises(ab.Cancelled):self.builder().sync()
        window.assert_not_called();self.assertEqual(head,fx.git(self.repo,'rev-parse','HEAD'))
    def test_sensitive_file_body_omitted(self):
        self.disable_ui();self.remote_commit('credentials.json','{"private":"NEVER_SHOW_PRIVATE"}\n');self.builder().sync()
        self.assertIn('credentials.json',self.text());self.assertNotIn('NEVER_SHOW_PRIVATE',self.text())
        self.assertNotIn('NEVER_SHOW_PRIVATE',(self.runner.directory/gd.JSON_NAME).read_text())
    def test_binary_body_omitted(self):
        self.disable_ui();self.remote_commit('asset.png','NOT_ACTUALLY_PNG_FOR_TEST');self.builder().sync()
        self.assertIn('バイナリ',self.text());self.assertNotIn('NOT_ACTUALLY_PNG_FOR_TEST',self.text())
    def test_big_file_omitted(self):
        self.disable_ui();self.remote_commit('big.txt','x'*200)
        with patch.object(gd,'MAX_FILE_BYTES',100):self.builder().sync()
        self.assertIn('本文省略',self.text());self.assertNotIn('x'*200,self.text())
    def test_patch_truncation_explicit(self):
        self.disable_ui();self.remote_commit('long.txt','line\n'*100)
        with patch.object(gd,'MAX_PATCH_CHARS',30):self.builder().sync()
        self.assertTrue(self.sections()['incoming']['files'][0]['truncated']);self.assertIn('途中まで',self.text())
    def test_file_list_cap_explicit(self):
        self.disable_ui();self.remote_commit('new.txt','new\n')
        with patch.object(gd,'MAX_FILES',0):self.builder().sync()
        self.assertEqual(self.sections()['incoming']['omitted_files'],1);self.assertIn('残り1件',self.text())
    def test_reports_private_mode(self):
        self.disable_ui();self.builder().sync()
        for name in (gd.JSON_NAME,gd.TEXT_NAME):self.assertEqual(stat.S_IMODE((self.runner.directory/name).stat().st_mode),0o600)
    def test_no_raw_content_in_build_log(self):
        self.disable_ui();self.remote_commit('new.txt','SENTINEL_DIFF_ONLY');self.builder().sync()
        self.assertIn('SENTINEL_DIFF_ONLY',self.text());self.assertNotIn('SENTINEL_DIFF_ONLY',self.runner.log_path.read_text())
    def test_report_cannot_execute_external_diff_driver(self):
        self.disable_ui();self.remote_commit('new.txt','source\n')
        sentinel=self.root/'external-executed';fx.git(self.repo,'config','diff.external',f'touch {sentinel}')
        self.builder().sync();self.assertFalse(sentinel.exists())
    def test_report_snapshot_does_not_follow_later_files(self):
        self.disable_ui();self.remote_commit('new.txt','committed snapshot\n');self.builder().sync()
        before=self.text();(self.repo/'new.txt').write_text('later unrelated edit')
        self.assertEqual(before,self.text());self.assertNotIn('later unrelated edit',self.text())
    def test_prepare_report_does_not_mutate_head_or_index(self):
        self.disable_ui();p,base,rel=self.base();p.write_text(base+'\n')
        before=(fx.git(self.repo,'rev-parse','HEAD'),fx.git(self.repo,'diff'),fx.git(self.repo,'diff','--cached'))
        b=self.builder();head=before[0];r=gd.GitDiffReport(self.repo,self.runner.directory,b.git,self.runner.redactor)
        r.begin(head,head,'origin','main')
        self.assertEqual(before,(fx.git(self.repo,'rev-parse','HEAD'),fx.git(self.repo,'diff'),fx.git(self.repo,'diff','--cached')))
    def test_git_flags_no_pager_no_ext_no_textconv(self):
        self.disable_ui();self.remote_commit('new.txt','new\n');self.builder().sync()
        calls=[c for c,k in self.runner.calls if 'diff' in c and '--no-pager' in c]
        self.assertTrue(calls)
        for c in calls:
            self.assertIn('--no-ext-diff',c);self.assertIn('--no-textconv',c);self.assertIn('--no-color',c)
    def test_local_snapshot_never_calls_diff_window(self):
        self.cfg['repo']=str(self.root/'does-not-exist')
        b=self.builder();b.args.local=str(self.project);b.local_dir=self.project
        with patch.object(ab.diff_window,'open_window') as window:
            b.prepare_local()
        window.assert_not_called();self.assertFalse((self.runner.directory/gd.TEXT_NAME).exists())
        b.cleanup()

if __name__=='__main__':unittest.main()
