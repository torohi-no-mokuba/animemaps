#!/usr/bin/env python3
"""Read-only live summary in the ORIGINAL terminal (Python 3.9+).

No credentials, build commands, log parsing, window control or worker signalling.
Observes one immutable run directory; success requires its completion marker.
"""
from __future__ import annotations
import datetime as dt
import os
from pathlib import Path
import shutil
import signal
import sys
import threading
import time
import unicodedata

import log_window
import build_control

PHASES = {
    'config_inspection': 'Config inspection', 'config_repair': 'Known issue repair (copy only)',
    'config_recheck': 'Config recheck',
    'local_snapshot': 'Local source snapshot', 'motion_fix': 'Motion purpose repair (copy only)',
    'git_auto_merge': 'Git update / merging local edits',
    'starting': 'starting', 'git_sync': 'Git update', 'preparing': 'environment setup',
    'node': 'Node / EAS setup', 'environment': 'production environment',
    'toolchain': 'toolchain check', 'dependencies': 'npm ci',
    'expo_config': 'Expo config', 'preflight': 'preflight', 'ready': 'ready',
    'build': 'EAS local build', 'validate': 'artifact verification',
    'stopping': 'stopping / cleanup', 'save': 'saving artifact', 'done': 'done', 'cleanup': 'cleanup',
}
ACTIVE = {'checking', 'building', 'validating', 'saving'}
DONE = {'succeeded', 'checks_passed', 'failed', 'cancelled', 'rejected'}


def clean(value):
    """No terminal control, multiline or bidi characters from a path/report."""
    return ''.join(c if not unicodedata.category(c).startswith('C') else ' ' for c in str(value))


def clip(text, columns):
    text = clean(text)
    if columns < 4:
        return text[:max(0, columns)]
    widths = [0 if unicodedata.combining(c) else (2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1) for c in text]
    if sum(widths) <= columns:
        return text
    used = 0
    out = []
    for c, width in zip(text, widths):
        if used + width > columns - 3:
            break
        out.append(c)
        used += width
    return ''.join(out) + '...'


def selected(target):
    return ('ios', 'android') if target == 'both' else ((target,) if target in ('ios', 'android') else ())


def platform_state(details, is_selected, result, action):
    if not is_selected:
        return 'not selected'
    status = details.get('status', 'pending')
    if status == 'succeeded':
        return 'succeeded'
    if status in ('failed', 'cancelled', 'skipped'):
        return status
    if result in ('failed', 'cancelled', 'rejected'):
        return ('cancelled' if result == 'cancelled' else 'failed') if status in ACTIVE else 'skipped'
    if result == 'checks_passed' and status == 'checks_passed':
        return 'checked (not built)'
    if result == 'succeeded':
        # A completion marker without per-platform success is not enough evidence.
        return 'unknown'
    return {
        'pending': 'waiting', 'checking': 'checking',
        'checks_passed': 'checked (not built)' if action == 'check' else 'waiting (ready)',
        'building': 'running', 'validating': 'verifying', 'saving': 'saving',
    }.get(status, 'unknown')


def snapshot(directory, result=None):
    launch = log_window.read_json(directory / 'launch.json')
    if launch.get('run_id') != directory.name:
        launch = {}
    report = log_window.read_json(directory / 'report.json')
    if report.get('run_id', directory.name) != directory.name:
        report = {}
    target = report.get('target', launch.get('target', ''))
    ps = report.get('platforms', {})
    if not isinstance(ps, dict):
        ps = {}
    if not selected(target):
        target = 'both' if 'ios' in ps and 'android' in ps else next((p for p in ('ios', 'android') if p in ps), '')
    action = report.get('action', 'run')
    stopping = result is None and bool(build_control.requested(directory))
    view = {
        'run': directory.name, 'project': clean(report.get('project', 'checking...')),
        'version': clean(report.get('app_version', '')),
        'source_mode': clean(report.get('source_mode', launch.get('source_mode', ''))),
        'started_at': report.get('started_at') or launch.get('started_at'),
        'phase': PHASES.get(report.get('phase'), 'preparing'),
        'overall': 'stopping' if stopping else result or ('finishing' if report.get('status') in DONE else 'running'),
        'platforms': {}, 'artifacts': [], 'result': result,
    }
    for p in ('ios', 'android'):
        details = ps.get(p, {})
        if not isinstance(details, dict):
            details = {}
        value = platform_state(details, p in selected(target), result, action)
        phase = PHASES.get(details.get('phase'), '')
        view['platforms'][p] = value + (' [' + phase + ']' if phase and p in selected(target) else '')
        if details.get('status') == 'succeeded' and isinstance(details.get('file'), str):
            view['artifacts'].append((p, clean(details['file'])))
    return view


def elapsed(started, current=None):
    try:
        began = dt.datetime.fromisoformat(started)
        if began.tzinfo is None:
            return '--:--:--'
        current = current or dt.datetime.now(dt.timezone.utc)
        seconds = max(0, int((current - began).total_seconds()))
        return f'{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}'
    except (ValueError, TypeError, OverflowError):
        return '--:--:--'


def lines_for(view, timer):
    version = (' / ' + view['version']) if view['version'] else ''
    return [
        'AnimeMaps build summary | ' + view['run'],
        'Project: ' + view['project'] + version + (' [' + view.get('source_mode', '') + ']' if view.get('source_mode') else ''),
        'iOS build situation: ' + view['platforms']['ios'],
        'Android build situation: ' + view['platforms']['android'],
        'Overall: ' + view['overall'] + ' | phase: ' + view['phase'],
        'Elapsed: ' + timer,
        'Stop: ~/bin/animemaps-build stop | Ctrl+C: detach summary only.' if not view['result'] else 'Finished. See result below.',
    ]


class Renderer:
    """Redraw only our own lines. Never clear the screen or close a window."""
    def __init__(self, stream, tty=None):
        self.stream = stream
        self.tty = (bool(getattr(stream, 'isatty', lambda: False)()) and os.environ.get('TERM') != 'dumb') if tty is None else tty
        self.last_key = None
        self.last_width = None
        self.last_height = None
        self.rows = 0

    def render(self, view, timer):
        # Redirected stdout gets state changes only, not one block every second.
        key = (view['project'], view['version'], view.get('source_mode', ''), view['overall'], view['phase'], tuple(view['platforms'].items()))
        if not self.tty and key == self.last_key:
            return
        lines = lines_for(view, timer)
        size = shutil.get_terminal_size((100, 24))
        width = max(1, size.columns - 1)
        if self.tty:
            if self.rows and self.last_width == width and self.last_height == size.lines and self.rows < size.lines - 1:
                self.stream.write(f'\x1b[{self.rows}A')
            # On resize, append a fresh bounded block rather than cursor-moving
            # through possibly rewrapped old output belonging to the user's shell.
            for line in lines:
                self.stream.write('\r\x1b[2K' + clip(line, width) + '\n')
        else:
            self.stream.write('\n' + '\n'.join(clean(line) for line in lines) + '\n')
        self.stream.flush()
        self.rows = len(lines)
        self.last_width = width
        self.last_height = size.lines
        self.last_key = key


def result_lines(directory, view):
    lines = ['\n結果: ' + clean(view['overall'])]
    lines.extend(p + ' 保存先: ' + path for p, path in view['artifacts'])
    lines.append('保存ログ: ' + str(directory / 'run.log'))
    if view['result'] != 'succeeded':
        # Do not copy possibly sensitive free-form error/report/env text into a new display.
        lines.append('失敗・中断の詳細は専用ログ窓または logs で確認してください。')
    return '\n'.join(lines) + '\n'


def watch(directory, poll=1.0, stream=None, dead_grace=3.0, startup_timeout=30.0):
    """Observe this run only. Ctrl+C/SIGHUP/pipe closure never signal the build."""
    directory = log_window.checked_run_dir(directory)
    stream = stream or sys.stdout
    renderer = Renderer(stream)
    start = time.monotonic()
    lost_since = None
    original_handlers = {}
    def detach(signum, frame):
        raise KeyboardInterrupt
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            original_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, detach)
    try:
        while True:
            result = log_window.run_result(directory)
            if result is None:
                pid = log_window.running_pid(directory)
                if pid is not None and not log_window.pid_alive(pid):
                    lost_since = lost_since if lost_since is not None else time.monotonic()
                    if time.monotonic() - lost_since >= dead_grace:
                        # Re-check the marker after liveness: worker may just have finished.
                        result = log_window.run_result(directory) or 'failed'
                elif pid is not None:
                    lost_since = None
                elif time.monotonic() - start > startup_timeout:
                    result = log_window.run_result(directory) or 'failed'
            view = snapshot(directory, result)
            renderer.render(view, elapsed(view['started_at']))
            if result is not None:
                stream.write(result_lines(directory, view))
                stream.flush()
                return 0 if result in ('succeeded', 'checks_passed') else (2 if result == 'rejected' else 1)
            time.sleep(poll)
    except KeyboardInterrupt:
        try:
            stream.write('\n要約表示を終了しました。ビルド本体は停止していません。\n'
                         '再表示: ~/bin/animemaps-build status --follow --run-id ' + directory.name + '\n')
            stream.flush()
        except OSError:
            pass
        return 0
    except OSError:
        # A disconnected UI is not a build failure; do not write completion state.
        return 0
    finally:
        for sig, handler in original_handlers.items():
            signal.signal(sig, handler)
