#!/usr/bin/env python3
"""1.0.6 known repairs. Real AST/Node evaluation and disposable Git; no EAS/Apple calls."""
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

import known_repairs as kr
import animemaps_build as ab
import test_automation as fx

PARSER = os.environ.get('AM_TEST_PARSER_MODULES', '')
PURPOSE = ab.DEFAULTS['motion_permission_text']
DOMAIN = 'applinks:animemaps.com'
MESSAGE = 'Production builds require GOOGLE_SERVICES_JSON containing a valid Firebase Android client for com.animemaps.app.'
GUARD = "if (productionBuild && !validGoogleServicesFile) { throw new Error(" + json.dumps(MESSAGE) + "); }"
HELPER = Path(__file__).with_name('inspect_repairs.cjs')

def env():
    e = dict(os.environ)
    if PARSER: e['NODE_PATH'] = PARSER + os.pathsep + e.get('NODE_PATH', '')
    return e

def inspect_dynamic(project, file, request):
    p = subprocess.run(['node',str(HELPER),str(project),str(file),json.dumps(request)],env=env(),capture_output=True,text=True)
    if p.returncode: raise kr.RepairError(p.stderr.strip())
    return json.loads(p.stdout)

def evaluate(project, platform='ios', production=True, valid=False):
    script = '''const fs=require('node:fs'); const p=process.argv[1]; const config=JSON.parse(fs.readFileSync(p+'/app.json')).expo;
try { const f=require(p+'/app.config.js'); const result=typeof f==='function'?f({config}):f; console.log(JSON.stringify(result)); }
catch(e) { console.error(e.message); process.exit(3); }'''
    e=env();e.update(EAS_BUILD_PLATFORM=platform,PRODUCTION='1' if production else '',VALID='1' if valid else '')
    p=subprocess.run(['node','-e',script,str(project)],env=e,capture_output=True,text=True)
    return p

class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.project=self.root/'run/source-ios';self.project.mkdir(parents=True)
        (self.project/'package.json').write_text('{}')
        self.static=self.project/'app.json';self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN]},'extra':{'keep':True}}}))
        self.dynamic=self.project/'app.config.js';self.dynamic.write_text('module.exports=({config})=>config;')
        self.counter=0
    def tearDown(self): self.tmp.cleanup()
    def apply(self, request):
        plans=kr.plan(self.project,request,inspect_dynamic);self.counter+=1
        return kr.commit(plans,self.root/'run/backups'/str(self.counter),self.project,self.root/'run')
    def data(self): return json.loads(self.static.read_text())['expo']
    def test_known_firebase_only_ios_exemption(self):
        self.dynamic.write_text("module.exports=({config})=>{const productionBuild=!!process.env.PRODUCTION;const validGoogleServicesFile=!!process.env.VALID;"+GUARD+"return config;};")
        self.assertNotEqual(evaluate(self.project).returncode,0)
        records=self.apply({'firebase_ios':True});self.assertTrue(records)
        self.assertEqual(evaluate(self.project,'ios').returncode,0)
        self.assertIn(MESSAGE,evaluate(self.project,'android').stderr)
        self.assertIn(MESSAGE,evaluate(self.project,'').stderr)
        self.assertEqual(evaluate(self.project,'android',valid=True).returncode,0)
        self.assertEqual(evaluate(self.project,'ios',production=False).returncode,0)
    def test_firebase_already_ios_guarded_unchanged(self):
        for guard in ["productionBuild && process.env.EAS_BUILD_PLATFORM !== 'ios' && !validGoogleServicesFile", "productionBuild && process.env.EAS_BUILD_PLATFORM === 'android' && !validGoogleServicesFile"]:
            self.dynamic.write_text('module.exports=()=>{if ('+guard+') {throw new Error('+json.dumps(MESSAGE)+');}};')
            before=self.dynamic.read_bytes();self.assertEqual(self.apply({'firebase_ios':True}),[]);self.assertEqual(self.dynamic.read_bytes(),before)
    def test_firebase_preview_untouched(self):
        code="module.exports=()=>{"+GUARD.replace('productionBuild','previewBuild')+"};";self.dynamic.write_text(code)
        self.assertEqual(self.apply({'firebase_ios':True}),[]);self.assertEqual(self.dynamic.read_text(),code)
    def test_firebase_other_statements_not_changed(self):
        code='module.exports=()=>{'+GUARD.replace('throw new Error','audit();throw new Error')+'};';self.dynamic.write_text(code)
        self.assertEqual(self.apply({'firebase_ios':True}),[])
    def test_firebase_other_message_not_changed(self):
        self.dynamic.write_text('module.exports=()=>{'+GUARD.replace(MESSAGE,'Something else')+'};');self.assertEqual(self.apply({'firebase_ios':True}),[])
    def test_firebase_complex_condition_not_guessed(self):
        self.dynamic.write_text('module.exports=()=>{'+GUARD.replace('productionBuild &&','productionBuild && requireOther &&')+'};');self.assertEqual(self.apply({'firebase_ios':True}),[])
    def test_firebase_repeated_idempotent(self):
        self.dynamic.write_text('module.exports=()=>{'+GUARD+'};');self.apply({'firebase_ios':True});before=self.dynamic.read_bytes();self.assertEqual(self.apply({'firebase_ios':True}),[]);self.assertEqual(self.dynamic.read_bytes(),before)
    def test_firebase_multiple_guards_stop(self):
        self.dynamic.write_text('module.exports=()=>{'+GUARD+GUARD+'};');before=self.dynamic.read_bytes()
        with self.assertRaises(kr.RepairError):self.apply({'firebase_ios':True})
        self.assertEqual(self.dynamic.read_bytes(),before)
    def test_motion_only_false_changed(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:false, faceIDPermission:false};')
        self.apply({'motion':True,'purpose':PURPOSE});self.assertIn(json.dumps(PURPOSE),self.dynamic.read_text());self.assertIn('faceIDPermission:false',self.dynamic.read_text())
    def test_motion_valid_description_preserved(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:"Already valid"};');before=self.dynamic.read_bytes();self.assertEqual(self.apply({'motion':True,'purpose':PURPOSE}),[]);self.assertEqual(self.dynamic.read_bytes(),before)
    def test_motion_comments_strings_and_unicode_preserved(self):
        self.dynamic.write_text('// motionUsagePermission:false\nconst 日本語="😀 motionUsagePermission:false"; module.exports={motionUsagePermission:false};')
        self.apply({'motion':True,'purpose':PURPOSE});text=self.dynamic.read_text();self.assertIn('// motionUsagePermission:false',text);self.assertIn('😀 motionUsagePermission:false',text);self.assertIn(PURPOSE,text)
    def test_motion_dynamic_value_not_guessed(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:process.env.MOTION};');self.assertEqual(self.apply({'motion':True,'purpose':PURPOSE}),[])
    def test_static_motion_repaired(self):
        d={'expo':{'plugins':[['expo-location',{'motionUsagePermission':False,'locationAlwaysPermission':False}]],'other':1}};self.static.write_text(json.dumps(d))
        self.apply({'motion':True,'purpose':PURPOSE});data=self.data();self.assertEqual(data['plugins'][0][1]['motionUsagePermission'],PURPOSE);self.assertFalse(data['plugins'][0][1]['locationAlwaysPermission']);self.assertEqual(data['other'],1)
    def test_static_other_plugin_motion_not_changed(self):
        self.static.write_text(json.dumps({'expo':{'plugins':[['other',{'motionUsagePermission':False}]]}}));self.assertEqual(self.apply({'motion':True,'purpose':PURPOSE}),[])
    def test_motion_multiple_candidates_stops(self):
        self.dynamic.write_text('module.exports={a:{motionUsagePermission:false},b:{motionUsagePermission:false}};')
        with self.assertRaises(kr.RepairError):self.apply({'motion':True,'purpose':PURPOSE})
    def test_motion_bad_purpose_rejected(self):
        for text in ['', 'a\nb', None, ' '*5, 'x'*2001]:
            with self.assertRaises(kr.RepairError):self.apply({'motion':True,'purpose':text})
    def test_static_domain_dedupe_preserves_order(self):
        self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN,DOMAIN,'webcredentials:animemaps.com',DOMAIN]},'other':1}}))
        self.apply({'static_domains':True});self.assertEqual(self.data()['ios']['associatedDomains'],[DOMAIN,'webcredentials:animemaps.com']);self.assertEqual(self.data()['other'],1)
    def test_dynamic_domains_production_and_preview_kept(self):
        self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN,DOMAIN]}}}))
        self.dynamic.write_text("module.exports=({config})=>{const productionBuild=!!process.env.PRODUCTION;const previewBuild=!productionBuild;const previewAssociatedDomains=['applinks:preview.example','applinks:preview.example'];return {...config,ios:{...config.ios,associatedDomains:productionBuild ? (config.ios?.associatedDomains || []) : (previewBuild ? previewAssociatedDomains : [])}};};")
        self.apply({'domains':True,'static_domains':True})
        self.assertEqual(json.loads(evaluate(self.project).stdout)['ios']['associatedDomains'],[DOMAIN])
        self.assertEqual(json.loads(evaluate(self.project,production=False).stdout)['ios']['associatedDomains'],['applinks:preview.example'])
        self.assertIn('previewBuild',self.dynamic.read_text())
    def test_dynamic_domain_literal_keeps_unique_values(self):
        self.dynamic.write_text("module.exports={ios:{associatedDomains:['a','a','b']}};");self.apply({'domains':True});self.assertEqual(json.loads(evaluate(self.project).stdout)['ios']['associatedDomains'],['a','b'])
    def test_domains_idempotent(self):
        self.dynamic.write_text("module.exports={ios:{associatedDomains:['a','a']}};");self.apply({'domains':True});before=self.dynamic.read_bytes();self.assertEqual(self.apply({'domains':True}),[]);self.assertEqual(self.dynamic.read_bytes(),before)
    def test_ambiguous_domains_no_partial_writes(self):
        self.dynamic.write_text("module.exports={ios:{associatedDomains:['a']},other:{associatedDomains:['b']}};");self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN,DOMAIN]}}}));before=self.static.read_bytes()
        with self.assertRaises(kr.RepairError):self.apply({'domains':True,'static_domains':True})
        self.assertEqual(self.static.read_bytes(),before)
    def test_invalid_js_no_static_change(self):
        self.dynamic.write_text('module.exports={,,};');self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN,DOMAIN]}}}));before=self.static.read_bytes()
        with self.assertRaises(kr.RepairError):self.apply({'domains':True,'static_domains':True})
        self.assertEqual(self.static.read_bytes(),before)
    def test_duplicate_json_keys_rejected(self):
        self.static.write_text('{"expo":{"ios":{},"ios":{}}}')
        with self.assertRaises(kr.RepairError):kr.read_static(self.project)
    def test_invalid_json_constants_rejected(self):
        self.static.write_text('{"expo":{"x":NaN}}')
        with self.assertRaises(kr.RepairError):kr.read_static(self.project)
    def test_backup_private_and_hashes_valid(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:false};');before=self.dynamic.read_bytes();r=self.apply({'motion':True,'purpose':PURPOSE})
        self.assertEqual(r[0]['before_sha256'],kr.digest(before));self.assertEqual(r[0]['after_sha256'],kr.digest(self.dynamic.read_bytes()))
        for f in (self.root/'run/backups/1').iterdir(): self.assertEqual(f.stat().st_mode & 0o777,0o600)
    def test_changed_since_inspect_stops(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:false};');plans=kr.plan(self.project,{'motion':True,'purpose':PURPOSE},inspect_dynamic);self.dynamic.write_text('new user value')
        with self.assertRaises(kr.RepairError):kr.commit(plans,self.root/'run/bak',self.project,self.root/'run')
        self.assertEqual(self.dynamic.read_text(),'new user value')
    def test_outside_snapshot_write_rejected(self):
        plans=[{'path':self.dynamic,'before':self.dynamic.read_bytes(),'after':b'x','findings':[]}]
        with self.assertRaises(kr.RepairError):kr.commit(plans,self.root/'backup',self.project,self.root/'unrelated')
    def test_symlink_config_rejected(self):
        self.dynamic.unlink();self.dynamic.symlink_to(self.static)
        with self.assertRaises(kr.RepairError):self.apply({'domains':True})
    def test_plan_does_not_execute_config(self):
        sentinel=self.root/'unexpected';self.dynamic.write_text('require("fs").writeFileSync('+json.dumps(str(sentinel))+',"bad");module.exports={motionUsagePermission:false};')
        kr.plan(self.project,{'motion':True,'purpose':PURPOSE},inspect_dynamic);self.assertFalse(sentinel.exists())
    def test_second_file_write_error_rolls_back_first(self):
        self.dynamic.write_text('module.exports={motionUsagePermission:false};');self.static.write_text(json.dumps({'expo':{'plugins':[['expo-location',{'motionUsagePermission':False}]]}}));before=[self.dynamic.read_bytes(),self.static.read_bytes()]
        plans=kr.plan(self.project,{'motion':True,'purpose':PURPOSE},inspect_dynamic);original=os.replace;calls=[0]
        def fail_second(a,b):
            calls[0]+=1
            if calls[0]==2: raise OSError('fixture')
            return original(a,b)
        with patch.object(kr.os,'replace',side_effect=fail_second):
            with self.assertRaises(OSError):kr.commit(plans,self.root/'run/backup',self.project,self.root/'run')
        self.assertEqual([self.dynamic.read_bytes(),self.static.read_bytes()],before)

class InspectionTests(unittest.TestCase):
    setUp=PlannerTests.setUp;tearDown=PlannerTests.tearDown;data=PlannerTests.data
    def inspect(self,data=None,platform='ios'):
        return kr.inspect_config(self.project,data if data is not None else self.data(),platform,[DOMAIN])
    def test_valid_unchanged(self):self.assertEqual(self.inspect(),{'motion':False,'domains':False,'static_domains':False})
    def test_missing_domains_stop(self):
        with self.assertRaises(kr.RepairError):self.inspect({'ios':{'associatedDomains':[]}})
    def test_unknown_domains_stop_even_with_duplicates(self):
        with self.assertRaises(kr.RepairError):self.inspect({'ios':{'associatedDomains':[DOMAIN,'applinks:evil.example',DOMAIN]}})
    def test_bad_domain_types_stop(self):
        for d in [None, 'abc', [1], [''], [DOMAIN,None]]:
            with self.assertRaises(kr.RepairError):self.inspect({'ios':{'associatedDomains':d}})
    def test_duplicate_domains_detected(self):self.assertTrue(self.inspect({'ios':{'associatedDomains':[DOMAIN,DOMAIN]}})['domains'])
    def test_static_duplicates_detected_when_final_clean(self):
        self.static.write_text(json.dumps({'expo':{'ios':{'associatedDomains':[DOMAIN,DOMAIN]}}}));self.assertTrue(self.inspect({'ios':{'associatedDomains':[DOMAIN]}})['static_domains'])
    def test_motion_false_ios_detected(self):
        d=self.data();d['plugins']=[['expo-location',{'motionUsagePermission':False}]];self.assertTrue(self.inspect(d)['motion'])
    def test_android_does_not_repair_motion(self):
        d=self.data();d['plugins']=[['expo-location',{'motionUsagePermission':False}]];self.assertFalse(self.inspect(d,'android')['motion'])
    def test_multiple_location_plugins_stop(self):
        d=self.data();d['plugins']=[['expo-location',{'motionUsagePermission':False}]]*2
        with self.assertRaises(kr.RepairError):self.inspect(d)

class AutoIntegrationTests(unittest.TestCase):
    setUp=fx.Tests.setUp;tearDown=fx.Tests.tearDown;make_project=fx.Tests.make_project
    builder=fx.Tests.builder;run_builder=fx.Tests.run_builder
    def setUp(self):
        fx.Tests.setUp(self)
        if PARSER: self.old_nodepath=os.environ.get('NODE_PATH');os.environ['NODE_PATH']=PARSER
    def tearDown(self):
        if PARSER:
            if self.old_nodepath is None:os.environ.pop('NODE_PATH',None)
            else:os.environ['NODE_PATH']=self.old_nodepath
        fx.Tests.tearDown(self)
    def bad_static(self):
        p=self.project/'app.json';d=json.loads(p.read_text());d['expo']['ios']['associatedDomains']*=2;d['expo']['plugins']=[['expo-location',{'motionUsagePermission':False}]];p.write_text(json.dumps(d));return p
    def test_default_both_repairs_without_flag_and_source_unchanged(self):
        p=self.bad_static();before=p.read_bytes();b=self.builder();self.run_builder(b)
        self.assertEqual(b.report['status'],'succeeded');self.assertEqual(p.read_bytes(),before)
        for platform in ('ios','android'):self.assertTrue(b.report['config_checks'][platform]['rechecked']);self.assertTrue(b.report['source_adjustments'][platform])
        self.assertIn('-configfix-',b.report['platforms']['ios']['file'])
    def test_default_check_repairs_but_no_build(self):
        self.bad_static();b=self.builder(action='check');self.run_builder(b);self.assertEqual(b.report['status'],'checks_passed');self.assertFalse(list(self.project.glob('*.ipa')))
    def test_normal_config_no_changes(self):
        b=self.builder();self.run_builder(b);self.assertEqual(b.report['source_adjustments'],{'ios':[],'android':[]})
    def test_no_auto_fix_flag_stops(self):
        self.bad_static();b=self.builder();b.args.no_auto_fix=True
        with self.assertRaises(ab.BuildError):self.run_builder(b)
    def test_unknown_domain_stops_before_any_build(self):
        p=self.bad_static();d=json.loads(p.read_text());d['expo']['ios']['associatedDomains'].append('applinks:unknown.invalid');p.write_text(json.dumps(d));b=self.builder()
        with self.assertRaises(ab.BuildError):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_missing_motion_string_still_stops(self):
        p=self.project/'app.json';d=json.loads(p.read_text());d['expo']['ios'].pop('infoPlist');p.write_text(json.dumps(d));b=self.builder()
        with self.assertRaisesRegex(ab.BuildError,'Motion'):self.run_builder(b)
    def test_final_ipa_still_required_after_repair(self):
        self.bad_static();self.runner.missing_motion=True;b=self.builder()
        with self.assertRaisesRegex(ab.BuildError,'完成IPA'):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_android_missing_firebase_still_stops(self):
        self.firebase.unlink();b=self.builder(target='android')
        with self.assertRaisesRegex(ab.BuildError,'Firebase'):self.run_builder(b)
    def test_android_wrong_firebase_package_stops(self):
        self.firebase.write_text('{"client":[]}');b=self.builder(target='android')
        with self.assertRaisesRegex(ab.BuildError,'package'):self.run_builder(b)
    def test_preflight_failure_after_repairs_still_stops(self):
        self.bad_static();self.runner.bad_preflight=True;b=self.builder()
        with self.assertRaises(ab.CommandError):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_inspect_repair_recheck_order(self):
        self.bad_static();b=self.builder();states=[];orig=b.persist
        def persist():states.append(b.report['phase']);orig()
        b.persist=persist;self.run_builder(b)
        self.assertLess(states.index('config_inspection'),states.index('config_repair'))
        self.assertLess(states.index('config_repair'),states.index('config_recheck'))
        self.assertLess(states.index('config_recheck'),states.index('preflight'))
    def test_only_isolated_copy_accepted(self):
        b=self.builder();b.output_project=self.project
        with self.assertRaises(ab.BuildError):b.inspect_repair_and_validate(self.project,{},'ios',self.cfg['expected_project_id'])
    def test_unchanged_valid_motion_text_is_preserved(self):
        p=self.bad_static();d=json.loads(p.read_text());d['expo']['plugins'][0][1]['motionUsagePermission']='既存の正しい説明';p.write_text(json.dumps(d));b=self.builder();self.run_builder(b)
        changes=[c for r in b.report['source_adjustments']['ios'] for c in r['changes']];self.assertFalse(any('motion' in c['kind'] for c in changes))
    def test_start_forwards_inspection_only_flag(self):
        with patch.object(ab.sys,'platform','darwin'),patch.object(ab.subprocess,'Popen',return_value=SimpleNamespace(pid=123)) as po,contextlib.redirect_stdout(io.StringIO()):
            ab.main(['start','ios','--no-auto-fix','--no-log-window','--no-summary'])
        self.assertIn('--no-auto-fix',po.call_args.args[0])


class RealConfigRunner(fx.FakeRunner):
    """Evaluate dynamic app config in real Node; EAS/network/build remain mocked."""
    def command(self, command, **kwargs):
        if list(command)[:3] == ['node','node_modules/expo/bin/cli','config']:
            self.calls.append((list(command),kwargs))
            script='''const fs=require('fs');const root=process.argv[1];const data=JSON.parse(fs.readFileSync(root+'/app.json'));const f=require(root+'/app.config.js');const result=typeof f==='function'?f({config:data.expo}):f;process.stdout.write(JSON.stringify(result));'''
            result=subprocess.run(['node','-e',script,str(kwargs['cwd'])],env=kwargs['env'],capture_output=True)
            if result.returncode: raise ab.CommandError('dynamic config failed (fixture)')
            return result.stdout,0
        return super().command(command,**kwargs)

class RealConfigIntegrationTests(unittest.TestCase):
    make_project=fx.Tests.make_project;builder=fx.Tests.builder;run_builder=fx.Tests.run_builder
    def setUp(self):
        fx.Tests.setUp(self)
        self.runner.log.close();self.runner=RealConfigRunner(self.state/'runs'/'20261002-120000-123abc')
        self.old_nodepath=os.environ.get('NODE_PATH')
        if PARSER:os.environ['NODE_PATH']=PARSER
    def tearDown(self):
        if self.old_nodepath is None:os.environ.pop('NODE_PATH',None)
        else:os.environ['NODE_PATH']=self.old_nodepath
        fx.Tests.tearDown(self)
    def dynamic(self, extra=''):
        return """module.exports=({config})=>{
const productionBuild=process.env.ANIMEMAPS_RELEASE_MODE==='production';
const validGoogleServicesFile=Boolean(process.env.GOOGLE_SERVICES_JSON);
"""+GUARD+"""
const result={...config,ios:{...config.ios,associatedDomains:[...(config.ios?.associatedDomains||[]),'applinks:animemaps.com']},plugins:[['expo-location',{motionUsagePermission:false}]]};
"""+extra+"return result;};"
    def test_all_three_on_real_js_in_local_source_without_git(self):
        local=self.root/'real local';shutil.copytree(self.project,local);(local/'app.config.js').write_text(self.dynamic())
        args=SimpleNamespace(local=str(local),project=None,no_update=False,target='ios',action='check',fix_motion=False)
        self.cfg['repo']=str(self.root/'no-repo');self.cfg['firebase_path']=str(self.root/'missing.json')
        before={p.name:p.read_bytes() for p in local.iterdir() if p.is_file()}
        b=fx.FixtureBuilder(args,self.cfg,self.runner);self.run_builder(b)
        self.assertEqual(b.report['status'],'checks_passed')
        records=b.report['source_adjustments']['ios'];kinds={c['kind'] for r in records for c in r['changes']}
        self.assertEqual(kinds,{'firebase_ios_guard','motion_false','domains_expression_dedupe'})
        self.assertTrue(b.report['config_checks']['ios']['rechecked'])
        for n,v in before.items():self.assertEqual((local/n).read_bytes(),v)
        self.assertFalse(any(cmd[0]=='git' for cmd,kw in self.runner.calls))
    def test_git_both_use_source_repairs_by_platform(self):
        p=self.project/'app.config.js';p.write_text(self.dynamic());before=p.read_bytes();b=self.builder();self.run_builder(b)
        self.assertEqual(b.report['status'],'succeeded');self.assertEqual(p.read_bytes(),before)
        ios={c['kind'] for r in b.report['source_adjustments']['ios'] for c in r['changes']}
        android={c['kind'] for r in b.report['source_adjustments']['android'] for c in r['changes']}
        self.assertIn('firebase_ios_guard',ios);self.assertIn('motion_false',ios)
        self.assertEqual(android,{'domains_expression_dedupe'})
    def test_unsupported_motion_expression_stops(self):
        (self.project/'app.config.js').write_text(self.dynamic().replace('motionUsagePermission:false','motionUsagePermission:!productionBuild'))
        b=self.builder(target='ios')
        with self.assertRaisesRegex(ab.BuildError,'再検査'):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_reintroduced_domains_after_expression_repair_stops(self):
        (self.project/'app.config.js').write_text(self.dynamic("result.ios.associatedDomains.push('applinks:animemaps.com');"))
        b=self.builder(target='ios')
        with self.assertRaisesRegex(ab.BuildError,'再検査'):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_unknown_firebase_guard_stops_without_guess(self):
        (self.project/'app.config.js').write_text(self.dynamic().replace('productionBuild && !validGoogleServicesFile','productionBuild && !validGoogleServicesFile && true'))
        self.cfg['firebase_path']=str(self.root/'absent');b=self.builder(target='ios')
        with self.assertRaises(ab.CommandError):self.run_builder(b)
        self.assertEqual(b.report['source_adjustments']['ios'],[])
    def test_changed_identity_not_repaired(self):
        (self.project/'app.config.js').write_text(self.dynamic("result.ios.bundleIdentifier='not.animemaps';"));b=self.builder(target='ios')
        with self.assertRaisesRegex(ab.BuildError,'bundleIdentifier'):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))
    def test_no_correct_domains_does_not_add_expected_domain(self):
        (self.project/'app.config.js').write_text(self.dynamic().replace("associatedDomains:[...(config.ios?.associatedDomains||[]),'applinks:animemaps.com']","associatedDomains:[]"));b=self.builder(target='ios')
        with self.assertRaisesRegex(ab.BuildError,'欠落'):self.run_builder(b)
        self.assertFalse(list(self.project.glob('*.ipa')))

if __name__=='__main__':unittest.main()
