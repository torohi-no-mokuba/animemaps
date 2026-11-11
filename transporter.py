#!/usr/bin/env python3
"""Optional Mac Studio Transporter handoff + conservative readiness notification.

No upload API, no credentials, no Deliver/Verify button presses. UI permission
failures/unknown layouts must never be interpreted as readiness. Separate from
build success; this helper cannot turn an otherwise valid IPA into a failure.
"""
from __future__ import annotations
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
import build_control
import transporter_native

BUNDLE = 'com.apple.TransporterApp'
VERSION = '1.0.12'
SETTINGS = 'transporter.json'
CURRENT = 'transporter-current.json'
REQUEST = 'transporter-request.json'
STATUS = 'transporter-status.json'
NOTICE = 'transporter-notification.json'
HANDOFF = 'transporter-handoff.json'
LABELS = {'Deliver', 'デリバリ'}
PREFS = {'Preferences', 'Settings', '環境設定', '設定'}
WAIT = {'Wait for Selection', '選択を待機'}
GROUPS = {'AXGroup', 'AXRow', 'AXLayoutArea', 'AXCollectionItem', 'AXLayoutItem', 'AXCell'}
BLOCKED_WORDS = re.compile(r'(?:\berror\b|\bfailed\b|\bwarning\b|\buploading\b|\bverifying\b|\bdelivering\b|\bsign[ -]?in\b|エラー|失敗|警告|アップロード中|検証中|デリバリ中|サインイン|ログイン)', re.I)

class TransporterError(RuntimeError): pass
class TransientUIError(TransporterError): pass
class WatchCancelled(TransporterError): pass

def now(): return dt.datetime.now().astimezone().isoformat(timespec='seconds')
def read(p):
    try:
        if Path(p).stat().st_size > 1024*1024: return {}
        d=json.loads(Path(p).read_text(encoding='utf-8'))
        return d if isinstance(d,dict) else {}
    except (OSError,ValueError): return {}

def write(p,d):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    q=p.with_name('.'+p.name+'.'+uuid.uuid4().hex)
    with q.open('x',encoding='utf-8') as f:
        os.chmod(q,0o600); json.dump(d,f,ensure_ascii=False,indent=2); f.write('\n')
    os.replace(q,p)

def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def words(n):
    return [str(n[k]).strip() for k in ('name','description','value','label')
            if isinstance(n.get(k),(str,int)) and str(n[k]).strip()]

def walk(n, path=()):
    yield path,n
    for i,c in enumerate(n.get('children',[])):
        if isinstance(c,dict):yield from walk(c,path+(i,))

def nodes(s):
    for i,w in enumerate(s.get('windows',[])):
        if isinstance(w,dict):yield from walk(w,(i,))

def blocked_snapshot(s):
    if not isinstance(s,dict) or s.get('bundle_id')!=BUNDLE or s.get('complete') is not True or not isinstance(s.get('windows'),list) or not s['windows']:
        return 'UIを完全に取得できません（権限・ログイン・対応画面を確認してください）'
    for _,n in nodes(s):
        if (n.get('modal') is True or n.get('role') in ('AXSheet','AXSecureTextField')
            or n.get('subrole') in ('AXDialog','AXSystemDialog','AXSecureTextField')):
            return 'Transporterにダイアログまたはログイン画面があります'
    return None

def manual_preference(s):
    return not blocked_snapshot(s) and transporter_native.manual_preference(s)


def is_deliver(n):
    return n.get('role')=='AXButton' and any(
        transporter_native.norm(x).casefold() in {'deliver','デリバリ'} for x in words(n))


def identity(n, target):
    # Require exact version/build pair in a single field, never a number
    # somewhere else on the screen. English/Japanese labelled pairs accepted.
    texts=[]; pair_nodes=0; static_pair_nodes=0; pairs=set(); version_nodes=0; build_nodes=0
    for _,c in walk(n):
        # Only leaf-level display fields, not aggregate parent labels. This
        # prevents matching the identity of a delivered sibling to another
        # card's only remaining Deliver button.
        if c.get('role') in ('AXStaticText','AXImage','AXLink','AXButton'):
            ws=words(c); texts.extend(ws)
            node_pairs=[m.groups() for x in ws for m in re.finditer(
                r'(?<![\w.])(\d+(?:\.\d+){1,3})\s*[（(]\s*(\d+(?:\.\d+){0,3})\s*[)）]',x)]
            if node_pairs:
                pair_nodes+=1;pairs.update(node_pairs)
                if c.get('role')=='AXStaticText':static_pair_nodes+=1
            if any(re.fullmatch(r'(?:Version|バージョン)\s*[:：]?\s*\d+(?:\.\d+){0,3}', x, re.I) for x in ws):version_nodes+=1
            if any(re.fullmatch(r'(?:Build|ビルド)\s*[:：]?\s*\d+(?:\.\d+){0,3}', x, re.I) for x in ws):build_nodes+=1
    # Native AXImage accessibility labels sometimes repeat the adjacent text.
    # Permit only one real static pair plus identical image/link annotations;
    # two static rows or different pairs remain ambiguous and are rejected.
    if (len(pairs)>1 or (pair_nodes>1 and static_pair_nodes!=1)
        or version_nodes>1 or build_nodes>1):return None
    v=re.escape(str(target['version'])); b=re.escape(str(target['build']))
    pair=re.compile(r'(?<![\w.])'+v+r'\s*[（(]\s*'+b+r'\s*[)）](?!\d)')
    version_label=re.compile(r'^(?:Version|バージョン)\s*[:：]?\s*'+v+r'$',re.I)
    build_label=re.compile(r'^(?:Build|ビルド)\s*[:：]?\s*'+b+r'$',re.I)
    has_pair=any(pair.search(x) for x in texts) or (
        any(version_label.fullmatch(x) for x in texts) and any(build_label.fullmatch(x) for x in texts))
    if not has_pair and not pairs:
        # Alternative native layout: separate static version and '(build)' fields.
        version_fields=[words(c) for _,c in walk(n) if c.get('role')=='AXStaticText'
                        and any(re.fullmatch(r'\d+(?:\.\d+){1,3}',x) for x in words(c))]
        build_fields=[words(c) for _,c in walk(n) if c.get('role')=='AXStaticText'
                      and any(re.fullmatch(r'[（(]\s*\d+(?:\.\d+){0,3}\s*[)）]',x) for x in words(c))]
        has_pair=(len(version_fields)==1 and len(build_fields)==1
                  and str(target['version']) in version_fields[0]
                  and any(re.fullmatch(r'[（(]\s*'+b+r'\s*[)）]',x) for x in build_fields[0]))
    # File name is generated by the builder and checked against its report.
    file_hit=any(x==target['filename'] or x.endswith('/'+target['filename']) for x in texts)
    bundle_hit=target['bundle_id'] in texts
    name_hit=any(x in target.get('names',[]) for x in texts)
    if not has_pair: return None
    if file_hit: return 'filename+version+build'
    if bundle_hit: return 'bundle+version+build'
    if name_hit: return 'name+version+build'
    return None

def candidates(s,target,allow_name=False):
    if blocked_snapshot(s):return []
    result={}
    for wp,w in enumerate(s['windows']):
        if w.get('minimized') is True or w.get('hidden') is True:continue
        if transporter_native.window_is_preferences(w):continue
        for path,g in walk(w,(wp,)):
            if g.get('role') not in GROUPS or g.get('hidden') is True:continue
            all_nodes=list(walk(g,path))
            buttons=[(p,n) for p,n in all_nodes if is_deliver(n)]
            if len(buttons)!=1:continue
            how=identity(g,target)
            if not how or (how=='name+version+build' and not allow_name):continue
            bp,button=buttons[0]
            # Smallest identity+button container wins. Never borrow a button
            # from a different sibling card or from the whole window.
            record={'button_path':list(bp),'how':how,'enabled':button.get('enabled') is True,
                    'visible':not any(n.get('hidden') is True for p,n in all_nodes if tuple(bp[:len(p)])==tuple(p)),
                    'blocked':any(n.get('role')=='AXProgressIndicator' or BLOCKED_WORDS.search('\n'.join(words(n)))
                                  or re.search(r'\bdelivered\b|デリバリ済み','\n'.join(words(n)),re.I)
                                  for _,n in all_nodes if n.get('hidden') is not True),'size':len(all_nodes)}
            key=tuple(bp)
            if key not in result or record['size']<result[key]['size']:result[key]=record
    return list(result.values())

def assess(s,target,allow_name=False):
    reason=blocked_snapshot(s)
    if reason:return {'ready':False,'reason':reason}
    if len(matching_existing_rows(s,target))>1:
        return {'ready':False,'reason':'同じIPA識別情報の項目が複数あります。重複履歴を確認してください'}
    matches=candidates(s,target,allow_name)
    if len(matches)!=1:return {'ready':False,'reason':'今回のIPAと対応する1項目を特定できません（未追加・複数一致・未対応レイアウト）'}
    m=matches[0]
    if not m['enabled'] or not m['visible'] or m['blocked']:
        return {'ready':False,'reason':'対象のデリバリが無効、非表示、検証中、または警告・エラーがあります'}
    return {'ready':True,'reason':'対象IPAの有効なデリバリを確認','identity':m['how'],'button_path':m['button_path']}

def matching_existing_rows(s, target):
    """Identify existing same-version rows, including already delivered entries.

    Unlike candidates(), this does not require a Deliver button. A delivered
    row must not be mistaken for an empty list and cause a duplicate addition.
    Names are allowed here ONLY to block an ambiguous handoff, not to notify.
    """
    if blocked_snapshot(s):return []
    found=[]
    for i,w in enumerate(s['windows']):
        if transporter_native.window_is_preferences(w):continue
        for path,g in walk(w,(i,)):
            if g.get('role') not in GROUPS:continue
            how=identity(g,target)
            if how:found.append((path,g,how))
    # Keep deepest complete identity containers, avoid double-counting row/cell.
    deepest=[x for x in found if not any(len(y[0])>len(x[0]) and y[0][:len(x[0])]==x[0] for y in found)]
    return [{'path':list(p),'how':how,'has_deliver':any(
              is_deliver(n) for _,n in walk(g))}
            for p,g,how in deepest]

class MacAdapter:
    def __init__(self,script=None):
        self.script=Path(script or Path(__file__).with_name('transporter_ui.js'))
        match=re.fullmatch(r'transporter-ui-([0-9a-f]{32})\.js',self.script.name)
        self.native_script=(self.script.with_name('transporter-native-'+match[1]+'.py')
                            if match else Path(__file__).with_name('transporter_native.py'))
    def check_gui(self):
        if sys.platform!='darwin':raise TransporterError('Mac Studio上で実行してください')
        if os.stat('/dev/console').st_uid!=os.getuid():raise TransporterError('同じユーザーでMac Studioのデスクトップへログインしてください')
    def call(self,action,*args):
        self.check_gui()
        r=subprocess.run(['/usr/bin/osascript','-l','JavaScript',str(self.script),action,*map(str,args)],
                         capture_output=True,text=True,timeout=25)
        try: data=json.loads(r.stdout)
        except ValueError: data={}
        if r.returncode or not data or data.get('error'):
            if action=='notify':
                raise TransporterError('macOSへの通知要求が失敗しました。通知設定・同じGUIユーザーでの実行を確認してください')
            raise TransporterError('Transporter画面を取得できません。アクセシビリティ／オートメーション許可・ログイン・画面構造を確認してください')
        return data
    def native(self,action):
        self.check_gui()
        if action not in ('startup','snapshot','preferences','close-preferences','diagnose'):
            raise TransporterError('不明なネイティブ画面操作です')
        r=subprocess.run([sys.executable,'-u',str(self.native_script),action],
                         capture_output=True,text=True,timeout=45)
        try:data=json.loads(r.stdout)
        except ValueError:data={}
        if r.returncode or not data or data.get('error'):
            # Native helper returns constant, privacy-safe errors (no UI text).
            detail=data.get('error','ネイティブ画面読み取りに失敗しました')
            raise (TransientUIError if data.get('retryable') is True else TransporterError)(str(detail)[:500])
        return data
    def snapshot(self):return self.native('snapshot')
    def diagnose(self):return self.native('diagnose')
    def ensure_started(self,cancel=None,progress=None,timeout=90,sleep=time.sleep,clock=time.monotonic):
        """Launch by bundle ID without a document, then wait for a usable GUI."""
        cancel=cancel or (lambda:False)
        progress=progress or (lambda _message:None)
        if cancel():raise WatchCancelled('Transporter起動前に停止しました')
        self.check_gui()
        progress('Transporterを起動します。まだIPAは渡していません')
        r=subprocess.run(['/usr/bin/open','-b',BUNDLE],capture_output=True,timeout=15)
        if r.returncode:raise TransporterError('Mac StudioにTransporterが見つからないか起動できません')
        deadline=clock()+timeout;stable=0;pid=None;last='起動直後の画面を待機中'
        while clock()<deadline:
            if cancel():raise WatchCancelled('Transporter起動待ちを中断しました')
            try:
                probe=self.native('startup')
                if probe.get('ready') is True and type(probe.get('pid')) is int:
                    stable=stable+1 if pid==probe['pid'] else 1;pid=probe['pid']
                    if stable>=2:return probe
                else:stable=0;pid=None
                last=probe.get('reason','起動直後の画面を待機中')
            except (TransientUIError,subprocess.TimeoutExpired):
                stable=0;pid=None;last='画面取得が一時的に失敗しました。起動完了を待っています'
            progress(last)
            end=min(deadline,clock()+0.5)
            while clock()<end:
                if cancel():raise WatchCancelled('Transporter起動待ちを中断しました')
                sleep(min(0.1,max(0,end-clock())))
        raise TransporterError('Transporter起動待ちが時間上限になりました。'+str(last))

    def manual_check(self,prepared=False,cancel=None):
        cancel=cancel or (lambda:False)
        if not prepared:self.ensure_started(cancel=cancel,progress=lambda x:print('[Transporter起動] '+x,flush=True))
        if cancel():raise WatchCancelled('設定確認前に停止しました')
        # Only open/close preferences. NEVER set auto-delivery or click Deliver.
        if not manual_preference(self.native('preferences')):
            raise TransporterError('「パッケージ追加時：選択を待機」をUIから確認できません。Transporterの設定を確認してください。IPAは渡していません')
        if cancel():raise WatchCancelled('設定確認中に停止しました')
        if self.native('close-preferences').get('closed') is not True:
            raise TransporterError('設定ウィンドウを閉じられないためIPAを渡していません')
    def add(self,path):
        # Open request is not evidence that the file was added. Snapshot
        # matching below must succeed before any readiness notification.
        r=subprocess.run(['/usr/bin/open','-b',BUNDLE,str(path)],capture_output=True,timeout=15)
        if r.returncode:raise TransporterError('TransporterへIPA追加要求を送れませんでした')
    def notify(self,target):
        return self.call('notify','AnimeMaps：デリバリできます',
                         f"バージョン {target['version']}／ビルド {target['build']} の送信操作を開始できます。Transporterで確認してください。")
    def test(self):return self.call('notify','AnimeMaps Build：通知テスト',
                                   'Mac Studioの通知テストです。デリバリ状態はまだ確認していません。')

def enabled(config_dir):return read(Path(config_dir)/SETTINGS).get('enabled') is True

def configure(config_dir,turn_on,adapter=None,state_dir=None):
    path=Path(config_dir)/SETTINGS
    if turn_on:
        a=adapter or MacAdapter()
        if state_dir:
            with (Path(state_dir)/'transporter-ui.lock').open('a+') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:raise TransporterError('Transporter監視中です。transporter-stop後に設定してください')
                a.manual_check();a.test()
        else:a.manual_check();a.test()
    write(path,{'enabled':bool(turn_on),'updated_at':now(),'destination':'mac-studio',
                'automatic_delivery':False})
    print('Transporter自動追加・準備通知を有効化しました。通知テストはMac Studio画面で確認してください。' if turn_on
          else 'Transporter連携を無効化しました。')

def target_from_report(directory,expected_bundle):
    report=read(Path(directory)/'report.json'); ios=report.get('platforms',{}).get('ios',{})
    if report.get('run_id')!=Path(directory).name or report.get('action')=='check' or ios.get('status')!='succeeded':
        raise TransporterError('この実行には検査・保存済みのiOS成果物がありません')
    path=Path(ios.get('file','')).expanduser()
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.suffix.lower()!='.ipa':
        raise TransporterError('検査済みIPAの実ファイルを確認できません')
    if path.parent.resolve()!=Path(report.get('output_directory','')).resolve():raise TransporterError('IPA保存先がレポートと違います')
    if digest(path)!=ios.get('sha256'):raise TransporterError('IPAがビルド後に変化しています。渡しません')
    with zipfile.ZipFile(path) as z:
        items=[n for n in z.namelist() if re.fullmatch(r'Payload/[^/]+\.app/Info\.plist',n)]
        if len(items)!=1 or z.getinfo(items[0]).file_size>1024*1024:raise TransporterError('IPAメタデータを特定できません')
        info=plistlib.loads(z.read(items[0]))
    bundle=info.get('CFBundleIdentifier');v=str(info.get('CFBundleShortVersionString',''));b=str(info.get('CFBundleVersion',''))
    if bundle!=expected_bundle or not re.fullmatch(r'\d+(?:\.\d+){0,3}',v) or not re.fullmatch(r'\d+(?:\.\d+){0,3}',b):
        raise TransporterError('IPAのBundle ID／バージョン／ビルド番号を確認できません')
    if v!=str(ios.get('app_version')) or b!=str(ios.get('build_number')):raise TransporterError('IPAメタデータがレポートと違います')
    names=[n for n in (info.get('CFBundleDisplayName'),info.get('CFBundleName')) if isinstance(n,str) and n.strip()]
    return {'path':str(path),'filename':path.name,'sha256':ios['sha256'],'version':v,'build':b,
            'bundle_id':bundle,'names':list(dict.fromkeys(names))}

def select_run(state_dir,rid=None):
    if rid:return build_control.directory_for(Path(state_dir),rid)
    cur=read(Path(state_dir)/CURRENT)
    if cur.get('run_id'):return build_control.directory_for(Path(state_dir),cur['run_id'])
    record=read(Path(state_dir)/'latest.json') or read(Path(state_dir)/'latest-start.json')
    if not record.get('run_id'):raise TransporterError('まだ実行履歴がありません')
    return build_control.directory_for(Path(state_dir),record['run_id'])

def notification_done(record,target):
    return record.get('sha256')==target['sha256'] and record.get('notification_requested') is True


def handoff_provenance(directory,target):
    """Only our recorded, completed open request permits name-only row matching."""
    h=read(Path(directory)/HANDOFF)
    return (h.get('run_id')==Path(directory).name and h.get('target')==target
            and h.get('baseline_absent') is True and h.get('open_requested') is True)


def enqueue(directory,state_dir,expected_bundle,spawn=True,retry_notification=False):
    directory=Path(directory);target=target_from_report(directory,expected_bundle)
    previous=read(directory/REQUEST)
    if (not retry_notification and previous.get('target',{}).get('sha256')==target['sha256']
            and notification_done(read(directory/NOTICE),target)):
        return {'status':'notification_already_attempted','run_id':directory.name}
    token=uuid.uuid4().hex
    # In-flight helpers use their own UI code copy even if tool is updated.
    script=directory/('transporter-ui-'+token+'.js')
    shutil.copyfile(Path(__file__).with_name('transporter_ui.js'),script);os.chmod(script,0o600)
    native=directory/('transporter-native-'+token+'.py')
    shutil.copyfile(Path(__file__).with_name('transporter_native.py'),native);os.chmod(native,0o600)
    request={'run_id':directory.name,'token':token,'created_at':now(),'target':target,
             'max_wait_seconds':1200,'poll_seconds':4,'stable_checks':2,
             'retry_notification':bool(retry_notification)}
    write(directory/REQUEST,request)
    write(directory/STATUS,{'status':'queued','run_id':directory.name,'token':token,'updated_at':now()})
    write(Path(state_dir)/CURRENT,{'run_id':directory.name,'token':token})
    if spawn:
        # Intentionally detached: Android compilation continues while this
        # bounded watcher waits. It observes the existing per-run cancel flag.
        with (directory/'transporter.log').open('ab') as log:
            try:
                subprocess.Popen([sys.executable,'-u',str(Path(__file__).resolve()),'watch',
                                  '--state-dir',str(state_dir),'--run-id',directory.name,'--token',token],
                                 stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                                 start_new_session=True,close_fds=True)
            except OSError:
                write(directory/STATUS,{'status':'unavailable','run_id':directory.name,'token':token,
                                        'detail':'監視プロセスを起動できませんでした','updated_at':now()})
                raise
    return {'status':'queued','run_id':directory.name,'token':token}

def is_cancelled(directory,state_dir,token):
    current=read(Path(state_dir)/CURRENT)
    if current!={'run_id':Path(directory).name,'token':token}:return True
    if read(Path(directory)/REQUEST).get('token')!=token:return True
    if (Path(directory)/('transporter-stop-'+token+'.json')).exists():return True
    if build_control.requested(Path(directory)):return True
    status=read(Path(directory)/'completion.json').get('status')
    return status in ('cancelled','rejected')

def monitor(directory,state_dir,token,adapter=None,sleep=time.sleep,clock=time.monotonic):
    directory=Path(directory);r=read(directory/REQUEST)
    if r.get('token')!=token or r.get('run_id')!=directory.name:return 1
    a=adapter or MacAdapter(directory/('transporter-ui-'+token+'.js'))
    def update(status,detail=''):
        if read(directory/REQUEST).get('token')!=token:return
        write(directory/STATUS,{'run_id':directory.name,'token':token,'status':status,'detail':detail,
              'version':r['target']['version'],'build':r['target']['build'],'updated_at':now()})
        print(status+': '+detail,flush=True)
    cancel=lambda:is_cancelled(directory,state_dir,token)
    def pause(seconds):
        end=clock()+seconds
        while clock()<end:
            if cancel():return False
            sleep(min(0.25,max(0,end-clock())))
        return not cancel()
    try:
        # One watcher may drive Transporter at a time. Old requests observe
        # CURRENT changing and exit; no process names/PIDs are blindly killed.
        lock=Path(state_dir)/'transporter-ui.lock'
        with lock.open('a+') as held:
            deadline=clock()+30
            while True:
                if cancel():update('cancelled');return 0
                try:fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:
                    if clock()>deadline:raise TransporterError('別のTransporter処理が操作中です')
                    pause(0.25)
            target=target_from_report(directory,r['target']['bundle_id'])
            if target!=r['target']:raise TransporterError('準備中に対象IPAが変化しました')
            if cancel():update('cancelled');return 0
            update('launching','Transporter起動・操作可能な画面になるまで待機中。IPAはまだ渡していません')
            a.ensure_started(cancel=cancel,progress=lambda message:update('launching',message))
            if cancel():update('cancelled');return 0
            update('checking_preferences','起動確認済み。選択を待機を確認中。まだIPAは渡していません')
            a.manual_check(prepared=True,cancel=cancel)
            if cancel():update('cancelled');return 0
            before=a.snapshot()
            if blocked_snapshot(before):raise TransporterError(blocked_snapshot(before))
            existing=matching_existing_rows(before,target)
            old=candidates(before,target,True)
            if existing and not old:
                raise TransporterError('同じバージョン・ビルドの既存項目がありますが、デリバリ待ちとは確認できません。デリバリ済み履歴などを確認してください。重複追加・準備完了通知はしていません')
            # Do not infer identity from a pre-existing app-name/version row.
            proven=handoff_provenance(directory,target)
            allow_name=not old or proven
            if old and (len(old)!=1 or (old[0]['how']!='filename+version+build' and not proven)):
                raise TransporterError('同じバージョン・ビルドの項目が既にあります。今回のIPAか自動判別できないため追加しません')
            if not old:
                # Recheck bytes immediately before handoff.
                if digest(target['path'])!=target['sha256']:raise TransporterError('IPAが変更されています')
                if cancel():update('cancelled');return 0
                write(directory/HANDOFF,{'run_id':directory.name,'token':token,'target':target,
                      'baseline_absent':not existing,'open_requested':False,'requested_at':now()})
                a.add(target['path'])
                write(directory/HANDOFF,{'run_id':directory.name,'token':token,'target':target,
                      'baseline_absent':not existing,'open_requested':True,'requested_at':now()})
            update('waiting','IPA追加要求済み。対象項目の有効なデリバリを確認中')
            deadline=clock()+min(3600,max(1,int(r.get('max_wait_seconds',1200))))
            stable=0;signature=None;last_reason='対象IPAがまだ確認できません';attempts=0
            while clock()<deadline:
                if cancel():update('cancelled');return 0
                try:result=assess(a.snapshot(),target,allow_name)
                except (TransientUIError,subprocess.TimeoutExpired):
                    result={'ready':False,'reason':'Transporterの画面取得を再試行中です'}
                if result['ready']:
                    key=(result['identity'],target['sha256'],target['version'],target['build'])
                    stable=stable+1 if key==signature else 1;signature=key
                else:
                    stable=0;signature=None
                    if result['reason']!=last_reason:update('waiting',result['reason'])
                    last_reason=result['reason']
                if stable>=max(2,int(r.get('stable_checks',2))):
                    if cancel():update('cancelled');return 0
                    if digest(target['path'])!=target['sha256']:raise TransporterError('検出中にIPAが変更されました')
                    # A successful request is deduplicated. Failed 1.0.10 claims
                    # must NOT permanently suppress the notification on retry.
                    sent=read(directory/NOTICE)
                    if notification_done(sent,target) and not (r.get('retry_notification') is True and sent.get('token')!=token):
                        update('notification_already_attempted','同じIPAの通知要求は成功済みです。表示はMac Studioの通知設定を確認してください');return 0
                    attempts+=1
                    notice={'run_id':directory.name,'token':token,'sha256':target['sha256'],
                            'identity':result['identity'],'attempts':attempts,
                            'claimed_at':now(),'notification_requested':False,'state':'sending'}
                    write(directory/NOTICE,notice)
                    if cancel():update('cancelled');return 0
                    update('notifying','デリバリ可能を確認。Mac Studioへ通知を送信中')
                    try:
                        answer=a.notify(target)
                        if answer.get('notification_requested') is not True:
                            raise TransporterError('通知要求の完了を確認できません')
                    except subprocess.TimeoutExpired:
                        notice.update(state='uncertain',failed_at=now());write(directory/NOTICE,notice)
                        update('notification_uncertain','通知の応答が時間切れです。表示された可能性もあるため自動再送しません。未表示なら transporter-open で再確認・再試行できます');return 1
                    except (TransporterError,OSError) as exc:
                        notice.update(state='failed',failed_at=now());write(directory/NOTICE,notice)
                        if attempts>=3:
                            update('notification_failed','デリバリ可能ですが通知要求が3回失敗しました。transporter-test とMac Studioの通知設定を確認してください');return 1
                        update('notification_retry','通知要求を再試行します。デリバリ可能状態をもう一度確認します')
                        stable=0;signature=None
                    else:
                        notice.update(state='requested',notification_requested=True,requested_at=now())
                        write(directory/NOTICE,notice)
                        update('ready_notification_requested','デリバリ可能を確認し、Mac Studioへ通知を要求しました。バナーの実表示は通知設定に依存します');return 0
                if not pause(float(r.get('poll_seconds',4))):update('cancelled');return 0
            update('not_confirmed',last_reason+'。準備完了通知は出していません');return 1
    except WatchCancelled:
        update('cancelled','Transporter連携を中断しました');return 0
    except (TransporterError,OSError,ValueError,subprocess.SubprocessError,zipfile.BadZipFile,plistlib.InvalidFileException) as e:
        update('unavailable',str(e)[:600]);return 1

def check_delivery_state(version=None, build=None):
    log_dir = Path('/private/tmp/transporter-logs')
    if not log_dir.is_dir(): return None
    logs = sorted(log_dir.glob('Transporter_*.txt'), key=lambda p: p.stat().st_mtime, reverse=True)
    if not logs: return None
    try:
        latest = logs[0]
        size = latest.stat().st_size
        with latest.open('r', encoding='utf-8', errors='replace') as f:
            if size > 300 * 1024:
                f.seek(size - 300 * 1024)
            content = f.read()
        target_token = f"({build})" if build else None
        for line in reversed(content.splitlines()):
            if target_token and target_token not in line and 'import state' not in line and 'Show Progress:' not in line:
                continue
            if "is in import state 'VALID'" in line or 'VALID_BINARY' in line or 'BETA_INTERNAL_TESTING' in line:
                return 'アップロード完了・App Store Connect処理完了 (VALID / 内部テスト準備完了)'
            if "is in import state 'PROCESSING'" in line or 'PROCESSING' in line:
                return 'アップロード完了・App Store Connectにて処理中 (PROCESSING)'
            if 'Show Progress: App Store Connectにアップロード中' in line:
                return 'App Store Connectへアップロード中…'
            if 'Show Progress: パッケージを分析中' in line:
                return 'パッケージを分析中…'
        return None
    except Exception:
        return None

def status(state_dir,rid=None):
    d=select_run(state_dir,rid);s=read(d/STATUS)
    rep=read(d/'report.json')
    ios=rep.get('platforms',{}).get('ios',{})
    v=s.get('version') or ios.get('app_version')
    b=s.get('build') or ios.get('build_number')
    print('実行ID:',d.name)
    if v and b:
        print(f'対象アプリ: Version {v} ({b})')
    ds=check_delivery_state(v,b)
    if ds:
        print('デリバリ状態:', ds)
    print('Transporter:',s.get('status'))
    if s.get('detail'):
        print(s.get('detail',''))
    notice=read(d/NOTICE)
    if notice:print('通知要求:',notice.get('state','旧形式'),' / 成功:',notice.get('notification_requested',False))
    print('ログ:',d/'transporter.log');return 0

def stop(state_dir,rid=None):
    d=select_run(state_dir,rid);r=read(d/REQUEST)
    if not r.get('token'):print('停止するTransporter監視はありません');return 0
    write(d/('transporter-stop-'+r['token']+'.json'),{'requested_at':now()})
    print('Transporter監視の停止を要求しました。ビルド・Transporterアプリ・手動開始済みの送信は停止しません');return 0

def main(argv=None):
    p=argparse.ArgumentParser();p.add_argument('action',choices=['watch']);p.add_argument('--state-dir',required=True)
    p.add_argument('--run-id',required=True);p.add_argument('--token',required=True);a=p.parse_args(argv)
    if not re.fullmatch(r'[0-9a-f]{32}',a.token):raise TransporterError('識別子が不正です')
    d=build_control.directory_for(Path(a.state_dir),a.run_id)
    return monitor(d,Path(a.state_dir),a.token)

if __name__=='__main__':
    try:raise SystemExit(main())
    except (TransporterError,build_control.ControlError,OSError,ValueError) as e:
        print('Transporter監視停止: '+str(e),file=sys.stderr);raise SystemExit(1)
