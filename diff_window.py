#!/usr/bin/env python3
"""Read-only, dedicated Terminal Git-diff viewer. Never signals build processes.

No shell commands from diff contents, no auto-close, no pager shell escapes.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

import git_diff
import log_window

MAX_VIEW_BYTES = 12 * 1024 * 1024


def report_path(directory):
    directory = log_window.checked_run_dir(directory)
    path = directory / git_diff.TEXT_NAME
    if path.is_symlink() or not path.is_file():
        raise ValueError('この実行にはGit差分レポートがありません。--local / --no-updateではGit更新差分を作成しません。')
    if path.stat().st_size > MAX_VIEW_BYTES:
        raise ValueError('Git差分レポートが大きすぎます')
    return path


def viewer_shell_command(directory):
    args = [sys.executable, '-u', str(Path(__file__).resolve()), 'show',
            '--run-dir', str(directory), '--pager']
    return ' '.join(shlex.quote(str(x)) for x in args)


def open_window(directory):
    """New Terminal window ONLY; unlike log_window this never auto-closes."""
    directory = log_window.checked_run_dir(directory)
    report_path(directory)
    if sys.platform != 'darwin':
        print('Git差分窓はmacOSのみです。~/bin/animemaps-build diff で確認してください。', flush=True)
        return False
    token = uuid.uuid4().hex
    title = 'AnimeMaps Git diff | ' + directory.name + ' | ' + token[:8]
    try:
        result = subprocess.run(['/usr/bin/osascript', '-', viewer_shell_command(directory), title],
                                input=log_window.OPEN_SCRIPT, text=True, capture_output=True, timeout=20)
        if result.returncode:
            raise RuntimeError('Terminalのオートメーション許可またはGUI接続を確認してください')
        lines = result.stdout.strip().splitlines()
        if len(lines) != 2 or not lines[0].isdigit():
            raise RuntimeError('差分窓の作成を確認できませんでした')
        # Distinct prefix: log_window's success auto-closer never sees this window.
        log_window.write_json(directory / ('diff-window-' + token + '.json'), {
            'run_id': directory.name, 'token': token, 'window_id': int(lines[0]),
            'title': title, 'auto_close': False})
        print('Git差分を専用の別ウィンドウで表示しました。成功後も残ります。', flush=True)
        return True
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print('Git差分窓を開けませんでした。ビルドは継続します: ' + git_diff.terminal_safe(str(exc))[:300], flush=True)
        print('差分の再表示: ~/bin/animemaps-build diff-window --run-id ' + directory.name, flush=True)
        return False


def pager_environment():
    env = dict(os.environ)
    # less has both LESSOPEN preprocessors and shell/editor escape commands.
    for key in list(env):
        if key.startswith(('LESS', 'GIT_PAGER')) or key in ('PAGER', 'VISUAL', 'EDITOR'):
            env.pop(key, None)
    env['LESSSECURE'] = '1'
    return env


def show(directory, pager=False):
    path = report_path(directory)
    text = git_diff.terminal_safe(path.read_text(encoding='utf-8'))
    if not pager or not sys.stdout.isatty() or not Path('/usr/bin/less').is_file():
        print(text, end='', flush=True)
        return 0
    print('Git差分: ↑↓ / Spaceで移動、/で検索、qで閲覧終了。ビルドは独立して継続します。', flush=True)
    try:
        # Feed text, not an arbitrary path, into a fixed pager. -R/-r omitted:
        # neither file content nor a malicious commit can emit terminal controls.
        with subprocess.Popen(['/usr/bin/less', '-S', '-X', '-F'],
                              stdin=subprocess.PIPE, env=pager_environment()) as proc:
            try:
                proc.communicate(text.encode('utf-8'))
            except KeyboardInterrupt:
                proc.terminate()
                proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        print(text, end='', flush=True)
    print('\n差分の閲覧を終了しました。この窓は閉じて構いません。ビルドは停止していません。', flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='AnimeMaps Git差分表示（ビルド操作なし）')
    parser.add_argument('action', choices=['show', 'open'])
    parser.add_argument('--run-dir', required=True)
    parser.add_argument('--pager', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.action == 'open':
            return 0 if open_window(args.run_dir) else 1
        return show(args.run_dir, pager=args.pager)
    except KeyboardInterrupt:
        print('\n閲覧だけを終了しました。ビルドは継続します。')
        return 0
    except (OSError, ValueError) as exc:
        print(git_diff.terminal_safe(str(exc)), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
