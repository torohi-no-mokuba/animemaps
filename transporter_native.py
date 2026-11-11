#!/usr/bin/env python3
"""Native macOS AX reader for Transporter (Python 3.9+, standard library only).

Read AXWindows/AXChildren/AXContents directly, rather than System Events'
uiElements projection. No screenshots, OCR, pointer positioning or login fields.
Only two allowlisted actions exist: open Settings menu, close Settings window.
No Verify/Deliver click, setting writes, IPA opening, notification or upload here.
The stdout snapshot is an ephemeral IPC payload; use diagnose for shareable output.
"""
from __future__ import annotations
import argparse
import collections
import ctypes as C
import json
import os
import re
import signal
import subprocess
import sys
import time

BUNDLE = 'com.apple.TransporterApp'
PREFS = {'設定', '環境設定', 'Preferences', 'Settings'}
WAIT = {'選択を待機', 'Wait for Selection'}
AUTO = {'検証してデリバリ', 'Verify and Deliver', '検証', 'Verify'}
PACKAGE = {'パッケージ追加時', 'When a Package Is Added', 'When a package is added'}
OTHER_PREFS = {'デリバリ履歴', 'Delivery History', '転送プロトコル', 'Transfer Protocol',
               'アップロード速度', 'Upload Speed'}
SAFE_LABELS = PREFS | WAIT | AUTO | PACKAGE | OTHER_PREFS | {
    'Transporter', 'パッケージを追加', 'Add Package', 'デリバリ', 'Deliver',
    'デリバリ済み', 'Delivered', 'Log', 'ログ', '自動', 'Automatic',
    'すべてのデリバリを表示', 'Show All Deliveries'}
INPUT_ROLES = {'AXTextField', 'AXTextArea', 'AXSecureTextField', 'AXComboBox'}
EXPECTED_ABSENT = {-25205, -25212}  # unsupported attribute / no value
ERRORS = {0:'success', -25200:'failure', -25201:'illegal_argument',
          -25202:'invalid_element', -25204:'cannot_complete', -25205:'attribute_unsupported',
          -25208:'not_implemented', -25211:'api_disabled', -25212:'no_value'}

class AXError(RuntimeError):
    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = bool(retryable)


def norm(text):
    if not isinstance(text, str): return ''
    return re.sub(r'(?:…|\.\.\.)$', '', text.strip()).strip().rstrip(':：').strip()

def safe_label(value):
    if type(value) in (bool, int): return value
    if value is None: return '（未取得）'
    text=norm(value)
    if not text: return '（空）'
    return text if text in SAFE_LABELS else '（他の文字列は非表示）'

def walk(n, path=()):
    yield path, n
    for i, c in enumerate(n.get('children', [])):
        if isinstance(c,dict): yield from walk(c,path+(i,))

def words(n):
    return [norm(n.get(k)) for k in ('name','description','value','label')
            if isinstance(n.get(k),str) and norm(n.get(k))]

def window_is_preferences(w):
    if w.get('role')!='AXWindow': return False
    if any(x in PREFS for x in words(w)): return True
    # Untitled windows must contain two independent settings labels.
    # A waiting popup in a main app row is never sufficient.
    labels={x for _, n in walk(w) if n.get('role')=='AXStaticText' for x in words(n)}
    return bool(labels & PACKAGE) and bool(labels & OTHER_PREFS)

def preference_windows(s):
    if not isinstance(s,dict): return []
    return [(i,w) for i,w in enumerate(s.get('windows',[]))
            if isinstance(w,dict) and window_is_preferences(w)]

def has_blocker(s):
    return any(n.get('modal') is True or n.get('role') in ('AXSheet','AXSecureTextField')
               or n.get('subrole') in ('AXDialog','AXSystemDialog','AXSecureTextField')
               for w in s.get('windows',[]) for _,n in walk(w))

def manual_preference(s):
    if (not isinstance(s,dict) or s.get('bundle_id')!=BUNDLE or s.get('complete') is not True
        or not isinstance(s.get('windows'),list) or has_blocker(s)): return False
    ws=preference_windows(s)
    if len(ws)!=1: return False
    w=ws[0][1]
    if w.get('minimized') is True or w.get('hidden') is True: return False
    selected=[]
    for _, n in walk(w):
        if n.get('role')!='AXPopUpButton': continue
        # Only the control's selected value, NEVER menu options in descendants.
        value=norm(n.get('value')) or norm(n.get('name'))
        if value in WAIT|AUTO or any(x in PACKAGE for x in words(n)):
            selected.append((n,value))
    if len(selected)!=1: return False
    n,value=selected[0]
    return n.get('enabled') is True and n.get('hidden') is not True and value in WAIT

# NSRunningApplication enumerates ONLY Transporter's PID; no System Events UI.
PID_SCRIPT = '''ObjC.import('AppKit');
var xs = $.NSRunningApplication.runningApplicationsWithBundleIdentifier('com.apple.TransporterApp');
var out = [];
for (var i = 0; i < Number(xs.count); i++) {
  var a = xs.objectAtIndex(i);
  if (ObjC.unwrap(a.bundleIdentifier) === 'com.apple.TransporterApp') out.push(Number(a.processIdentifier));
}
JSON.stringify(out);'''

def discover_pid(allow_absent=False):
    try:
        r=subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',PID_SCRIPT],
                         capture_output=True,text=True,timeout=8)
        pids=json.loads(r.stdout) if r.returncode==0 else []
    except (OSError,ValueError,subprocess.TimeoutExpired):
        raise AXError('Transporterのプロセス情報を取得できません。Transporterを起動してください。')
    if pids == [] and allow_absent:
        return None
    if not isinstance(pids,list) or len(pids)!=1 or type(pids[0]) is not int or pids[0]<=1:
        raise AXError('Transporterを1つに特定できません。起動状態を確認してください。', retryable=(pids == []))
    pid=pids[0]
    r=subprocess.run(['/bin/ps','-p',str(pid),'-o','uid='],capture_output=True,text=True,timeout=3)
    if r.returncode or r.stdout.strip()!=str(os.getuid()):
        raise AXError('Transporterと同じデスクトップユーザーで実行してください。')
    return pid

class NativeAX:
    def __init__(self):
        if sys.platform!='darwin': raise AXError('Mac Studio上で実行してください。')
        self.cf=C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.ax=C.CDLL('/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices')
        self.refs=[]; self.strings={}
        P=C.c_void_p
        for lib,name,args,res in [
            (self.cf,'CFRelease',[P],None), (self.cf,'CFEqual',[P,P],C.c_ubyte),
            (self.cf,'CFHash',[P],C.c_ulong), (self.cf,'CFGetTypeID',[P],C.c_ulong),
            (self.cf,'CFStringGetTypeID',[],C.c_ulong), (self.cf,'CFArrayGetTypeID',[],C.c_ulong),
            (self.cf,'CFBooleanGetTypeID',[],C.c_ulong), (self.cf,'CFNumberGetTypeID',[],C.c_ulong),
            (self.cf,'CFBooleanGetValue',[P],C.c_ubyte),
            (self.cf,'CFNumberGetValue',[P,C.c_int,P],C.c_ubyte),
            (self.cf,'CFArrayGetCount',[P],C.c_long),
            (self.cf,'CFArrayGetValueAtIndex',[P,C.c_long],P),
            (self.cf,'CFStringCreateWithCString',[P,C.c_char_p,C.c_uint32],P),
            (self.cf,'CFStringGetLength',[P],C.c_long),
            (self.cf,'CFStringGetMaximumSizeForEncoding',[C.c_long,C.c_uint32],C.c_long),
            (self.cf,'CFStringGetCString',[P,P,C.c_long,C.c_uint32],C.c_ubyte),
            (self.ax,'AXIsProcessTrusted',[],C.c_ubyte),
            (self.ax,'AXUIElementGetTypeID',[],C.c_ulong),
            (self.ax,'AXUIElementCreateApplication',[C.c_int],P),
            (self.ax,'AXUIElementCopyAttributeValue',[P,P,C.POINTER(P)],C.c_int32),
            (self.ax,'AXUIElementSetMessagingTimeout',[P,C.c_float],C.c_int32),
            (self.ax,'AXUIElementGetPid',[P,C.POINTER(C.c_int)],C.c_int32),
            (self.ax,'AXUIElementPerformAction',[P,P],C.c_int32),
        ]:
            fn=getattr(lib,name); fn.argtypes=args; fn.restype=res
    def own(self,p):
        if p:self.refs.append(p)
        return p
    def close(self):
        for p in reversed(self.refs):self.cf.CFRelease(p)
        self.refs.clear();self.strings.clear()
    def string(self,s):
        if s not in self.strings:
            p=self.own(self.cf.CFStringCreateWithCString(None,s.encode('utf-8'),0x08000100))
            if not p:raise AXError('属性名の作成に失敗しました。')
            self.strings[s]=p
        return self.strings[s]
    def attr(self,e,key):
        p=C.c_void_p(); err=int(self.ax.AXUIElementCopyAttributeValue(e,self.string(key),C.byref(p)))
        self.own(p.value)
        return err,p.value
    def scalar(self,e,key):
        err,p=self.attr(e,key)
        if err or not p:return err,None
        kind=self.cf.CFGetTypeID(p)
        if kind==self.cf.CFBooleanGetTypeID():return 0,bool(self.cf.CFBooleanGetValue(p))
        if kind==self.cf.CFNumberGetTypeID():
            n=C.c_longlong()
            return (0,int(n.value)) if self.cf.CFNumberGetValue(p,4,C.byref(n)) else (-25200,None)
        if kind==self.cf.CFStringGetTypeID():
            n=int(self.cf.CFStringGetLength(p))
            if n>4096:return -25200,None
            cap=int(self.cf.CFStringGetMaximumSizeForEncoding(n,0x08000100))+1
            if cap<=0:return -25200,None
            b=C.create_string_buffer(cap)
            if self.cf.CFStringGetCString(p,b,cap,0x08000100):return 0,b.value.decode('utf-8',errors='replace')
        return 0,None
    def array(self,e,key):
        err,p=self.attr(e,key)
        if err:return err,[]
        if not p:return 0,[]
        if self.cf.CFGetTypeID(p)!=self.cf.CFArrayGetTypeID():return -25200,[]
        n=int(self.cf.CFArrayGetCount(p))
        if n>8000:return -25200,[]
        elements=[self.cf.CFArrayGetValueAtIndex(p,i) for i in range(n)]
        if any(not c or self.cf.CFGetTypeID(c)!=self.ax.AXUIElementGetTypeID() for c in elements):
            return -25200,[]
        return 0,elements
    def equal(self,a,b):return bool(self.cf.CFEqual(a,b))
    def hash(self,e):return int(self.cf.CFHash(e))
    def app(self,pid):
        e=self.own(self.ax.AXUIElementCreateApplication(pid))
        if not e:raise AXError('Transporterのアクセシビリティ起点を作成できません。')
        self.ax.AXUIElementSetMessagingTimeout(e,0.4)
        return e
    def pid(self,e):
        pid=C.c_int();err=int(self.ax.AXUIElementGetPid(e,C.byref(pid)))
        return err,pid.value
    def press(self,e):
        # Callers below allow ONLY Settings menu item or Settings close button.
        err=int(self.ax.AXUIElementPerformAction(e,self.string('AXPress')))
        if err:raise AXError('設定ウィンドウの操作が失敗しました: '+ERRORS.get(err,str(err)))

class Scanner:
    def __init__(self,api,pid,max_nodes=6000,max_depth=32,seconds=25,clock=time.monotonic):
        self.api=api;self.pid=pid;self.max_nodes=max_nodes;self.max_depth=max_depth
        self.clock=clock;self.deadline=clock()+seconds;self.count=0;self.refs={};self.seen={};self.issues=[]
    def issue(self,key,code=None):
        if len(self.issues)<40:self.issues.append(key+((':'+str(code)) if code is not None else ''))
    def get_scalar(self,e,key,required=False):
        self.check_time()
        err,v=self.api.scalar(e,key)
        if err and (required or err not in EXPECTED_ABSENT):self.issue(key,err)
        return v if not err else None
    def get_array(self,e,key,required=False):
        self.check_time()
        err,v=self.api.array(e,key)
        if err and (required or err not in EXPECTED_ABSENT):self.issue(key,err)
        return err,v
    def check_time(self):
        if self.clock()>self.deadline:raise AXError('画面読み取りが時間上限を超えました。', retryable=True)
    def remember(self,e):
        h=self.api.hash(e);bucket=self.seen.setdefault(h,[])
        if any(self.api.equal(e,x) for x in bucket):return False
        bucket.append(e);return True
    def unique(self,items):
        buckets={};out=[]
        for e in items:
            h=self.api.hash(e);b=buckets.setdefault(h,[])
            if not any(self.api.equal(e,x) for x in b):out.append(e);b.append(e)
        return out
    def scan(self,e,path=(),depth=0):
        self.check_time()
        if self.count>=self.max_nodes or depth>self.max_depth:
            self.issue('tree_limit');return None
        if not self.remember(e):return None # duplicate edges/cycles, not missing data
        self.count+=1;self.refs[path]=e
        role=self.get_scalar(e,'AXRole',True)
        if not role:self.issue('missing_role');return None
        sub=self.get_scalar(e,'AXSubrole') or ''
        n={'role':role,'subrole':sub,'name':'','description':'','value':'','children':[],
           'enabled':self.get_scalar(e,'AXEnabled'),'hidden':self.get_scalar(e,'AXHidden'),
           'modal':self.get_scalar(e,'AXModal'),'minimized':self.get_scalar(e,'AXMinimized')}
        if role in INPUT_ROLES or sub=='AXSecureTextField':
            n['protected_input']=True
            return n # do not read text/title/description, or input descendants
        for k,attr in [('name','AXTitle'),('description','AXDescription'),('value','AXValue'),('label','AXLabel')]:
            v=self.get_scalar(e,attr)
            n[k]=v if isinstance(v,(str,int,bool)) else ''
        # Prefer rows so cells shared by AXColumns keep a single row ancestry.
        child_refs=[];rows=[];row_vis_err=-25205;visible_rows=[]
        if role in ('AXTable','AXOutline'):
            _,rows=self.get_array(e,'AXRows');child_refs.extend(rows)
            row_vis_err,visible_rows=self.get_array(e,'AXVisibleRows')
        err,children=self.get_array(e,'AXChildren')
        child_refs.extend(children)
        # AXContents / AXRows can expose elements outside first-order AXChildren.
        # AXVisibleChildren is a subset of AXChildren, NOT of this combined list.
        if role in ('AXScrollArea','AXGroup','AXLayoutArea','AXWindow'):
            _,content=self.get_array(e,'AXContents');child_refs.extend(content)
        vis_err,visible=(self.get_array(e,'AXVisibleChildren')
                         if role in ('AXTable','AXOutline','AXScrollArea') else (-25205,[]))
        contains=lambda xs, ref:any(self.api.equal(ref,x) for x in xs)
        for ref in self.unique(child_refs):
            child_path=path+(len(n['children']),)
            child=self.scan(ref,child_path,depth+1)
            if child is not None:
                if contains(rows,ref) and row_vis_err==0:
                    invisible=not contains(visible_rows,ref)
                elif contains(children,ref) and vis_err==0:
                    invisible=not contains(visible,ref)
                else:
                    invisible=False  # not evidence of invisibility
                if n['hidden'] is True or n['minimized'] is True or invisible:
                    for _, desc in walk(child):desc['hidden']=True
                n['children'].append(child)
        return n
    def snapshot(self,app):
        _,ws=self.get_array(app,'AXWindows',True)
        if not ws:self.issue('no_windows')
        windows=[]
        for i,w in enumerate(self.unique(ws)):
            err,pid=self.api.pid(w)
            if err or pid!=self.pid:self.issue('foreign_window');continue
            n=self.scan(w,(len(windows),))
            if n:windows.append(n)
        # Refuse transient snapshots where Settings appeared/disappeared mid-read.
        _,after=self.get_array(app,'AXWindows',True)
        after=self.unique(after)
        if len(ws)!=len(after) or any(not any(self.api.equal(x,y) for y in after) for x in ws):
            self.issue('windows_changed')
        return {'bundle_id':BUNDLE,'source':'native-ax','complete':not self.issues,
                'windows':windows,'count':self.count,'issues':self.issues,'pid':self.pid}

def close_settings_ref(s,scanner):
    if not manual_preference(s):raise AXError('選択を待機を確認できません。IPAは渡していません。')
    index,w=preference_windows(s)[0]
    candidates=[]
    for path,n in walk(w,(index,)):
        if n.get('role')=='AXButton' and n.get('subrole')=='AXCloseButton' and n.get('enabled') is True:
            candidates.append(path)
    if len(candidates)!=1:raise AXError('設定ウィンドウの閉じるボタンを特定できません。')
    return scanner.refs[candidates[0]]

def settings_menu_ref(api,app,pid):
    err,menu=api.attr(app,'AXMenuBar')
    if err or not menu:raise AXError('設定メニューを取得できません。Transporterの設定画面を手動で開いてください。')
    scan=Scanner(api,pid,max_nodes=700,seconds=8)
    tree=scan.scan(menu)
    if not tree or scan.issues:raise AXError('設定メニューの情報が不完全です。設定画面を手動で開いてください。')
    found=[]
    for top_path,top in walk(tree):
        if top.get('role')!='AXMenuBarItem' or norm(top.get('name'))!='Transporter':continue
        for path,n in walk(top,top_path):
            if n.get('role')=='AXMenuItem' and norm(n.get('name')) in PREFS and n.get('enabled') is True:
                found.append(scan.refs[path])
    if len(found)!=1:raise AXError('設定メニューを一意に特定できません。設定画面を手動で開いてください。')
    return found[0]

def diagnostic(s):
    result={'読み取り方式':'native-ax','ウィンドウ数':len(s.get('windows',[])),
            '取得要素数':s.get('count'),'走査完了':s.get('complete'),
            '取得問題':s.get('issues',[]),'設定ウィンドウ候補数':len(preference_windows(s)),
            '選択を待機の確認':manual_preference(s),'windows':[]}
    for i,w in enumerate(s.get('windows',[])):
        types=collections.Counter(n.get('role') for _,n in walk(w))
        controls=[]
        for path,n in walk(w,(i,)):
            if n.get('role')=='AXPopUpButton':
                controls.append({'種類':'AXPopUpButton','名前':safe_label(n.get('name')),
                    '選択値':safe_label(n.get('value')),'有効':n.get('enabled'),
                    '非表示':n.get('hidden')})
        result['windows'].append({'番号':i+1,'名前':safe_label(w.get('name')),
            '設定窓':window_is_preferences(w),'要素種別':dict(sorted(types.items())),
            '選択コントロール':controls})
    return result

def startup_ready(s):
    """Only readable app chrome/settings proves GUI readiness; open exit 0 does not."""
    if s.get('complete') is not True or has_blocker(s):return False
    for w in s.get('windows',[]):
        if w.get('hidden') is True or w.get('minimized') is True:continue
        if window_is_preferences(w):return True
        for _,n in walk(w):
            if n.get('role')=='AXButton' and n.get('enabled') is True and n.get('hidden') is not True:
                if set(words(n)) & {'パッケージを追加','Add Package','Add a Package'}:return True
    return False


def wait_snapshot(api,app,pid,predicate,seconds=12,sleep=time.sleep,clock=time.monotonic):
    """Wait for one allowlisted window action to settle, never repeat AXPress."""
    deadline=clock()+seconds
    while True:
        current=Scanner(api,pid).snapshot(app)
        if current.get('complete') is True and not has_blocker(current) and predicate(current):return current
        if has_blocker(current):raise AXError('Transporterにダイアログがあります。画面を確認してください。')
        if clock()>=deadline:raise AXError('Transporterの画面変更が完了しませんでした。',retryable=True)
        sleep(min(0.35,max(0,deadline-clock())))


def run(mode):
    if sys.platform!='darwin':raise AXError('Mac Studio上で実行してください。')
    if os.stat('/dev/console').st_uid!=os.getuid():raise AXError('同じユーザーでMac Studioのデスクトップにログインしてください。')
    api=NativeAX()
    try:
        if not api.ax.AXIsProcessTrusted():raise AXError('ネイティブ画面読取りの許可がありません。実行元のアクセシビリティ許可を確認してください。')
        pid=discover_pid(allow_absent=(mode=='startup'))
        if pid is None:return {'running':False,'ready':False,'reason':'Transporterのプロセスを待機中'}
        app=api.app(pid);scanner=Scanner(api,pid);s=scanner.snapshot(app)
        if mode=='startup':
            reason=('ログインまたはダイアログの操作が必要です' if has_blocker(s)
                    else 'ウィンドウの読取り完了を待機中')
            return {'running':True,'ready':startup_ready(s),'pid':pid,'reason':reason,
                    'complete':s.get('complete'),'window_count':len(s.get('windows',[]))}

        if mode=='diagnose':return diagnostic(s)
        if mode=='snapshot':return s
        if s.get('complete') is not True or has_blocker(s):raise AXError('画面情報が不完全、またはダイアログが表示中です。IPAは渡していません。')
        if mode=='preferences':
            if preference_windows(s):return s
            ref=settings_menu_ref(api,app,pid)
            api.press(ref)
            return wait_snapshot(api,app,pid,lambda x:len(preference_windows(x))==1)
        if mode=='close-preferences':
            ref=close_settings_ref(s,scanner)
            api.press(ref)
            after=wait_snapshot(api,app,pid,lambda x:not preference_windows(x))
            return {'closed':after.get('complete') is True and not preference_windows(after)}
        raise AXError('不明な操作です。')
    finally:api.close()

def timeout_handler(_signum,_frame):raise AXError('Transporter画面読取りを時間上限で中止しました。',retryable=True)

def main():
    p=argparse.ArgumentParser(description='TransporterのネイティブAX読み取り・診断')
    p.add_argument('mode',choices=['startup','snapshot','diagnose','preferences','close-preferences'],nargs='?',default='diagnose')
    args=p.parse_args()
    signal.signal(signal.SIGALRM,timeout_handler);signal.alarm(40)
    try:
        print(json.dumps(run(args.mode),ensure_ascii=False));return 0
    except (AXError,OSError,subprocess.SubprocessError) as exc:
        detail=str(exc) if isinstance(exc,AXError) else 'macOS画面取得の呼び出しに失敗しました。'
        print(json.dumps({'error':detail,'retryable':getattr(exc,'retryable',False)},ensure_ascii=False));return 1
    except KeyboardInterrupt:return 130
    finally:signal.alarm(0)

if __name__=='__main__':raise SystemExit(main())
