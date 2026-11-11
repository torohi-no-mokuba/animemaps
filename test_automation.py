#!/usr/bin/env python3
"""Network-free tests. Real temporary Git repos; mocked EAS and macOS toolchains."""
import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from types import SimpleNamespace

import animemaps_build as ab


def git(root, *args):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True)
    return r.stdout.decode().strip()


class FakeRunner(ab.Runner):
    def __init__(self, directory):
        super().__init__(directory)
        self.calls = []
        self.fail_android = False
        self.missing_motion = False
        self.bad_preflight = False

    def command(self, command, **kwargs):
        command = [str(x) for x in command]
        self.calls.append((command, kwargs))
        cwd = Path(kwargs.get("cwd") or ".")
        if command[0] == "npx":
            op = command[3]
            if op == "whoami":
                return b"onewayaltair\n", 0
            if op == "project:info":
                return b"@onewayaltair/animemaps\n", 0
            if op == "env:pull":
                assert "--non-interactive" in command
                Path(command[command.index("--path") + 1]).write_text("EXPO_PUBLIC_TEST=fresh-value\n# GOOGLE_SERVICES_JSON=***** (secret)\n")
                return b"", 0
            if op == "build" and "--help" in command:
                return b"--freeze-credentials --non-interactive --output", 0
            if op == "build":
                assert "--non-interactive" in command and "--freeze-credentials" in command
                assert "--local" in command
                assert "--auto-submit" not in command
                target = command[command.index("--platform") + 1]
                env = kwargs["env"]
                assert env["EXPO_NO_KEYCHAIN"] == "1"
                assert env["EXPO_PUBLIC_TEST"] == "fresh-value"
                if target == "android" and self.fail_android:
                    raise ab.CommandError("simulated Gradle failure")
                destination = Path(command[command.index("--output") + 1])
                with zipfile.ZipFile(destination, "w") as z:
                    if target == "ios":
                        data = {"CFBundleIdentifier": "com.animemaps.app", "CFBundleVersion": "300", "CFBundleShortVersionString": "0.96.2"}
                        if not self.missing_motion:
                            data["NSMotionUsageDescription"] = "Fixture purpose text"
                        z.writestr("Payload/AnimeMaps.app/Info.plist", plistlib.dumps(data))
                    else:
                        z.writestr("BundleConfig.pb", b"fixture")
                        z.writestr("base/manifest/AndroidManifest.xml", b"fixture")
                return b"", 0
        if command[:2] == ["npm", "ci"]:
            (cwd / "node_modules").mkdir(exist_ok=True)
            return b"", 0
        if command[:3] == ["npm", "run", "eas-build-pre-install"]:
            if self.bad_preflight:
                raise ab.CommandError("simulated preflight failure")
            return b"preflight passed", 0
        if command[:3] == ["node", "node_modules/expo/bin/cli", "config"]:
            data = json.loads((cwd / "app.json").read_text())["expo"]
            return json.dumps(data).encode(), 0
        return super().command(command, **kwargs)


class FixtureBuilder(ab.Builder):
    def node_environment(self, project, package, profile, eas):
        self.report.update({"node": "22.23.1", "npm": "10.9.8", "eas_cli": "22.6.0"})
        return self.env.copy(), ["npx", "--yes", "eas-cli@22.6.0"]

    def toolchain(self, env, platform):
        return env


class ResolvingFixtureBuilder(FixtureBuilder):
    def node_environment(self, project, package, profile, eas):
        pin = ab.choose_eas_cli(eas, self.cfg, self.runner, self.env)
        self.report.update({"node": "22.23.1", "npm": "10.9.8", "eas_cli": pin})
        return self.env.copy(), ["npx", "--yes", "eas-cli@" + pin]


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.origin = self.root / "origin.git"
        self.repo = self.root / "kota"
        self.state = self.root / "state"
        self.config_dir = self.root / "config"
        self.patches = [patch.object(ab, "STATE_DIR", self.state), patch.object(ab, "CONFIG_DIR", self.config_dir)]
        for p in self.patches:
            p.start()
        subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(self.origin)], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(self.origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / ".gitignore").write_text("node_modules/\n.env*\n")
        self.project = self.repo / "animemaps-mobile-0.96.2v2"
        self.make_project(self.project)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "fixture")
        git(self.repo, "push", "origin", "main")
        self.firebase = self.root / "google-services.json"
        self.firebase.write_text(json.dumps({"client": [{"client_info": {"android_client_info": {"package_name": "com.animemaps.app"}}}]}))
        self.cfg = {**ab.DEFAULTS, "repo": str(self.repo), "firebase_path": str(self.firebase), "minimum_free_gib": 0}
        self.runner = FakeRunner(self.state / "runs" / "20261002-120000-123abc")
        self.stdout = contextlib.redirect_stdout(io.StringIO())
        self.stdout.__enter__()

    def make_project(self, path):
        path.mkdir()
        (path / "package.json").write_text(json.dumps({"name": "animemaps-mobile", "version": "0.96.2", "scripts": {"eas-build-pre-install": "node scripts/preflight.js"}}))
        (path / "package-lock.json").write_text('{"lockfileVersion":3}')
        (path / "app.config.js").write_text("module.exports = ({config}) => config;\n")
        (path / "app.json").write_text(json.dumps({"expo": {"name": "AnimeMaps", "slug": "animemaps", "owner": "onewayaltair", "extra": {"eas": {"projectId": ab.DEFAULTS["expected_project_id"]}}, "ios": {"associatedDomains": ["applinks:animemaps.com"], "bundleIdentifier": "com.animemaps.app", "infoPlist": {"NSMotionUsageDescription": "Fixture purpose"}}, "android": {"package": "com.animemaps.app"}}}))
        (path / "eas.json").write_text(json.dumps({"cli": {"version": "22.6.0", "appVersionSource": "remote"}, "build": {"production": {"node": "22.23.1", "autoIncrement": True, "environment": "production", "android": {"buildType": "app-bundle"}}}}))

    def tearDown(self):
        self.runner.log.close()
        self.stdout.__exit__(None, None, None)
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    def builder(self, action="run", target="both", **kw):
        args = SimpleNamespace(action=action, target=target, no_update=kw.get("no_update", False), project=kw.get("project"))
        return FixtureBuilder(args, self.cfg, self.runner)

    def run_builder(self, b):
        try:
            with patch.object(ab.sys, "platform", "darwin"):
                b.execute()
        finally:
            b.cleanup()

    def remote_commit(self, path, text):
        other = self.root / "other"
        subprocess.run(["git", "clone", str(self.origin), str(other)], check=True, capture_output=True)
        git(other, "config", "user.email", "friend@example.invalid")
        git(other, "config", "user.name", "Friend")
        dest = other / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
        git(other, "add", ".")
        git(other, "commit", "-m", "remote update")
        git(other, "push", "origin", "main")

    def test_version_order(self):
        names = ["animemaps-mobile-0.96.2", "animemaps-mobile-0.96.2v2", "animemaps-mobile-0.96.2v10", "animemaps-mobile-0.96.10"]
        self.assertEqual(sorted(reversed(names), key=ab.version_key), names)
        self.assertIsNone(ab.version_key("animemaps-0.90.5-verification"))

    def test_profile_inheritance(self):
        eas = {"build": {"base": {"env": {"A": "x"}, "autoIncrement": True}, "production": {"extends": "base", "env": {"B": "y"}, "android": {"buildType": "app-bundle"}}}}
        p = ab.resolve_profile(eas, "production", "android")
        self.assertEqual(p["env"], {"A": "x", "B": "y"})
        self.assertEqual(p["buildType"], "app-bundle")

    def test_profile_cycle_stops(self):
        with self.assertRaises(ab.BuildError):
            ab.resolve_profile({"build": {"a": {"extends": "b"}, "b": {"extends": "a"}}}, "a", "ios")

    def test_node_conflict_stops(self):
        (self.project / ".nvmrc").write_text("24.0.0")
        with self.assertRaises(ab.BuildError):
            ab.choose_node(self.project, {}, {"node": "22.23.1"}, self.cfg)

    def test_exact_cli_rejects_injection(self):
        with self.assertRaises(ab.BuildError):
            ab.exact_version("22.6.0; rm -rf ~", "cli")

    def test_git_same_commit_preserves_local(self):
        p = self.project / "app.config.js"
        p.write_text(p.read_text() + "// LOCAL EDIT\n")
        before = p.read_bytes()
        b = self.builder()
        b.sync()
        b.select_project()
        snapshot = b.make_worktree("test")
        self.assertEqual((snapshot / "app.config.js").read_bytes(), before)
        self.assertEqual(p.read_bytes(), before)
        b.cleanup()
        self.assertFalse((self.runner.directory / "source-test").exists())
        self.assertIn("LOCAL EDIT", p.read_text())

    def test_git_fast_forward_preserves_nonconflicting_changes(self):
        p = self.project / "app.config.js"
        p.write_text(p.read_text() + "// LOCAL\n")
        self.remote_commit("README.txt", "new remote content")
        b = self.builder()
        b.sync()
        self.assertEqual((self.repo / "README.txt").read_text(), "new remote content")
        self.assertIn("LOCAL", p.read_text())

    def test_git_conflict_does_not_modify_sources(self):
        p = self.project / "app.config.js"
        p.write_text("// LOCAL\n")
        head = git(self.repo, "rev-parse", "HEAD")
        self.remote_commit("animemaps-mobile-0.96.2v2/app.config.js", "// REMOTE\n")
        b = self.builder()
        with self.assertRaisesRegex(ab.BuildError, "同じファイル"):
            b.sync()
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)
        self.assertEqual(p.read_text(), "// LOCAL\n")

    def test_staged_new_file_is_in_snapshot(self):
        new = self.project / "new-source.js"
        new.write_text("export const x=1;\n")
        git(self.repo, "add", str(new))
        b = self.builder(no_update=True)
        b.sync(); b.select_project()
        snap = b.make_worktree("test")
        self.assertEqual((snap / "new-source.js").read_text(), new.read_text())
        b.cleanup()

    def test_untracked_source_is_not_silently_omitted(self):
        (self.project / "new-source.js").write_text("export const x=1;")
        b = self.builder(no_update=True)
        b.sync()
        with self.assertRaisesRegex(ab.BuildError, "未追跡"):
            b.select_project()

    def test_untracked_ipa_is_preserved(self):
        old = self.project / "build-123.ipa"
        old.write_bytes(b"old")
        b = self.builder(no_update=True)
        b.sync(); b.select_project()
        self.assertEqual(old.read_bytes(), b"old")

    def test_secret_redaction(self):
        r = ab.Redactor()
        r.add({"EXPO_TOKEN": "tokentest123456789", "PUBLIC_TITLE": "visible"})
        self.assertNotIn("tokentest", r.apply("token tokentest123456789"))
        self.assertIn("visible", r.apply("visible"))

    def test_dotenv_is_data_not_shell(self):
        e = self.root / "test.env"
        marker = self.root / "should-not-exist"
        e.write_text(f'VALUE="$(touch {marker})"\nHASH="a#b"\nSPACE="hello world"\n')
        b = self.builder()
        values = b.parse_env_file(e, b.env)
        self.assertFalse(marker.exists())
        self.assertEqual(values["HASH"], "a#b")
        self.assertEqual(values["SPACE"], "hello world")

    def test_both_builds_and_artifacts_in_original_folder(self):
        p = self.project / "app.config.js"
        p.write_text(p.read_text() + "// local config\n")
        old = self.project / "build-old.ipa"
        old.write_bytes(b"keep old")
        envfile = self.project / ".env.local"
        envfile.write_text("EXPO_PUBLIC_TEST=old-value\n")
        b = self.builder()
        self.run_builder(b)
        self.assertEqual(b.report["status"], "succeeded")
        self.assertEqual(len(list(self.project.glob("AnimeMaps-*.ipa"))), 1)
        self.assertEqual(len(list(self.project.glob("AnimeMaps-*.aab"))), 1)
        self.assertEqual(old.read_bytes(), b"keep old")
        self.assertEqual(envfile.read_text(), "EXPO_PUBLIC_TEST=old-value\n")
        self.assertIn("local config", p.read_text())
        builds = [(c, k) for c, k in self.runner.calls if c[0] == "npx" and c[3] == "build" and "--local" in c]
        self.assertEqual(len(builds), 2)
        self.assertNotEqual(builds[0][1]["cwd"], builds[1][1]["cwd"])
        self.assertTrue(b.report["local_changes"])

    def test_check_does_not_build_or_increment(self):
        b = self.builder(action="check")
        self.run_builder(b)
        self.assertEqual(b.report["status"], "checks_passed")
        self.assertFalse(list(self.project.glob("AnimeMaps-*.ipa")))
        commands = [c for c, k in self.runner.calls]
        self.assertFalse(any("build:version:set" in c for c in commands))
        self.assertFalse(any(c[0] == "npx" and "--local" in c for c in commands))

    def test_duplicate_domains_stops_when_auto_repair_disabled(self):
        self.cfg["auto_fix_known_issues"] = False
        path = self.project / "app.json"
        data = json.loads(path.read_text())
        data["expo"]["ios"]["associatedDomains"] *= 2
        path.write_text(json.dumps(data))
        b = self.builder()
        with self.assertRaisesRegex(ab.BuildError, "associatedDomains"):
            self.run_builder(b)
        self.assertFalse(list(self.project.glob("AnimeMaps-*.ipa")))
        self.assertEqual(len(json.loads(path.read_text())["expo"]["ios"]["associatedDomains"]), 2)

    def test_motion_false_stops_when_auto_repair_disabled(self):
        self.cfg["auto_fix_known_issues"] = False
        path = self.project / "app.json"
        data = json.loads(path.read_text())
        data["expo"]["plugins"] = [["expo-location", {"motionUsagePermission": False}]]
        path.write_text(json.dumps(data))
        b = self.builder()
        with self.assertRaisesRegex(ab.BuildError, "motionUsagePermission"):
            self.run_builder(b)

    def test_wrong_project_stops(self):
        self.cfg["expected_project_id"] = "different-id"
        b = self.builder()
        with self.assertRaisesRegex(ab.BuildError, "projectId"):
            self.run_builder(b)

    def test_missing_firebase_stops_android(self):
        self.firebase.unlink()
        b = self.builder(target="android")
        with self.assertRaisesRegex(ab.BuildError, "Firebase"):
            self.run_builder(b)

    def test_wrong_firebase_package_stops(self):
        self.firebase.write_text('{"client":[]}')
        b = self.builder(target="android")
        with self.assertRaisesRegex(ab.BuildError, "package名"):
            self.run_builder(b)

    def test_missing_motion_in_final_ipa_not_published(self):
        self.runner.missing_motion = True
        b = self.builder(target="ios")
        with self.assertRaisesRegex(ab.BuildError, "完成IPA"):
            self.run_builder(b)
        self.assertFalse(list(self.project.glob("AnimeMaps-*.ipa")))

    def test_android_failure_keeps_successful_ios(self):
        self.runner.fail_android = True
        b = self.builder()
        with self.assertRaises(ab.CommandError):
            self.run_builder(b)
        self.assertEqual(len(list(self.project.glob("AnimeMaps-*.ipa"))), 1)
        self.assertFalse(list(self.project.glob("AnimeMaps-*.aab")))

    def test_preflight_failure_never_disables_check(self):
        self.runner.bad_preflight = True
        b = self.builder()
        with self.assertRaisesRegex(ab.CommandError, "preflight"):
            self.run_builder(b)
        self.assertFalse(any("--local" in c for c, k in self.runner.calls if c[0] == "npx"))

    def test_server_env_fetch_before_npm_install(self):
        b = self.builder(action="check", target="ios")
        self.run_builder(b)
        commands = [c for c, k in self.runner.calls]
        pull = next(i for i, c in enumerate(commands) if "env:pull" in c)
        ci = next(i for i, c in enumerate(commands) if c[:2] == ["npm", "ci"])
        self.assertLess(pull, ci)
        # The user's app.config.js was not altered to bypass validation.
        self.assertEqual((self.project / "app.config.js").read_text(), "module.exports = ({config}) => config;\n")

    def test_server_env_fetch_uses_same_project_id(self):
        b = self.builder(action="check", target="ios")
        self.run_builder(b)
        helper = json.loads((self.runner.directory / "env-reader/app.json").read_text())
        self.assertEqual(helper["expo"]["extra"]["eas"]["projectId"], self.cfg["expected_project_id"])
        self.assertNotIn("plugins", helper["expo"])

    def test_default_selection_uses_highest_tracked_version(self):
        newer = self.repo / "animemaps-mobile-0.97.0"
        self.make_project(newer)
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "newer")
        git(self.repo, "push", "origin", "main")
        b = self.builder()
        b.sync(); b.select_project()
        self.assertEqual(b.output_project, newer)

    def test_no_destructive_original_git_commands(self):
        b = self.builder(action="check")
        self.run_builder(b)
        commands = [c for c, k in self.runner.calls]
        self.assertFalse(any(c[0] == "git" and any(x in c[3:] for x in ("reset", "clean", "stash", "commit", "push")) for c in commands))
        self.assertFalse(any("credentials" in c or "submit" in c or "build:version:set" in c for c in commands))


    def test_cli_range_mock_check_preserves_source(self):
        path = self.project / "eas.json"
        data = json.loads(path.read_text())
        data["cli"]["version"] = ">=22.6.0"
        path.write_text(json.dumps(data))
        before = path.read_bytes()
        args = SimpleNamespace(action="check", target="both", no_update=True, project=None)
        b = ResolvingFixtureBuilder(args, self.cfg, self.runner)
        self.run_builder(b)
        self.assertEqual(b.report["status"], "checks_passed")
        self.assertEqual(b.report["eas_cli"], "22.6.0")
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(b.report["local_changes"])
        calls = [c for c, k in self.runner.calls if c[0] == "npx"]
        self.assertTrue(calls)
        self.assertTrue(all(c[2] == "eas-cli@22.6.0" for c in calls))
        self.assertFalse(any("--local" in c for c in calls))

    def test_cli_range_mock_both_build(self):
        path = self.project / "eas.json"
        data = json.loads(path.read_text())
        data["cli"]["version"] = ">=22.6.0"
        path.write_text(json.dumps(data))
        args = SimpleNamespace(action="run", target="both", no_update=True, project=None)
        b = ResolvingFixtureBuilder(args, self.cfg, self.runner)
        self.run_builder(b)
        self.assertEqual(b.report["status"], "succeeded")
        self.assertEqual(len(list(self.project.glob("AnimeMaps-*.ipa"))), 1)
        self.assertEqual(len(list(self.project.glob("AnimeMaps-*.aab"))), 1)
        self.assertEqual(json.loads(path.read_text())["cli"]["version"], ">=22.6.0")

    def test_cli_range_mismatch_stops_before_env_fetch(self):
        path = self.project / "eas.json"
        data = json.loads(path.read_text())
        data["cli"]["version"] = ">=24.0.0"
        path.write_text(json.dumps(data))
        args = SimpleNamespace(action="check", target="both", no_update=True, project=None)
        b = ResolvingFixtureBuilder(args, self.cfg, self.runner)
        with self.assertRaisesRegex(ab.BuildError, "適合しません"):
            self.run_builder(b)
        self.assertFalse(any(c[0] == "npx" for c, k in self.runner.calls))

    def test_real_node_environment_selects_cli_range(self):
        nvm = self.root / "nvm"
        bindir = nvm / "versions/node/v22.23.1/bin"
        bindir.mkdir(parents=True)
        (nvm / "nvm.sh").write_text("# simulated nvm\n")
        (bindir / "node").symlink_to(shutil.which("node"))
        (bindir / "npm").symlink_to(shutil.which("npm"))
        original_command = self.runner.command
        def fake_toolchain(command, **kw):
            if command[0] == "/bin/bash":
                return b"nvm simulated\n", 0
            if list(command[1:]) == ["-p", "process.versions.node"]:
                return b"22.23.1\n", 0
            if list(command) == ["npm", "--version"]:
                return b"10.9.8\n", 0
            return original_command(command, **kw)
        args = SimpleNamespace(action="check", target="both", no_update=True, project=None)
        b = ab.Builder(args, self.cfg, self.runner)
        with patch.dict(os.environ, {"NVM_DIR": str(nvm)}), patch.object(self.runner, "command", side_effect=fake_toolchain):
            env, cli = b.node_environment(self.project, {}, {"node": "22.23.1"}, {"cli": {"version": ">=22.6.0"}})
        self.assertEqual(cli, ["npx", "--yes", "eas-cli@22.6.0"])
        self.assertEqual(b.report["eas_cli_requirement"], ">=22.6.0")
        self.assertEqual(b.report["node"], "22.23.1")


class CliVersionTests(unittest.TestCase):
    """Real npm semver tests; no npm install, GitHub, EAS, or Apple calls."""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.runner = ab.Runner(self.root / "run")
        self.env = os.environ.copy()
        self.cfg = dict(ab.DEFAULTS)
        self.stdout = contextlib.redirect_stdout(io.StringIO())
        self.stdout.__enter__()

    def tearDown(self):
        self.runner.log.close()
        self.stdout.__exit__(None, None, None)
        self.temp.cleanup()

    def choose(self, requirement):
        return ab.choose_eas_cli({"cli": {"version": requirement}}, self.cfg, self.runner, self.env)

    def test_reported_greater_equal_constraint(self):
        self.assertEqual(self.choose(">=22.6.0"), "22.6.0")

    def test_spacing_in_constraint(self):
        self.assertEqual(self.choose("  >= 22.6.0  "), "22.6.0")

    def test_exact_project_pin_takes_priority(self):
        self.assertEqual(self.choose("24.3.0"), "24.3.0")

    def test_exact_v_prefix(self):
        self.assertEqual(self.choose("v22.6.0"), "22.6.0")

    def test_range_uses_explicit_config_candidate(self):
        self.cfg["eas_cli_fallback"] = "23.2.0"
        self.assertEqual(self.choose(">=22.6.0 <24"), "23.2.0")

    def test_caret_tilde_and_union_ranges(self):
        for req in ("^22.6.0", "~22.6.0", ">=22.0.0 <23.0.0", "22.6.x", "22.x", "22.6.0 - 23.0.0", "^21 || ^22.6.0", "*"):
            with self.subTest(req=req):
                self.assertEqual(self.choose(req), "22.6.0")

    def test_incompatible_fallback_does_not_autoupgrade(self):
        for req in (">=22.7.0", "^23.0.0", "<22.6.0", "~22.5.0", "23.x"):
            with self.subTest(req=req), self.assertRaisesRegex(ab.BuildError, "適合しません"):
                self.choose(req)

    def test_no_version_uses_fallback(self):
        for req in (None, "", "  "):
            with self.subTest(req=req):
                self.assertEqual(self.choose(req), "22.6.0")

    def test_malformed_ranges_rejected(self):
        for req in ("latest", ">=potato", "npm:eas-cli@22.6.0"):
            with self.subTest(req=req), self.assertRaisesRegex(ab.BuildError, "semver"):
                self.choose(req)

    def test_non_string_version_rejected(self):
        for req in (True, 22, ["22.6.0"], {"version": "22.6.0"}):
            with self.subTest(req=req), self.assertRaises(ab.BuildError):
                self.choose(req)

    def test_invalid_fallback_stops(self):
        self.cfg["eas_cli_fallback"] = "latest"
        with self.assertRaises(ab.BuildError):
            self.choose(">=22.6.0")

    def test_shell_payload_is_not_executed(self):
        marker = self.root / "not-created"
        with self.assertRaises(ab.BuildError):
            self.choose(">=22.6.0; touch " + str(marker))
        self.assertFalse(marker.exists())

    def test_missing_npm_stops(self):
        with patch.object(ab.shutil, "which", return_value=None), self.assertRaisesRegex(ab.BuildError, "npm"):
            self.choose(">=22.6.0")

    def test_unreadable_semver_stops(self):
        with patch.object(self.runner, "command", return_value=(b'{"status":"semver-unavailable"}', 0)), self.assertRaisesRegex(ab.BuildError, "semver"):
            self.choose(">=22.6.0")

    def test_invalid_check_output_stops(self):
        for output in (b"not-json", b"[]", b'{"status":"checked","satisfies":"true"}'):
            with self.subTest(output=output), patch.object(self.runner, "command", return_value=(output, 0)), self.assertRaises(ab.BuildError):
                self.choose(">=22.6.0")

    def test_version_command(self):
        out = subprocess.run([os.sys.executable, str(Path(ab.__file__)), "--version"], check=True, capture_output=True, text=True)
        self.assertIn(ab.TOOL_VERSION, out.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
