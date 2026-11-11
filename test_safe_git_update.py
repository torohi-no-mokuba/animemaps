#!/usr/bin/env python3
"""Real local Git tests; no GitHub/EAS/Apple/network access."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import animemaps_build as ab
import safe_git_update as sg
import test_automation as fixtures


class SafeGitUpdateTests(unittest.TestCase):
    setUp = fixtures.Tests.setUp
    tearDown = fixtures.Tests.tearDown
    make_project = fixtures.Tests.make_project
    builder = fixtures.Tests.builder
    remote_commit = fixtures.Tests.remote_commit
    run_builder = fixtures.Tests.run_builder

    def base(self, filename='app.json', text=None):
        path = self.project / filename
        if text is None:
            data = json.loads(path.read_text())
            data['expo']['version'] = '0.96.2'
            text = json.dumps(data, indent=2) + '\n'
        path.write_text(text)
        fixtures.git(self.repo, 'add', str(path))
        fixtures.git(self.repo, 'commit', '-m', 'multiline base')
        fixtures.git(self.repo, 'push', 'origin', 'main')
        return path, text, path.relative_to(self.repo).as_posix()

    def simple_changes(self):
        p, base, rel = self.base()
        local = json.loads(base)
        local['expo']['ios']['infoPlist']['CFBundleAllowMixedLocalizations'] = True
        local['expo']['ios']['infoPlist']['ITSAppUsesNonExemptEncryption'] = False
        local['expo']['ios']['entitlements'] = {
            'com.apple.security.application-groups': ['group.com.animemaps.app']}
        p.write_text(json.dumps(local, indent=2) + '\n')
        remote = json.loads(base)
        remote['expo']['version'] = '0.96.3'
        self.remote_commit(rel, json.dumps(remote, indent=2) + '\n')
        return p

    def fetched_updater(self):
        b = self.builder()
        b.git('fetch', 'origin')
        target = fixtures.git(self.repo, 'rev-parse', 'origin/main')
        incoming = set(b.git('diff', '--name-only', '--no-renames', '-z', 'HEAD', target)[0].split(b'\0')) - {b''}
        local = set(b.git('diff', '--name-only', '--no-renames', '-z', 'HEAD')[0].split(b'\0')) - {b''}
        u = sg.SafeUpdater(self.repo, self.state, self.runner.directory,
                          b.git, self.runner.say, self.runner, b.env)
        return b, u, target, sorted(incoming & local), incoming, local

    def journal(self, u, target, overlaps, incoming, local):
        j, _, _ = u.prepare(target, overlaps, incoming, local)
        sg.save_json(u.directory / 'transaction.json', j)
        sg.save_json(u.pending, {'directory': str(u.directory.resolve())})
        return j

    def test_user_example_updates_main_and_preserves_local_ios_fields(self):
        p = self.simple_changes()
        b = self.builder()
        b.sync()
        data = json.loads(p.read_text())['expo']
        self.assertEqual(data['version'], '0.96.3')
        self.assertIs(data['ios']['infoPlist']['ITSAppUsesNonExemptEncryption'], False)
        self.assertEqual(data['ios']['entitlements']['com.apple.security.application-groups'], ['group.com.animemaps.app'])
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), fixtures.git(self.repo, 'rev-parse', 'origin/main'))
        self.assertEqual(fixtures.git(self.repo, 'diff', '--cached'), '')
        self.assertEqual(b.report['git_update']['mode'], 'three_way')
        self.assertEqual(fixtures.git(self.repo, 'stash', 'list'), '')
        self.assertIn('ITSAppUsesNonExemptEncryption', b.patch.decode())
        self.assertNotIn('-    "version": "0.96.2"', b.patch.decode())

    def test_same_remote_change_already_applied_locally_becomes_clean(self):
        p, base, rel = self.base()
        changed = base.replace('"version": "0.96.2"', '"version": "0.96.3"')
        p.write_text(changed)
        self.remote_commit(rel, changed)
        self.builder().sync()
        self.assertEqual(fixtures.git(self.repo, 'status', '--porcelain'), '')

    def test_true_conflict_preserves_head_index_and_file_bytes(self):
        p, base, rel = self.base()
        p.write_text(base.replace('"version": "0.96.2"', '"version": "0.96.8"'))
        expected = p.read_bytes()
        head = fixtures.git(self.repo, 'rev-parse', 'HEAD')
        self.remote_commit(rel, base.replace('"version": "0.96.2"', '"version": "0.96.3"'))
        with self.assertRaisesRegex(ab.BuildError, '競合'):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), expected)
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(fixtures.git(self.repo, 'diff', '--cached'), '')
        self.assertTrue((self.runner.directory / 'git-update' / '0.conflict').is_file())
        self.assertFalse(list((self.state / 'pending-git-updates').glob('*.json')))

    def test_no_content_is_logged_on_conflict(self):
        p, base, rel = self.base('app.config.js', 'first\nconst secret="initial";\nlast\n')
        p.write_text(base.replace('initial', 'PRIVATE_TOKEN_LOCAL_XYZ'))
        self.remote_commit(rel, base.replace('initial', 'PRIVATE_TOKEN_REMOTE_XYZ'))
        with self.assertRaises(ab.BuildError):
            self.builder().sync()
        log = self.runner.log_path.read_text()
        self.assertNotIn('PRIVATE_TOKEN_', log)

    def test_both_build_snapshots_get_merged_content_and_same_commit(self):
        p = self.simple_changes()
        (self.project / 'old.ipa').write_bytes(b'prior artifact')
        b = self.builder()
        b.sync(); b.select_project()
        ios = b.make_worktree('ios-test')
        android = b.make_worktree('android-test')
        self.assertEqual((ios / 'app.json').read_bytes(), p.read_bytes())
        self.assertEqual((android / 'app.json').read_bytes(), p.read_bytes())
        self.assertEqual(fixtures.git(ios, 'rev-parse', 'HEAD'), fixtures.git(android, 'rev-parse', 'HEAD'))
        self.assertEqual((self.project / 'old.ipa').read_bytes(), b'prior artifact')
        b.cleanup()

    def test_real_sync_followed_by_mock_both_build_succeeds(self):
        self.simple_changes()
        b = self.builder()
        self.run_builder(b)
        self.assertEqual(b.report['status'], 'succeeded')
        self.assertTrue(list(self.project.glob('AnimeMaps-*.ipa')))
        self.assertTrue(list(self.project.glob('AnimeMaps-*.aab')))

    def test_next_update_without_overlap_needs_no_manual_stash(self):
        p = self.simple_changes()
        self.builder().sync()
        other = self.root / 'other'
        (other / 'README.txt').write_text('next update')
        fixtures.git(other, 'add', '.')
        fixtures.git(other, 'commit', '-m', 'second update')
        fixtures.git(other, 'push', 'origin', 'main')
        self.builder().sync()
        self.assertEqual((self.repo / 'README.txt').read_text(), 'next update')
        self.assertIn('ITSAppUsesNonExemptEncryption', p.read_text())

    def test_next_same_file_version_bump_reintegrates_on_new_run(self):
        p = self.simple_changes()
        self.builder().sync()
        other = self.root / 'other'
        rp = other / p.relative_to(self.repo)
        rp.write_text(rp.read_text().replace('"version": "0.96.3"', '"version": "0.96.4"'))
        fixtures.git(other, 'add', '.')
        fixtures.git(other, 'commit', '-m', 'second same-file update')
        fixtures.git(other, 'push', 'origin', 'main')
        self.runner.log.close()
        self.runner = fixtures.FakeRunner(self.state / 'runs' / '20261002-120001-abcdef')
        self.builder().sync()
        data = json.loads(p.read_text())['expo']
        self.assertEqual(data['version'], '0.96.4')
        self.assertIn('ITSAppUsesNonExemptEncryption', data['ios']['infoPlist'])

    def test_existing_stashes_not_used_or_dropped(self):
        p = self.project / 'app.config.js'
        p.write_text(p.read_text() + '// saved stash\n')
        fixtures.git(self.repo, 'stash', 'push', '-m', 'user-stash')
        stash = fixtures.git(self.repo, 'rev-parse', 'refs/stash')
        self.simple_changes()
        self.builder().sync()
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'refs/stash'), stash)

    def test_staged_overlap_stops_without_touching_index(self):
        p = self.simple_changes()
        fixtures.git(self.repo, 'add', str(p))
        staged = fixtures.git(self.repo, 'diff', '--cached')
        head = fixtures.git(self.repo, 'rev-parse', 'HEAD')
        before = p.read_bytes()
        with self.assertRaisesRegex(ab.BuildError, 'ステージ済み'):
            self.builder().sync()
        self.assertEqual(fixtures.git(self.repo, 'diff', '--cached'), staged)
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(p.read_bytes(), before)

    def test_staged_then_undone_worktree_change_is_not_missed(self):
        p, base, rel = self.base()
        p.write_text(base.replace('"version": "0.96.2"', '"version": "0.96.8"'))
        fixtures.git(self.repo, 'add', str(p))
        p.write_text(base)
        staged = fixtures.git(self.repo, 'diff', '--cached')
        self.remote_commit(rel, base.replace('"version": "0.96.2"', '"version": "0.96.3"'))
        with self.assertRaisesRegex(ab.BuildError, 'ステージ済み'):
            self.builder().sync()
        self.assertEqual(fixtures.git(self.repo, 'diff', '--cached'), staged)
        self.assertEqual(p.read_text(), base)

    def test_staged_disjoint_file_is_preserved(self):
        self.simple_changes()
        q = self.project / 'app.config.js'
        q.write_text(q.read_text() + '// stage this\n')
        fixtures.git(self.repo, 'add', str(q))
        before = fixtures.git(self.repo, 'diff', '--cached')
        self.builder().sync()
        self.assertEqual(fixtures.git(self.repo, 'diff', '--cached'), before)

    def test_no_update_does_not_merge_or_fetch(self):
        p = self.simple_changes()
        head, data = fixtures.git(self.repo, 'rev-parse', 'HEAD'), p.read_bytes()
        b = self.builder(no_update=True)
        b.sync()
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(data, p.read_bytes())
        self.assertEqual(b.report['git_update']['mode'], 'no_update')
        self.assertFalse(any('fetch' in c for c, _ in self.runner.calls))

    def test_config_can_disable_automatic_merging(self):
        p = self.simple_changes()
        data = p.read_bytes()
        self.cfg['auto_merge_local_changes'] = False
        with self.assertRaisesRegex(ab.BuildError, '無効'):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), data)

    def test_untracked_and_ignored_files_are_not_lost(self):
        self.simple_changes()
        paths = [self.project / 'old.ipa', self.project / '.env.local']
        for p in paths:
            p.write_bytes(b'preserve-me')
        self.builder().sync()
        for p in paths:
            self.assertEqual(p.read_bytes(), b'preserve-me')

    def test_remote_file_collision_rolls_back_temporary_working_revert(self):
        p = self.simple_changes()
        before, head = p.read_bytes(), fixtures.git(self.repo, 'rev-parse', 'HEAD')
        # Add another upstream file colliding with an ignored local env.
        other = self.root / 'other'
        rp = other / self.project.relative_to(self.repo) / '.env.local'
        rp.write_text('REMOTE=1\n')
        fixtures.git(other, 'add', '-f', str(rp))
        fixtures.git(other, 'commit', '-m', 'incoming collision')
        fixtures.git(other, 'push', 'origin', 'main')
        q = self.project / '.env.local'
        q.write_text('LOCAL=private\n')
        with self.assertRaises(ab.BuildError):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertEqual(q.read_text(), 'LOCAL=private\n')
        self.assertFalse(list((self.state / 'pending-git-updates').glob('*.json')))

    def test_binary_overlap_stops(self):
        p, base, rel = self.base('app.config.js', 'one\ntwo\nthree\n')
        p.write_bytes(b'one\0LOCAL\n')
        self.remote_commit(rel, 'one\nREMOTE\nthree\n')
        with self.assertRaisesRegex(ab.BuildError, 'UTF-8'):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), b'one\0LOCAL\n')

    def test_delete_modify_stops(self):
        p, base, rel = self.base()
        p.unlink()
        self.remote_commit(rel, base.replace('0.96.2', '0.96.3'))
        with self.assertRaisesRegex(ab.BuildError, '削除'):
            self.builder().sync()
        self.assertFalse(p.exists())

    def test_remote_rename_stops(self):
        p = self.simple_changes()
        data = p.read_bytes()
        other = self.root / 'other'
        old = other / p.relative_to(self.repo)
        fixtures.git(other, 'mv', str(old), str(old.with_name('renamed.json')))
        fixtures.git(other, 'commit', '-m', 'rename')
        fixtures.git(other, 'push', 'origin', 'main')
        with self.assertRaisesRegex(ab.BuildError, '移動'):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), data)

    def test_symlink_local_stops(self):
        p = self.simple_changes()
        outside = self.root / 'outside.json'
        outside.write_bytes(p.read_bytes())
        p.unlink(); p.symlink_to(outside)
        before = outside.read_bytes()
        with self.assertRaisesRegex(ab.BuildError, 'シンボリック'):
            self.builder().sync()
        self.assertEqual(outside.read_bytes(), before)
        self.assertTrue(p.is_symlink())

    def test_file_mode_change_stops(self):
        p = self.simple_changes()
        p.chmod(0o755)
        with self.assertRaisesRegex(ab.BuildError, '実行権限'):
            self.builder().sync()
        self.assertEqual(p.stat().st_mode & 0o777, 0o755)

    def test_invalid_json_stops_before_update(self):
        p, base, rel = self.base()
        p.write_text(base.replace('"expo": {', '"expo": {\nBROKEN'))
        before = p.read_bytes()
        self.remote_commit(rel, base.replace('0.96.2', '0.96.3'))
        with self.assertRaisesRegex(ab.BuildError, 'JSON'):
            self.builder().sync()
        self.assertEqual(p.read_bytes(), before)

    def test_duplicate_json_keys_stop_before_update(self):
        p, base, rel = self.base()
        p.write_text(base.replace('"version": "0.96.2"', '"version": "0.96.2", "version": "0.96.8"'))
        self.remote_commit(rel, base.replace('0.96.2', '0.96.3'))
        with self.assertRaisesRegex(ab.BuildError, 'JSON'):
            self.builder().sync()

    def test_custom_merge_driver_is_not_executed(self):
        p = self.simple_changes()
        (self.repo / '.gitattributes').write_text('*.json merge=always-ours\n')
        fixtures.git(self.repo, 'config', 'merge.always-ours.driver', 'echo unsafe')
        with self.assertRaisesRegex(ab.BuildError, '特殊属性'):
            self.builder().sync()

    def test_post_merge_hook_not_executed(self):
        self.simple_changes()
        marker = self.root / 'hook-ran'
        hook = self.repo / '.git/hooks/post-merge'
        hook.write_text('#!/bin/sh\ntouch "' + str(marker) + '"\n')
        hook.chmod(0o755)
        self.builder().sync()
        self.assertFalse(marker.exists())

    def test_git_environment_overrides_removed(self):
        with patch.dict(os.environ, {'GIT_INDEX_FILE':'/tmp/wrong-index', 'GIT_DIR':'/wrong', 'GIT_CONFIG_COUNT':'1'}):
            env = ab.base_environment()
        self.assertNotIn('GIT_INDEX_FILE', env)
        self.assertNotIn('GIT_DIR', env)
        self.assertNotIn('GIT_CONFIG_COUNT', env)

    def test_recovery_before_fast_forward_restores_local(self):
        p = self.simple_changes()
        before, head = p.read_bytes(), fixtures.git(self.repo, 'rev-parse', 'HEAD')
        b, u, target, overlap, incoming, local = self.fetched_updater()
        j = self.journal(u, target, overlap, incoming, local)
        sg.durable_write(p, (u.directory / '0.base').read_bytes(), j['files'][0]['permissions'])
        self.assertEqual(u.recover_pending(), 'rolled_back')
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), head)
        self.assertFalse(u.pending.exists())

    def test_recovery_after_fast_forward_restores_merged(self):
        p = self.simple_changes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        j = self.journal(u, target, overlap, incoming, local)
        sg.durable_write(p, (u.directory / '0.base').read_bytes(), j['files'][0]['permissions'])
        fixtures.git(self.repo, 'merge', '--ff-only', target)
        self.assertEqual(u.recover_pending(), 'completed')
        self.assertEqual(p.read_bytes(), (u.directory / '0.merged').read_bytes())
        self.assertFalse(u.pending.exists())

    def test_recovery_does_not_overwrite_new_user_edit(self):
        p = self.simple_changes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        self.journal(u, target, overlap, incoming, local)
        p.write_text('a new user edit after interruption\n')
        with self.assertRaisesRegex(sg.UpdateError, '別の手元修正'):
            u.recover_pending()
        self.assertEqual(p.read_text(), 'a new user edit after interruption\n')
        self.assertTrue(u.pending.exists())

    def test_recovery_checks_backup_hash(self):
        self.simple_changes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        self.journal(u, target, overlap, incoming, local)
        (u.directory / '0.local').write_text('tampered\n')
        with self.assertRaisesRegex(sg.UpdateError, '整合性'):
            u.recover_pending()
        self.assertTrue(u.pending.exists())

    def test_git_index_lock_stops(self):
        self.simple_changes()
        lock = self.repo / '.git/index.lock'
        lock.touch()
        try:
            with self.assertRaisesRegex(ab.BuildError, 'index.lock'):
                self.builder().sync()
        finally:
            lock.unlink()

    def test_checkout_umask_077_preserves_original_file_permissions(self):
        p = self.simple_changes()
        p.chmod(0o644)
        oldmask = os.umask(0o077)
        try:
            self.builder().sync()
        finally:
            os.umask(oldmask)
        self.assertEqual(p.stat().st_mode & 0o777, 0o644)
        self.assertIn('ITSAppUsesNonExemptEncryption', p.read_text())

    def test_multiple_overlaps_one_conflict_changes_nothing(self):
        p = self.simple_changes()
        q = self.project / 'app.config.js'
        q.write_text('// LOCAL\n')
        other = self.root / 'other'
        (other / q.relative_to(self.repo)).write_text('// REMOTE\n')
        fixtures.git(other, 'add', '.')
        fixtures.git(other, 'commit', '-m', 'second overlap conflict')
        fixtures.git(other, 'push', 'origin', 'main')
        before = p.read_bytes(), q.read_bytes(), fixtures.git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaises(ab.BuildError):
            self.builder().sync()
        self.assertEqual((p.read_bytes(), q.read_bytes(), fixtures.git(self.repo, 'rev-parse', 'HEAD')), before)

    def test_merge_error_restores_original_without_stash(self):
        p = self.simple_changes()
        before = p.read_bytes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        real_git = u.git
        def fail(*args, **kw):
            if 'merge' in args:
                raise ab.CommandError('simulated fast-forward command error')
            return real_git(*args, **kw)
        u.git = fail
        with self.assertRaises(ab.CommandError):
            u.integrate(target, overlap, incoming, local)
        self.assertEqual(p.read_bytes(), before)
        self.assertFalse(u.pending.exists())
        self.assertEqual(fixtures.git(self.repo, 'stash', 'list'), '')

    def test_cancellation_restores_original_and_does_not_build(self):
        p = self.simple_changes()
        before = p.read_bytes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        real_git = u.git
        def cancel(*args, **kw):
            if 'merge' in args:
                raise ab.Cancelled('cancelled')
            return real_git(*args, **kw)
        u.git = cancel
        with self.assertRaises(ab.Cancelled):
            u.integrate(target, overlap, incoming, local)
        self.assertEqual(p.read_bytes(), before)
        self.assertFalse(u.pending.exists())

    def test_protected_snapshot_file_permissions(self):
        self.simple_changes()
        self.builder().sync()
        for p in (self.runner.directory / 'git-update').iterdir():
            if p.is_file():
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)


    def test_changed_head_during_preview_stops_before_touching_working_files(self):
        p = self.simple_changes()
        before = p.read_bytes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        actual = self.runner.command
        def run(command, **kw):
            result = actual(command, **kw)
            if 'merge-file' in command:
                (self.project / 'app.config.js').write_text('// changed while checking\n')
            return result
        with patch.object(self.runner, 'command', side_effect=run):
            with self.assertRaisesRegex(sg.UpdateError, '確認中'):
                u.integrate(target, overlap, incoming, local)
        self.assertEqual(p.read_bytes(), before)
        self.assertFalse(u.pending.exists())

    def test_json_check_rejects_invalid_merged_output(self):
        p = self.simple_changes()
        before = p.read_bytes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        actual = self.runner.command
        def run(command, **kw):
            if 'merge-file' in command:
                return b'{"x": 1, "x": 2}', 0
            return actual(command, **kw)
        with patch.object(self.runner, 'command', side_effect=run):
            with self.assertRaisesRegex(sg.UpdateError, '統合後のJSON'):
                u.integrate(target, overlap, incoming, local)
        self.assertEqual(p.read_bytes(), before)

    def test_restore_io_failure_leaves_recoverable_journal(self):
        p = self.simple_changes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        actual = sg.durable_write
        def fail_restore(path, data, mode=0o600):
            if Path(path) == p and b'ITSAppUsesNonExemptEncryption' in data:
                raise OSError('simulated storage failure')
            return actual(path, data, mode)
        with patch.object(sg, 'durable_write', side_effect=fail_restore):
            with self.assertRaises(OSError):
                u.integrate(target, overlap, incoming, local)
        self.assertTrue(u.pending.exists())
        self.assertEqual(fixtures.git(self.repo, 'rev-parse', 'HEAD'), target)
        self.assertEqual(u.recover_pending(), 'completed')
        self.assertIn('ITSAppUsesNonExemptEncryption', p.read_text())
        self.assertFalse(u.pending.exists())

    def test_automatic_next_start_recovers_interrupted_update_first(self):
        p = self.simple_changes()
        before = p.read_bytes()
        b, u, target, overlap, incoming, local = self.fetched_updater()
        j = self.journal(u, target, overlap, incoming, local)
        sg.durable_write(p, (u.directory / '0.base').read_bytes(), j['files'][0]['permissions'])
        self.runner.log.close()
        self.runner = fixtures.FakeRunner(self.state / 'runs' / '20261002-120001-abcdef')
        # No update requested: recovery still prevents an incomplete worktree build.
        b = self.builder(no_update=True)
        b.sync()
        self.assertEqual(p.read_bytes(), before)
        self.assertFalse(u.pending.exists())

    def test_remote_main_never_receives_local_change(self):
        self.simple_changes()
        remote_before = fixtures.git(self.origin, 'rev-parse', 'refs/heads/main')
        self.builder().sync()
        self.assertEqual(fixtures.git(self.origin, 'rev-parse', 'refs/heads/main'), remote_before)
        blob = fixtures.git(self.origin, 'show', 'refs/heads/main:animemaps-mobile-0.96.2v2/app.json')
        self.assertNotIn('ITSAppUsesNonExemptEncryption', blob)

if __name__ == '__main__':
    unittest.main()
