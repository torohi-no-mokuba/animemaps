#!/usr/bin/env python3
"""Local snapshots, native sources and opt-in Motion repair. No Expo/Apple calls.

AST tests use an already installed @babel/parser or acorn via NODE_PATH; no
network installation is performed. Set AM_TEST_PARSER_MODULES to an existing
node_modules directory when running tests outside an Expo project.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import animemaps_build as ab
import local_source as ls
import motion_fix as mf
import test_automation as fx

PURPOSE = ab.DEFAULTS['motion_permission_text']
PARSER_PATH = os.environ.get('AM_TEST_PARSER_MODULES', '')


def inspect_real(root, path, purpose):
    env = dict(os.environ)
    if PARSER_PATH:
        env['NODE_PATH'] = PARSER_PATH + os.pathsep + env.get('NODE_PATH', '')
    run = subprocess.run(['node', str(Path(__file__).with_name('inspect_motion.cjs')), str(root), str(path), purpose],
                         env=env, capture_output=True, text=True)
    if run.returncode:
        raise mf.MotionFixError(run.stderr.strip())
    return json.loads(run.stdout)


def parser_available():
    if not shutil.which('node'):
        return False
    with tempfile.TemporaryDirectory() as t:
        r = Path(t); (r/'package.json').write_text('{}'); (r/'app.config.js').write_text('module.exports={motionUsagePermission:false};')
        try: inspect_real(r, r/'app.config.js', PURPOSE)
        except mf.MotionFixError: return False
    return True


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.source=self.root/'AnimeMaps ローカル 0.96.6'
        self.source.mkdir()
        for name,obj in [('package.json',{}),('eas.json',{}),('app.json',{'expo':{}}),('package-lock.json',{'lockfileVersion':3})]:
            (self.source/name).write_text(json.dumps(obj))
        self.dest=self.root/'snapshot'
    def tearDown(self): self.tmp.cleanup()
    def make(self, path, text='test'):
        p=self.source/path; p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text);return p
    def test_validate_no_git_required(self):
        self.assertEqual(ls.validate_source(self.source), self.source)
    def test_verification_folder_rejected(self):
        (self.source/'package.json').unlink()
        with self.assertRaises(ls.LocalSourceError): ls.validate_source(self.source)
    def test_invalid_lock_rejected(self):
        (self.source/'package-lock.json').write_text('{}')
        with self.assertRaises(ls.LocalSourceError): ls.validate_source(self.source)
    def test_wrong_json_shape_rejected(self):
        (self.source/'package.json').write_text('[]')
        with self.assertRaises(ls.LocalSourceError): ls.validate_source(self.source)
    def test_forbidden_ancestor_rejected(self):
        with self.assertRaises(ls.LocalSourceError): ls.validate_source(self.source, [self.source/'tool-state'])
    def test_secret_cache_dependencies_and_old_artifacts_excluded(self):
        for name in ['.env.local','keys/release.p12','keys/AuthKey_abc.p8','credentials.json','secrets.env','old.ipa','app.aab','run.log','app.aab.sha256','node_modules/pkg/index.js','.git/config','ios/Pods/secret','ios/build/binary','android/app/build/binary','.expo/state.json']:
            self.make(name)
        keep=['App.tsx','assets/アイコン.png','plugins/withCustom.js','.gitignore','.easignore','scripts/preflight.mjs','ios/AnimeMaps/Info.plist','android/app/src/main/AndroidManifest.xml']
        for name in keep:self.make(name)
        snap=ls.create_snapshot(self.source,self.dest)
        for name in keep:self.assertIn(name,snap['files'])
        self.assertNotIn('.env.local',snap['files']);self.assertNotIn('.git/config',snap['files'])
        self.assertFalse((self.dest/'node_modules').exists())
        self.assertTrue((self.source/'.env.local').exists())
    def test_hash_stable_and_changes_with_contents(self):
        first=ls.inventory(self.source);self.assertEqual(ls.manifest_hash(first),ls.manifest_hash(ls.inventory(self.source)))
        self.make('App.tsx','new');self.assertNotEqual(ls.manifest_hash(first),ls.manifest_hash(ls.inventory(self.source)))
    def test_executable_preserved(self):
        script=self.make('scripts/build.sh');script.chmod(0o755)
        ls.create_snapshot(self.source,self.dest)
        self.assertTrue((self.dest/'scripts/build.sh').stat().st_mode & 0o100)
    def test_external_file_symlink_rejected(self):
        external=self.root/'private';external.write_text('PRIVATE')
        (self.source/'leak').symlink_to(external)
        with self.assertRaises(ls.LocalSourceError):ls.create_snapshot(self.source,self.dest)
    def test_directory_symlink_rejected(self):
        (self.source/'linked').symlink_to(self.root,target_is_directory=True)
        with self.assertRaises(ls.LocalSourceError):ls.create_snapshot(self.source,self.dest)
    def test_ignored_node_modules_symlink_is_not_followed(self):
        (self.source/'node_modules').symlink_to(self.root,target_is_directory=True)
        ls.create_snapshot(self.source,self.dest);self.assertFalse((self.dest/'node_modules').exists())
    def test_fifo_rejected_without_waiting(self):
        os.mkfifo(self.source/'pipe')
        with self.assertRaises(ls.LocalSourceError):ls.create_snapshot(self.source,self.dest)
    def test_nested_destination_rejected(self):
        with self.assertRaises(ls.LocalSourceError):ls.create_snapshot(self.source,self.source/'copy')
    def test_edited_seed_stops_second_copy(self):
        m=ls.create_snapshot(self.source,self.dest)
        (self.dest/'app.json').write_text('{"changed":true}')
        with self.assertRaises(ls.LocalSourceError):ls.clone_snapshot(self.dest,self.root/'second',m['sha256'])
    def test_second_platform_uses_frozen_snapshot(self):
        self.make('App.tsx','initial')
        m=ls.create_snapshot(self.source,self.dest)
        self.make('App.tsx','edit after start')
        a=ls.clone_snapshot(self.dest,self.root/'ios',m['sha256']);b=ls.clone_snapshot(self.dest,self.root/'android',m['sha256'])
        self.assertEqual((a/'App.tsx').read_text(),'initial');self.assertEqual((b/'App.tsx').read_text(),'initial')
    def test_change_during_copy_stops(self):
        self.make('App.tsx','old')
        real=ls.shutil.copyfileobj
        def change(*a,**kw):
            real(*a,**kw);self.make('App.tsx','modified')
        with patch.object(ls.shutil,'copyfileobj',side_effect=change):
            with self.assertRaises(ls.LocalSourceError):ls.create_snapshot(self.source,self.dest)
    def test_existing_output_never_overwritten(self):
        self.dest.mkdir();(self.dest/'important').write_text('old')
        with self.assertRaises(FileExistsError):ls.create_snapshot(self.source,self.dest)
        self.assertEqual((self.dest/'important').read_text(),'old')


@unittest.skipUnless(parser_available(), 'AST tests require installed Babel parser/acorn (AM_TEST_PARSER_MODULES)')
class MotionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.project=self.root/'source';self.project.mkdir()
        (self.project/'package.json').write_text('{}');(self.project/'app.json').write_text('{"expo":{}}')
        self.file=self.project/'app.config.js';self.file.write_text('module.exports=({config}) => ({...config, motionUsagePermission: false});')
        self.backup=self.root/'backups'
    def tearDown(self):self.tmp.cleanup()
    def apply(self,purpose=PURPOSE):return mf.apply(self.project,purpose,self.backup,inspect_real)
    def test_false_repaired_and_backed_up(self):
        before=self.file.read_bytes();records=self.apply();self.assertEqual(len(records),1)
        self.assertIn(PURPOSE,self.file.read_text());self.assertEqual((self.backup/'app.config.js.before').read_bytes(),before)
    def test_single_and_double_quoted_property_supported(self):
        for quote in ["'",'"']:
            self.file.write_text('module.exports={'+quote+'motionUsagePermission'+quote+':false};')
            out=inspect_real(self.project,self.file,PURPOSE);self.assertTrue(out['changed'])
    def test_comments_strings_regex_template_not_changed(self):
        original='// motionUsagePermission: false,\nconst s="motionUsagePermission: false,";\nconst r=/motionUsagePermission:false/;\nconst t=`motionUsagePermission:false`;\nmodule.exports={};'
        self.file.write_text(original);self.assertEqual(self.apply(),[]);self.assertEqual(self.file.read_text(),original)
    def test_nonempty_existing_description_preserved(self):
        text="module.exports={motionUsagePermission:'Existing correct usage'};";self.file.write_text(text)
        self.assertEqual(self.apply(),[]);self.assertEqual(self.file.read_text(),text)
    def test_other_permissions_stay_false(self):
        self.file.write_text('module.exports={faceIDPermission:false, motionUsagePermission:false, isIosBackgroundLocationEnabled:false};')
        self.apply();self.assertIn('faceIDPermission:false',self.file.read_text());self.assertIn('isIosBackgroundLocationEnabled:false',self.file.read_text())
    def test_unicode_offsets(self):
        self.file.write_text('const 日本語="😀近くのイベント"; module.exports={motionUsagePermission:false};')
        self.apply();self.assertIn('😀近くのイベント',self.file.read_text());self.assertIn(PURPOSE,self.file.read_text())
    def test_duplicate_candidates_stop(self):
        original='module.exports={a:{motionUsagePermission:false},b:{motionUsagePermission:false}};';self.file.write_text(original)
        with self.assertRaises(mf.MotionFixError):self.apply()
        self.assertEqual(self.file.read_text(),original)
    def test_invalid_js_stops_without_static_write(self):
        self.file.write_text('module.exports={motionUsagePermission:false,,};')
        static=self.project/'app.json';static.write_text(json.dumps({'expo':{'plugins':[['expo-location',{'motionUsagePermission':False}]]}}));before=static.read_bytes()
        with self.assertRaises(mf.MotionFixError):self.apply()
        self.assertEqual(static.read_bytes(),before)
    def test_static_plugin_false_updated(self):
        self.file.write_text('module.exports=({config})=>config;')
        p=self.project/'app.json';p.write_text(json.dumps({'expo':{'plugins':[['expo-location',{'motionUsagePermission':False,'locationAlwaysPermission':False}]],'extra':{'keep':123}}}))
        self.apply();d=json.loads(p.read_text())['expo'];self.assertEqual(d['plugins'][0][1]['motionUsagePermission'],PURPOSE);self.assertIs(d['plugins'][0][1]['locationAlwaysPermission'],False);self.assertEqual(d['extra']['keep'],123)
    def test_repeat_no_changes_no_rewrite(self):
        self.apply();before=self.file.read_bytes();self.assertEqual(self.apply(),[]);self.assertEqual(self.file.read_bytes(),before)
    def test_invalid_purpose_rejected(self):
        for text in ['',None,'\n',123]:
            with self.assertRaises(mf.MotionFixError):self.apply(text)
    def test_dynamic_value_not_guessed(self):
        self.file.write_text('module.exports={motionUsagePermission:process.env.MOTION};')
        self.assertEqual(self.apply(),[])
    def test_missing_parser_clear_error(self):
        # Empty module resolution environment; isolate from global test modules.
        with patch.dict(os.environ, {'NODE_PATH':''}):
            global PARSER_PATH
            saved=PARSER_PATH;PARSER_PATH=''
            try:
                with self.assertRaises(mf.MotionFixError):inspect_real(self.project,self.file,PURPOSE)
            finally:PARSER_PATH=saved


class LocalBuildTests(unittest.TestCase):
    setUp=fx.Tests.setUp
    tearDown=fx.Tests.tearDown
    make_project=fx.Tests.make_project
    def builder(self,target='both',action='run',fix=False):
        local=self.root/'ダウンロード済み 0.96.6'
        if not local.exists():shutil.copytree(self.project,local)
        args=SimpleNamespace(local=str(local),fix_motion=fix,project=None,no_update=False,target=target,action=action)
        self.cfg['repo']=str(self.root/'DOES_NOT_EXIST')
        b=fx.FixtureBuilder(args,self.cfg,self.runner)
        if PARSER_PATH:b.env['NODE_PATH']=PARSER_PATH
        return b
    def execute(self,b):
        try:
            with patch.object(ab.sys,'platform','darwin'):b.execute()
        finally:b.cleanup()
    def test_non_git_both_artifacts_saved_in_input_folder(self):
        b=self.builder();self.execute(b)
        self.assertEqual(b.report['source_mode'],'local');self.assertIsNone(b.report['git_commit'])
        for p in ('ios','android'):
            f=Path(b.report['platforms'][p]['file']);self.assertEqual(f.parent,b.local_dir);self.assertIn('snapshot-',f.name)
        self.assertFalse(any(cmd[0]=='git' for cmd,kw in self.runner.calls))
        self.assertFalse((b.local_dir/'.git').exists())
        self.assertFalse(b.local_seed.exists())
    def test_check_no_build_numbers_or_artifacts(self):
        b=self.builder(action='check');self.execute(b)
        self.assertEqual(b.report['status'],'checks_passed');self.assertFalse(list(b.local_dir.glob('*.ipa')))
        self.assertFalse(any(cmd[0]=='npx' and cmd[3]=='build' and '--local' in cmd for cmd,kw in self.runner.calls))
    def test_original_source_unchanged(self):
        b=self.builder();before=ls.inventory(b.local_dir);self.execute(b)
        self.assertEqual(before,ls.inventory(b.local_dir))
    def test_env_reader_and_platform_have_explicit_non_vcs_roots(self):
        b=self.builder();self.execute(b)
        for cmd,kw in self.runner.calls:
            if cmd[0]=='npx':
                self.assertEqual(kw['env']['EAS_NO_VCS'],'1');self.assertEqual(kw['env']['EAS_PROJECT_ROOT'],str(kw['cwd']))
    def test_android_only_not_blocked_by_ios_motion(self):
        b=self.builder(target='android');p=b.local_dir/'app.json';d=json.loads(p.read_text());d['expo']['plugins']=[['expo-location',{'motionUsagePermission':False}]];p.write_text(json.dumps(d))
        self.execute(b);self.assertEqual(b.report['platforms']['android']['status'],'succeeded')
    def test_explicit_inspection_only_motion_false_stops(self):
        self.cfg["auto_fix_known_issues"] = False
        b=self.builder(target='ios');p=b.local_dir/'app.json';d=json.loads(p.read_text());d['expo']['plugins']=[['expo-location',{'motionUsagePermission':False}]];p.write_text(json.dumps(d))
        with self.assertRaisesRegex(ab.BuildError,'--fix-motion'):self.execute(b)
    @unittest.skipUnless(parser_available(),'parser needed')
    def test_fix_flag_repairs_copy_and_preserves_source(self):
        b=self.builder(fix=True);p=b.local_dir/'app.json';d=json.loads(p.read_text());d['expo']['plugins']=[['expo-location',{'motionUsagePermission':False}]];p.write_text(json.dumps(d))
        before=p.read_bytes();self.execute(b);self.assertEqual(p.read_bytes(),before)
        self.assertTrue(b.report['source_adjustments']['ios'])
        self.assertIn('-configfix-', b.report['platforms']['ios']['file'])
        self.assertEqual(b.report['source_adjustments']['android'], [])
    @unittest.skipUnless(parser_available(),'parser needed')
    def test_fix_flag_does_not_skip_final_ipa_check(self):
        b=self.builder(target='ios',fix=True);self.runner.missing_motion=True
        with self.assertRaisesRegex(ab.BuildError,'完成IPA'):self.execute(b)
    def test_missing_package_lock_does_not_fallback_to_git(self):
        b=self.builder();(b.local_dir/'package-lock.json').unlink()
        with self.assertRaises(ab.BuildError):self.execute(b)
        self.assertFalse(any(cmd[0]=='git' for cmd,kw in self.runner.calls))
    def test_explicit_local_ignores_latest_repo_version(self):
        b=self.builder(target='android');self.execute(b)
        self.assertEqual(b.report['project'],b.local_dir.name)
    def test_existing_ipa_kept_and_not_copied(self):
        b=self.builder(target='ios');old=b.local_dir/'old.ipa';old.write_bytes(b'old')
        self.execute(b);self.assertEqual(old.read_bytes(),b'old')
        manifest=json.loads((self.runner.directory/'local-source-manifest.json').read_text());self.assertNotIn('old.ipa',manifest['files'])
    def test_native_sources_kept_in_local_input_snapshot(self):
        b=self.builder(target='ios');native=b.local_dir/'ios/AnimeMaps/Info.plist';native.parent.mkdir(parents=True);native.write_text('native')
        b.prepare_local();copy=b.make_worktree('test');self.assertTrue((copy/'ios/AnimeMaps/Info.plist').is_file());b.cleanup();self.assertTrue(native.is_file())
    def test_repair_method_refuses_original_source(self):
        b=self.builder(fix=True);b.output_project=b.local_dir
        with self.assertRaises(ab.BuildError):b.repair_motion(b.local_dir,{},'ios')
    def test_process_environment_no_vcs_not_leaked_to_git_mode(self):
        with patch.dict(os.environ,{'EAS_NO_VCS':'1','EAS_PROJECT_ROOT':'/wrong'}):
            env=ab.base_environment();self.assertNotIn('EAS_NO_VCS',env);self.assertNotIn('EAS_PROJECT_ROOT',env)


class LocalStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.local=self.root/'local folder';self.local.mkdir()
        for f in ['package.json','eas.json','app.json']:(self.local/f).write_text('{}')
        (self.local/'package-lock.json').write_text('{"lockfileVersion":3}')
        self.state=self.root/'state';self.config=self.root/'config'
    def tearDown(self):self.tmp.cleanup()
    def test_start_forwards_absolute_source_and_fix_flag(self):
        old=Path.cwd();os.chdir(self.local)
        try:
            proc=SimpleNamespace(pid=123)
            with patch.object(ab,'STATE_DIR',self.state),patch.object(ab,'CONFIG_DIR',self.config),patch.object(ab.sys,'platform','darwin'),patch.object(ab.subprocess,'Popen',return_value=proc) as popen,contextlib.redirect_stdout(io.StringIO()):
                ab.main(['start','both','--local','.','--fix-motion','--no-log-window','--no-summary'])
            command=popen.call_args.args[0];self.assertEqual(command[command.index('--local')+1],str(self.local));self.assertIn('--fix-motion',command)
        finally:os.chdir(old)
    def test_local_and_project_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):ab.main(['start','both','--local',str(self.local),'--project','x'])
    def test_missing_local_fails_before_launch(self):
        with patch.object(ab.subprocess,'Popen') as popen:
            with self.assertRaises(OSError):ab.main(['start','both','--local',str(self.root/'missing')])
            popen.assert_not_called()

if __name__=='__main__':unittest.main()
