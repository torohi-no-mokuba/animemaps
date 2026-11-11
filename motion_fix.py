#!/usr/bin/env python3
"""Opt-in repair on an isolated build copy only; validation stays enabled."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import uuid

class MotionFixError(RuntimeError):
    pass


def apply(project, purpose, backup_dir, inspect_dynamic):
    project, backup_dir = Path(project), Path(backup_dir)
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 2000 or any(ord(c) < 32 for c in purpose):
        raise MotionFixError('motion_permission_textに空でない用途説明を設定してください')
    plans = {}
    # app.config.ts takes precedence in Expo. Never modify an inactive JS file.
    dynamic = next((project / name for name in ('app.config.ts', 'app.config.js') if (project / name).is_file()), None)
    if dynamic:
        if dynamic.is_symlink():
            raise MotionFixError('Motion設定ファイルのリンクは変更しません')
        before = dynamic.read_bytes()
        result = inspect_dynamic(project, dynamic, purpose)
        if not isinstance(result, dict) or type(result.get('changed')) is not bool:
            raise MotionFixError('Motion設定解析の応答が不正です')
        if result['changed']:
            if not isinstance(result.get('content'), str):
                raise MotionFixError('修正後のMotion設定を読み込めません')
            plans[dynamic] = (before, result['content'].encode('utf-8'))
    static = project / 'app.json'
    if static.is_symlink():
        raise MotionFixError('app.jsonのリンクは変更しません')
    if static.is_file():
        before = static.read_bytes()
        data = json.loads(before)
        app = data.get('expo', data)
        changed = False
        for plugin in app.get('plugins', []):
            if isinstance(plugin, list) and len(plugin) >= 2 and plugin[0] == 'expo-location' and isinstance(plugin[1], dict):
                if plugin[1].get('motionUsagePermission') is False:
                    plugin[1]['motionUsagePermission'] = purpose
                    changed = True
        if changed:
            plans[static] = (before, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())
    # All parsing succeeds before writes. Originals are outside this worktree.
    records = []
    for target, (before, after) in plans.items():
        if target.read_bytes() != before:
            raise MotionFixError('Motion設定が解析後に変更されました')
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for suffix, content in (('.before', before), ('.after', after)):
            dest = backup_dir / (target.name + suffix)
            with dest.open('xb') as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(content)
        temp = target.with_name('.' + target.name + '.motion-' + uuid.uuid4().hex[:8])
        with temp.open('xb') as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(after)
        os.replace(temp, target)
        records.append({'file': target.name, 'before_sha256': hashlib.sha256(before).hexdigest(),
                        'after_sha256': hashlib.sha256(after).hexdigest(), 'kind':'motionUsagePermission false -> purpose string'})
    return records
