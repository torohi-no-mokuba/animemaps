#!/usr/bin/env python3
"""Optional macOS Terminal viewer. No build commands, tokens or credentials here.

The viewer follows one immutable run directory, never latest.json. Its helper
closes only the newly created, one-tab Terminal window matching id/title/tty,
and only once the viewer has returned and the tab is idle. Closing the viewer
manually never signals the detached build worker.
"""
from __future__ import annotations
import argparse
import codecs
import datetime as dt
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid

RUNS_DIR = Path.home() / '.local/state/animemaps-build/runs'
RUN_ID = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{6}$')
TOKEN = re.compile(r'^[0-9a-f]{32}$')
TERMINAL_STATES = {'succeeded', 'failed', 'cancelled', 'checks_passed', 'rejected'}

# All variable strings are argv values, not interpolated AppleScript source.
OPEN_SCRIPT = r'''
on run argv
    set viewerCommand to item 1 of argv
    set viewerTitle to item 2 of argv
    tell application "Terminal"
        set previousIDs to id of every window
        set viewerTab to do script viewerCommand
        set custom title of viewerTab to viewerTitle
        set viewerTTY to tty of viewerTab
        repeat with candidate in windows
            if (id of candidate) is not in previousIDs then
                if (count of tabs of candidate) is 1 then
                    if (tty of tab 1 of candidate) is viewerTTY then
                        set visible of candidate to true
                        activate
                        return (id of candidate as text) & linefeed & viewerTTY
                    end if
                end if
            end if
        end repeat
    end tell
    error "Created log window could not be identified safely; will not auto-close."
end run
'''

CLOSE_SCRIPT = r'''
on run argv
    set wantedID to (item 1 of argv) as integer
    set wantedTitle to item 2 of argv
    set wantedTTY to item 3 of argv
    if application "Terminal" is not running then return "gone"
    tell application "Terminal"
        repeat with candidate in windows
            if (id of candidate) is wantedID then
                if (count of tabs of candidate) is not 1 then return "not-owned"
                set candidateTab to tab 1 of candidate
                if (tty of candidateTab) is not wantedTTY then return "not-owned"
                if (custom title of candidateTab) is not wantedTitle then return "not-owned"
                if busy of candidateTab then return "busy"
                close candidate saving no
                return "closed"
            end if
        end repeat
    end tell
    return "gone"
end run
'''


def read_json(path):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path, value):
    path = Path(path)
    temp = path.with_name(path.name + '.tmp-' + uuid.uuid4().hex[:8])
    with temp.open('x', encoding='utf-8') as out:
        os.chmod(temp, 0o600)
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write('\n')
    os.replace(temp, path)


def checked_run_dir(directory):
    directory = Path(directory).expanduser().resolve()
    if (directory.parent != RUNS_DIR.resolve() or not RUN_ID.fullmatch(directory.name)
            or not directory.is_dir()):
        raise ValueError('ログの実行ディレクトリが不正です')
    return directory


def checked_token(token):
    if not TOKEN.fullmatch(token or ''):
        raise ValueError('ログウィンドウ識別子が不正です')
    return token


def window_paths(directory, token):
    checked_token(token)
    return (directory / ('log-window-' + token + '.json'),
            directory / ('log-window-' + token + '-viewer.json'))


def viewer_shell_command(directory, token, auto_close):
    args = [sys.executable, '-u', str(Path(__file__).resolve()), 'watch',
            '--run-dir', str(directory), '--token', token]
    if auto_close:
        args.append('--auto-close')
    # Return to the existing shell when the viewer ends. Never exec/exit the
    # shell: this keeps failed runs visible regardless of Terminal profile.
    return ' '.join(shlex.quote(str(arg)) for arg in args)


def open_window(directory, auto_close=True):
    """Open a NEW Terminal window; failure must not abort a running build."""
    directory = checked_run_dir(directory)
    if sys.platform != 'darwin':
        print('ログ窓の自動表示はmacOSのみです。logs --followで確認してください。', flush=True)
        return False
    token = uuid.uuid4().hex
    title = 'AnimeMaps build log | ' + directory.name + ' | ' + token[:8]
    metadata, _ = window_paths(directory, token)
    command = viewer_shell_command(directory, token, auto_close)
    try:
        result = subprocess.run(
            ['/usr/bin/osascript', '-', command, title], input=OPEN_SCRIPT,
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or 'Terminalへの操作が許可されませんでした')
        lines = result.stdout.strip().splitlines()
        if len(lines) != 2 or not lines[0].isdigit() or not re.fullmatch(r'/dev/tty[^\s]*', lines[1]):
            raise RuntimeError('ログ窓のIDを安全に確認できません')
        write_json(metadata, {'run_id': directory.name, 'token': token,
                             'window_id': int(lines[0]), 'tty': lines[1], 'title': title})
        print('別ウィンドウでログ表示を開始しました。成功時は自動で閉じ、失敗時は残します。', flush=True)
        return True
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        # Do not kill the build or retry do script (which could open duplicates).
        message = str(exc) if not isinstance(exc, subprocess.TimeoutExpired) else 'Terminalの応答を確認できませんでした'
        print('ログ窓を自動表示できませんでした: ' + message[:500], flush=True)
        print('ビルド本体は継続します。~/bin/animemaps-build logs --follow で確認してください。', flush=True)
        return False


def pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 1:
            return False
        status = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='],
                                capture_output=True, text=True, timeout=5)
        return status.returncode == 0 and bool(status.stdout.strip()) and not status.stdout.strip().startswith('Z')
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return False


def run_result(directory):
    """Read only this run's terminal marker; do not trust an early success flag."""
    completed = read_json(directory / 'completion.json')
    if completed.get('run_id') == directory.name and completed.get('status') in TERMINAL_STATES:
        return completed['status']
    report = read_json(directory / 'report.json')
    # Compatibility for an already-finished 1.0.1 run opened manually.
    if not (directory / 'worker.json').exists():
        if report.get('finished_at') and report.get('status') in TERMINAL_STATES:
            return report['status']
    return None


def running_pid(directory):
    for filename in ('worker.json', 'launch.json'):
        record = read_json(directory / filename)
        if record.get('run_id') == directory.name and record.get('pid'):
            return record['pid']
    return None


def should_close(directory, token):
    _, viewer_path = window_paths(directory, token)
    viewer = read_json(viewer_path)
    return (viewer.get('run_id') == directory.name and viewer.get('token') == token
            and viewer.get('status') == 'succeeded' and viewer.get('auto_close') is True
            and run_result(directory) == 'succeeded')


def close_once(metadata):
    result = subprocess.run(
        ['/usr/bin/osascript', '-', str(metadata['window_id']), metadata['title'], metadata['tty']],
        input=CLOSE_SCRIPT, capture_output=True, text=True, timeout=10,
    )
    return result.stdout.strip() if result.returncode == 0 else 'error'


def close_when_idle(directory, token, timeout=60):
    directory = checked_run_dir(directory)
    metadata_path, _ = window_paths(directory, token)
    # Give the viewer time to return to its shell. Never force-close a busy tab.
    time.sleep(2)
    deadline = time.monotonic() + timeout
    outcome = 'timeout'
    while time.monotonic() < deadline:
        if not should_close(directory, token):
            outcome = 'not-successful'
            break
        metadata = read_json(metadata_path)
        if (metadata.get('run_id') != directory.name or metadata.get('token') != token
                or type(metadata.get('window_id')) is not int or metadata['window_id'] <= 0
                or not isinstance(metadata.get('title'), str)
                or not isinstance(metadata.get('tty'), str)
                or not re.fullmatch(r'/dev/tty[^\s]*', metadata['tty'])):
            # Creation metadata may not yet be written if a short build finished.
            time.sleep(0.5)
            continue
        try:
            outcome = close_once(metadata)
        except (OSError, subprocess.TimeoutExpired):
            outcome = 'error'
        if outcome != 'busy':
            break
        time.sleep(0.5)
    write_json(directory / ('log-window-' + token + '-close.json'), {'outcome': outcome})
    return 0 if outcome in ('closed', 'gone') else 1


def launch_closer(directory, token):
    with open(os.devnull, 'wb') as null:
        subprocess.Popen(
            [sys.executable, '-u', str(Path(__file__).resolve()), 'close',
             '--run-dir', str(directory), '--token', token],
            stdin=subprocess.DEVNULL, stdout=null, stderr=null,
            start_new_session=True, close_fds=True,
        )


def display_summary(directory, result):
    report = read_json(directory / 'report.json')
    print('\n' + '=' * 60)
    print('結果: ' + result)
    for platform, details in report.get('platforms', {}).items():
        if isinstance(details, dict):
            print(platform + ': ' + str(details.get('status', 'unknown')))
            if details.get('file'):
                print('保存先: ' + str(details['file']))
    # run.log already contains the masked error; don't expose raw launch logs.
    print('保存ログ: ' + str(directory / 'run.log'))
    if result != 'succeeded':
        print('失敗・中断したため、このログウィンドウは自動で閉じません。')
        if not (directory / 'run.log').exists():
            print('開始前のエラーは次のファイルを確認してください: ' + str(directory / 'launcher.log'))
    print('=' * 60, flush=True)


def watch(directory, token, auto_close=True, poll=0.5):
    directory = checked_run_dir(directory)
    _, viewer_path = window_paths(directory, token)
    print('AnimeMaps ビルドログ / ' + directory.name)
    print('この窓を閉じてもビルドは継続します。停止する場合は animemaps-build stop を使ってください。')
    print('成功時はこの窓だけ自動で閉じます。失敗・中断時は残します。\n', flush=True)
    log = None
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    start = last_notice = time.monotonic()
    lost_since = None
    result = None
    try:
        while True:
            if log is None and (directory / 'run.log').is_file():
                log = (directory / 'run.log').open('rb')
            if log:
                chunk = log.read(65536)
                if chunk:
                    print(decoder.decode(chunk), end='', flush=True)
                    last_notice = time.monotonic()
                    # Drain existing output before considering a terminal marker.
                    continue
            result = run_result(directory)
            if result:
                break
            pid = running_pid(directory)
            if pid is not None and not pid_alive(pid):
                lost_since = lost_since or time.monotonic()
                if time.monotonic() - lost_since >= 3:
                    result = 'failed'
                    break
            elif pid is not None:
                lost_since = None
            elif time.monotonic() - start > 30:
                result = 'failed'
                break
            if time.monotonic() - last_notice >= 20:
                report = read_json(directory / 'report.json')
                phases = ', '.join(k + '=' + str(v.get('status', '?')) for k, v in report.get('platforms', {}).items() if isinstance(v, dict))
                print('\n[' + dt.datetime.now().strftime('%H:%M:%S') + '] 処理継続中 ' + phases, flush=True)
                last_notice = time.monotonic()
            time.sleep(poll)
        # Flush a final partial UTF-8 sequence without losing preceding output.
        print(decoder.decode(b'', final=True), end='', flush=True)
        display_summary(directory, result)
        write_json(viewer_path, {'run_id': directory.name, 'token': token,
                                'status': result, 'auto_close': auto_close})
        if result == 'succeeded' and auto_close:
            print('ビルド完了。このログウィンドウを閉じます。ログは保存されています。', flush=True)
            launch_closer(directory, token)
        return 0 if result in ('succeeded', 'checks_passed') else 1
    except KeyboardInterrupt:
        print('\nログ表示だけを終了しました。ビルド本体は継続しています。', flush=True)
        return 0
    finally:
        if log:
            log.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description='AnimeMaps run-specific log viewer')
    parser.add_argument('action', choices=('watch', 'close'))
    parser.add_argument('--run-dir', required=True)
    parser.add_argument('--token', required=True)
    parser.add_argument('--auto-close', action='store_true')
    args = parser.parse_args()
    if args.action == 'watch':
        return watch(args.run_dir, args.token, args.auto_close)
    return close_when_idle(args.run_dir, args.token)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print('ログ表示エラー: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
