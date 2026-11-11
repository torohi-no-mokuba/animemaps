#!/usr/bin/env python3
"""Read-only Git update report, independent of integration/build decisions.

Reports compare fixed commit ids; local tracked changes are separate snapshots.
Diff drivers, textconv and Git pagers are disabled. Never writes the repository.
"""
from __future__ import annotations
import datetime as dt
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
import uuid

MAX_FILES = 200
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PATCH_CHARS = 120000
MAX_SECTION_CHARS = 600000
OID = re.compile(r'^[0-9a-f]{40}(?:[0-9a-f]{24})?$')
TEXT_NAME = 'git-diff.txt'
JSON_NAME = 'git-diff.json'
STATUS = {
    'prepared': '取得した変更の比較ができました（Gitへの取り込みは未完了）',
    'updated': 'Git更新・手元修正の統合が完了しました',
    'up_to_date': 'Git更新なし（既に同じコミットです）',
    'failed': 'Git更新は正常完了していません（競合・エラー等で停止）',
    'cancelled': 'Git更新中に停止要求がありました（取り込み完了は未確認）',
    'unavailable': '差分レポートを取得できませんでした',
}
SENSITIVE_SUFFIXES = {'.p12', '.p8', '.pfx', '.pem', '.key', '.jks', '.keystore', '.mobileprovision', '.env'}
BINARY_SUFFIXES = {'.zip', '.ipa', '.aab', '.apk', '.png', '.jpg', '.jpeg', '.webp', '.gif', '.pdf', '.ttf', '.otf', '.woff', '.woff2', '.mp4', '.mov', '.mp3', '.so', '.dylib', '.jar'}


def terminal_safe(value):
    """No control sequences from file names, commit messages or diff content."""
    result = []
    for c in str(value):
        if c in '\n\t':
            result.append(c)
        elif unicodedata.category(c).startswith('C'):
            result.append('\\u%04x' % ord(c))
        else:
            result.append(c)
    return ''.join(result)


def display_path(value):
    # Quote newlines/tabs as well; one filename must not impersonate a new row.
    return terminal_safe(value).replace('\n', '\\n').replace('\t', '\\t')


def sensitive_path(name):
    p = Path(name)
    parts = [s.lower() for s in p.parts]
    base = p.name.lower()
    return (p.suffix.lower() in SENSITIVE_SUFFIXES or base.startswith('.env')
            or base.startswith(('id_rsa', 'id_ed25519', 'authkey_'))
            or base in {'google-services.json', 'googleservice-info.plist', '.npmrc', '.netrc',
                        '.git-credentials', 'credentials.json'}
            or any(re.search(r'(^|[-_.])(secrets?|credentials?)([-_.]|$)', part) for part in parts)
            or any(part in {'.ssh', '.app-store', '.private_keys'} for part in parts)
            or bool(re.search(r'service[-_]?account', base)))


def masked_text(text, redactor=None):
    text = str(text)
    if redactor:
        text = redactor.apply(text)
    text = re.sub(r'(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----',
                  '[REDACTED PRIVATE KEY]', text)
    text = re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|AIza[\w-]{20,})', '[REDACTED KEY]', text)
    text = re.sub(r'(https?://)[^/\s:@]+:[^/\s@]+@', r'\1[REDACTED]@', text)
    text = re.sub(r'(?i)(authorization\s*:\s*bearer\s+)\S+', r'\1[REDACTED]', text)
    # Reports are for viewing, NOT apply-able patches. Deliberately hide entire
    # credential-assignment lines rather than guess where quoted values end.
    lines = []
    for line in text.splitlines(keepends=True):
        if re.search(r'(?i)(?:password|passwd|secret|api[_-]?key|private[_-]?key|access[_-]?token|expo_token)\b[\s\"\x27]*[:=]', line):
            prefix = line[0] if line[:1] in ('+', '-', ' ') else ''
            line = prefix + '[REDACTED: credential-like assignment]\n'
        lines.append(line)
    return terminal_safe(''.join(lines))


def write_private(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name('.' + path.name + '-' + uuid.uuid4().hex)
    try:
        with tmp.open('x', encoding='utf-8') as f:
            os.chmod(tmp, 0o600)
            f.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def parse_raw(raw):
    fields = raw.split(b'\0')
    entries = []
    i = 0
    while i < len(fields) and fields[i]:
        header = fields[i].decode('ascii').split()
        if len(header) != 5 or not header[0].startswith(':') or i + 1 >= len(fields):
            raise ValueError('Git差分の一覧形式を確認できません')
        old_mode, new_mode, old_oid, new_oid, change = header
        if change not in {'A', 'D', 'M', 'T', 'U', 'X', 'B'}:
            raise ValueError('想定外のGit差分形式です')
        if not OID.fullmatch(old_oid) or not OID.fullmatch(new_oid):
            raise ValueError('Git差分のobject idが不正です')
        name = os.fsdecode(fields[i + 1])
        if not name:
            raise ValueError('空のGit差分ファイル名です')
        entries.append({'path': name, 'change': change, 'old_mode': old_mode[1:],
                        'new_mode': new_mode, 'old_oid': old_oid, 'new_oid': new_oid})
        i += 2
    return entries


class GitDiffReport:
    def __init__(self, repo, directory, git, redactor=None):
        self.repo = Path(repo).resolve()
        self.directory = Path(directory)
        self.git = git
        self.redactor = redactor
        self.data = {'schema_version': 1, 'run_id': self.directory.name, 'status': 'prepared',
                     'created_at': dt.datetime.now().astimezone().isoformat(),
                     'repo': display_path(self.repo), 'sections': [], 'notes': []}

    def g(self, *args):
        return self.git('--no-pager', '--literal-pathspecs', '-c', 'color.ui=false',
                        '-c', 'diff.autoRefreshIndex=false', *args)[0]

    def diff(self, *args):
        return self.g('diff', '--no-ext-diff', '--no-textconv', '--no-color', '--no-renames',
                      '--submodule=short', *args)

    def size(self, oid, rel, mode):
        if mode == '000000':
            return 0
        if mode not in ('100644', '100755'):
            return None
        if set(oid) != {'0'}:
            return int(self.g('cat-file', '-s', oid).strip())
        # Working tree only. Never follow a symlink, including ancestor dirs.
        p = Path(rel)
        if p.is_absolute() or '..' in p.parts or '.git' in p.parts:
            return None
        full = self.repo
        for part in p.parts:
            full /= part
            if full.is_symlink():
                return None
        try:
            info = full.lstat()
        except FileNotFoundError:
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) else None

    def collect(self, key, title, before, after=None):
        if not OID.fullmatch(before) or (after is not None and not OID.fullmatch(after)):
            raise ValueError('比較コミットIDが不正です')
        refs = [before] + ([after] if after else [])
        entries = parse_raw(self.diff('--raw', '-z', '--no-abbrev', *refs, '--'))
        section = {'key': key, 'title': title, 'from': before,
                   'to': after or 'tracked working tree', 'total_files': len(entries),
                   'omitted_files': max(0, len(entries) - MAX_FILES), 'files': []}
        budget = MAX_SECTION_CHARS
        for entry in entries[:MAX_FILES]:
            rel = entry['path']
            item = {'path': display_path(rel), 'change': entry['change']}
            reason = None
            if sensitive_path(rel):
                reason = '秘密情報を含み得るファイルのため本文非表示'
            elif Path(rel).suffix.lower() in BINARY_SUFFIXES:
                reason = 'バイナリ/成果物のため本文非表示'
            elif budget <= 0:
                reason = 'レポート容量上限のため本文省略'
            else:
                sizes = (self.size(entry['old_oid'], rel, entry['old_mode']),
                         self.size(entry['new_oid'], rel, entry['new_mode']))
                if any(n is None for n in sizes):
                    reason = 'シンボリックリンク/サブモジュール等のため本文非表示'
                elif any(n > MAX_FILE_BYTES for n in sizes):
                    reason = '大きいファイルのため本文省略（片側2MiB超）'
            if reason:
                item['note'] = reason
            else:
                patch = self.diff('--patch', '--unified=3', '--src-prefix=a/', '--dst-prefix=b/',
                                  *refs, '--', rel).decode('utf-8', errors='replace')
                text = masked_text(patch, self.redactor)
                limit = min(MAX_PATCH_CHARS, budget)
                if len(text) > limit:
                    text = text[:limit] + '\n[省略: このファイルの差分表示は途中までです]\n'
                    item['truncated'] = True
                item['patch'] = text
                budget -= len(text)
            section['files'].append(item)
        return section

    def begin(self, before, target, remote, branch):
        self.data.update({'from': before, 'to': target, 'remote': display_path(remote),
                          'branch': display_path(branch)})
        self.data['sections'] = [
            self.collect('incoming', '1. GitHubから取得した変更（更新前HEAD → 取得先コミット）', before, target),
            self.collect('local_before', '2. 更新前の手元修正（更新前HEAD → 更新前作業ツリー）', before),
        ]
        self.save()

    def finish(self, status, after=None, error=None):
        self.data['status'] = status
        self.data['finished_at'] = dt.datetime.now().astimezone().isoformat()
        if after:
            self.data['actual_after'] = after
        if status in ('updated', 'up_to_date') and after:
            # This is NOT incoming changes; show remaining user edits separately.
            self.data['sections'] = [s for s in self.data['sections'] if s['key'] != 'local_after']
            self.data['sections'].append(self.collect(
                'local_after', '3. 更新後に残った手元修正（更新後HEAD → 統合後作業ツリー）', after))
        if error:
            self.data['error'] = masked_text(str(error), self.redactor)[:2000]
        self.save()

    def save(self):
        # The text file is replaced atomically, so viewers never read half a diff.
        write_private(self.directory / TEXT_NAME, render(self.data))
        write_private(self.directory / JSON_NAME, json.dumps(self.data, ensure_ascii=False, indent=2) + '\n')

    def summary(self):
        return {'status': self.data['status'], 'file': str(self.directory / TEXT_NAME),
                'metadata': str(self.directory / JSON_NAME), 'from': self.data.get('from'),
                'to': self.data.get('to'), 'sections': [
                    {'key': s['key'], 'changed_files': s['total_files'], 'omitted_files': s['omitted_files']}
                    for s in self.data['sections']]}


def render(data):
    lines = ['AnimeMaps | Git更新の差分', '=' * 72,
             'Run: ' + data['run_id'], '状態: ' + STATUS.get(data['status'], data['status']),
             'リポジトリ: ' + data.get('repo', ''),
             '取得元: ' + data.get('remote', '') + '/' + data.get('branch', ''),
             '更新前: ' + data.get('from', '(未確認)'), '取得先: ' + data.get('to', '(未確認)')]
    if data.get('actual_after'):
        lines.append('更新後: ' + data['actual_after'])
    lines += ['', 'これは閲覧用です。+ は追加、- は削除です。パッチ適用には使用しないでください。',
              '手元修正とGitHub更新は別欄です。未追跡/無視ファイル・ビルド用自動補正は比較対象外です。',
              '移動は削除と追加で表示します。大量/大きい差分は省略を明記します。',
              '秘密ファイル本文は非表示、既知のキー/トークンはマスクします（完全な秘匿は保証しません）。',
              '差分窓を閉じてもビルドは止まりません。承認待ちにはならず、ビルドはそのまま続きます。',
              'このレポートの状態はGit更新の結果です。ビルド結果はstatus/logsで確認してください。']
    if data.get('error'):
        lines += ['', 'Git更新時の停止理由: ' + data['error']]
    for section in data['sections']:
        lines += ['', '=' * 72, section['title'],
                  f"比較: {section['from']} → {section['to']}",
                  f"変更ファイル: {section['total_files']} 件"]
        if not section['total_files']:
            lines.append('差分なし')
        for item in section['files']:
            lines.append('  ' + item['change'] + '  ' + item['path'] + ('  [' + item['note'] + ']' if item.get('note') else ''))
        if section['omitted_files']:
            lines.append(f"[省略: ファイル一覧は先頭{MAX_FILES}件のみ。残り{section['omitted_files']}件]")
        for item in section['files']:
            if item.get('patch'):
                lines += ['', '--- ' + item['path'] + ' ---', item['patch']]
    return terminal_safe('\n'.join(lines)) + '\n'
