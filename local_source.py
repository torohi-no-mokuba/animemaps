#!/usr/bin/env python3
"""Snapshot an explicitly selected non-Git source directory without modifying it.

No fetching, git init/clean/reset, symlink following, or install hooks. Source
contents are copied once, hashed, and re-checked before per-platform copies are
made. Runtime outputs and local secret files are not application source.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat

class LocalSourceError(RuntimeError):
    pass

EXCLUDED_DIRS = {'.git', 'node_modules', '.expo', '.gradle', '.cxx', '__pycache__'}
NATIVE_GENERATED = {'ios/Pods', 'ios/build', 'android/build', 'android/app/build'}
SECRET_SUFFIXES = {'.p12', '.p8', '.jks', '.keystore', '.mobileprovision', '.provisionprofile'}
ARTIFACT_SUFFIXES = {'.ipa', '.aab', '.apk', '.log', '.sha256'}


def excluded(relative):
    relative = Path(relative)
    return (any(p in EXCLUDED_DIRS for p in relative.parts)
            or relative.as_posix() in NATIVE_GENERATED
            or relative.name.startswith('.env')
            or relative.name in {'.DS_Store', 'credentials.json', 'secrets.env', 'local.properties'}
            or relative.name.startswith('animemaps-build-report-')
            or relative.suffix.lower() in ARTIFACT_SUFFIXES | SECRET_SUFFIXES)


def validate_source(path, forbidden_roots=()):
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_dir():
        raise LocalSourceError('ローカル指定先がフォルダではありません: ' + str(source))
    for root in forbidden_roots:
        root = Path(root).resolve()
        if source == root or source in root.parents or root in source.parents:
            raise LocalSourceError('ツールの設定・状態・インストール先と重なるフォルダは指定できません')
    for name in ('package.json', 'package-lock.json', 'eas.json', 'app.json'):
        p = source / name
        if p.is_symlink() or not p.is_file():
            raise LocalSourceError(f'{name} がありません（またはリンクです）。検証資料や親フォルダではなく、アプリ本体を指定してください: {source}')
        try:
            content = json.loads(p.read_text(encoding='utf-8'))
        except (ValueError, OSError) as exc:
            raise LocalSourceError(f'{name} をJSONとして読めません: {exc}')
        if not isinstance(content, dict):
            raise LocalSourceError(name + ' はJSONオブジェクトである必要があります')
        if name == 'package-lock.json' and (not isinstance(content.get('lockfileVersion'), int) or content['lockfileVersion'] < 1):
            raise LocalSourceError('package-lock.json のlockfileVersionが不正です。自動再生成せず停止します')
    return source


def inventory(root):
    root = Path(root).resolve()
    result = {}
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current = Path(current)
        keep = []
        for name in sorted(dirs):
            p = current / name
            relative = p.relative_to(root)
            if excluded(relative):
                continue
            if p.is_symlink():
                raise LocalSourceError('ローカルソース内のシンボリックリンクには未対応です: ' + str(relative))
            keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            p = current / name
            relative = p.relative_to(root)
            if excluded(relative):
                continue
            st = p.lstat()
            if not stat.S_ISREG(st.st_mode) or p.resolve() != p:
                raise LocalSourceError('通常ファイル以外が含まれています: ' + str(relative))
            digest = hashlib.sha256()
            flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
            with os.fdopen(os.open(p, flags), 'rb') as f:
                opened = os.fstat(f.fileno())
                if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns):
                    raise LocalSourceError('読み取り中にソースが変化しました: ' + str(relative))
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    digest.update(chunk)
                after = os.fstat(f.fileno())
            if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                raise LocalSourceError('読み取り中にソースが変化しました: ' + str(relative))
            result[relative.as_posix()] = {'sha256': digest.hexdigest(), 'bytes': st.st_size, 'executable': bool(st.st_mode & 0o111)}
    return result


def manifest_hash(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def create_snapshot(source, destination):
    source, destination = Path(source).resolve(), Path(destination).absolute()
    if destination == source or source in destination.parents or destination in source.parents:
        raise LocalSourceError('コピー元とコピー先が重なっています')
    before = inventory(source)
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    for relative, record in before.items():
        src, dest = source / relative, destination / relative
        if src.resolve() != src or src.is_symlink():
            raise LocalSourceError('コピー中にリンクへ変更されたファイルがあります: ' + relative)
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(src, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as reader, dest.open('xb') as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        dest.chmod(0o700 if record['executable'] else 0o600)
    copied = inventory(destination)
    after = inventory(source)
    if before != copied or before != after:
        raise LocalSourceError('コピー中にソースが変更されました。編集中の保存を終えてから再実行してください')
    return {'sha256': manifest_hash(before), 'files': before,
            'file_count': len(before), 'bytes': sum(x['bytes'] for x in before.values())}


def clone_snapshot(seed, destination, expected_hash):
    seed, destination = Path(seed), Path(destination)
    if manifest_hash(inventory(seed)) != expected_hash:
        raise LocalSourceError('固定したローカルソースの整合性が変化しました')
    shutil.copytree(seed, destination, symlinks=False)
    if manifest_hash(inventory(destination)) != expected_hash:
        raise LocalSourceError('ビルド用コピーの整合性が一致しません')
    return destination
