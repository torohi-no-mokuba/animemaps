#!/usr/bin/env python3
"""Known build-config repair plans. Inspect -> write ONLY isolated copies -> revalidate.

No build commands, Git updates, permission/validation bypasses, or package changes here.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import uuid

class RepairError(RuntimeError):
    pass

def digest(data):
    return hashlib.sha256(data).hexdigest()

def read_static(project):
    path = Path(project) / 'app.json'
    if path.is_symlink():
        raise RepairError('app.jsonのシンボリックリンクは補正しません')
    try:
        raw = path.read_bytes()
        def unique_pairs(pairs):
            out = {}
            for key, value in pairs:
                if key in out:
                    raise ValueError("duplicate key")
                out[key] = value
            return out
        def invalid_constant(value):
            raise ValueError("non JSON constant")
        data = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
        app = data.get('expo', data)
        if not isinstance(app, dict):
            raise ValueError()
    except (OSError, ValueError, AttributeError):
        raise RepairError('app.jsonをJSONオブジェクトとして読み取れません')
    return path, raw, data, app

def domains(value, label):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise RepairError(label + 'は空でない文字列の配列である必要があります')
    return list(dict.fromkeys(value))

def inspect_config(project, effective, platform, expected, require_motion=True):
    """Validate identities elsewhere first. Never invent missing/unknown domains."""
    expected = domains(expected, '期待するAssociated Domains')
    ios = effective.get('ios', {})
    if not isinstance(ios, dict):
        raise RepairError('Expoのios設定が不正です')
    actual = ios.get('associatedDomains', [])
    unique = domains(actual, 'Expo associatedDomains')
    if unique != expected:
        raise RepairError('Associated Domainsに欠落・未知の値・順序差があります。重複除去では直らないため停止: ' + repr(actual))
    _, _, _, app = read_static(project)
    static_ios = app.get('ios', {})
    if not isinstance(static_ios, dict):
        raise RepairError('app.jsonのios設定が不正です')
    static = static_ios.get('associatedDomains', [])
    unique_static = domains(static, 'app.json associatedDomains')
    # Static source can be empty if the dynamic config deliberately supplies it.
    # But never silently remove or accept an unknown value while repairing duplicates.
    if len(static) != len(unique_static) and any(x not in expected for x in unique_static):
        raise RepairError('app.jsonに未知のAssociated Domainがあります。自動で削除しません')
    options = []
    if platform == 'ios' and require_motion:
        plugins = effective.get('plugins', [])
        if not isinstance(plugins, list):
            raise RepairError('Expo plugins設定が不正です')
        for entry in plugins:
            if isinstance(entry, list) and len(entry) > 1 and entry[0] == 'expo-location':
                if not isinstance(entry[1], dict):
                    raise RepairError('expo-locationの設定が不正です')
                options.append(entry[1].get('motionUsagePermission'))
        if len(options) > 1:
            raise RepairError('expo-locationが複数設定されています。Motionを自動補正しません')
    return {'motion': any(x is False for x in options),
            'domains': len(actual) != len(unique),
            'static_domains': len(static) != len(unique_static)}

def plan(project, request, inspect_dynamic):
    """Compute a complete read-only plan. An exception means nothing was written."""
    root = Path(project)
    plans = []
    dynamic = next((root / x for x in ('app.config.ts', 'app.config.js') if (root / x).is_file()), None)
    if dynamic:
        if dynamic.is_symlink():
            raise RepairError('動的設定ファイルのリンクは補正しません')
        before = dynamic.read_bytes()
        result = inspect_dynamic(root, dynamic, request)
        if not isinstance(result, dict) or type(result.get('changed')) is not bool or result.get('before_sha256') != digest(before):
            raise RepairError('動的設定検査の応答が不正、または検査中にファイルが変更されました')
        if result['changed']:
            content, findings = result.get('content'), result.get('findings')
            if not isinstance(content, str) or not isinstance(findings, list) or not findings:
                raise RepairError('動的設定の補正計画が不正です')
            plans.append({'path':dynamic,'before':before,'after':content.encode('utf-8'),'findings':findings})
    if not request.get('motion') and not request.get('static_domains'):
        return plans
    p, before, data, app = read_static(root)
    findings = []
    if request.get('static_domains'):
        ios = app.get('ios', {})
        old = ios.get('associatedDomains', [])
        clean = domains(old,'app.json associatedDomains')
        if clean != old:
            ios['associatedDomains'] = clean
            findings.append({'kind':'static_domains_dedupe','reason':'app.jsonの同一ドメインだけ重複除去'})
    if request.get('motion'):
        purpose = request.get('purpose')
        if not isinstance(purpose,str) or not purpose.strip() or len(purpose)>2000 or any(ord(c)<32 for c in purpose):
            raise RepairError('motion_permission_textが不正です')
        for plugin in app.get('plugins', []):
            if isinstance(plugin,list) and len(plugin)>1 and plugin[0]=='expo-location' and isinstance(plugin[1],dict):
                if plugin[1].get('motionUsagePermission') is False:
                    plugin[1]['motionUsagePermission'] = purpose
                    findings.append({'kind':'static_motion_false','reason':'app.jsonのexpo-location Motion:falseを用途説明へ変更'})
    if findings:
        plans.append({'path':p,'before':before,'after':(json.dumps(data,ensure_ascii=False,indent=2)+'\n').encode('utf-8'),'findings':findings})
    return plans

def commit(plans, backup_dir, project, isolated_root):
    """Apply already inspected plans with private backups and failure rollback.

The caller additionally rejects output_project; this function enforces containment,
no symlinks, no out-of-copy paths, no modified-between-inspection-and-write files.
"""
    project, isolated_root, backup_dir = Path(project), Path(isolated_root), Path(backup_dir)
    if project.is_symlink() or isolated_root.resolve() not in project.resolve().parents:
        raise RepairError('補正先が隔離ビルド用コピーではありません')
    if not plans:
        return []
    for item in plans:
        p = item['path']
        if p.is_symlink() or p.parent.resolve()!=project.resolve() or p.name not in ('app.json','app.config.js','app.config.ts'):
            raise RepairError('想定外の補正対象パスです')
        if p.read_bytes()!=item['before']:
            raise RepairError('検査後に設定が変更されたため補正しません')
    if len({str(x['path']) for x in plans})!=len(plans):
        raise RepairError('補正計画に同一ファイルが複数あります')
    backup_dir.mkdir(parents=True,exist_ok=False,mode=0o700)
    os.chmod(backup_dir,0o700)
    records=[]
    for item in plans:
        for suffix, content in (('.before',item['before']),('.after',item['after'])):
            with (backup_dir/(item['path'].name+suffix)).open('xb') as f:
                os.fchmod(f.fileno(),0o600); f.write(content)
        records.append({'file':item['path'].name,'before_sha256':digest(item['before']),
                        'after_sha256':digest(item['after']),'changes':item['findings'],
                        'kind':'known_issue_repair'})
    applied=[]
    def replace(p, content):
        temp=p.with_name('.'+p.name+'.repair-'+uuid.uuid4().hex[:8])
        try:
            with temp.open('xb') as f:
                os.fchmod(f.fileno(),0o600); f.write(content); f.flush(); os.fsync(f.fileno())
            os.replace(temp,p)
        finally:
            if temp.exists(): temp.unlink()
    try:
        for item in plans:
            if item['path'].read_bytes()!=item['before']:
                raise RepairError('設定が書き込み直前に変更されました')
            replace(item['path'],item['after']); applied.append(item)
    except BaseException:
        for item in reversed(applied): replace(item['path'],item['before'])
        raise
    return records
