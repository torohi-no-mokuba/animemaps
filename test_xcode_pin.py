#!/usr/bin/env python3
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import animemaps_build as ab


class Runner:
    def __init__(self, directory, selected_dir, version='26.6'):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.selected_dir = str(selected_dir)
        self.version = version
        self.calls = []
        self.cancelled = False
        self.log = open(self.directory / 'run.log', 'a+', encoding='utf-8')

    def command(self, command, **kwargs):
        command = [str(x) for x in command]
        self.calls.append((command, kwargs))
        if command == ['/usr/bin/xcode-select', '-p']:
            return (self.selected_dir + '\n').encode(), 0
        if command == ['/usr/bin/xcodebuild', '-version']:
            return (f'Xcode {self.version}\nBuild version TEST\n').encode(), 0
        if command == ['/usr/bin/xcodebuild', '-checkFirstLaunchStatus']:
            return b'', 0
        raise AssertionError(command)

    def say(self, message):
        self.log.write(str(message) + '\n')
        self.log.flush()

    def check_cancelled(self):
        return None


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.config = self.root / 'config'
        self.dev = self.root / 'Xcode.app' / 'Contents' / 'Developer'
        self.dev.mkdir(parents=True)
        self.patches = [patch.object(ab, 'STATE_DIR', self.state), patch.object(ab, 'CONFIG_DIR', self.config)]
        for item in self.patches:
            item.start()
        self.args = SimpleNamespace(action='run', target='ios', local=None, fix_motion=False, xcode=None)
        self.cfg = {**ab.DEFAULTS, 'repo': str(self.root / 'repo'), 'xcode_choice': '26.6', 'xcode_app_path': 'auto'}

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.temp.cleanup()

    def builder(self, version='26.6'):
        runner = Runner(self.state / 'runs' / 'test-run', self.dev, version)
        return ab.Builder(self.args, self.cfg, runner), runner

    def test_auto_uses_current_xcode_26_without_global_change(self):
        builder, runner = self.builder('26.6')
        try:
            selected = builder.select_xcode({'PATH': '/usr/bin'})
            self.assertEqual(selected['DEVELOPER_DIR'], str(self.dev))
            self.assertEqual(builder.report['xcode']['choice'], '26.6')
            self.assertEqual(builder.report['xcode']['version'], '26.6')
            self.assertFalse(any(call[0][:2] == ['/usr/bin/xcode-select', '-s'] for call in runner.calls))
        finally:
            runner.log.close()

    def test_xcode_27_is_rejected_when_no_26_exists(self):
        builder, runner = self.builder('27.0')
        try:
            with self.assertRaisesRegex(ab.BuildError, r'Xcode 26[.]6 が見つかりません'):
                builder.select_xcode({'PATH': '/usr/bin'})
        finally:
            runner.log.close()

    def test_latest_accepts_current_newer_xcode(self):
        self.args.xcode = 'latest'
        builder, runner = self.builder('27.1')
        try:
            selected = builder.select_xcode({'PATH': '/usr/bin'})
            self.assertEqual(selected['DEVELOPER_DIR'], str(self.dev))
            self.assertEqual(builder.report['xcode']['choice'], 'latest')
            self.assertEqual(builder.report['xcode']['version'], '27.1')
        finally:
            runner.log.close()

    def test_cli_choice_overrides_config(self):
        self.cfg['xcode_choice'] = 'latest'
        self.args.xcode = '26.6'
        builder, runner = self.builder('26.6')
        try:
            builder.select_xcode({'PATH': '/usr/bin'})
            self.assertEqual(builder.report['xcode']['choice'], '26.6')
        finally:
            runner.log.close()

    def test_explicit_xcode_path_is_pinned(self):
        self.cfg['xcode_app_path'] = str(self.dev.parent.parent)
        builder, runner = self.builder('26.6')
        try:
            selected = builder.select_xcode({'PATH': '/usr/bin'})
            self.assertEqual(selected['DEVELOPER_DIR'], str(self.dev))
            self.assertFalse(any(call[0] == ['/usr/bin/xcode-select', '-p'] for call in runner.calls))
        finally:
            runner.log.close()

    def test_toolchain_keeps_developer_dir_for_following_commands(self):
        builder, runner = self.builder('26.6')
        try:
            with patch.object(ab.shutil, 'which', return_value='/usr/bin/fake'):
                selected = builder.toolchain({'PATH': '/usr/bin'}, 'ios')
            self.assertEqual(selected['DEVELOPER_DIR'], str(self.dev))
            build_calls = [kwargs for command, kwargs in runner.calls if command and command[0] == '/usr/bin/xcodebuild']
            self.assertTrue(build_calls)
            self.assertTrue(all(x['env']['DEVELOPER_DIR'] == str(self.dev) for x in build_calls))
        finally:
            runner.log.close()


if __name__ == '__main__':
    unittest.main()
