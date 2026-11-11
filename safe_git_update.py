#!/usr/bin/env python3
"""Conservative three-way integration of local, unstaged text edits (Python 3.9+).

No stash, commit, push, hard reset, or conflict preference. Compute every merge
before changing the original worktree. Journal the small fast-forward transaction
so an interrupted update cannot silently build a half-restored working tree.
Staged overlaps, renames/deletions, binaries and custom filters stop for review.
"""
from __future__ import annotations
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import uuid


class UpdateError(RuntimeError):
    pass


MAX_TEXT_BYTES = 4 * 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def durable_write(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name('.' + path.name + '.am-update-' + uuid.uuid4().hex)
    try:
        with open(temp, 'xb') as f:
            os.chmod(temp, mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        try:
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as e:
            if e.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
    finally:
        if temp.exists():
            temp.unlink()


def save_json(path, data):
    durable_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode())


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError('non-JSON constant')
    return json.loads(data.decode('utf-8'), object_pairs_hook=pairs,
                      parse_constant=invalid_constant)


class SafeUpdater:
    def __init__(self, repo, state_dir, run_dir, git, say, runner, env):
        self.repo = Path(repo).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.directory = Path(run_dir) / 'git-update'
        self.git = git
        self.say = say
        self.runner = runner
        self.env = env
        key = digest(os.fsencode(str(self.repo)))
        self.pending = self.state_dir / 'pending-git-updates' / (key + '.json')

    def g(self, *args, **kwargs):
        return self.git('--literal-pathspecs', *args, **kwargs)

    def head(self):
        return self.g('rev-parse', 'HEAD')[0].decode().strip()

    def branch(self):
        return self.g('symbolic-ref', '-q', 'HEAD')[0].decode().strip()

    def patch(self, cached=False):
        extra = ['--cached'] if cached else []
        return self.g('diff', '--binary', '--no-ext-diff', '--no-textconv',
                      '--no-renames', *extra, 'HEAD')[0]

    def busy_check(self):
        for name in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD',
                     'rebase-merge', 'rebase-apply', 'index.lock'):
            p = Path(self.g('rev-parse', '--git-path', name)[0].decode().strip())
            if not p.is_absolute():
                p = self.repo / p
            if p.exists():
                raise UpdateError(f'Gitの別操作または未完了操作を検出したため更新しません: {name}')

    def path(self, rel):
        p = Path(rel)
        if (not isinstance(rel, str) or not p.parts or p.is_absolute()
                or '..' in p.parts or '.git' in p.parts
                or any(ord(c) < 32 or ord(c) == 127 for c in rel)):
            raise UpdateError('安全に扱えないファイル名のため自動統合しません')
        current = self.repo
        for part in p.parts:
            current /= part
            if current.is_symlink():
                raise UpdateError(f'シンボリックリンクは自動統合しません: {rel}')
        return current

    def read_working(self, rel):
        path = self.path(rel)
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise UpdateError(f'削除・移動されたファイルは自動統合しません: {rel}')
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise UpdateError(f'通常の単独ファイル以外は自動統合しません: {rel}')
        if info.st_size > MAX_TEXT_BYTES:
            raise UpdateError(f'大きいファイルは自動統合しません: {rel}')
        return path.read_bytes(), stat.S_IMODE(info.st_mode)

    def blob(self, commit, rel):
        out = self.g('ls-tree', '-z', commit, '--', rel)[0]
        entries = [x for x in out.split(b'\0') if x]
        if len(entries) != 1:
            raise UpdateError(f'追加・削除・移動を伴うため自動統合しません: {rel}')
        metadata, name = entries[0].split(b'\t', 1)
        mode, kind, oid = metadata.decode().split()
        if os.fsdecode(name) != rel or kind != 'blob' or mode not in ('100644', '100755'):
            raise UpdateError(f'通常のテキストファイルではないため自動統合しません: {rel}')
        size = int(self.g('cat-file', '-s', oid)[0])
        if size > MAX_TEXT_BYTES:
            raise UpdateError(f'大きいファイルは自動統合しません: {rel}')
        return mode, oid, self.g('cat-file', 'blob', oid)[0]

    def index_entry(self, rel):
        out = self.g('ls-files', '--stage', '-z', '--', rel)[0]
        items = [x for x in out.split(b'\0') if x]
        if len(items) != 1:
            raise UpdateError(f'インデックスを安全に確認できません: {rel}')
        metadata, name = items[0].split(b'\t', 1)
        mode, oid, stage = metadata.decode().split()
        if os.fsdecode(name) != rel or stage != '0':
            raise UpdateError(f'未解決のインデックスを検出しました: {rel}')
        return mode, oid

    def check_text_rules(self, incoming, local):
        # A customized checkout/merge/filter could transform bytes under our feet.
        # Do not guess at those semantics. Ordinary Expo JSON/JS uses none of these.
        if any(Path(os.fsdecode(p)).name == '.gitattributes' for p in incoming | local):
            raise UpdateError('.gitattributesの変更と同時には自動統合しません')
        for setting in ('core.autocrlf', 'core.sparseCheckout'):
            out, code = self.g('config', '--get', setting, allow_failure=True)
            if code == 0 and out.strip().lower() not in (b'', b'false', b'no', b'off', b'0'):
                raise UpdateError(f'{setting}の特別設定があるため自動統合しません')

    def check_attributes(self, rel):
        attrs = self.g('check-attr', '-z', 'filter', 'working-tree-encoding', 'eol', 'merge', '--', rel)[0].split(b'\0')
        for i in range(0, len(attrs) - 2, 3):
            value = attrs[i + 2]
            if value not in (b'unspecified',):
                raise UpdateError(f'フィルターまたは特殊属性があるため自動統合しません: {rel}')
        marker = self.g('ls-files', '-v', '-z', '--', rel)[0][:1]
        if marker != b'H':
            raise UpdateError(f'skip-worktree/assume-unchanged等を検出しました: {rel}')

    def prepare(self, target, overlaps, incoming, local):
        self.busy_check()
        old = self.head()
        branch = self.branch()
        original_patch, cached_patch = self.patch(), self.patch(True)
        # Applying an automatic stash would lose/mix the user's staging choices.
        # This version intentionally auto-merges only unstaged overlapping files.
        staged = set(self.g('diff', '--cached', '--name-only', '--no-renames', '-z', 'HEAD')[0].split(b'\0')) - {b''}
        if staged & set(overlaps):
            raise UpdateError('ステージ済みの変更とGitHub更新が同じファイルにあるため自動統合しません。ステージ状態を保護して停止します')
        self.check_text_rules(incoming, local)
        self.directory.mkdir(parents=True, exist_ok=False, mode=0o700)
        durable_write(self.directory / 'working-before.patch', original_patch)
        durable_write(self.directory / 'index-before.patch', cached_patch)
        files = []
        self.say('同じファイルへの変更を検出しました。一時ファイルで3-way統合を事前検証します')
        for i, raw in enumerate(sorted(overlaps)):
            rel = os.fsdecode(raw)
            self.check_attributes(rel)
            mode, oid, base = self.blob(old, rel)
            remote_mode, remote_oid, remote = self.blob(target, rel)
            current, perms = self.read_working(rel)
            if self.index_entry(rel) != (mode, oid):
                raise UpdateError(f'インデックスが変更されているため自動統合しません: {rel}')
            if mode != remote_mode or bool(perms & 0o111) != (mode == '100755'):
                raise UpdateError(f'実行権限変更を伴うため自動統合しません: {rel}')
            try:
                for content in (base, current, remote):
                    content.decode('utf-8')
                    if b'\0' in content or b'\r' in content:
                        raise ValueError('binary or non-LF file')
                if rel.endswith('.json'):
                    for content in (base, current, remote):
                        strict_json(content)
            except (UnicodeError, ValueError):
                raise UpdateError(f'通常のUTF-8/LFテキスト、または有効なJSONでないため自動統合しません: {rel}')
            versions = {'base': base, 'local': current, 'remote': remote}
            for label, content in versions.items():
                durable_write(self.directory / f'{i}.{label}', content)
            if current == remote or current == base:
                merged, code = remote, 0
            elif remote == base:
                merged, code = current, 0
            else:
                merged, code = self.runner.command(
                    ['git', '-c', 'merge.conflictStyle=diff3', 'merge-file', '--stdout',
                     '-L', 'LOCAL', '-L', 'BASE', '-L', 'GITHUB',
                     str(self.directory / f'{i}.local'), str(self.directory / f'{i}.base'),
                     str(self.directory / f'{i}.remote')],
                    cwd=self.directory, env=self.env, capture=True, allow_failure=True, timeout=30)
            if code:
                # Keep details private; never put file contents / secrets into run.log.
                durable_write(self.directory / f'{i}.conflict', merged)
                save_json(self.directory / 'conflict.json', {'path': rel, 'git_exit_code': code})
                raise UpdateError(
                    f'同じファイルの同じ変更範囲に競合、または統合エラーがあります: {rel}\n'
                    f'元のmain・手元ファイルは変更していません。詳細: {self.directory}/conflict.json')
            if rel.endswith('.json'):
                try:
                    strict_json(merged)
                except (ValueError, UnicodeError):
                    raise UpdateError(f'統合後のJSON検査に失敗したため元ファイルを変更せず停止: {rel}')
            versions['merged'] = merged
            durable_write(self.directory / f'{i}.merged', merged)
            # Git checkout may recreate a file using the process umask.
            mask = os.umask(0o077)
            os.umask(mask)
            checkout_mode = (0o777 if mode == '100755' else 0o666) & ~mask
            files.append({'path': rel, 'permissions': perms, 'checkout_permissions': checkout_mode, 'mode': mode,
                          'base_oid': oid, 'remote_oid': remote_oid,
                          'sha256': {k: digest(v) for k, v in versions.items()}})
            self.say(f'自動統合の事前検証OK: {rel}')
        if (self.head() != old or self.branch() != branch
                or self.patch() != original_patch or self.patch(True) != cached_patch):
            raise UpdateError('確認中にGitまたは手元の編集が変わりました。元ファイルを変更せず停止します')
        self.busy_check()
        return {'repo': str(self.repo), 'old': old, 'target': target, 'branch': branch,
                'phase': 'prepared', 'files': files}, original_patch, cached_patch

    def read_saved(self, directory, i, label, entry):
        path = directory / f'{i}.{label}'
        if path.is_symlink() or not path.is_file():
            raise UpdateError('更新バックアップが見つかりません。自動復旧しません')
        data = path.read_bytes()
        if digest(data) != entry['sha256'][label]:
            raise UpdateError('更新バックアップの整合性が一致しません。自動復旧しません')
        return data

    def finish(self, directory, journal, result):
        journal['phase'] = result
        save_json(directory / 'transaction.json', journal)
        if self.pending.exists():
            self.pending.unlink()

    def recover_pending(self, announce=True):
        if not self.pending.exists():
            return None
        pointer = json.loads(self.pending.read_text())
        directory = Path(pointer['directory']).resolve()
        # A pointer cannot authorize restoring arbitrary files.
        if not directory.is_relative_to(self.state_dir / 'runs') or directory.name != 'git-update':
            raise UpdateError('更新記録の保存先が不正です。自動復旧しません')
        journal = json.loads((directory / 'transaction.json').read_text())
        if journal.get('repo') != str(self.repo):
            raise UpdateError('更新記録のリポジトリが一致しません')
        if journal.get('phase') in ('completed', 'rolled_back'):
            self.pending.unlink()
            return journal['phase']
        self.busy_check()
        head = self.head()
        if self.branch() != journal['branch'] or head not in (journal['old'], journal['target']):
            raise UpdateError(f'未完了のGit更新がありますがHEADが変わっています。バックアップを保護して停止: {directory}')
        use_remote = head == journal['target']
        desired_label = 'merged' if use_remote else 'local'
        allowed_label = 'remote' if use_remote else 'base'
        # Validate ALL files before restoring any of them. Unknown concurrent edits
        # are preserved, not overwritten by a recovery guess.
        restore = []
        for i, entry in enumerate(journal['files']):
            rel = entry['path']
            desired = self.read_saved(directory, i, desired_label, entry)
            allowed = self.read_saved(directory, i, allowed_label, entry)
            current, perms = self.read_working(rel)
            oid = entry['remote_oid'] if use_remote else entry['base_oid']
            if self.index_entry(rel) != (entry['mode'], oid):
                raise UpdateError(f'中断後にステージ状態が変わっています。上書きせず停止: {rel}\nバックアップ: {directory}')
            permitted = {entry['permissions']}
            if use_remote and current == allowed:
                permitted.add(entry['checkout_permissions'])
            if current not in (desired, allowed) or perms not in permitted:
                raise UpdateError(f'中断後の別の手元修正を検出しました。上書きせず停止: {rel}\nバックアップ: {directory}')
            restore.append((rel, current, desired, perms, entry['permissions']))
        for rel, expected, desired, observed_mode, mode in restore:
            current, perms = self.read_working(rel)
            if current != expected or perms != observed_mode:
                raise UpdateError(f'復旧中にファイルが変わりました。上書きせず停止: {rel}')
            if current != desired or perms != mode:
                durable_write(self.path(rel), desired, mode)
        result = 'completed' if use_remote else 'rolled_back'
        self.finish(directory, journal, result)
        if announce:
            self.say('中断されたGit更新を安全な状態へ復元しました: ' + result)
        return result

    def integrate(self, target, overlaps, incoming, local):
        journal, original_patch, cached_patch = self.prepare(target, overlaps, incoming, local)
        # Persist backups/journal before temporarily restoring only overlap files.
        save_json(self.directory / 'transaction.json', journal)
        self.pending.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.pending.exists():
            raise UpdateError('未完了のGit更新があります。新しい更新を重ねず停止します')
        save_json(self.pending, {'directory': str(self.directory.resolve())})
        try:
            if (self.head() != journal['old'] or self.branch() != journal['branch']
                    or self.patch() != original_patch or self.patch(True) != cached_patch):
                raise UpdateError('更新直前にGitまたは手元修正が変わりました。上書きしません')
            for i, entry in enumerate(journal['files']):
                current, perms = self.read_working(entry['path'])
                if digest(current) != entry['sha256']['local'] or perms != entry['permissions']:
                    raise UpdateError('更新直前のファイル変更を検出したため停止します')
                base = self.read_saved(self.directory, i, 'base', entry)
                durable_write(self.path(entry['path']), base, entry['permissions'])
            # Index/staging has not been altered. Non-overlap local edits remain.
            if self.head() != journal['old'] or self.branch() != journal['branch'] or self.patch(True) != cached_patch:
                raise UpdateError('更新中にGitの状態が変わりました。上書きせず停止します')
            for entry in journal['files']:
                if digest(self.read_working(entry['path'])[0]) != entry['sha256']['base']:
                    raise UpdateError('更新中に同じファイルの別編集を検出しました')
            self.busy_check()
            self.g('-c', 'merge.autoStash=false', '-c', 'core.hooksPath=/dev/null',
                   'merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', target,
                   label='最新mainを取り込み、手元修正を自動統合')
            # The same journal recovery path also performs the normal final restore.
            if self.head() != journal['target']:
                raise UpdateError('Git更新後のコミットが一致しません')
            self.recover_pending(announce=False)
        except BaseException:
            was_cleaning = getattr(self.runner, 'cleaning', False)
            self.runner.cleaning = True
            try:
                if self.pending.exists():
                    self.recover_pending()
            except BaseException:
                self.say(f'Git更新の復旧記録を保持しています。元ファイルのバックアップ: {self.directory}')
            finally:
                self.runner.cleaning = was_cleaning
            raise
        self.say('Git更新と手元修正の自動統合が完了しました。commit・pushは行っていません')
        return {'mode': 'three_way', 'from': journal['old'], 'to': target,
                'merged_files': [x['path'] for x in journal['files']],
                'backup_directory': str(self.directory)}
