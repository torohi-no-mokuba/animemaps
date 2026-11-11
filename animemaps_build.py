#!/usr/bin/env python3
"""AnimeMaps local build automation. Python 3.9+, macOS. No third-party Python packages.

Git's original working tree is never reset, cleaned, stashed, or committed.
EAS works in disposable detached worktrees or isolated local snapshots. Final artifacts go to the original
version folder. All commands are argument arrays, never user-string shell eval.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, IO, Sequence
import uuid
import zipfile

import build_control
import build_summary
import diff_window
import git_diff
import known_repairs
import local_source
import log_window
import motion_fix
import safe_git_update
import transporter

# --- 定数定義 (ルール8: 意味のある固定値には名前を付ける) ---

TOOL_VERSION: str = "1.0.17"
REAL_POPEN_TYPE: type[subprocess.Popen[Any]] = subprocess.Popen

HOME: Path = Path.home()
CONFIG_DIR: Path = HOME / "bin" / "animemaps-build-config"
STATE_DIR: Path = HOME / ".local" / "state" / "animemaps-build"
CONFIG_PATH: Path = CONFIG_DIR / "config.json"
AAB_EXPORT_DIR: Path = HOME / "aab build file"
TRANSPORTER_APP_PATH: Path = Path("/Applications/Transporter.app")

# パーミッション設定（所有者のみアクセス可能: 8進数表記）
PRIVATE_UMASK: int = 0o077
PRIVATE_DIR_MODE: int = 0o700
PRIVATE_FILE_MODE: int = 0o600

# バッファサイズ・容量計算単位（単位: バイト）
COPY_BUFFER_BYTES: int = 1024 * 1024  # SHA-256計算およびファイルコピー時のバッファサイズ（1 MiB）
BYTES_PER_GIB: int = 1024 ** 3  # 空き容量計算用の1 GiBあたりバイト数

# コマンドおよびプロセスのタイムアウト設定（単位: 秒）
DEFAULT_COMMAND_TIMEOUT_SECONDS: int = 7200
NPM_INSTALL_TIMEOUT_SECONDS: int = 1800
NPM_GLOBAL_UPDATE_TIMEOUT_SECONDS: int = 900
PREFLIGHT_TIMEOUT_SECONDS: int = 900
GIT_COMMAND_TIMEOUT_SECONDS: int = 180
EXPO_CONFIG_TIMEOUT_SECONDS: int = 180
EAS_AUTH_TIMEOUT_SECONDS: int = 180
XCODE_CHECK_TIMEOUT_SECONDS: int = 120
BUNDLETOOL_TIMEOUT_SECONDS: int = 120
SHORT_COMMAND_TIMEOUT_SECONDS: int = 60
SEMVER_CHECK_TIMEOUT_SECONDS: int = 30
TRANSPORTER_OPEN_TIMEOUT_SECONDS: int = 30
PROCESS_TERMINATE_TIMEOUT_SECONDS: int = 8
PROCESS_KILL_TIMEOUT_SECONDS: int = 5
CAFFEINATE_STOP_TIMEOUT_SECONDS: int = 3
DEFAULT_STOP_TIMEOUT_SECONDS: float = 60.0
OUTPUT_POLL_INTERVAL_SECONDS: float = 0.5
TRANSPORTER_RESTART_DELAY_SECONDS: float = 0.5

# 検証・表示の上限値
MIN_SECRET_VALUE_LENGTH: int = 8  # マスク対象とする秘密情報文字列の最小文字数
MAX_DIFF_ERROR_LENGTH: int = 2000  # Git差分エラー要約の最大保存文字数
MAX_UNSUPPORTED_FILES_PREVIEW: int = 15  # エラー時に表示する未追跡ファイルパスの最大件数
MAX_XCODE_CHECKED_PREVIEW: int = 8  # エラー時に表示するXcode候補検査結果の最大件数
COMMIT_SHORT_HASH_LENGTH: int = 10  # 成果物ファイル名に付与するコミット/スナップショットハッシュ長
COMMIT_LOG_HASH_LENGTH: int = 12  # ログ表示用のコミット/スナップショットハッシュ長
DEFAULT_LOG_TAIL_LINES: int = 80  # `logs` サブコマンドで末尾表示する既定行数

# プロセス終了コード
EXIT_CODE_SUCCESS: int = 0
EXIT_CODE_ERROR: int = 1
EXIT_CODE_REJECTED_DUPLICATE: int = 2
EXIT_CODE_CANCELLED: int = 130

# 検証用正規表現パターン
EXACT: re.Pattern[str] = re.compile(r"^v?(\d+\.\d+\.\d+)$")
PROJECT_NAME: re.Pattern[str] = re.compile(r"^animemaps-mobile-(\d+)\.(\d+)\.(\d+)(?:v(\d+))?$")
RUN_ID_PATTERN: re.Pattern[str] = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")
VALID_REMOTE_NAME_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_./-]+$")
VALID_ENVIRONMENT_NAME_PATTERN: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_-]+$")
NPM_PACKAGE_MANAGER_PATTERN: re.Pattern[str] = re.compile(r"^npm@(\d+\.\d+\.\d+)(?:\+.*)?$")
XCODE_VERSION_LINE_PATTERN: re.Pattern[str] = re.compile(r"(?m)^Xcode\s+(\d+)(?:\.(\d+))?(?:\.(\d+))?")
SECRET_KEY_NAME_PATTERN: re.Pattern[str] = re.compile(
    r"TOKEN|PASSWORD|SECRET|API_KEY|PRIVATE|CREDENTIAL", re.IGNORECASE
)
PULLED_SECRET_COMMENT_PATTERN: re.Pattern[str] = re.compile(
    r"^#\s*([A-Za-z_][A-Za-z0-9_]*)=\*+.*\(secret\)", re.MULTILINE
)
IPA_INFO_PLIST_ENTRY_PATTERN: re.Pattern[str] = re.compile(r"^Payload/[^/]+\.app/Info\.plist$")

SYSTEM_PATH_PREFIXES: tuple[str, ...] = (
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
)

BANNED_SECRET_ENV_KEYS: tuple[str, ...] = (
    "EXPO_APPLE_PASSWORD",
    "FASTLANE_PASSWORD",
    "FASTLANE_SESSION",
)

REQUIRED_EAS_BUILD_FLAGS: tuple[str, ...] = (
    "--non-interactive",
    "--freeze-credentials",
    "--output",
)

REQUIRED_AAB_ENTRIES: tuple[str, ...] = (
    "BundleConfig.pb",
    "base/manifest/AndroidManifest.xml",
)

DEFAULTS: dict[str, Any] = {
    "repo": "~/kota",
    "branch": "main",
    "remote": "origin",
    "profile": "production",
    "project": "auto",
    "expected_project_id": "69a75951-c64a-45e6-a385-3cdca3f9d3a9",
    "expected_bundle_id": "com.animemaps.app",
    "expected_associated_domains": ["applinks:animemaps.com"],
    "require_motion_description": True,
    "auto_fix_known_issues": True,
    "node_fallback": "22.23.1",
    "eas_cli_fallback": "22.6.0",
    "java_major": "17",
    "android_api_level": "36",
    "xcode_choice": "26.6",
    "xcode_app_path": "auto",
    "firebase_path": "~/bin/animemaps-build-config/google-services.json",
    "minimum_free_gib": 10,
    "command_timeout_seconds": DEFAULT_COMMAND_TIMEOUT_SECONDS,
    "open_log_window": True,
    "open_git_diff_window": True,
    "show_build_summary": True,
    "auto_merge_local_changes": True,
    "motion_permission_text": "AnimeMaps uses motion activity data to support location-related features.",
}


class BuildError(RuntimeError):
    """ビルド設定・環境検査・成果物検証の失敗を表す例外。"""


class CommandError(BuildError):
    """外部コマンドの非ゼロ終了またはタイムアウトを表す例外。"""


class Cancelled(BuildError):
    """ユーザーの停止要求（シグナルまたは制御ファイル）による中断を表す例外。"""


@dataclass(frozen=True)
class CommandExecutionOptions:
    """Runnerによる外部コマンド実行時の制御オプション。"""

    cwd: Path | str | None = None  # 実行時のカレントディレクトリ
    env: dict[str, str] | None = None  # 子プロセスへ渡す環境変数辞書
    capture: bool = False  # Trueの場合は標準出力を取得して返し、Falseの場合はログへ逐次出力する
    label: str | None = None  # ログへ記録する処理ラベル
    timeout: int = DEFAULT_COMMAND_TIMEOUT_SECONDS  # タイムアウト秒数
    input_bytes: bytes | None = None  # 標準入力へ渡すバイト列
    allow_failure: bool = False  # Trueの場合は非ゼロ終了時もCommandErrorを送出しない


@dataclass(frozen=True)
class EnvLayers:
    """プラットフォーム別の環境変数を構築するための3階層データ（ベース環境・EAS取得値・ローカル秘密値）。"""

    base_env: dict[str, str]
    pulled_values: dict[str, str]
    private_values: dict[str, str]


def format_current_timestamp() -> str:
    """現在時刻をローカルタイムゾーンのISO-8601形式（秒精度）で返す。

    :return: ISO-8601形式の日時文字列（例: '2026-11-08T01:30:00+09:00'）。
    データ変更: なし。
    """
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# 既存テスト・外部呼び出し互換エイリアス
now = format_current_timestamp


def generate_run_id() -> str:
    """ビルド実行を一意に識別する実行ID（YYYYMMDD-HHMMSS-6桁16進数）を生成して返す。

    :return: 実行ID文字列。
    データ変更: なし。
    """
    random_suffix: str = uuid.uuid4().hex[:6]
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + random_suffix


run_id = generate_run_id


def ensure_private_directory(path: Path | str) -> None:
    """指定パスのディレクトリ（親を含む）を作成し、所有者のみアクセス可能な 0700 権限を設定する。

    :param path: 作成・権限設定対象のディレクトリパス。
    :raises OSError: ディレクトリ作成や権限変更に失敗した場合は OSError を送出する。
    データ変更: ファイルシステム上にディレクトリを作成し、パーミッションを 0700 に変更する。
    """
    target_path: Path = Path(path)
    target_path.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    os.chmod(target_path, PRIVATE_DIR_MODE)


ensure_private = ensure_private_directory


def write_private_bytes(path: Path | str, data: bytes) -> None:
    """一時ファイル経由でバイト列をアトミックに書き込み、所有者のみ読み書き可能な 0600 権限を設定する。

    :param path: 保存先ファイルパス。
    :param data: 書き込むバイト列。
    :raises OSError: I/O失敗時は OSError を送出する。
    データ変更: 親ディレクトリを 0700 で作成し、対象ファイルを 0600 で新規作成または上書きする。
    """
    target_path: Path = Path(path)
    target_path.parent.mkdir(parents=True, exist_ok=True, mode=PRIVATE_DIR_MODE)
    temp_path: Path = target_path.with_name(target_path.name + ".tmp-" + uuid.uuid4().hex[:8])
    with open(temp_path, "xb") as temp_file:
        os.chmod(temp_path, PRIVATE_FILE_MODE)
        temp_file.write(data)
    os.replace(temp_path, target_path)


write_private = write_private_bytes


def write_private_json(path: Path | str, data: Any) -> None:
    """データを整形済みUTF-8 JSONとして 0600 権限でアトミックに保存する。

    :param path: 保存先JSONファイルパス。
    :param data: JSONシリアライズ可能なデータ。
    :raises OSError: シリアライズ失敗時は TypeError/ValueError、I/O失敗時は OSError を送出する。
    データ変更: 対象JSONファイルを 0600 で作成または上書きする。
    """
    encoded_json: bytes = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_private_bytes(path, encoded_json)


write_json = write_private_json


def load_json_file(path: Path | str) -> Any:
    """UTF-8のJSONファイルを読み込んでパース結果を返す。

    :param path: 読み込むJSONファイルのパス。
    :return: パースされたJSONデータ（dict, list 等）。
    :raises BuildError: ファイル不在・読み込み失敗・JSON構文エラー時は BuildError を送出する。
    データ変更: なし。
    """
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"JSONを読み込めません: {path} ({exc})") from exc


load_json = load_json_file


def expand_user_path(value: Path | str) -> Path:
    """パス文字列内の `~` を展開し、正規化した絶対パス（Path）を返す。

    :param value: 展開対象のパス。
    :return: 解決済みの絶対 Path オブジェクト。
    データ変更: なし。
    """
    return Path(os.path.expanduser(str(value))).resolve()


expand = expand_user_path


def calculate_file_sha256(path: Path | str) -> str:
    """指定ファイルのSHA-256ハッシュ値を小文字16進数文字列で計算して返す。

    :param path: 計算対象のファイルパス。
    :return: 64文字の16進数SHA-256ダイジェスト文字列。
    :raises OSError: ファイル読み込み失敗時は OSError を送出する。
    データ変更: なし。
    """
    digest = hashlib.sha256()
    with open(path, "rb") as file_handle:
        for chunk_bytes in iter(lambda: file_handle.read(COPY_BUFFER_BYTES), b""):
            digest.update(chunk_bytes)
    return digest.hexdigest()


sha256 = calculate_file_sha256


def parse_version_key(name: str) -> tuple[int, int, int, int] | None:
    """`animemaps-mobile-X.Y.Z[vN]` 形式のフォルダ名を比較用の4要素整数タプルへ変換する。

    :param name: 検査対象のディレクトリ名。
    :return: 一致する場合は `(major, minor, patch, revision)`、不一致の場合は `None`。
    データ変更: なし。
    """
    match = PROJECT_NAME.fullmatch(name)
    if not match:
        return None
    parts: tuple[int, ...] = tuple(int(part or 0) for part in match.groups())
    return (parts[0], parts[1], parts[2], parts[3])


version_key = parse_version_key


def merge_nested_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """2つの辞書を再帰的にマージした新しい辞書を返す。

    :param base: ベースとなる辞書。
    :param override: 上書きする値を持つ辞書。
    :return: マージ後の新しい辞書。
    データ変更: なし（引数の `base`・`override` は変更しない）。
    """
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(value, dict) and isinstance(existing, dict):
            merged[key] = merge_nested_dicts(existing, value)
        else:
            merged[key] = value
    return merged


deep_merge = merge_nested_dicts


def resolve_build_profile(eas: dict[str, Any], name: str, platform: str) -> dict[str, Any]:
    """`eas.json` から指定ビルドプロファイルを解決し、`extends` 継承とOS別設定を合成して返す。

    :param eas: パース済みの `eas.json` 辞書。
    :param name: プロファイル名（例: 'production'）。
    :param platform: 対象OS（'ios' または 'android'）。
    :return: 継承およびOS別オーバーライド適用後のプロファイル辞書。
    :raises BuildError: プロファイル不在や `extends` の循環参照がある場合は BuildError を送出する。
    データ変更: なし（引数の `eas` は変更しない）。
    """
    build_profiles: Any = eas.get("build", {})

    def _resolve_chain(current_name: str, visited_names: tuple[str, ...]) -> dict[str, Any]:
        """`extends` の継承チェーンを再帰的にたどり、循環参照を検出しながら辞書を合成する。

        :param current_name: 現在解決中のプロファイル名。
        :param visited_names: 循環参照検出用の訪問済みプロファイル名タプル。
        :return: 親プロファイルとOS別設定をマージしたプロファイル辞書。
        :raises BuildError: プロファイル不在または `extends` の循環参照がある場合。
        データ変更: なし。
        """
        if current_name in visited_names:
            raise BuildError("eas.json の extends が循環しています")
        raw_profile: Any = build_profiles.get(current_name) if isinstance(build_profiles, dict) else None
        if not isinstance(raw_profile, dict):
            raise BuildError(f"eas.json に {current_name} プロファイルがありません")
        profile_copy: dict[str, Any] = dict(raw_profile)
        parent_name: Any = profile_copy.pop("extends", None)
        base_profile: dict[str, Any] = (
            _resolve_chain(str(parent_name), visited_names + (current_name,))
            if parent_name
            else {}
        )
        merged_profile: dict[str, Any] = merge_nested_dicts(base_profile, profile_copy)
        # OS別設定（ios / android）は共通設定および親プロファイルの設定を上書きする
        platform_override: Any = merged_profile.get(platform, {})
        if isinstance(platform_override, dict):
            return merge_nested_dicts(merged_profile, platform_override)
        return merged_profile

    return _resolve_chain(name, ())


resolve_profile = resolve_build_profile


def read_static_project_id(project: Path | str) -> str | None:
    """指定プロジェクト配下の `app.json` から静的な `expo.extra.eas.projectId` を読み取る。

    :param project: プロジェクトディレクトリのパス。
    :return: `projectId` 文字列。ファイル不在・未定義・読み込み不能時は `None`。
    データ変更: なし。
    """
    app_json_path: Path = Path(project) / "app.json"
    if not app_json_path.is_file():
        return None
    try:
        data: Any = load_json_file(app_json_path)
    except BuildError:
        return None
    if not isinstance(data, dict):
        return None
    expo_section: Any = data.get("expo", data)
    if not isinstance(expo_section, dict):
        return None
    project_id: Any = expo_section.get("extra", {}).get("eas", {}).get("projectId")
    return str(project_id) if isinstance(project_id, str) else None


static_project_id = read_static_project_id


def validate_exact_version(value: Any, label: str) -> str:
    """バージョン文字列が `x.y.z`（先頭 `v` 許容）の固定版であることを検証し、`x.y.z` 形式で返す。

    :param value: 検証対象のバージョン値。
    :param label: エラーメッセージに表示する設定項目名。
    :return: 正規化された `x.y.z` バージョン文字列。
    :raises BuildError: 固定バージョン形式でない場合は BuildError を送出する。
    データ変更: なし。
    """
    match = EXACT.fullmatch(str(value or "").strip())
    if not match:
        raise BuildError(f"{label} は x.y.z の固定版が必要です。現在の指定: {value!r}")
    return match.group(1)


exact_version = validate_exact_version


# 選択済みnpmに同梱されたsemverモジュールを利用してバージョン範囲を判定するNodeスクリプト。
# ネットワーク通信やリポジトリ変更を行わず、明示固定されたローカルfallback版が条件を満たすか検査する。
EAS_CLI_RANGE_CHECK_JS: str = r"""
const fs = require('node:fs');
const { createRequire } = require('node:module');
const [npmPath, requirement, candidate] = process.argv.slice(1);
let result;
try {
  const semver = createRequire(fs.realpathSync(npmPath))('semver');
  const validRange = semver.validRange(requirement);
  result = validRange === null
    ? { status: 'invalid-range' }
    : { status: 'checked', satisfies: semver.satisfies(candidate, requirement) };
} catch (_) {
  result = { status: 'semver-unavailable' };
}
process.stdout.write(JSON.stringify(result));
"""


def select_eas_cli_version(
    eas: dict[str, Any],
    cfg: dict[str, Any],
    runner: Runner,
    env: dict[str, str],
) -> str:
    """`eas.json` の `cli.version` 条件を満たす固定バージョンのEAS CLIを選択・検証する。

    プロジェクト側が固定版ならそれを優先し、semver範囲指定の場合は `cfg["eas_cli_fallback"]` が
    条件を満たすことをnpm同梱の `semver` で検証する。

    :param eas: パース済みの `eas.json` 辞書。
    :param cfg: ビルド設定辞書。
    :param runner: コマンド実行・ログ出力用の Runner。
    :param env: Node/npm の PATH を含む環境変数辞書。
    :return: 使用する EAS CLI の固定バージョン文字列（`x.y.z`）。
    :raises BuildError: 条件不正・semver検査失敗・バージョン不適合時は BuildError を送出する。
    データ変更: `runner` を通じてログファイルへ検査結果を追記する（設定ファイルやソースは変更しない）。
    """
    cli_section: Any = eas.get("cli", {})
    if not isinstance(cli_section, dict):
        raise BuildError("eas.json の cli はオブジェクトで指定してください")
    raw_version: Any = cli_section.get("version")
    if raw_version is None or raw_version == "":
        return validate_exact_version(cfg["eas_cli_fallback"], "eas_cli_fallback")
    if not isinstance(raw_version, str):
        raise BuildError("eas.json の cli.version は文字列で指定してください")
    requirement: str = raw_version.strip()
    if not requirement:
        return validate_exact_version(cfg["eas_cli_fallback"], "eas_cli_fallback")
    if EXACT.fullmatch(requirement):
        return validate_exact_version(requirement, "EAS CLI")

    candidate_version: str = validate_exact_version(cfg["eas_cli_fallback"], "eas_cli_fallback")
    npm_binary: str | None = shutil.which("npm", path=env.get("PATH", ""))
    if not npm_binary:
        raise BuildError("EAS CLIのバージョン条件確認に必要なnpmが見つかりません")

    output_bytes: bytes = runner.command(
        ["node", "-e", EAS_CLI_RANGE_CHECK_JS, npm_binary, requirement, candidate_version],
        env=env,
        capture=True,
        label="EAS CLIバージョン条件を確認",
        timeout=SEMVER_CHECK_TIMEOUT_SECONDS,
    )[0]
    try:
        check_result: Any = json.loads(output_bytes)
    except (ValueError, TypeError) as exc:
        raise BuildError("EAS CLIのバージョン条件の検査結果を読み取れません") from exc
    if not isinstance(check_result, dict):
        raise BuildError("EAS CLIのバージョン条件の検査結果が不正です")
    if check_result.get("status") == "invalid-range":
        raise BuildError(f"eas.json の cli.version が有効なsemver条件ではありません: {requirement!r}")
    if check_result.get("status") != "checked":
        raise BuildError("選択したnpmからsemverを読み込めません。検査を省略せず停止します")
    if check_result.get("satisfies") is not True:
        raise BuildError(
            f"EAS CLI条件 {requirement!r} に自動化ツールの固定版 {candidate_version} は適合しません。"
            f"{CONFIG_PATH} の eas_cli_fallback を、条件を満たす固定版へ明示的に変更してください。"
            "最新版への自動更新やeas.jsonの書き換えは行いません"
        )
    runner.say(f"EAS CLI: requirement={requirement} / selected={candidate_version}（固定）")
    return candidate_version


choose_eas_cli = select_eas_cli_version


def select_node_version(
    project: Path | str,
    package: dict[str, Any],
    profile: dict[str, Any],
    cfg: dict[str, Any],
) -> str:
    """ビルドプロファイル・`.nvmrc`・`package.json` から使用するNode.jsの固定バージョンを決定する。

    :param project: プロジェクトディレクトリのパス。
    :param package: パース済みの `package.json` 辞書。
    :param profile: 解決済みのビルドプロファイル辞書。
    :param cfg: ビルド設定辞書。
    :return: Node.js の固定バージョン文字列（`x.y.z`）。
    :raises BuildError: 複数箇所の指定が食い違う場合や固定版形式でない場合は BuildError を送出する。
    データ変更: なし。
    """
    candidates: list[str] = []
    if profile.get("node"):
        candidates.append(validate_exact_version(profile["node"], "production.node"))
    nvmrc_path: Path = Path(project) / ".nvmrc"
    if nvmrc_path.is_file():
        candidates.append(validate_exact_version(nvmrc_path.read_text(encoding="utf-8").strip(), ".nvmrc"))
    engine_node: Any = package.get("engines", {}).get("node")
    if engine_node and EXACT.fullmatch(str(engine_node)):
        candidates.append(validate_exact_version(engine_node, "engines.node"))
    if len(set(candidates)) > 1:
        raise BuildError(f"Node固定版が設定間で一致しません: {candidates}")
    if candidates:
        return candidates[0]
    return validate_exact_version(cfg["node_fallback"], "node_fallback")


choose_node = select_node_version


def is_artifact_or_environment(name: Path | str) -> bool:
    """ファイル名がビルド成果物・ログ・`.env*`・レポート・`.DS_Store` のいずれかであるか判定する。

    :param name: 判定対象のファイルパスまたはファイル名。
    :return: 成果物・環境ファイル等の場合は `True`、未追跡ソースとして扱うべき場合は `False`。
    データ変更: なし。
    """
    file_path: Path = Path(name)
    return (
        file_path.suffix.lower() in (".ipa", ".aab", ".apk", ".log")
        or file_path.name == ".DS_Store"
        or file_path.name.startswith(".env")
        or file_path.name.startswith("animemaps-build-report-")
        or file_path.name.endswith(".sha256")
    )


class Redactor:
    """ログおよび標準出力から秘密情報の値・APIキー・認証トークンをマスク（秘匿化）するクラス。"""

    def __init__(self) -> None:
        """マスク対象文字列の集合を空で初期化する。"""
        self.values: set[str] = set()

    def add_sensitive_env(self, env: dict[str, Any]) -> None:
        """環境変数辞書から秘密情報に該当するキーの値（8文字以上）をマスク対象として登録する。

        :param env: 検査対象の環境変数辞書。
        データ変更: `self.values` にマスク対象の秘密文字列を追加する。
        """
        for key, value in env.items():
            value_str: str = str(value) if value is not None else ""
            if len(value_str) >= MIN_SECRET_VALUE_LENGTH and SECRET_KEY_NAME_PATTERN.search(str(key)):
                self.values.add(value_str)

    # 既存呼び出し互換エイリアス
    add = add_sensitive_env

    def apply_redaction(self, text: str) -> str:
        """文字列内の登録済み秘密値およびGoogle APIキー・Bearerトークン・URL認証情報をマスクして返す。

        :param text: マスク処理対象の文字列。
        :return: 秘密情報を `[REDACTED]` 等に置換した文字列。
        データ変更: なし。
        """
        redacted_text: str = text
        for secret_value in sorted(self.values, key=len, reverse=True):
            redacted_text = redacted_text.replace(secret_value, "[REDACTED]")
        redacted_text = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}", "[REDACTED_GOOGLE_KEY]", redacted_text)
        redacted_text = re.sub(r"(?i)(authorization\s*:\s*bearer\s+)\S+", r"\1[REDACTED]", redacted_text)
        redacted_text = re.sub(r"(https://)[^/\s:@]+:[^/\s@]+@", r"\1[REDACTED]@", redacted_text)
        return redacted_text

    # 既存呼び出し互換エイリアス
    apply = apply_redaction


class Runner:
    """外部子プロセスの実行・出力ログ記録・秘密情報マスク・安全なキャンセル停止を管理するクラス。"""

    def __init__(self, directory: Path | str) -> None:
        """指定された実行ディレクトリ内に `run.log`（権限 0600）を開き、Runnerを初期化する。

        :param directory: このビルド実行の状態・ログを格納するディレクトリパス。
        :raises OSError: ディレクトリ作成やログファイルオープンに失敗した場合は OSError を送出する。
        データ変更: `directory`（0700）および `run.log`（0600）を作成する。
        """
        self.directory: Path = Path(directory)
        ensure_private_directory(self.directory)
        self.log_path: Path = self.directory / "run.log"
        self.log: IO[str] = open(self.log_path, "a", encoding="utf-8", buffering=1)
        os.chmod(self.log_path, PRIVATE_FILE_MODE)
        self.redactor: Redactor = Redactor()
        self.active: subprocess.Popen[bytes] | None = None
        self.active_tree: build_control.ProcessTree | None = None
        self.trees: list[build_control.ProcessTree] = []
        self.cancelled: bool = False
        self.cleaning: bool = False
        self.spawning: bool = False
        self.monitor: build_control.RequestMonitor | None = None
        self.stop_results: list[dict[str, Any]] = []

    def start_control(self) -> None:
        """停止要求ファイルを監視するバックグラウンドモニターを開始する。

        データ変更: `self.monitor` スレッドを起動する。
        """
        self.monitor = build_control.RequestMonitor(
            self.directory, lambda: os.kill(os.getpid(), signal.SIGTERM)
        )
        self.monitor.start()

    def handle_interrupt_signal(self, signum: int, frame: Any) -> None:
        """SIGINT/SIGTERM受信時にキャンセル状態を記録し、子プロセス起動中・後片付け中でなければ Cancelled を送出する。

        :param signum: 受信したシグナル番号。
        :param frame: 現在のスタックフレーム（未使用）。
        :raises Cancelled: 安全に中断可能なタイミングであれば Cancelled を送出する。
        データ変更: `self.cancelled` を `True` に更新する。
        """
        del signum, frame
        if self.cancelled:
            return
        self.cancelled = True
        if not self.spawning and not self.cleaning:
            raise Cancelled("ユーザーの停止操作により中断しました")

    interrupt = handle_interrupt_signal

    def check_cancelled(self) -> None:
        """停止シグナルまたは停止要求ファイルの有無を確認し、停止要求があれば Cancelled を送出する。

        :raises Cancelled: 停止要求がある場合は Cancelled を送出する。
        データ変更: 停止要求検出時に `self.cancelled` を `True` に更新する。
        """
        if not self.cleaning and (self.cancelled or build_control.requested(self.directory)):
            self.cancelled = True
            raise Cancelled("ユーザーの停止操作により中断しました")

    def is_force_stop_requested(self) -> bool:
        """停止要求ファイルに `--force`（強制停止）が指定されているかを返す。

        :return: 強制停止が要求されている場合は `True`、それ以外は `False`。
        データ変更: なし。
        """
        return bool(build_control.requested(self.directory).get("force"))

    force_requested = is_force_stop_requested

    def log_message(self, text: Any) -> None:
        """文字列から秘密情報をマスクしたうえで `run.log` と標準出力の両方へ1行出力する。

        :param text: 出力するメッセージ。
        データ変更: `self.log_path`（`run.log`）へ1行追記する。
        """
        clean_text: str = self.redactor.apply_redaction(str(text))
        self.log.write(clean_text + "\n")
        print(clean_text, flush=True)

    say = log_message

    def terminate_active_process(self) -> None:
        """現在実行中の子プロセスツリー（または直接の子プロセス）を停止させる。

        データ変更: 実行中プロセスへ SIGTERM/SIGKILL を送り、`self.stop_results` に結果を追記する。
        """
        if self.active_tree:
            result: dict[str, Any] = self.active_tree.stop(force=self.is_force_stop_requested)
            self.stop_results.append(result)
        elif self.active and self.active.poll() is None:
            # 自身が起動した未回収の直接の子プロセスのみを対象とし、無関係なPIDやプロセス名には触れない
            self.active.terminate()
            try:
                self.active.wait(timeout=PROCESS_TERMINATE_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                self.active.kill()
                self.active.wait(timeout=PROCESS_KILL_TIMEOUT_SECONDS)

    terminate = terminate_active_process

    def stop_children(self) -> bool:
        """追跡中の全プロセスツリーを停止し、結果を `stop-result.json` に保存する。

        :return: 残存プロセスや停止エラーが1件もなければ `True`、残存またはエラーがあれば `False`。
        データ変更: 子プロセスを停止し、`self.directory / "stop-result.json"` を書き込む。
        """
        for tree in self.trees:
            self.stop_results.append(tree.stop(force=self.is_force_stop_requested))
        self.trees.clear()
        remaining_pids: list[int] = sorted(
            {pid for result in self.stop_results for pid in result["remaining_pids"]}
        )
        # 後の停止処理で既に終了したPIDは残存扱いしない
        remaining_pids = [pid for pid in remaining_pids if build_control.pid_alive(pid)]
        errors: list[str] = [err for result in self.stop_results for err in result["errors"]]
        build_control.write(
            self.directory / "stop-result.json",
            {
                "run_id": self.directory.name,
                "remaining_pids": remaining_pids,
                "errors": errors,
                "finished_at": format_current_timestamp(),
            },
        )
        if remaining_pids or errors:
            self.log_message("停止確認の注意: 子プロセスの一部を確認できません。stop-result.jsonを確認してください")
        return not remaining_pids and not errors

    def close_control(self) -> None:
        """停止要求モニターを閉じ、追跡中のプロセスツリー監視をすべて終了する。

        データ変更: モニタースレッドおよびプロセスツリー監視を停止し、`self.trees` を空にする。
        """
        if self.monitor:
            self.monitor.close()
        for tree in self.trees:
            tree.freeze()
        self.trees.clear()

    def execute_command(
        self,
        command: Sequence[str | Path],
        options: CommandExecutionOptions | None = None,
    ) -> tuple[bytes, int]:
        """新しいセッションで外部コマンドを起動し、タイムアウト・キャンセル監視・出力取得またはログ配信を行う。

        :param command: 実行するコマンドと引数のシーケンス（シェル展開なし）。
        :param options: 実行ディレクトリ・環境変数・タイムアウト等の制御オプション。
        :return: `(標準出力バイト列, 終了コード)` のタプル（`capture=False` の場合、バイト列は `b""`）。
        :raises CommandError: キャンセル時は Cancelled、タイムアウトまたは非ゼロ終了（`allow_failure=False` 時）は CommandError を送出する。
        データ変更: 子プロセスを起動し、出力を `run.log` に追記する。
        """
        opts: CommandExecutionOptions = options or CommandExecutionOptions()
        self.check_cancelled()
        self.redactor.add_sensitive_env(opts.env or {})
        if opts.label:
            self.log_message(f"\n[{format_current_timestamp()}] {opts.label}")

        # Popen()直後からプロセスツリー登録までの間にシグナルで子プロセスを見失うのを防ぐためspawningフラグを立てる
        self.spawning = True
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                [str(arg) for arg in command],
                cwd=opts.cwd,
                env=opts.env,
                stdin=subprocess.PIPE if opts.input_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if opts.capture else subprocess.STDOUT,
                start_new_session=True,
            )
            self.active = proc
            self.active_tree = build_control.ProcessTree(proc, self.directory)
            self.trees.append(self.active_tree)
        except BaseException:
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=PROCESS_KILL_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=PROCESS_KILL_TIMEOUT_SECONDS)
            self.active = None
            self.active_tree = None
            raise
        finally:
            self.spawning = False

        command_label: str = str(opts.label or command[0])
        try:
            self.check_cancelled()
            if opts.capture:
                out_bytes = self._communicate_captured(proc, opts, command_label)
            else:
                self._stream_process_output(proc, opts, command_label)
                out_bytes = b""

            self.check_cancelled()
            return_code: int = proc.returncode or 0
            if return_code and not opts.allow_failure:
                if opts.capture and out_bytes:
                    self.log_message(out_bytes.decode("utf-8", errors="replace").rstrip())
                raise CommandError(
                    f"失敗: {command_label} (終了コード {return_code})。ログ: {self.log_path}"
                )
            return out_bytes, return_code
        except subprocess.TimeoutExpired as exc:
            self.terminate_active_process()
            raise CommandError(f"制限時間を超えたため停止: {command_label}") from exc
        finally:
            try:
                if proc.poll() is None or (self.cancelled and not self.cleaning):
                    self.terminate_active_process()
            finally:
                if self.active_tree:
                    self.active_tree.freeze()
                self.active = None
                self.active_tree = None
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    if stream is not None:
                        stream.close()

    def _communicate_captured(
        self,
        proc: subprocess.Popen[bytes],
        options: CommandExecutionOptions,
        command_label: str,
    ) -> bytes:
        """子プロセスの標準出力・標準エラー出力を一括取得し、標準エラーがあればログへ記録して標準出力を返す。

        :param proc: 実行中の子プロセス。
        :param options: 入力バイト列とタイムアウト秒数を含む実行オプション。
        :param command_label: エラー表示用のコマンド名ラベル。
        :return: 子プロセスの標準出力バイト列。
        :raises CommandError: タイムアウト時はプロセスを停止して CommandError を送出する。
        データ変更: 標準エラー出力がある場合は `run.log` に追記する。
        """
        try:
            out_bytes, err_bytes = proc.communicate(options.input_bytes, timeout=options.timeout)
        except subprocess.TimeoutExpired as exc:
            self.terminate_active_process()
            raise CommandError(f"制限時間を超えたため停止: {command_label}") from exc
        if err_bytes:
            self.log_message(err_bytes.decode("utf-8", errors="replace").rstrip())
        return out_bytes

    def _stream_process_output(
        self,
        proc: subprocess.Popen[bytes],
        options: CommandExecutionOptions,
        command_label: str,
    ) -> None:
        """子プロセスの出力を1行ずつリアルタイムにログへ記録しながら、キャンセルとタイムアウトを監視する。

        :param proc: 実行中の子プロセス。
        :param options: 入力バイト列とタイムアウト秒数を含む実行オプション。
        :param command_label: エラー表示用のコマンド名ラベル。
        :raises CommandError: キャンセル時は Cancelled、タイムアウト時は CommandError を送出する。
        データ変更: 子プロセスの出力行を順次 `run.log` へ追記する。
        """
        if options.input_bytes is not None and proc.stdin is not None:
            proc.stdin.write(options.input_bytes)
            proc.stdin.close()

        line_queue: queue.Queue[bytes | None] = queue.Queue()

        def _enqueue_stdout_lines() -> None:
            """子プロセスの標準出力からEOFまで1行ずつ読み取り、`line_queue` へ格納する。"""
            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, b""):
                    line_queue.put(raw_line)
            line_queue.put(None)

        reader_thread = threading.Thread(target=_enqueue_stdout_lines, daemon=True)
        reader_thread.start()
        deadline_monotonic: float = time.monotonic() + options.timeout

        while True:
            self.check_cancelled()
            if time.monotonic() > deadline_monotonic:
                self.terminate_active_process()
                raise CommandError(f"制限時間を超えたため停止: {command_label}")
            try:
                line_bytes = line_queue.get(timeout=OUTPUT_POLL_INTERVAL_SECONDS)
            except queue.Empty:
                continue
            if line_bytes is None:
                break
            self.log_message(line_bytes.decode("utf-8", errors="replace").rstrip())

        remaining_seconds: float = max(0.1, deadline_monotonic - time.monotonic())
        proc.wait(timeout=remaining_seconds)

    def command(self, command: Sequence[str | Path], **kwargs: Any) -> tuple[bytes, int]:
        """キーワード引数から `CommandExecutionOptions` を組み立てて `execute_command` を呼び出す。

        :param command: 実行するコマンドと引数のシーケンス。
        :param kwargs: `CommandExecutionOptions` の各フィールドに対応するキーワード引数。
        :return: `(標準出力バイト列, 終了コード)` のタプル。
        :raises CommandError: `execute_command` と同様に Cancelled または CommandError を送出する。
        データ変更: 子プロセスを起動し、ログを記録する。
        """
        options = CommandExecutionOptions(**kwargs)
        return self.execute_command(command, options)


def create_base_environment() -> dict[str, str]:
    """前回の対話ビルド環境や外部Git設定の混入を排除したクリーンなベース環境変数辞書を生成する。

    :return: サニタイズ済みの環境変数辞書。
    データ変更: なし（`os.environ` 本体は変更しない）。
    """
    env: dict[str, str] = dict(os.environ)
    # 過去の対話ビルドで残ったプロジェクト固有の環境変数を再利用しないよう除去する
    for env_key in list(env):
        if (
            env_key.startswith(
                ("EXPO_PUBLIC_", "ANIMEMAPS_", "GOOGLE_MOBILE_ADS_", "EAS_BUILD_", "EAS_LOCAL_BUILD_")
            )
            or env_key in ("GOOGLE_MAPS_API_KEY", "GOOGLE_SERVICES_JSON", "NODE_ENV", "NODE_OPTIONS")
        ):
            env.pop(env_key, None)

    # 呼び出し元の一時インデックスやworktree指定が対象リポジトリのGit操作に干渉しないよう除去する
    for env_key in list(env):
        if (
            env_key
            in (
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_INDEX_FILE",
                "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "EAS_NO_VCS",
                "EAS_PROJECT_ROOT",
            )
            or env_key.startswith("GIT_CONFIG_")
        ):
            env.pop(env_key, None)

    env.update(
        {
            "CI": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "EXPO_NO_KEYCHAIN": "1",
            "EXPO_NO_DOTENV": "1",
        }
    )
    # SSH経由のGit通信でも対話的なパスワード入力待ちを発生させない
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
    env["PATH"] = ":".join(SYSTEM_PATH_PREFIXES) + ":" + env.get("PATH", "")
    return env


base_environment = create_base_environment


class Builder:
    """Gitまたはローカルスナップショットの準備・ツールチェーン検証・EASローカルビルド・成果物検査を統括するクラス。"""

    def __init__(self, args: argparse.Namespace, cfg: dict[str, Any], runner: Runner) -> None:
        """ビルド対象OS・入力モード（Git / ローカル）・進捗レポート辞書を初期化する。

        :param args: 解析済みのCLI引数オブジェクト。
        :param cfg: ビルド設定辞書。
        :param runner: プロセス実行・ログ管理用の Runner。
        データ変更: インスタンス属性を初期化する（ファイル変更は行わない）。
        """
        self.args: argparse.Namespace = args
        self.cfg: dict[str, Any] = cfg
        self.runner: Runner = runner
        self.repo: Path = expand_user_path(cfg["repo"])
        self.local_dir: Path | None = (
            expand_user_path(args.local) if getattr(args, "local", None) else None
        )
        self.local_seed: Path | None = None
        self.local_manifest: dict[str, Any] | None = None
        self.local_copies: list[Path] = []
        self.worktrees: list[Path] = []
        self.env: dict[str, str] = create_base_environment()
        platforms: list[str] = ["ios", "android"] if args.target == "both" else [args.target]
        self.report: dict[str, Any] = {
            "tool_version": TOOL_VERSION,
            "run_id": runner.directory.name,
            "target": args.target,
            "action": args.action,
            "started_at": format_current_timestamp(),
            "status": "running",
            "phase": "starting",
            "active_platform": None,
            "platforms": {platform: {"status": "pending"} for platform in platforms},
            "source_mode": "local" if self.local_dir else "git",
            "motion_fix_requested": bool(getattr(args, "fix_motion", False)),
            "source_adjustments": {},
            "config_checks": {},
        }
        self.output_project: Path | None = None
        self.report_path: Path | None = None
        self.project_rel: Path | None = None
        self.patch: bytes = b""
        self.commit: str | None = None
        self.git_diff_report: git_diff.GitDiffReport | None = None

    def run_git(
        self,
        *git_args: str,
        cwd: Path | str | None = None,
        allow_failure: bool = False,
        label: str | None = None,
    ) -> tuple[bytes, int]:
        """指定ディレクトリ（省略時は `self.repo`）に対してGitコマンドを実行し、標準出力と終了コードを返す。

        :param git_args: `git -C <cwd>` に続けて渡すサブコマンド・引数。
        :param cwd: 対象リポジトリまたはworktreeのパス（省略時は `self.repo`）。
        :param allow_failure: `True` の場合は非ゼロ終了時も例外を送出しない。
        :param label: ログに記録する処理ラベル。
        :return: `(標準出力バイト列, 終了コード)` のタプル。
        :raises CommandError: コマンド失敗時（`allow_failure=False`）は CommandError、中断時は Cancelled を送出する。
        データ変更: 渡されたGitサブコマンドに応じた操作およびログ記録を行う。
        """
        target_cwd: str = str(cwd or self.repo)
        out_bytes, exit_code = self.runner.command(
            ["git", "-C", target_cwd, *git_args],
            env=self.env,
            capture=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            allow_failure=allow_failure,
            label=label,
        )
        return out_bytes, exit_code

    git = run_git

    def save_report_state(self) -> None:
        """現在の進捗レポートを `report.json`・`latest.json`・プロジェクト直下のレポートファイルへ保存する。

        :raises OSError: ファイル書き込み失敗時は OSError を送出する。
        データ変更: `run_dir/report.json`、`STATE_DIR/latest.json`、および `self.report_path`（設定済みの場合）を更新する。
        """
        write_private_json(self.runner.directory / "report.json", self.report)
        latest_state: dict[str, Any] = {
            "pid": os.getpid(),
            "run_id": self.runner.directory.name,
            "status": self.report["status"],
            "started_at": self.report["started_at"],
            "run_dir": str(self.runner.directory),
            "project": str(self.output_project or ""),
            "target": self.args.target,
        }
        write_private_json(STATE_DIR / "latest.json", latest_state)
        if self.report_path:
            write_private_json(self.report_path, self.report)

    persist = save_report_state

    def update_progress(
        self,
        phase: str,
        platform: str | None = None,
        status_value: str | None = None,
    ) -> None:
        """キャンセル確認を行ったうえで、現在のビルドフェーズおよびOS別ステータスを更新して保存する。

        :param phase: 現在の処理フェーズ名（例: 'git_sync', 'toolchain', 'build'）。
        :param platform: 処理中のOS名（'ios' または 'android'、全体フェーズ時は `None`）。
        :param status_value: OS別の状態文字列（例: 'checking', 'building'、変更しない場合は `None`）。
        :raises Cancelled: 停止要求がある場合は Cancelled を送出する。
        データ変更: `self.report` を更新し、レポートJSONファイル群へ書き込む。
        """
        self.runner.check_cancelled()
        self.report["phase"] = phase
        self.report["active_platform"] = platform
        if platform:
            platform_details: dict[str, Any] = self.report["platforms"][platform]
            platform_details["phase"] = phase
            if status_value:
                platform_details["status"] = status_value
        self.save_report_state()

    progress = update_progress

    def prepare_git_diff(self, before_commit: str, target_commit: str) -> None:
        """Git更新前後のコミット（`before_commit` と `target_commit`）を比較する読み取り専用の差分レポートを開始する。

        :param before_commit: 更新前のローカルHEADコミットハッシュ。
        :param target_commit: 取得したリモートブランチのコミットハッシュ。
        :raises Cancelled: キャンセル時は Cancelled を送出する（その他の差分生成エラーはログに記録しビルド自体は継続する）。
        データ変更: 実行ディレクトリ配下にGit差分レポートの初期ファイルを作成し、`self.report["git_diff"]` を更新する。
        """
        remote_name: str = str(self.cfg["remote"])
        branch_name: str = str(self.cfg["branch"])
        self.git_diff_report = git_diff.GitDiffReport(
            self.repo, self.runner.directory, self.git, self.runner.redactor
        )
        try:
            self.runner.redactor.add_sensitive_env(self.env)
            self.git_diff_report.begin(before_commit, target_commit, remote_name, branch_name)
            self.report["git_diff"] = self.git_diff_report.summary()
            self.save_report_state()
        except Cancelled:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            self.report["git_diff"] = {"status": "unavailable"}
            self.git_diff_report = None
            self.runner.say("[差分] 比較情報を保存できませんでした。Git更新の安全確認は継続します: " + str(exc))

    def finish_git_diff(self, outcome: str, error: BaseException | str | None = None) -> None:
        """Git差分レポートの結果を確定して保存し、設定が有効であれば別Terminalで差分表示ウィンドウを開く。

        :param outcome: 更新結果（'updated', 'up_to_date', 'failed', 'cancelled' のいずれか）。
        :param error: 失敗または中断時のエラー情報（正常時は `None`）。
        :raises Cancelled: キャンセル時は Cancelled を送出する。
        データ変更: 実行ディレクトリ内の差分レポートファイルを確定保存し、`self.report["git_diff"]` を更新する。
        """
        report = self.git_diff_report
        if report is None:
            return
        try:
            resolved_outcome: str = outcome
            if resolved_outcome == "updated" and report.data.get("from") == self.commit:
                resolved_outcome = "up_to_date"
            after_commit: str | None = (
                self.commit if resolved_outcome in ("updated", "up_to_date") else None
            )
            report.finish(resolved_outcome, after=after_commit, error=error)
            self.report["git_diff"] = report.summary()
            self.save_report_state()
            self.runner.say(
                "[差分] Git更新の比較を保存しました: " + str(self.runner.directory / git_diff.TEXT_NAME)
            )
        except Cancelled:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            self.runner.say("[差分] 結果の記録に失敗しました。差分レポートは完了扱いにしません: " + str(exc))
            try:
                report.data["status"] = "unavailable"
                report.data["error"] = git_diff.masked_text(
                    str(exc), self.runner.redactor
                )[:MAX_DIFF_ERROR_LENGTH]
                report.save()
                self.report["git_diff"] = report.summary()
                self.save_report_state()
            except (OSError, ValueError) as save_exc:
                self.runner.say("[差分] 失敗状態の保存もスキップしました: " + str(save_exc))
            return

        # キャンセル停止中のワーカーからは新しいTerminalウィンドウを開かない
        should_open_window: bool = (
            outcome != "cancelled"
            and not self.runner.cancelled
            and not getattr(self.args, "no_diff_window", False)
            and bool(self.cfg.get("open_git_diff_window", True))
        )
        if should_open_window:
            try:
                diff_window.open_window(self.runner.directory)
            except Cancelled:
                raise
            except (OSError, ValueError, RuntimeError) as exc:
                self.runner.say("[差分] 窓を開けませんでした。diffコマンドで確認できます: " + str(exc))

    def sync_git_repository(self) -> None:
        """Gitリポジトリをリモートブランチと安全に同期し、更新前後の差分レポートを記録する。

        :raises BuildError: ブランチ不一致・競合・更新失敗時は BuildError、中断時は Cancelled を送出する。
        データ変更: リポジトリのfast-forward更新（またはローカル変更の安全統合）を行い、レポートとパッチを保存する。
        """
        try:
            self._sync_with_diff()
            self.finish_git_diff("updated")
        except Cancelled as exc:
            self.finish_git_diff("cancelled", exc)
            raise
        except (BuildError, OSError, ValueError) as exc:
            self.finish_git_diff("failed", exc)
            raise

    sync = sync_git_repository

    def _sync_with_diff(self) -> None:
        """未コミット変更を保護・バックアップしながら、Gitのfetchおよびfast-forward（または安全統合）を実行する。

        :raises BuildError: 未解決競合・ブランチ相違・履歴分岐・統合失敗時は BuildError を送出する。
        データ変更: リモートからfetchしてワークツリーを安全に更新し、未コミット差分のパッチを実行ディレクトリへ保存する。
        """
        self.git("rev-parse", "--show-toplevel", label="リポジトリ確認")
        current_branch: str = self.git("branch", "--show-current")[0].decode("utf-8").strip()
        expected_branch: str = str(self.cfg["branch"])
        if current_branch != expected_branch:
            raise BuildError(
                f"現在のブランチは {current_branch!r}。指定ブランチ {expected_branch!r} へ勝手には切り替えません"
            )
        if self.git("ls-files", "-u")[0]:
            raise BuildError("未解決のGit競合があります。自動更新しません")

        updater = safe_git_update.SafeUpdater(
            self.repo,
            STATE_DIR,
            self.runner.directory,
            self.git,
            self.runner.say,
            self.runner,
            self.env,
        )
        try:
            updater.busy_check()
            updater.recover_pending()
        except safe_git_update.UpdateError as exc:
            raise BuildError(str(exc)) from exc

        original_patch: bytes = self.git("diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD")[0]
        if original_patch:
            write_private_bytes(self.runner.directory / "local-before-update.patch", original_patch)
            self.runner.say("未コミット修正をバックアップしました。自動で削除・stash・commitはしません")

        if not self.args.no_update:
            remote_name: str = str(self.cfg["remote"])
            if not VALID_REMOTE_NAME_PATTERN.fullmatch(remote_name) or remote_name.startswith("-"):
                raise BuildError("不正なremote名です")
            self.git("check-ref-format", "--branch", expected_branch)
            self.git(
                "fetch",
                "--no-tags",
                remote_name,
                f"+refs/heads/{expected_branch}:refs/remotes/{remote_name}/{expected_branch}",
                label="GitHubから更新取得",
            )
            target_commit: str = (
                self.git("rev-parse", f"refs/remotes/{remote_name}/{expected_branch}")[0]
                .decode("utf-8")
                .strip()
            )
            before_commit: str = self.git("rev-parse", "HEAD")[0].decode("utf-8").strip()
            self.prepare_git_diff(before_commit, target_commit)

            if self.git("merge-base", "--is-ancestor", "HEAD", target_commit, allow_failure=True)[1]:
                raise BuildError(
                    "ローカルmainとremoteが分岐、またはローカルに未pushのコミットがあります。強制更新せず停止します"
                )
            incoming_files: set[bytes] = set(
                self.git("diff", "--name-only", "--no-renames", "-z", "HEAD", target_commit)[0].split(b"\0")
            ) - {b""}
            local_modified_files: set[bytes] = set(
                self.git("diff", "--name-only", "-z", "HEAD")[0].split(b"\0")
            ) - {b""}
            staged_files: set[bytes] = set(
                self.git("diff", "--cached", "--name-only", "--no-renames", "-z", "HEAD")[0].split(b"\0")
            ) - {b""}
            local_modified_files |= staged_files
            overlapping_files: list[bytes] = sorted(incoming_files & local_modified_files)

            if overlapping_files:
                if self.cfg.get("auto_merge_local_changes", True) is not True:
                    formatted_paths: str = "\n".join(
                        raw_path.decode("utf-8", errors="replace") for raw_path in overlapping_files
                    )
                    raise BuildError("同じファイルへの変更を検出しました。自動統合は設定で無効です:\n" + formatted_paths)
                self.update_progress("git_auto_merge")
                try:
                    self.report["git_update"] = updater.integrate(
                        target_commit, overlapping_files, incoming_files, local_modified_files
                    )
                except safe_git_update.UpdateError as exc:
                    raise BuildError(str(exc)) from exc
            else:
                # --no-overwrite-ignore により無視対象の .env 等も上書きから保護する
                self.git(
                    "-c",
                    "merge.autoStash=false",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "merge",
                    "--ff-only",
                    "--no-autostash",
                    "--no-overwrite-ignore",
                    target_commit,
                    label="安全にfast-forward更新",
                )
                self.report["git_update"] = {
                    "mode": "fast_forward",
                    "from": before_commit,
                    "to": target_commit,
                }
        else:
            self.report["git_update"] = {"mode": "no_update"}

        self.commit = self.git("rev-parse", "HEAD")[0].decode("utf-8").strip()
        self.patch = self.git("diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD")[0]
        if self.patch:
            write_private_bytes(self.runner.directory / "local-build.patch", self.patch)
        self.report.update(
            {
                "git_commit": self.commit,
                "local_changes": bool(self.patch),
                "local_patch_sha256": hashlib.sha256(self.patch).hexdigest(),
                "source_repo": str(self.repo),
            }
        )

    def select_project(self) -> None:
        """Git管理下の `animemaps-mobile-x.y.z` から最新（または指定）のプロジェクトフォルダを選択・検証する。

        :raises BuildError: 対象フォルダが存在しない場合や、未追跡のソースファイルが残っている場合は BuildError を送出する。
        データ変更: `self.project_rel`・`self.output_project`・`self.report_path`・`self.report` を設定する。
        """
        tracked_entries: list[str] = self.git("ls-files", "-z")[0].decode("utf-8").split("\0")
        candidate_projects: list[str] = []
        for entry in tracked_entries:
            path_parts = Path(entry).parts
            if len(path_parts) == 2 and path_parts[1] == "package.json" and parse_version_key(path_parts[0]):
                project_dir = self.repo / path_parts[0]
                if (project_dir / "eas.json").is_file() and (project_dir / "package-lock.json").is_file():
                    candidate_projects.append(path_parts[0])

        chosen_project: str = str(self.args.project or self.cfg.get("project", "auto"))
        if chosen_project == "auto":
            if not candidate_projects:
                raise BuildError("Git管理下に animemaps-mobile-x.y.z の本体がありません。検証資料フォルダは対象外です")
            chosen_project = max(candidate_projects, key=lambda name: parse_version_key(name) or (0, 0, 0, 0))
        elif chosen_project not in candidate_projects:
            raise BuildError(
                f"指定プロジェクトを確認できません: {chosen_project}。package.json/eas.json/package-lock.jsonが必要です"
            )

        self.project_rel = Path(chosen_project)
        self.output_project = self.repo / chosen_project
        if self.output_project.is_symlink():
            raise BuildError("プロジェクトフォルダのシンボリックリンクには対応していません")

        untracked_files: list[str] = (
            self.git("ls-files", "--others", "--exclude-standard", "-z", "--", chosen_project)[0]
            .decode("utf-8")
            .split("\0")
        )
        unsupported_untracked: list[str] = [
            item for item in untracked_files if item and not is_artifact_or_environment(item)
        ]
        if unsupported_untracked:
            preview = "\n".join(unsupported_untracked[:MAX_UNSUPPORTED_FILES_PREVIEW])
            raise BuildError(
                "未追跡のソースを勝手に除外しないため停止します。Gitへ追加するか別の場所へ退避してください:\n" + preview
            )

        self.report.update({"project": chosen_project, "output_directory": str(self.output_project)})
        self.report_path = self.output_project / f"animemaps-build-report-{self.runner.directory.name}.json"
        commit_preview: str = (self.commit or "")[:COMMIT_LOG_HASH_LENGTH]
        self.runner.say(
            f"対象: {self.output_project}\nコミット: {commit_preview}\n未コミット修正も含める: {bool(self.patch)}"
        )

    def prepare_local(self) -> None:
        """指定されたローカルフォルダを検証し、元のフォルダを変更しないビルド専用の固定スナップショットを作成する。

        :raises BuildError: フォルダ検証失敗やディスク空き容量不足時は BuildError を送出する。
        データ変更: 実行ディレクトリ配下に `source-local-original` とマニフェストJSONを作成する（元のフォルダは変更しない）。
        """
        try:
            validated_local_dir: Path = local_source.validate_source(
                self.local_dir, (STATE_DIR, CONFIG_DIR, Path(__file__).resolve().parent)
            )
            self.local_dir = validated_local_dir
            self.output_project = validated_local_dir
            self.project_rel = Path(".")
            self.report.update(
                {
                    "project": validated_local_dir.name,
                    "source_directory": str(validated_local_dir),
                    "output_directory": str(validated_local_dir),
                    "git_commit": None,
                    "git_update": {"mode": "local_folder_no_git"},
                    "local_changes": None,
                }
            )
            self.report_path = self.output_project / f"animemaps-build-report-{self.runner.directory.name}.json"
            self.save_report_state()
            self.runner.say(
                f"入力方式: ローカルフォルダ（Git取得・pull・mergeなし）\n対象: {self.local_dir}\n保存先: {self.output_project}"
            )
            # 空きディスク容量の算出（単位: GiB = 1024^3 バイト）
            free_space_gib: float = (
                min(
                    shutil.disk_usage(self.local_dir).free,
                    shutil.disk_usage(self.runner.directory).free,
                )
                / BYTES_PER_GIB
            )
            if free_space_gib < float(self.cfg["minimum_free_gib"]):
                raise BuildError(f"空き容量が少ないため停止: {free_space_gib:.1f} GiB")

            seed_dir: Path = self.runner.directory / "source-local-original"
            self.local_copies.append(seed_dir)
            self.local_manifest = local_source.create_snapshot(self.local_dir, seed_dir)
            self.local_seed = seed_dir
            self.report["source_snapshot_sha256"] = self.local_manifest["sha256"]
            self.report["source_snapshot_file_count"] = self.local_manifest["file_count"]
            write_private_json(self.runner.directory / "local-source-manifest.json", self.local_manifest)
            snapshot_hash_preview: str = self.local_manifest["sha256"][:COMMIT_LOG_HASH_LENGTH]
            self.runner.say(
                f"ローカルソースを固定: {self.local_manifest['file_count']} files / SHA256={snapshot_hash_preview}"
            )
            self.save_report_state()
        except local_source.LocalSourceError as exc:
            raise BuildError(str(exc)) from exc

    def repair_motion(self, project: Path | str, env: dict[str, str], platform: str) -> None:
        """旧 `--fix-motion` オプション指定時に、ビルド用コピー内のMotion用途説明（NSMotionUsageDescription）のみを補正する。

        :param project: ビルド専用コピーのプロジェクトパス。
        :param env: Node実行環境を含む環境変数辞書。
        :param platform: 対象OS名（'ios' または 'android'）。
        :raises BuildError: 対象パスが元ソースである場合や構文解析・補正に失敗した場合は BuildError を送出する。
        データ変更: ビルド専用コピー内の設定ファイルのみを補正し、`self.report["source_adjustments"]` に記録する（元ソースは変更しない）。
        """
        if not getattr(self.args, "fix_motion", False):
            return
        project_path: Path = Path(project).resolve()
        if self.runner.directory.resolve() not in project_path.parents or project_path == self.output_project:
            raise BuildError("Motion修正先がビルド用コピーではありません。元ソースは変更しません")
        self.update_progress("motion_fix", platform, "checking")

        def _inspect_dynamic(root: Path, path: Path, purpose: str) -> dict[str, Any]:
            """ビルド用コピーに対して `inspect_motion.cjs` によるAST構文解析を実行し、結果辞書を返す。

            :param root: ビルド用コピーのプロジェクトルートパス。
            :param path: 構文解析対象の設定ファイルパス（`app.config.js` 等）。
            :param purpose: 設定する `NSMotionUsageDescription` の説明文。
            :return: 構文解析結果と修正候補を格納した辞書。
            :raises CommandError: Nodeスクリプトの実行に失敗した場合。
            データ変更: なし（解析のみ）。
            """
            out_bytes: bytes = self.runner.command(
                ["node", str(Path(__file__).with_name("inspect_motion.cjs")), str(root), str(path), purpose],
                cwd=root,
                env=env,
                capture=True,
                label="Motion設定を構文解析（ビルド用コピーのみ）",
                timeout=SHORT_COMMAND_TIMEOUT_SECONDS,
            )[0]
            return json.loads(out_bytes)

        try:
            changed_records = motion_fix.apply(
                project_path,
                self.cfg["motion_permission_text"],
                self.runner.directory / "motion-fix" / platform,
                _inspect_dynamic,
            )
        except motion_fix.MotionFixError as exc:
            raise BuildError(str(exc)) from exc

        self.report["source_adjustments"][platform] = changed_records
        self.save_report_state()
        if changed_records:
            self.runner.say("Motion用途説明を補いました（元ソースは変更せず、ビルド用コピーだけ修正）")
        else:
            self.runner.say("Motion修正: 対象のfalseなし。既存文言を保持し、最終設定を検証します")

    def inspect_repair_and_validate(
        self,
        project: Path | str,
        env: dict[str, str],
        platform: str,
        project_id: str,
    ) -> dict[str, Any]:
        """ビルド用コピーに対して既知設定問題（iOS Firebase・Associated Domains・Motion説明）の検査・補正・再検証を行う。

        :param project: ビルド専用コピーのプロジェクトパス。
        :param env: プラットフォーム別の環境変数辞書。
        :param platform: 対象OS（'ios' または 'android'）。
        :param project_id: 期待される EAS `projectId`。
        :return: 検証を通過した最終的な Expo 設定辞書。
        :raises BuildError: 補正不能または再検証でも問題が残る場合は BuildError を送出する（検査の無効化は一切行わない）。
        データ変更: ビルド専用コピー内の設定ファイルのみを必要最小限で補正し、元ソースは一切変更しない。
        """
        project_path: Path = Path(project).resolve()
        if project_path == self.output_project or self.runner.directory.resolve() not in project_path.parents:
            raise BuildError("検査・補正の対象がビルド用コピーではありません。元ソースを変更しません")

        auto_repair_enabled: bool = bool(
            self.cfg.get("auto_fix_known_issues", True) and not getattr(self.args, "no_auto_fix", False)
        )
        self.report["config_checks"][platform] = {
            "auto_repair_enabled": auto_repair_enabled,
            "rechecked": False,
        }
        self.report["source_adjustments"].setdefault(platform, [])
        self.update_progress("config_inspection", platform, "checking")

        if not auto_repair_enabled:
            # 自動補正が無効でも、明示指定された --fix-motion は利用可能とする
            self.repair_motion(project_path, env, platform)
            evaluated = self.expo_config(project_path, env, project_id)
            self.report["config_checks"][platform]["rechecked"] = True
            self.save_report_state()
            return evaluated

        def _inspect_dynamic(root: Path, path: Path, request: dict[str, Any]) -> dict[str, Any]:
            """ビルド用コピーに対して `inspect_repairs.cjs` でAST解析を実行し、修正計画データを返す。

            :param root: ビルド用コピーのプロジェクトルートパス。
            :param path: 構文解析対象の設定ファイルパス。
            :param request: 検査・補正対象の項目を指定する辞書。
            :return: AST解析結果の辞書。
            :raises CommandError: Nodeスクリプトの実行に失敗した場合。
            データ変更: なし（元ソースおよびコピーへの書き込みなし）。
            """
            out_bytes: bytes = self.runner.command(
                [
                    "node",
                    str(Path(__file__).with_name("inspect_repairs.cjs")),
                    str(root),
                    str(path),
                    json.dumps(request, ensure_ascii=False),
                ],
                cwd=root,
                env=env,
                capture=True,
                label="[検査] 設定を構文解析（元ソースへの書き込みなし）",
                timeout=SHORT_COMMAND_TIMEOUT_SECONDS,
            )[0]
            return json.loads(out_bytes)

        def _apply_repair_plans(plans: list[dict[str, Any]], stage: str) -> list[dict[str, Any]]:
            """策定されたAST補正計画をビルド専用コピーへ反映し、変更履歴をレポートへ記録する。

            :param plans: `known_repairs.plan` が生成した補正計画辞書のリスト。
            :param stage: 補正段階の識別名（'firebase' または 'motion-domains'）。
            :return: 適用された変更レコード辞書のリスト。
            :raises known_repairs.RepairError: 補正の適用に失敗した場合。
            データ変更: ビルド専用コピー内の対象ファイルを更新し、バックアップとレポートを保存する。
            """
            if not plans:
                return []
            for plan_item in plans:
                for finding in plan_item["findings"]:
                    self.runner.say("[検査] " + finding["reason"] + " / " + plan_item["path"].name)
            self.update_progress("config_repair", platform, "checking")
            records: list[dict[str, Any]] = known_repairs.commit(
                plans,
                self.runner.directory / "config-repairs" / platform / stage,
                project_path,
                self.runner.directory,
            )
            self.report["source_adjustments"][platform].extend(records)
            self.save_report_state()
            self.runner.say("[修正] " + str(len(records)) + "ファイルをビルド用コピーだけ補正しました")
            return records

        try:
            # Android用Firebaseファイルの免除補正はiOSビルド用コピーにのみ適用する
            if platform == "ios":
                firebase_plans = known_repairs.plan(project_path, {"firebase_ios": True}, _inspect_dynamic)
                _apply_repair_plans(firebase_plans, "firebase")
                if not firebase_plans:
                    self.runner.say("[検査] iOS Firebase: 対象の全OS必須判定なし（変更なし）")
                elif known_repairs.plan(project_path, {"firebase_ios": True}, _inspect_dynamic):
                    raise BuildError("iOS Firebase補正後の再検査で同じ問題が残っています")
            else:
                self.runner.say("[検査] Android Firebase: 必須検査を維持します（iOS用補正は適用しません）")

            self.update_progress("config_inspection", platform, "checking")
            before_config: dict[str, Any] = self.read_expo_config(project_path, env)
            self.validate_config_identity(before_config, project_id)
            detected_issues: dict[str, Any] = known_repairs.inspect_config(
                project_path,
                before_config,
                platform,
                self.cfg["expected_associated_domains"],
                self.cfg["require_motion_description"],
            )
            self.report["config_checks"][platform]["detected"] = detected_issues
            self.save_report_state()
            domains_label: str = (
                "重複あり"
                if detected_issues["domains"] or detected_issues["static_domains"]
                else "正常・変更なし"
            )
            motion_label: str = (
                "falseを検出"
                if detected_issues["motion"]
                else ("最終検証へ・補正不要" if platform == "ios" else "Androidのみのため補正しません")
            )
            self.runner.say("[検査] Associated Domains: " + domains_label)
            self.runner.say("[検査] Motion: " + motion_label)

            if any(detected_issues.values()):
                motion_purpose: Any = (
                    before_config.get("ios", {}).get("infoPlist", {}).get("NSMotionUsageDescription")
                )
                if not isinstance(motion_purpose, str) or not motion_purpose.strip():
                    motion_purpose = self.cfg["motion_permission_text"]
                repair_request: dict[str, Any] = {**detected_issues, "purpose": motion_purpose}
                repair_plans = known_repairs.plan(project_path, repair_request, _inspect_dynamic)
                if not repair_plans:
                    raise BuildError(
                        "既知の問題を検出しましたが、安全な補正先を特定できません。検査は無効化せず停止します"
                    )
                _apply_repair_plans(repair_plans, "motion-domains")

            self.update_progress("config_recheck", platform, "checking")
            after_config: dict[str, Any] = self.read_expo_config(project_path, env)
            self.validate_config_identity(after_config, project_id)
            remaining_issues: dict[str, Any] = known_repairs.inspect_config(
                project_path,
                after_config,
                platform,
                self.cfg["expected_associated_domains"],
                self.cfg["require_motion_description"],
            )
            if any(remaining_issues.values()):
                raise BuildError(
                    "補正後の再検査でMotion/Associated Domainsの問題が残っています。追加の推測修正は行わず停止します"
                )
            self.update_progress("expo_config", platform, "checking")
            self.validate_evaluated_expo_config(after_config, env, project_id)
            self.report["config_checks"][platform]["rechecked"] = True
            self.save_report_state()
            self.runner.say("[再検査] 設定確認OK。続けてproduction preflightを実行します")
            return after_config
        except known_repairs.RepairError as exc:
            raise BuildError(str(exc)) from exc

    def make_worktree(self, name: str) -> Path:
        """ビルド作業用に隔離されたデタッチドGit worktree（またはローカルスナップショットの複製）を作成して返す。

        :param name: 作業コピーの識別名（例: 'bootstrap', 'ios', 'android'）。
        :return: 作業コピー内の対象プロジェクトディレクトリパス。
        :raises BuildError: スナップショット未作成・ハッシュ不一致・Git操作失敗時は BuildError を送出する。
        データ変更: 実行ディレクトリ配下に `source-<name>` を作成し、未コミット変更パッチがあればそのコピーへ適用する。
        """
        worktree_path: Path = self.runner.directory / ("source-" + name)
        if self.local_dir:
            if not self.local_seed or not self.local_manifest:
                raise BuildError("ローカルソースの固定コピーが未作成です")
            self.local_copies.append(worktree_path)
            try:
                return local_source.clone_snapshot(
                    self.local_seed, worktree_path, self.local_manifest["sha256"]
                )
            except local_source.LocalSourceError as exc:
                raise BuildError(str(exc)) from exc

        assert self.commit is not None
        assert self.project_rel is not None
        self.git("worktree", "add", "--detach", str(worktree_path), self.commit, label=f"{name}: ビルド専用コピー作成")
        self.worktrees.append(worktree_path)
        if self.patch:
            self.runner.command(
                ["git", "-C", str(worktree_path), "apply", "--binary", "--whitespace=nowarn", "-"],
                env=self.env,
                capture=True,
                input_bytes=self.patch,
                label=f"{name}: 保存済みのローカル修正をコピーに反映",
            )
        return worktree_path / self.project_rel

    def prepare_node_environment(
        self,
        project: Path | str,
        package: dict[str, Any],
        profile: dict[str, Any],
        eas: dict[str, Any],
    ) -> tuple[dict[str, str], list[str]]:
        """nvm経由で指定バージョンのNode.js・npm・EAS CLIを準備し、環境変数辞書とEAS CLI実行配列を返す。

        :param project: プロジェクトディレクトリのパス。
        :param package: パース済みの `package.json` 辞書。
        :param profile: 解決済みのビルドプロファイル辞書。
        :param eas: パース済みの `eas.json` 辞書。
        :return: `(NodeのPATHを設定した環境変数辞書, EAS CLI起動コマンドリスト)` のタプル。
        :raises BuildError: nvm不在・バージョン不一致・非npm指定時は BuildError を送出する。
        データ変更: nvm配下へのNode/npm導入および `self.report` のバージョン情報更新を行う。
        """
        node_version: str = select_node_version(project, package, profile, self.cfg)
        nvm_dir: Path = expand_user_path(os.environ.get("NVM_DIR", "~/.nvm"))
        if not (nvm_dir / "nvm.sh").is_file():
            raise BuildError(f"nvm.sh がありません: {nvm_dir}/nvm.sh。既存のnvm設定を確認してください")

        env: dict[str, str] = dict(self.env, NVM_DIR=str(nvm_dir))
        self.runner.command(
            [
                "/bin/bash",
                "--noprofile",
                "--norc",
                "-c",
                'set -e; . "$NVM_DIR/nvm.sh"; nvm install "$1"; nvm use "$1"',
                "nvm-setup",
                node_version,
            ],
            env=env,
            label=f"Node {node_version} を用意",
            timeout=NPM_INSTALL_TIMEOUT_SECONDS,
        )
        node_bin_dir: Path = nvm_dir / "versions" / "node" / ("v" + node_version) / "bin"
        if not (node_bin_dir / "node").is_file():
            raise BuildError(f"nvmのNode実体が見つかりません: {node_bin_dir}")

        env["PATH"] = str(node_bin_dir) + ":" + env["PATH"]
        actual_node: str = (
            self.runner.command([str(node_bin_dir / "node"), "-p", "process.versions.node"], env=env, capture=True)[0]
            .decode("utf-8")
            .strip()
        )
        if actual_node != node_version:
            raise BuildError(f"Node不一致: required={node_version}, actual={actual_node}")

        npm_pin: str | None = None
        package_manager_field: str = str(package.get("packageManager", ""))
        if package_manager_field:
            npm_manager_match = NPM_PACKAGE_MANAGER_PATTERN.fullmatch(package_manager_field)
            if not npm_manager_match:
                raise BuildError(f"この自動化はnpm用です。packageManager={package_manager_field}")
            npm_pin = npm_manager_match.group(1)

        engine_npm: Any = package.get("engines", {}).get("npm")
        if engine_npm and EXACT.fullmatch(str(engine_npm)):
            required_npm: str = validate_exact_version(engine_npm, "engines.npm")
            if npm_pin and npm_pin != required_npm:
                raise BuildError("packageManagerとengines.npmが一致しません")
            npm_pin = required_npm

        npm_actual: str = (
            self.runner.command(["npm", "--version"], env=env, capture=True)[0].decode("utf-8").strip()
        )
        if npm_pin and npm_actual != npm_pin:
            self.runner.command(
                ["npm", "install", "--global", "npm@" + npm_pin],
                env=env,
                label=f"nvm配下のnpmを {npm_pin} へ合わせる",
                timeout=NPM_GLOBAL_UPDATE_TIMEOUT_SECONDS,
            )
            npm_actual = (
                self.runner.command(["npm", "--version"], env=env, capture=True)[0].decode("utf-8").strip()
            )

        cli_pin: str = select_eas_cli_version(eas, self.cfg, self.runner, env)
        self.report["eas_cli_requirement"] = eas.get("cli", {}).get("version")
        self.report.update({"node": node_version, "npm": npm_actual, "eas_cli": cli_pin})
        self.runner.say(f"Node={node_version} / npm={npm_actual} / EAS CLI={cli_pin}")
        return env, ["npx", "--yes", "eas-cli@" + cli_pin]

    node_environment = prepare_node_environment

    def parse_env_file(self, path: Path | str | None, env: dict[str, str]) -> dict[str, str]:
        """シェル展開を使わずにNodeの `util.parseEnv` で `.env` ファイルを安全にパースし、秘密値をマスク登録する。

        :param path: 読み込む `.env` ファイルのパス（`None` または不在時は空辞書を返す）。
        :param env: Node実行用の環境変数辞書。
        :return: パースされた環境変数のキー・値辞書。
        :raises CommandError: コマンド失敗時は CommandError、JSON解析失敗時は ValueError を送出する。
        データ変更: `self.runner.redactor` に秘密情報キーの値をマスク対象として登録する。
        """
        if not path or not Path(path).is_file():
            return {}
        parse_script: str = (
            'const fs=require("node:fs"), u=require("node:util"); '
            'process.stdout.write(JSON.stringify(u.parseEnv(fs.readFileSync(process.argv[1],"utf8"))));'
        )
        out_bytes: bytes = self.runner.command(["node", "-e", parse_script, str(path)], env=env, capture=True)[0]
        parsed_values: dict[str, str] = json.loads(out_bytes)
        self.runner.redactor.add_sensitive_env(parsed_values)
        return parsed_values

    def load_bootstrap_env_values(
        self,
        node_env: dict[str, str],
        project_id: str,
        environment: str,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """`.env.local`（またはキャッシュ）の初期環境変数値と `secrets.env` の秘密設定値を読み込んで返す。

        :param node_env: Node実行用の環境変数辞書。
        :param project_id: EAS `projectId`。
        :param environment: EAS環境名（例: 'production'）。
        :return: `(bootstrap_values, private_values)` の2要素タプル。
        :raises BuildError: `secrets.env` に禁止されたAppleパスワード類が含まれる場合は BuildError を送出する。
        データ変更: 読み込んだ秘密値を `self.runner.redactor` に登録する（ファイル変更はなし）。
        """
        assert self.output_project is not None
        current_env_file: Path = self.output_project / ".env.local"
        cache_env_file: Path = CONFIG_DIR / "env-cache" / (project_id + "-" + environment + ".env")
        source_env_file: Path | None
        if current_env_file.is_file():
            source_env_file = current_env_file
        elif cache_env_file.is_file():
            source_env_file = cache_env_file
        elif not self.local_dir:
            candidates: list[Path] = [
                candidate
                for candidate in self.repo.glob("animemaps-mobile-*/.env.local")
                if parse_version_key(candidate.parent.name)
                and read_static_project_id(candidate.parent) == project_id
            ]
            source_env_file = (
                max(candidates, key=lambda item: parse_version_key(item.parent.name) or (0, 0, 0, 0))
                if candidates
                else None
            )
        else:
            source_env_file = None

        if source_env_file:
            self.runner.say(f"環境変数取得の初期値: {source_env_file}（値は表示しません）")
        bootstrap_values: dict[str, str] = (
            self.parse_env_file(source_env_file, node_env) if source_env_file else {}
        )
        private_values: dict[str, str] = self.parse_env_file(CONFIG_DIR / "secrets.env", node_env)
        # 既存のEASリモート署名情報を再利用するため、Appleパスワード等のローカル保存は禁止する
        banned_keys: list[str] = [key for key in private_values if key in BANNED_SECRET_ENV_KEYS]
        if banned_keys:
            raise BuildError("secrets.env にはAppleパスワード/セッションを設定しません。既存署名情報を再利用してください")
        return bootstrap_values, private_values

    bootstrap_values = load_bootstrap_env_values

    def build_platform_environment(
        self,
        env_layers: EnvLayers,
        profile: dict[str, Any],
        platform: str,
    ) -> dict[str, str]:
        """対象OS（`ios` または `android`）向けに、ベース環境・EAS取得値・プロファイル設定・Firebaseパスを統合した環境変数を構築する。

        :param env_layers: ベース環境・EAS取得値・ローカル秘密値を保持する `EnvLayers`。
        :param profile: 解決済みのビルドプロファイル辞書。
        :param platform: 対象OS（'ios' または 'android'）。
        :return: プラットフォームビルド用の環境変数辞書。
        :raises BuildError: Androidビルド時に `google-services.json` が不在またはパッケージ名不一致の場合は BuildError を送出する。
        データ変更: `self.runner.redactor` に秘密値を登録する（ファイル変更はなし）。
        """
        env: dict[str, str] = dict(env_layers.base_env)
        # dotenvはシェルコードとして実行せず、純粋な辞書データとしてマージする
        for layer in (env_layers.pulled_values, env_layers.private_values, profile.get("env", {})):
            if not isinstance(layer, dict):
                raise BuildError("env設定がオブジェクトではありません")
            env.update({str(key): str(val) for key, val in layer.items() if val is not None})

        # サーバー側やローカルのenv設定で選択済みツールチェーンのPATHが上書きされないように保護する
        env["PATH"] = env_layers.base_env["PATH"]
        for preserved_key in ("HOME", "NVM_DIR"):
            if preserved_key in env_layers.base_env:
                env[preserved_key] = env_layers.base_env[preserved_key]
        env.pop("NODE_OPTIONS", None)
        env.pop("NODE_ENV", None)  # npm ci で devDependencies も確実に導入するため NODE_ENV は除外する
        env.update(
            {
                "CI": "1",
                "EXPO_NO_KEYCHAIN": "1",
                "EXPO_NO_DOTENV": "1",
                "EAS_BUILD_PLATFORM": platform,
                "EAS_BUILD_PROFILE": str(self.cfg["profile"]),
                "ANIMEMAPS_RELEASE_MODE": "production",
                "ANIMEMAPS_RELEASE_CHANNEL": "production",
            }
        )
        firebase_path: Path = expand_user_path(self.cfg["firebase_path"])
        env.pop("GOOGLE_SERVICES_JSON", None)
        if firebase_path.is_file():
            env["GOOGLE_SERVICES_JSON"] = str(firebase_path)
        if platform == "android":
            if not firebase_path.is_file():
                raise BuildError(f"Android用Firebaseファイルがありません: {firebase_path}。EAS Secretはローカル取得できません")
            firebase_content: Any = load_json_file(firebase_path)
            package_names: list[Any] = [
                client.get("client_info", {}).get("android_client_info", {}).get("package_name")
                for client in (firebase_content.get("client", []) if isinstance(firebase_content, dict) else [])
            ]
            if self.cfg["expected_bundle_id"] not in package_names:
                raise BuildError("google-services.json のpackage名がAnimeMapsと一致しません")
        self.runner.redactor.add_sensitive_env(env)
        return env

    def select_xcode(self, env: dict[str, str]) -> dict[str, str]:
        """このビルド実行のみで使用するXcode（インストール済み最新版または26.6系）を選択し、`DEVELOPER_DIR` を設定した環境変数を返す。

        システム全体の `xcode-select` 設定は変更せず、自動インストールやダウングレードも行わない。

        :param env: ベースとなる環境変数辞書。
        :return: `DEVELOPER_DIR` を設定した新しい環境変数辞書。
        :raises BuildError: 指定条件に合うXcodeが見つからない場合は BuildError を送出する。
        データ変更: `self.report["xcode"]` を更新してレポートファイルへ保存する。
        """
        raw_choice: Any = getattr(self.args, "xcode", None) or self.cfg.get("xcode_choice", "26.6")
        choice: str = str(raw_choice or "26.6").strip().lower()
        if choice not in ("latest", "26.6"):
            raise BuildError("Xcode選択は latest または 26.6 を指定してください")

        configured_path: str = str(self.cfg.get("xcode_app_path", "auto") or "auto").strip()
        candidates: list[tuple[Path, str]] = []
        seen_paths: set[str] = set()
        checked_results: list[str] = []

        def _add_candidate(raw_value: Path | str, source_name: str) -> None:
            """Xcode.appまたはDeveloperディレクトリのパスを正規化し、未登録であれば検査候補リストへ追加する。

            :param raw_value: Xcode.app または Contents/Developer のパス。
            :param source_name: 候補の取得元ラベル（'config', 'xcode-select', 'Applications'）。
            :return: なし。
            データ変更: 外側の `seen_paths` および `candidates` リストへ要素を追加する。
            """
            if not raw_value:
                return
            candidate_path = Path(os.path.expanduser(str(raw_value)))
            if candidate_path.suffix == ".app":
                candidate_path = candidate_path / "Contents" / "Developer"
            candidate_path = Path(os.path.abspath(str(candidate_path)))
            path_key = str(candidate_path)
            if path_key not in seen_paths:
                seen_paths.add(path_key)
                candidates.append((candidate_path, source_name))

        if configured_path != "auto":
            _add_candidate(configured_path, "config")
        else:
            try:
                xcode_select_out: bytes = self.runner.command(
                    ["/usr/bin/xcode-select", "-p"],
                    env=env,
                    capture=True,
                    label="現在のXcode選択を確認",
                    timeout=SHORT_COMMAND_TIMEOUT_SECONDS,
                )[0]
                _add_candidate(xcode_select_out.decode("utf-8", errors="replace").strip(), "xcode-select")
            except BuildError:
                checked_results.append("xcode-select: unavailable")
            applications_dir = Path("/Applications")
            if applications_dir.is_dir():
                for app_bundle in sorted(applications_dir.glob("Xcode*.app")):
                    _add_candidate(app_bundle, "Applications")

        available_xcodes: list[tuple[tuple[int, ...], int, Path, str]] = []
        for developer_dir, source_name in candidates:
            if not developer_dir.is_dir():
                checked_results.append(f"{developer_dir}: not_found")
                continue
            probe_env: dict[str, str] = dict(env, DEVELOPER_DIR=str(developer_dir))
            try:
                version_raw: bytes = self.runner.command(
                    ["/usr/bin/xcodebuild", "-version"],
                    env=probe_env,
                    capture=True,
                    label=f"Xcode候補を確認: {developer_dir}",
                    timeout=XCODE_CHECK_TIMEOUT_SECONDS,
                )[0]
            except BuildError:
                checked_results.append(f"{developer_dir}: unavailable")
                continue
            version_text: str = version_raw.decode("utf-8", errors="replace")
            version_match = XCODE_VERSION_LINE_PATTERN.search(version_text)
            if not version_match:
                checked_results.append(f"{developer_dir}: version_unknown")
                continue
            version_parts: tuple[int, ...] = tuple(int(part or 0) for part in version_match.groups())
            version_str: str = version_match.group(0).split(None, 1)[1]
            checked_results.append(f"{developer_dir}: Xcode {version_str}")
            priority: int = 1 if source_name == "xcode-select" else 0
            available_xcodes.append((version_parts, priority, developer_dir, version_str))

        if choice == "26.6":
            matching_xcodes = [
                item for item in available_xcodes if item[0][0] == 26 and item[0][1] == 6
            ]
            if not matching_xcodes:
                detail = "; ".join(checked_results[:MAX_XCODE_CHECKED_PREVIEW]) if checked_results else "候補なし"
                raise BuildError(
                    "Xcode 26.6 が見つかりません。自動更新・自動ダウングレードは行いません。"
                    f" / 確認結果: {detail}"
                )
            # 26.6系の中で最も高いパッチ版を選択し、同値なら現在のxcode-selectを優先する
            matching_xcodes.sort(key=lambda item: (item[0], item[1]), reverse=True)
        else:
            if not available_xcodes:
                detail = "; ".join(checked_results[:MAX_XCODE_CHECKED_PREVIEW]) if checked_results else "候補なし"
                raise BuildError(
                    "利用可能なXcodeが見つかりません。自動インストール・自動更新は行いません。"
                    f" / 確認結果: {detail}"
                )
            # latestはMac Studioに導入済みのXcodeの中で最も新しいバージョンを選択する
            available_xcodes.sort(key=lambda item: (item[0], item[1]), reverse=True)
            matching_xcodes = available_xcodes

        _, _, selected_developer_dir, selected_version = matching_xcodes[0]
        selected_env: dict[str, str] = dict(env, DEVELOPER_DIR=str(selected_developer_dir))
        self.report["xcode"] = {
            "choice": choice,
            "version": selected_version,
            "developer_dir": str(selected_developer_dir),
        }
        self.save_report_state()
        mode_label: str = "インストール済み最新版" if choice == "latest" else "26.6固定"
        self.runner.say(f"Xcode選択: {selected_version}（{mode_label}） / DEVELOPER_DIR={selected_developer_dir}")
        return selected_env

    def configure_platform_toolchain(self, env: dict[str, str], platform: str) -> dict[str, str]:
        """対象OSに応じてiOS（Xcode・pod・fastlane）またはAndroid（Java・Android SDK）のツールチェーンを検証・設定する。

        :param env: プラットフォーム別の環境変数辞書。
        :param platform: 対象OS（'ios' または 'android'）。
        :return: ツールチェーン設定反映後の環境変数辞書。
        :raises BuildError: 必須ツール・SDK・ライセンス確認に失敗した場合は BuildError を送出する。
        データ変更: `self.report`（iOS時のXcode情報）およびログを更新する。
        """
        if platform == "ios":
            ios_env: dict[str, str] = self.select_xcode(env)
            self.runner.command(
                ["/usr/bin/xcodebuild", "-version"],
                env=ios_env,
                label="Xcode選択確認",
                timeout=XCODE_CHECK_TIMEOUT_SECONDS,
            )
            # ライセンス未同意の場合は勝手に承認せずエラーで停止する
            self.runner.command(
                ["/usr/bin/xcodebuild", "-checkFirstLaunchStatus"],
                env=ios_env,
                label="Xcode初期設定・ライセンス確認",
                timeout=XCODE_CHECK_TIMEOUT_SECONDS,
            )
            for required_tool in ("pod", "fastlane"):
                if not shutil.which(required_tool, path=ios_env["PATH"]):
                    raise BuildError(f"{required_tool} がPATHにありません。Mac Studioの既存ビルド環境を確認してください")
            return ios_env

        java_out: bytes = self.runner.command(
            ["/usr/libexec/java_home", "-v", str(self.cfg["java_major"])],
            env=env,
            capture=True,
            label="Java確認",
            timeout=SHORT_COMMAND_TIMEOUT_SECONDS,
        )[0]
        java_home: str = java_out.decode("utf-8").strip()
        if not Path(java_home, "bin", "java").is_file():
            raise BuildError("Javaの場所を確認できません")
        android_sdk_dir: Path = expand_user_path("~/Library/Android/sdk")
        api_level: str = str(self.cfg["android_api_level"])
        if not (android_sdk_dir / "platforms" / ("android-" + api_level)).is_dir():
            raise BuildError(f"Android SDK API {api_level} がありません: {android_sdk_dir}")
        build_tools_dir: Path = android_sdk_dir / "build-tools"
        if not build_tools_dir.is_dir() or not list(build_tools_dir.iterdir()):
            raise BuildError("Android SDK Build-Toolsがありません")

        android_env: dict[str, str] = dict(env)
        android_env.update(
            {
                "JAVA_HOME": java_home,
                "ANDROID_HOME": str(android_sdk_dir),
                "ANDROID_SDK_ROOT": str(android_sdk_dir),
            }
        )
        android_env["PATH"] = ":".join(
            [
                java_home + "/bin",
                str(android_sdk_dir / "platform-tools"),
                str(android_sdk_dir / "cmdline-tools/latest/bin"),
                android_env["PATH"],
            ]
        )
        self.runner.command(
            ["java", "-version"],
            env=android_env,
            label="Java Runtime確認",
            timeout=SHORT_COMMAND_TIMEOUT_SECONDS,
        )
        return android_env

    toolchain = configure_platform_toolchain

    def read_expo_config(self, project: Path | str, env: dict[str, str]) -> dict[str, Any]:
        """`expo config --json` を実行してプロジェクトのExpo設定を評価し、辞書として返す。

        :param project: 評価対象のプロジェクトパス。
        :param env: 評価時に渡す環境変数辞書。
        :return: 評価されたExpo設定辞書。
        :raises BuildError: コマンド失敗時は CommandError、JSON形式不正時は BuildError を送出する。
        データ変更: なし。
        """
        out_bytes: bytes = self.runner.command(
            ["node", "node_modules/expo/bin/cli", "config", "--json"],
            cwd=project,
            env=env,
            capture=True,
            label="production Expo設定を評価",
            timeout=EXPO_CONFIG_TIMEOUT_SECONDS,
        )[0]
        try:
            config_data: Any = json.loads(out_bytes)
        except ValueError as exc:
            raise BuildError("Expo設定がJSONではありません。設定本体は秘密情報を含み得るため出力していません") from exc
        if not isinstance(config_data, dict):
            raise BuildError("Expo設定はJSONオブジェクトである必要があります")
        return config_data

    def validate_config_identity(self, data: dict[str, Any], expected_id: str) -> None:
        """評価済みExpo設定の `projectId`・iOS `bundleIdentifier`・Android `package` が期待値と一致するか検証する。

        :param data: 評価済みのExpo設定辞書。
        :param expected_id: 期待される EAS `projectId`。
        :raises BuildError: いずれかの識別子が一致しない場合は BuildError を送出する。
        データ変更: なし。
        """
        actual_id: Any = data.get("extra", {}).get("eas", {}).get("projectId")
        if actual_id != expected_id:
            raise BuildError("EAS projectIdが変化しています。補正・自動再リンクしません")
        if data.get("ios", {}).get("bundleIdentifier") != self.cfg["expected_bundle_id"]:
            raise BuildError("iOS bundleIdentifierが想定と違います")
        if data.get("android", {}).get("package") != self.cfg["expected_bundle_id"]:
            raise BuildError("Android packageが想定と違います")

    def validate_evaluated_expo_config(
        self,
        data: dict[str, Any],
        env: dict[str, str],
        expected_id: str,
    ) -> dict[str, Any]:
        """評価済みExpo設定のアプリ識別子・Associated Domains・iOS Motion用途説明を検証して返す。

        :param data: 評価済みのExpo設定辞書。
        :param env: ビルド環境変数辞書（`EAS_BUILD_PLATFORM` の判定に使用）。
        :param expected_id: 期待される EAS `projectId`。
        :return: 検証済みのExpo設定辞書 `data`。
        :raises BuildError: 設定が期待値と異なる場合やiOSでMotion用途説明が欠落している場合は BuildError を送出する。
        データ変更: なし（ログ出力のみ）。
        """
        actual_id: Any = data.get("extra", {}).get("eas", {}).get("projectId")
        if actual_id != expected_id:
            raise BuildError(f"EAS projectIdが変化しています: {actual_id}。自動再リンクしません")
        ios_config: dict[str, Any] = data.get("ios", {})
        associated_domains: Any = ios_config.get("associatedDomains", [])
        if associated_domains != self.cfg["expected_associated_domains"]:
            raise BuildError(
                f"associatedDomains が想定と一致しません: {associated_domains!r}。元ソースを修正してください。自動で検査は弱めません"
            )
        if ios_config.get("bundleIdentifier") != self.cfg["expected_bundle_id"]:
            raise BuildError("iOS bundleIdentifierが想定と違います")
        if data.get("android", {}).get("package") != self.cfg["expected_bundle_id"]:
            raise BuildError("Android packageが想定と違います")

        if env.get("EAS_BUILD_PLATFORM") == "ios" and self.cfg["require_motion_description"]:
            motion_text: Any = ios_config.get("infoPlist", {}).get("NSMotionUsageDescription")
            for plugin in data.get("plugins", []):
                if isinstance(plugin, list) and len(plugin) > 1 and plugin[0] == "expo-location":
                    motion_option: Any = plugin[1].get("motionUsagePermission")
                    if motion_option is False:
                        raise BuildError(
                            "motionUsagePermission:false です。元ソースを修正するか、用途説明を確認して --fix-motion を付けて再実行してください。検査は無効化しません"
                        )
                    if isinstance(motion_option, str) and motion_option.strip():
                        motion_text = motion_option
            if not isinstance(motion_text, str) or not motion_text.strip():
                raise BuildError("Motion用途説明をExpo設定から確認できません。自動で説明文を作らず停止します")

        self.runner.say("Associated Domains: " + repr(associated_domains))
        return data

    def expo_config(
        self,
        project: Path | str,
        env: dict[str, str],
        expected_id: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """プロジェクトのExpo設定を評価（`data` 未指定時）し、本番要件を満たしているか検証して返す。

        :param project: プロジェクトディレクトリのパス。
        :param env: 評価時の環境変数辞書。
        :param expected_id: 期待される EAS `projectId`。
        :param data: 事前評価済みの設定辞書（省略時は `read_expo_config` で取得する）。
        :return: 検証済みのExpo設定辞書。
        :raises BuildError: 検証失敗時は BuildError を送出する。
        データ変更: なし。
        """
        evaluated_data: dict[str, Any] = data if data is not None else self.read_expo_config(project, env)
        return self.validate_evaluated_expo_config(evaluated_data, env, expected_id)

    def validate_artifact(self, path: Path, platform: str, env: dict[str, str]) -> dict[str, Any]:
        """生成された `.ipa` または `.aab` のZIP整合性・内部メタデータ・必須エントリを検証し、成果物情報を返す。

        :param path: 検証対象の成果物ファイルパス。
        :param platform: 対象OS（'ios' または 'android'）。
        :param env: `bundletool` 検索・実行用の環境変数辞書。
        :return: ファイルサイズ・SHA256・バージョン情報を含む辞書。
        :raises BuildError: ファイル不在・CRC破損・Bundle ID不一致・Motion説明欠落・AAB構造不正時は BuildError を送出する。
        データ変更: なし（ログ出力のみ）。
        """
        if not path.is_file() or path.stat().st_size == 0:
            raise BuildError("EASが成功終了しましたが成果物がありません")
        artifact_info: dict[str, Any] = {
            "file": str(path),
            "bytes": path.stat().st_size,
            "sha256": calculate_file_sha256(path),
        }
        try:
            with zipfile.ZipFile(path) as archive_zip:
                corrupted_member: str | None = archive_zip.testzip()
                if corrupted_member:
                    raise BuildError("成果物ZIPのCRCが一致しません")
                if platform == "ios":
                    plist_names: list[str] = [
                        member
                        for member in archive_zip.namelist()
                        if IPA_INFO_PLIST_ENTRY_PATTERN.fullmatch(member)
                    ]
                    if len(plist_names) != 1:
                        raise BuildError("IPA内のメインInfo.plistを特定できません")
                    info_plist: dict[str, Any] = plistlib.loads(archive_zip.read(plist_names[0]))
                    if info_plist.get("CFBundleIdentifier") != self.cfg["expected_bundle_id"]:
                        raise BuildError("IPA内のbundleIdentifierが一致しません")
                    motion_description: Any = info_plist.get("NSMotionUsageDescription")
                    if self.cfg["require_motion_description"] and (
                        not isinstance(motion_description, str) or not motion_description.strip()
                    ):
                        raise BuildError("完成IPAにNSMotionUsageDescriptionがありません。アップロードしないでください")
                    artifact_info.update(
                        {
                            "app_version": info_plist.get("CFBundleShortVersionString"),
                            "build_number": info_plist.get("CFBundleVersion"),
                            "motion_description_present": bool(motion_description),
                        }
                    )
                    self.runner.say(
                        f"IPA確認OK: version={artifact_info['app_version']}, "
                        f"build={artifact_info['build_number']}, Motion説明あり={bool(motion_description)}"
                    )
                else:
                    archive_members: list[str] = archive_zip.namelist()
                    if any(required_entry not in archive_members for required_entry in REQUIRED_AAB_ENTRIES):
                        raise BuildError("AABの標準構造を確認できません")
                    artifact_info["version_code"] = None
                    artifact_info["version_code_verified"] = False

            bundletool_bin: str | None = shutil.which("bundletool", path=env["PATH"])
            if platform == "android" and bundletool_bin:
                version_code_out: bytes = self.runner.command(
                    [
                        bundletool_bin,
                        "dump",
                        "manifest",
                        "--bundle=" + str(path),
                        "--xpath=/manifest/@android:versionCode",
                    ],
                    env=env,
                    capture=True,
                    timeout=BUNDLETOOL_TIMEOUT_SECONDS,
                )[0]
                version_code_str: str = version_code_out.decode("utf-8").strip()
                if version_code_str.isdigit():
                    artifact_info.update(
                        {"version_code": int(version_code_str), "version_code_verified": True}
                    )
            if platform == "android":
                version_code_label: str = (
                    str(artifact_info["version_code"])
                    if artifact_info["version_code_verified"]
                    else "未検査（bundletool未導入または取得不可）。Play Consoleで確認してください"
                )
                self.runner.say("AAB構造・CRC確認OK。versionCode: " + version_code_label)
        except (zipfile.BadZipFile, plistlib.InvalidFileException) as exc:
            raise BuildError(f"成果物を解析できません: {exc}") from exc
        return artifact_info

    def pull_eas_environment(
        self,
        probe_dir: Path,
        node_env: dict[str, str],
        cli_cmd: list[str],
    ) -> EnvLayers:
        """隔離された最小構成ディレクトリを用いてEASリモート環境変数を取得し、CLIフラグ対応を確認して `EnvLayers` を返す。

        :param probe_dir: `app.json` 読み取り元のブートストラップ作業ディレクトリ。
        :param node_env: Node/npm実行用の環境変数辞書。
        :param cli_cmd: EAS CLI起動コマンドリスト。
        :return: ベース環境・EAS取得値・ローカル秘密値をまとめた `EnvLayers`。
        :raises BuildError: 認証失敗・`env:pull` 失敗・必須フラグ未対応時は BuildError を送出する。
        データ変更: 実行ディレクトリ内の `pulled-production.env` および `CONFIG_DIR/env-cache` を更新する。
        """
        project_id: str = str(self.report["eas_project_id"])
        environment_name: str = str(self.report.get("_eas_environment", "production"))
        bootstrap_vals, private_vals = self.load_bootstrap_env_values(
            node_env, project_id, environment_name
        )

        # 依存関係や動的app.configの評価サイクルを避けるため、同じprojectIdを持つ静的最小設定から環境変数を取得する
        auth_dir: Path = self.runner.directory / "env-reader"
        ensure_private_directory(auth_dir)
        original_app_raw: Any = load_json_file(probe_dir / "app.json")
        original_app: dict[str, Any] = (
            original_app_raw.get("expo", original_app_raw)
            if isinstance(original_app_raw, dict)
            else {}
        )
        minimal_app: dict[str, Any] = {
            "name": original_app.get("name", "AnimeMaps"),
            "slug": original_app.get("slug", "animemaps"),
            "extra": {"eas": {"projectId": project_id}},
        }
        if original_app.get("owner"):
            minimal_app["owner"] = original_app["owner"]
        write_private_json(auth_dir / "app.json", {"expo": minimal_app})
        write_private_json(
            auth_dir / "package.json",
            {"name": "animemaps-env-reader", "version": "1.0.0", "private": True},
        )

        auth_env: dict[str, str] = dict(node_env)
        auth_env.update(private_vals)
        auth_env["PATH"] = node_env["PATH"]
        auth_env.update({"CI": "1", "EXPO_NO_KEYCHAIN": "1", "EXPO_NO_DOTENV": "1"})
        if self.local_dir:
            auth_env.update({"EAS_NO_VCS": "1", "EAS_PROJECT_ROOT": str(auth_dir)})

        self.runner.command(
            cli_cmd + ["whoami"],
            cwd=auth_dir,
            env=auth_env,
            label="Expoログイン確認",
            timeout=EAS_AUTH_TIMEOUT_SECONDS,
        )
        self.runner.command(
            cli_cmd + ["project:info"],
            cwd=auth_dir,
            env=auth_env,
            label="EASプロジェクト権限確認",
            timeout=EAS_AUTH_TIMEOUT_SECONDS,
        )
        pulled_env_path: Path = self.runner.directory / "pulled-production.env"
        self.runner.command(
            cli_cmd
            + [
                "env:pull",
                "--environment",
                environment_name,
                "--path",
                str(pulled_env_path),
                "--non-interactive",
            ],
            cwd=auth_dir,
            env=auth_env,
            label="EAS production環境変数を取得",
            timeout=EAS_AUTH_TIMEOUT_SECONDS,
        )
        if not pulled_env_path.is_file():
            raise BuildError("env:pullは終了しましたが環境ファイルがありません")
        os.chmod(pulled_env_path, PRIVATE_FILE_MODE)

        pulled_values: dict[str, str] = self.parse_env_file(pulled_env_path, node_env)
        secret_names: list[str] = PULLED_SECRET_COMMENT_PATTERN.findall(
            pulled_env_path.read_text(encoding="utf-8")
        )
        # サーバーから取得できないSecret型の変数に限ってのみ、既存の .env.local 初期値を補完する
        local_secrets: dict[str, str] = {
            key: bootstrap_vals[key] for key in secret_names if key in bootstrap_vals
        }
        merged_private: dict[str, str] = {**local_secrets, **private_vals}
        ensure_private_directory(CONFIG_DIR / "env-cache")
        write_private_bytes(
            CONFIG_DIR / "env-cache" / (project_id + "-" + environment_name + ".env"),
            pulled_env_path.read_bytes(),
        )

        help_output: str = self.runner.command(
            cli_cmd + ["build", "--help"],
            cwd=auth_dir,
            env=auth_env,
            capture=True,
            timeout=EAS_AUTH_TIMEOUT_SECONDS,
        )[0].decode("utf-8")
        for required_flag in REQUIRED_EAS_BUILD_FLAGS:
            if required_flag not in help_output:
                raise BuildError(f"このEAS CLIで{required_flag}を確認できません。対話ビルドに切り替えず停止します")

        return EnvLayers(
            base_env=node_env,
            pulled_values=pulled_values,
            private_values=merged_private,
        )

    def copy_android_aab_to_export_dir(self, destination_path: Path) -> None:
        """検証済みのAndroid `.aab` 成果物を `~/aab build file` ディレクトリへコピーする。

        :param destination_path: 保存済みの `.aab` ファイルパス。
        データ変更: `~/aab build file/<ファイル名>` に成果物のコピーを作成する（失敗時はログに記録しビルドは継続する）。
        """
        try:
            AAB_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            exported_path: Path = AAB_EXPORT_DIR / destination_path.name
            shutil.copyfile(destination_path, exported_path)
            self.runner.say(f"Android成果物を保存しました: {exported_path}")
        except OSError as exc:
            self.runner.say(f"Android成果物コピーエラー: {exc}")

    def execute(self) -> None:
        """ソース準備・事前検査（preflight）・EASローカルビルド・成果物検証・保存の一連のパイプラインを実行する。

        :raises BuildError: 各工程の検証失敗やコマンドエラー時は BuildError/CommandError、中断時は Cancelled を送出する。
        データ変更: 隔離worktreeでのビルドを行い、完成した成果物（`.ipa`/`.aab`）と `.sha256`・レポートを保存する。
        """
        if sys.platform != "darwin":
            raise BuildError("この実行スクリプトはmacOSのMac Studio用です")
        if self.local_dir:
            self.update_progress("local_snapshot")
            self.prepare_local()
        else:
            self.update_progress("git_sync")
            self.sync()
            self.select_project()

        assert self.output_project is not None
        self.update_progress("preparing")
        free_space_gib: float = (
            min(
                shutil.disk_usage(self.output_project).free,
                shutil.disk_usage(self.runner.directory).free,
            )
            / BYTES_PER_GIB
        )
        if free_space_gib < float(self.cfg["minimum_free_gib"]):
            raise BuildError(f"空き容量が少ないため停止: {free_space_gib:.1f} GiB")
        self.runner.say(f"空き容量: {free_space_gib:.1f} GiB")

        probe_dir: Path = self.make_worktree("bootstrap")
        package_data: dict[str, Any] = load_json_file(probe_dir / "package.json")
        eas_data: dict[str, Any] = load_json_file(probe_dir / "eas.json")
        project_id: str | None = read_static_project_id(probe_dir)
        expected_project_id: str = str(self.cfg["expected_project_id"])
        if project_id != expected_project_id:
            raise BuildError(f"想定外のEAS projectIdです: {project_id}。config.jsonの設定と正本を確認してください")

        self.report.update({"app_version": package_data.get("version"), "eas_project_id": project_id})
        platforms: list[str] = ["ios", "android"] if self.args.target == "both" else [self.args.target]
        profiles: dict[str, dict[str, Any]] = {
            platform: resolve_build_profile(eas_data, str(self.cfg["profile"]), platform)
            for platform in platforms
        }
        primary_profile: dict[str, Any] = profiles[platforms[0]]

        self.update_progress("node")
        node_env, cli_cmd = self.node_environment(probe_dir, package_data, primary_profile, eas_data)
        environment_name: str = str(primary_profile.get("environment", "production"))
        if not VALID_ENVIRONMENT_NAME_PATTERN.fullmatch(environment_name):
            raise BuildError("EAS environment名が不正です")
        if eas_data.get("cli", {}).get("appVersionSource") != "remote":
            raise BuildError("appVersionSourceがremoteではありません。勝手にversion管理方式を変更しません")

        for platform, platform_profile in profiles.items():
            if platform_profile.get("autoIncrement") not in (True, "versionCode", "buildNumber"):
                raise BuildError(f"{platform}: autoIncrementが有効ではありません。重複番号を避けるため停止します")
            if platform_profile.get("environment", "production") != environment_name:
                raise BuildError("両OSでenvironmentが異なります。別々に実行してください")
            if select_node_version(probe_dir, package_data, platform_profile, self.cfg) != self.report["node"]:
                raise BuildError("両OSでNode版が異なります。別々に実行してください")
            if platform_profile.get("credentialsSource", "remote") != "remote":
                raise BuildError("この自動化はEASに保存済みのremote署名情報を再利用する構成です")

        self.update_progress("environment")
        self.report["_eas_environment"] = environment_name
        env_layers: EnvLayers = self.pull_eas_environment(probe_dir, node_env, cli_cmd)
        self.report.pop("_eas_environment", None)

        prepared_worktrees: dict[str, tuple[Path, dict[str, str]]] = {}
        for index, platform in enumerate(platforms):
            self.update_progress("toolchain", platform, "checking")
            worktree_dir: Path = probe_dir if index == 0 else self.make_worktree(platform)
            platform_env: dict[str, str] = self.build_platform_environment(
                env_layers, profiles[platform], platform
            )
            if self.local_dir:
                platform_env.update({"EAS_NO_VCS": "1", "EAS_PROJECT_ROOT": str(worktree_dir)})
            platform_env = self.toolchain(platform_env, platform)

            self.update_progress("dependencies", platform, "checking")
            self.runner.command(
                ["npm", "ci", "--include=dev"],
                cwd=worktree_dir,
                env=platform_env,
                label=f"{platform}: lockfileどおりに依存関係を用意",
                timeout=NPM_INSTALL_TIMEOUT_SECONDS,
            )
            self.inspect_repair_and_validate(worktree_dir, platform_env, platform, project_id)
            if "eas-build-pre-install" not in package_data.get("scripts", {}):
                raise BuildError("eas-build-pre-install がありません。確認を省略せず停止します")

            self.update_progress("preflight", platform, "checking")
            preflight_env: dict[str, str] = dict(platform_env, EAS_BUILD="true")
            self.runner.command(
                ["npm", "run", "eas-build-pre-install"],
                cwd=worktree_dir,
                env=preflight_env,
                label=f"{platform}: AnimeMaps production preflight",
                timeout=PREFLIGHT_TIMEOUT_SECONDS,
            )
            prepared_worktrees[platform] = (worktree_dir, platform_env)
            self.update_progress("ready", platform, "checks_passed")

        if self.args.action == "check":
            self.report["status"] = "checks_passed"
            self.runner.say("\n事前チェック完了。IPA/AABビルド・version番号更新・Appleログイン・ストア送信は実行していません")
            return

        # すべての対象OSの事前検査が完了してから、ビルド番号を消費する本ビルドへ進む
        for platform in platforms:
            worktree_dir, platform_env = prepared_worktrees[platform]
            build_env: dict[str, str] = dict(platform_env)
            if platform == "android":
                # 停止時にプロセスを確実に回収できるよう、共有の常駐Gradleデーモンを使用しない
                build_env["GRADLE_OPTS"] = (
                    build_env.get("GRADLE_OPTS", "") + " -Dorg.gradle.daemon=false"
                ).strip()
            self.update_progress("build", platform, "building")
            if platform == "android" and profiles[platform].get("buildType", "app-bundle") != "app-bundle":
                raise BuildError("production Androidがapp-bundleではありません。APKへの変更を勝手に行いません")

            extension: str = ".ipa" if platform == "ios" else ".aab"
            temp_artifact_path: Path = self.runner.directory / ("result-" + platform + extension)
            self.runner.command(
                cli_cmd
                + [
                    "build",
                    "--platform",
                    platform,
                    "--profile",
                    str(self.cfg["profile"]),
                    "--local",
                    "--non-interactive",
                    "--freeze-credentials",
                    "--output",
                    str(temp_artifact_path),
                ],
                cwd=worktree_dir,
                env=build_env,
                label=f"{platform}: 署名情報を再利用してローカルビルド",
                timeout=int(self.cfg["command_timeout_seconds"]),
            )
            self.update_progress("validate", platform, "validating")
            validated_info: dict[str, Any] = self.validate_artifact(
                temp_artifact_path, platform, build_env
            )
            self.update_progress("save", platform, "saving")

            version_stem: str = re.sub(
                r"[^A-Za-z0-9._-]", "_", str(package_data.get("version", "unknown"))
            )
            local_patch_mark: str = "-local" if self.patch else ""
            source_id: str = (
                ("snapshot-" + self.local_manifest["sha256"][:COMMIT_SHORT_HASH_LENGTH])
                if (self.local_dir and self.local_manifest)
                else (self.commit or "")[:COMMIT_SHORT_HASH_LENGTH]
            )
            configfix_mark: str = (
                "-configfix" if self.report["source_adjustments"].get(platform) else ""
            )
            artifact_filename: str = (
                f"AnimeMaps-{version_stem}-{platform}-{source_id}"
                f"{local_patch_mark}{configfix_mark}-{self.runner.directory.name}{extension}"
            )
            destination_path: Path = self.output_project / artifact_filename

            # 排他的新規作成（"xb"）により、万一ファイル名が衝突しても既存成果物を上書きしない
            with open(temp_artifact_path, "rb") as src_file, open(destination_path, "xb") as dest_file:
                try:
                    shutil.copyfileobj(src_file, dest_file, length=COPY_BUFFER_BYTES)
                    dest_file.flush()
                    os.fsync(dest_file.fileno())
                except BaseException:
                    destination_path.unlink(missing_ok=True)
                    raise

            validated_info["file"] = str(destination_path)
            checksum_line: bytes = f"{validated_info['sha256']}  {destination_path.name}\n".encode("utf-8")
            write_private_bytes(str(destination_path) + ".sha256", checksum_line)
            temp_artifact_path.unlink()

            self.report["platforms"][platform] = {
                "status": "succeeded",
                "phase": "done",
                **validated_info,
            }
            self.report["active_platform"] = None
            self.save_report_state()
            self.runner.say(f"保存先: {destination_path}")

            if platform == "android":
                self.copy_android_aab_to_export_dir(destination_path)
            if platform == "ios":
                self.open_transporter(destination_path)
                self.offer_transporter()

        self.runner.check_cancelled()
        self.report["status"] = "succeeded"
        self.runner.say("\n指定されたビルドが完了しました。ストアへは送信していません")

    def open_transporter(self, ipa_path: Path | str) -> None:
        """完成した `.ipa` ファイルを指定して Transporter.app を起動する。

        :param ipa_path: 起動時に渡す `.ipa` ファイルパス。
        :raises Cancelled: キャンセル時は Cancelled を送出する（Transporter起動失敗時はログ出力のみでビルドは継続する）。
        データ変更: 既存のTransporterプロセスがあれば再起動し、ログを記録する。
        """
        self.runner.check_cancelled()
        try:
            resolved_ipa_str: str = str(Path(ipa_path).resolve())
            self.runner.say(
                f"\n[Transporter] Transporterを起動し、IPAの自動デリバリを開始します: {Path(resolved_ipa_str).name}"
            )
            # 既にTransporterが開いている場合はモーダル干渉を避けるため一度終了してから起動する
            # killallの終了コード1は「起動中のプロセス0件」を表す正常状態
            try:
                kill_result = subprocess.run(
                    ["/usr/bin/killall", "Transporter"],
                    capture_output=True,
                    timeout=PROCESS_KILL_TIMEOUT_SECONDS,
                    check=False,
                )
                if kill_result.returncode == 0:
                    time.sleep(TRANSPORTER_RESTART_DELAY_SECONDS)
            except (OSError, subprocess.SubprocessError) as kill_exc:
                self.runner.say(f"[Transporter] 既存プロセスの再起動確認をスキップしました: {kill_exc}")

            open_cmd: list[str] = [
                "/usr/bin/open",
                "-a",
                str(TRANSPORTER_APP_PATH),
                resolved_ipa_str,
            ]
            open_result = subprocess.run(
                open_cmd,
                capture_output=True,
                timeout=TRANSPORTER_OPEN_TIMEOUT_SECONDS,
                check=False,
            )
            if open_result.returncode == 0:
                self.runner.say("[Transporter] Transporterを起動し、自動デリバリ（検証＆送信）を開始しました")
            else:
                stderr_text: str = open_result.stderr.decode("utf-8", errors="replace").strip()
                self.runner.say(f"[Transporter] 開けませんでした (code {open_result.returncode}): {stderr_text}")
        except (OSError, subprocess.SubprocessError) as exc:
            self.runner.say(f"[Transporter] 起動エラー: {exc}")

    def offer_transporter(self) -> None:
        """Transporter連携が有効な場合に、検査済みIPAをTransporter監視キューへ登録する。

        :raises Cancelled: キャンセル時は Cancelled を送出する（連携開始エラー時はレポートとログに記録しビルド自体は継続する）。
        データ変更: `self.report["transporter"]` およびレポートファイルを更新する。
        """
        self.runner.check_cancelled()
        if getattr(self.args, "no_transporter", False) or not transporter.enabled(CONFIG_DIR):
            return
        try:
            result: dict[str, Any] = transporter.enqueue(
                self.runner.directory, STATE_DIR, self.cfg["expected_bundle_id"]
            )
            self.report["transporter"] = result
            self.save_report_state()
            self.runner.say(
                "[Transporter] 検査済みIPAの追加・準備確認を開始します（Mac Studio側）。"
                "送信ボタンは押しません。確認: ~/bin/animemaps-build transporter-status"
            )
        except (
            transporter.TransporterError,
            OSError,
            ValueError,
            zipfile.BadZipFile,
            plistlib.InvalidFileException,
            subprocess.SubprocessError,
        ) as exc:
            self.report["transporter"] = {"status": "unavailable"}
            self.save_report_state()
            self.runner.say("[Transporter] 連携を開始できませんでした。IPAは保存済みで、ビルドは継続します: " + str(exc))

    def cleanup(self) -> None:
        """このビルド実行で作成した一時Git worktreeおよびローカルスナップショット複製を削除し、終了時刻を保存する。

        データ変更: 実行ディレクトリ配下の `source-*` 作業ディレクトリを削除し、レポートの `finished_at` を保存する。
        """
        self.update_progress("cleanup")
        for worktree_path in reversed(self.worktrees):
            # この実行ディレクトリ配下に作成した `source-*` のみを削除対象とする
            if worktree_path.parent != self.runner.directory or not worktree_path.name.startswith("source-"):
                continue
            try:
                self.git("worktree", "remove", "--force", str(worktree_path))
            except BuildError:
                self.runner.say(f"一時worktreeを自動削除できませんでした: {worktree_path}")

        for snapshot_path in reversed(self.local_copies):
            is_owned_snapshot: bool = (
                snapshot_path.parent == self.runner.directory
                and snapshot_path.name.startswith("source-")
                and snapshot_path != self.output_project
            )
            if is_owned_snapshot:
                if snapshot_path.is_symlink():
                    snapshot_path.unlink()
                elif snapshot_path.is_dir():
                    shutil.rmtree(snapshot_path)

        self.report["finished_at"] = format_current_timestamp()
        self.save_report_state()


def load_build_config() -> dict[str, Any]:
    """`DEFAULTS` に `CONFIG_PATH`（`config.json`）の設定値を上書きマージして返す。

    :return: ビルド設定辞書。
    :raises BuildError: `config.json` が存在するが壊れている場合は BuildError を送出する。
    データ変更: なし。
    """
    merged_config: dict[str, Any] = dict(DEFAULTS)
    if CONFIG_PATH.is_file():
        loaded_data: Any = load_json_file(CONFIG_PATH)
        if isinstance(loaded_data, dict):
            merged_config.update(loaded_data)
    return merged_config


config = load_build_config


def print_build_status() -> None:
    """現在実行中または直近のビルド実行の状態・対象・成果物・ログパスを標準出力へ表示する。

    データ変更: なし（標準出力への表示のみ）。
    """
    latest_path: Path = STATE_DIR / "latest.json"
    try:
        directory: Path | None = build_control.choose_run(STATE_DIR)
    except build_control.ControlError:
        directory = None
    if directory is None:
        latest_data: dict[str, Any] = (
            build_control.read(latest_path) or build_control.read(STATE_DIR / "latest-start.json")
        )
        if not latest_data.get("run_id"):
            print("まだ実行履歴がありません")
            return
        directory = build_control.directory_for(STATE_DIR, latest_data["run_id"])

    report_data: dict[str, Any] = build_control.read(directory / "report.json")
    launch_data: dict[str, Any] = build_control.read(directory / "launch.json")
    completion_data: dict[str, Any] = build_control.read(directory / "completion.json")
    is_stopping: bool = bool(build_control.requested(directory)) and not completion_data

    print("実行ID:", directory.name)
    display_status: str = (
        "stopping（停止処理中）"
        if is_stopping
        else str(completion_data.get("status", report_data.get("status", "starting")))
    )
    print("状態:", display_status)
    print("対象:", report_data.get("project", "確認中"))
    print("入力方式:", report_data.get("source_mode", launch_data.get("source_mode", "git")))
    if report_data.get("source_directory"):
        print("ローカルフォルダ:", report_data["source_directory"])
    print("開始:", report_data.get("started_at", launch_data.get("started_at")))
    for platform, details in report_data.get("platforms", {}).items():
        print(platform + ":", details.get("status"))
        if details.get("file"):
            print("  " + str(details["file"]))
    if report_data.get("error"):
        print("停止理由:", report_data["error"])
    print("ログ:", str(directory / "run.log"))
    if (directory / git_diff.TEXT_NAME).is_file():
        print("Git差分:", str(directory / git_diff.TEXT_NAME))
        print("差分窓: ~/bin/animemaps-build diff-window --run-id " + directory.name)
    transport_state: dict[str, Any] = transporter.read(directory / transporter.STATUS)
    if transport_state:
        print("Transporter:", transport_state.get("status"))
        print("  確認: ~/bin/animemaps-build transporter-status --run-id " + directory.name)
    if not completion_data:
        print("停止: ~/bin/animemaps-build stop --run-id " + directory.name)


status = print_build_status


def create_argument_parser() -> argparse.ArgumentParser:
    """`animemaps-build` CLIの全サブコマンドとオプションを定義した `ArgumentParser` を生成して返す。

    :return: 構築済みの `argparse.ArgumentParser`。
    データ変更: なし。
    """
    parser = argparse.ArgumentParser(
        description="AnimeMaps: Git更新・ローカルチェック・iOS/Androidビルド（ストア送信なし）"
    )
    parser.add_argument("--version", action="version", version="AnimeMaps local build " + TOOL_VERSION)
    subparsers = parser.add_subparsers(dest="action", required=True)

    for build_cmd in ("run", "start", "check"):
        subparser = subparsers.add_parser(build_cmd)
        subparser.add_argument("target", nargs="?", choices=("ios", "android", "both"), default="both")
        source_group = subparser.add_mutually_exclusive_group()
        source_group.add_argument("--project", help="Gitリポジトリ内の対象名。例: animemaps-mobile-0.96.2v2")
        source_group.add_argument(
            "--local",
            metavar="FOLDER",
            help="指定フォルダを直接ビルド（Git取得・統合なし）。例: --local .",
        )
        subparser.add_argument(
            "--fix-motion",
            action="store_true",
            help="旧版互換。1.0.6では既知の3項目を標準で検査・補正します",
        )
        subparser.add_argument(
            "--no-auto-fix",
            action="store_true",
            help="既知設定の自動補正を無効にして検査のみ（問題があれば停止）",
        )
        subparser.add_argument(
            "--no-update", action="store_true", help="Git fetch/fast-forwardを省略して現状を使用"
        )
        subparser.add_argument(
            "--no-diff-window",
            action="store_true",
            help="Git更新差分の別Terminal自動表示を省略（レポートは保存）",
        )
        subparser.add_argument(
            "--no-transporter", action="store_true", help="今回のビルドではTransporter連携を省略"
        )
        subparser.add_argument(
            "--xcode",
            choices=("latest", "26.6"),
            help="この実行だけXcodeを選択。latest=インストール済み最新版、26.6=26.6固定",
        )
        subparser.add_argument("--run-id", help=argparse.SUPPRESS)
        if build_cmd == "start":
            subparser.add_argument(
                "--no-log-window", action="store_true", help="別Terminalの自動ログ表示を省略"
            )
            subparser.add_argument(
                "--no-summary",
                action="store_true",
                help="元Terminalの自動要約を省略し、開始後すぐプロンプトへ戻る",
            )

    status_parser = subparsers.add_parser("status")
    status_parser.add_argument(
        "--follow", action="store_true", help="元Terminalで、このrunのOS別状況を継続表示"
    )
    status_parser.add_argument("--run-id", help="--followの対象run。省略時は開始時点の最新runを固定")

    log_win_parser = subparsers.add_parser("log-window", help="現在または指定runのログを別Terminalで表示")
    log_win_parser.add_argument("--run-id", help="省略時は最後の実行")

    for diff_action in ("diff", "diff-window"):
        diff_help = (
            "Git更新差分を表示"
            if diff_action == "diff"
            else "Git更新差分を専用の別Terminalで表示"
        )
        diff_parser = subparsers.add_parser(diff_action, help=diff_help)
        diff_parser.add_argument("--run-id", help="指定runの差分。省略時は現在/最後の実行を固定")

    logs_parser = subparsers.add_parser("logs")
    logs_parser.add_argument("--follow", action="store_true")

    stop_parser = subparsers.add_parser(
        "stop",
        help="実行中の自動ビルドを中断。通常停止で止まらない場合も対象runだけを安全照合して自動強制終了",
    )
    stop_parser.add_argument("--run-id", help="指定runだけを停止。省略時は現在の実行を固定")
    stop_parser.add_argument(
        "--force",
        action="store_true",
        help="通常停止の猶予を短縮し、対象runが記録したPID・ユーザー・開始時刻を照合して早めに強制終了",
    )
    stop_parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_STOP_TIMEOUT_SECONDS,
        help="停止確認の上限秒数。既定60、最大600",
    )

    xcode_parser = subparsers.add_parser("xcode", help="iOSビルドで使うXcodeの既定値を表示・変更")
    xcode_parser.add_argument("choice", nargs="?", choices=("status", "latest", "26.6"), default="status")

    for tp_setup_action in (
        "transporter-enable",
        "transporter-disable",
        "transporter-test",
        "transporter-diagnose",
        "transporter-launch",
    ):
        subparsers.add_parser(tp_setup_action, help="Transporter連携／Mac Studio通知を設定・テスト")

    for tp_run_action in (
        "transporter-open",
        "transporter-status",
        "transporter-stop",
        "transporter-check",
    ):
        tp_parser = subparsers.add_parser(
            tp_run_action, help="検査済みIPAのTransporter連携を操作・確認（自動送信なし）"
        )
        tp_parser.add_argument("--run-id", help="対象ビルド実行ID。省略時は現在/最後の対象")
        if tp_run_action == "transporter-open":
            tp_parser.add_argument(
                "--retry-notification",
                action="store_true",
                help="同じIPAの通知成功記録があっても、デリバリ可能状態を再確認して今回だけ再通知",
            )

    return parser


def handle_xcode_action(choice: str) -> int:
    """`xcode` サブコマンドを処理し、Xcode既定選択の表示または更新を行う。

    :param choice: 'status'（現在値表示）、'latest'、または '26.6'。
    :return: 終了コード（`EXIT_CODE_SUCCESS`）。
    :raises BuildError: `config.json` の形式が不正な場合は BuildError を送出する。
    データ変更: `choice` が 'latest' または '26.6' の場合は `CONFIG_PATH` の `xcode_choice` を更新する。
    """
    if choice == "status":
        print("Xcode既定選択:", load_build_config().get("xcode_choice", "26.6"))
        print("latest = Mac Studioにインストール済みのXcodeのうち最新版（自動更新はしません）")
        print("26.6 = Xcode 26.6系に固定")
        return EXIT_CODE_SUCCESS
    existing_config: Any = load_json_file(CONFIG_PATH) if CONFIG_PATH.is_file() else {}
    if not isinstance(existing_config, dict):
        raise BuildError("config.json の形式が不正です")
    existing_config["xcode_choice"] = choice
    write_private_json(CONFIG_PATH, existing_config)
    print("Xcode既定選択を変更しました:", choice)
    return EXIT_CODE_SUCCESS


def handle_transporter_action(args: argparse.Namespace) -> int:
    """`transporter-*` 系サブコマンドを実行し、終了コードを返す。

    :param args: 解析済みのCLI引数オブジェクト。
    :return: 終了コード（0 または 1）。
    :raises BuildError: Transporter操作・設定読み込み・ファイル検証に失敗した場合は BuildError を送出する。
    データ変更: サブコマンドに応じてTransporter設定ファイルや監視プロセス状態を更新する。
    """
    try:
        if args.action == "transporter-launch":
            with (STATE_DIR / "transporter-ui.lock").open("a+") as lock_file:
                try:
                    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise transporter.TransporterError(
                        "Transporter監視中です。終了後に起動テストしてください"
                    ) from exc
                transporter.MacAdapter().ensure_started(progress=lambda msg: print(msg, flush=True))
            print("Transporter起動確認完了。IPA追加・デリバリ・通知は行っていません。")
            return EXIT_CODE_SUCCESS
        if args.action == "transporter-diagnose":
            diagnostic: dict[str, Any] = transporter.MacAdapter().diagnose()
            print(json.dumps(diagnostic, ensure_ascii=False, indent=2))
            print("読み取り診断のみ。設定変更・IPA追加・送信・通知は行っていません。")
            return EXIT_CODE_SUCCESS
        if args.action == "transporter-enable":
            transporter.configure(CONFIG_DIR, True, state_dir=STATE_DIR)
            return EXIT_CODE_SUCCESS
        if args.action == "transporter-disable":
            transporter.configure(CONFIG_DIR, False)
            try:
                transporter.stop(STATE_DIR)
            except transporter.TransporterError as stop_exc:
                print(f"Transporter監視停止時の補足: {stop_exc}", file=sys.stderr)
            return EXIT_CODE_SUCCESS
        if args.action == "transporter-test":
            transporter.MacAdapter().test()
            print("通知要求を送りました。Mac Studio画面で表示を確認してください（デリバリ判定ではありません）")
            return EXIT_CODE_SUCCESS
        if args.action == "transporter-status":
            return int(transporter.status(STATE_DIR, args.run_id))
        if args.action == "transporter-stop":
            return int(transporter.stop(STATE_DIR, args.run_id))

        directory: Path | None = build_control.choose_run(STATE_DIR, args.run_id)
        if directory is None:
            latest_record: dict[str, Any] = transporter.read(STATE_DIR / "latest.json")
            if not latest_record.get("run_id"):
                raise transporter.TransporterError("検査済みIPAの実行履歴がありません")
            directory = build_control.directory_for(STATE_DIR, latest_record["run_id"])
        if args.action == "transporter-check":
            target: dict[str, Any] = transporter.target_from_report(
                directory, load_build_config()["expected_bundle_id"]
            )
            assessment: dict[str, Any] = transporter.assess(
                transporter.MacAdapter().snapshot(),
                target,
                transporter.handoff_provenance(directory, target),
            )
            print("今回のIPA:", target["filename"])
            print("画面判定:", assessment["reason"])
            print("※名前での照合には同じIPAの自動追加履歴が必要です。通知・ファイル追加は行いません。")
            return EXIT_CODE_SUCCESS if assessment["ready"] else EXIT_CODE_ERROR
        if not transporter.enabled(CONFIG_DIR):
            raise transporter.TransporterError("先に transporter-enable で設定・通知テストを実行してください")
        enqueue_result: dict[str, Any] = transporter.enqueue(
            directory,
            STATE_DIR,
            load_build_config()["expected_bundle_id"],
            retry_notification=getattr(args, "retry_notification", False),
        )
        print("Transporter連携:", enqueue_result["status"])
        print("確認: ~/bin/animemaps-build transporter-status --run-id " + directory.name)
        return EXIT_CODE_SUCCESS
    except (
        transporter.TransporterError,
        OSError,
        ValueError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        plistlib.InvalidFileException,
    ) as exc:
        raise BuildError(str(exc)) from exc


def handle_diff_action(action: str, requested_run_id: str | None) -> int:
    """`diff` または `diff-window` サブコマンドを処理し、Git更新差分を標準出力または別Terminalに表示する。

    :param action: 'diff' または 'diff-window'。
    :param requested_run_id: 対象の実行ID（省略時は最新または実行中のID）。
    :return: 終了コード（0 または 1）。
    :raises BuildError: 不正な `run_id` 指定時は BuildError を送出する。
    データ変更: なし。
    """
    try:
        directory: Path | None = build_control.choose_run(STATE_DIR, requested_run_id)
    except build_control.ControlError as exc:
        raise BuildError(str(exc)) from exc
    if directory is None:
        latest_record: dict[str, Any] = (
            build_control.read(STATE_DIR / "latest.json")
            or build_control.read(STATE_DIR / "latest-start.json")
        )
        if not latest_record.get("run_id"):
            print("まだ実行履歴がありません")
            return EXIT_CODE_SUCCESS
        directory = build_control.directory_for(STATE_DIR, latest_record["run_id"])
    if not (directory / git_diff.TEXT_NAME).is_file():
        print("この実行にはGit差分レポートがありません。取得前・取得失敗・--local・--no-updateでは表示できません。")
        return EXIT_CODE_ERROR
    if action == "diff-window":
        return EXIT_CODE_SUCCESS if diff_window.open_window(directory) else EXIT_CODE_ERROR
    return int(diff_window.show(directory))


def handle_status_action(follow: bool, requested_run_id: str | None) -> int:
    """`status` サブコマンドを処理し、現在のビルド状態の単発表示または継続監視（`--follow`）を行う。

    :param follow: `True` の場合は完了まで進捗要約を継続表示する。
    :param requested_run_id: `--follow` 時に対象とする実行ID（省略時は最新）。
    :return: 終了コード。
    :raises BuildError: `--follow` なしで `--run-id` を指定した場合や不正なID形式の場合は BuildError を送出する。
    データ変更: なし。
    """
    if follow:
        latest_path: Path = STATE_DIR / "latest.json"
        if not requested_run_id and not latest_path.is_file():
            print("まだ実行履歴がありません")
            return EXIT_CODE_SUCCESS
        resolved_run_id: str = str(requested_run_id or load_json_file(latest_path)["run_id"])
        if not RUN_ID_PATTERN.fullmatch(resolved_run_id):
            raise BuildError("run-idが不正です")
        return int(build_summary.watch(STATE_DIR / "runs" / resolved_run_id))
    if requested_run_id:
        raise BuildError("--run-id は status --follow と併用してください")
    status()
    return EXIT_CODE_SUCCESS


def handle_logs_action(follow: bool) -> int:
    """`logs` サブコマンドを処理し、最新の実行ログ（`run.log`）の末尾を `tail` で表示する。

    :param follow: `True` の場合は `tail -f` でリアルタイム追従する。
    :return: `tail` コマンドの終了コード（履歴未作成時は 0）。
    :raises BuildError: `latest.json` の読み込みに失敗した場合は BuildError を送出する。
    データ変更: なし。
    """
    latest_path: Path = STATE_DIR / "latest.json"
    if not latest_path.is_file():
        print("まだ実行履歴がありません")
        return EXIT_CODE_SUCCESS
    latest_data: dict[str, Any] = load_json_file(latest_path)
    tail_cmd: list[str] = ["/usr/bin/tail", "-n", str(DEFAULT_LOG_TAIL_LINES)]
    if follow:
        tail_cmd.append("-f")
    tail_cmd.append(str(Path(latest_data["run_dir"]) / "run.log"))
    return int(subprocess.call(tail_cmd))


def start_background_build(args: argparse.Namespace) -> int:
    """`start` サブコマンドを処理し、バックグラウンドでビルドワーカーを起動してログ窓および進捗要約を表示する。

    :param args: 解析済みのCLI引数オブジェクト。
    :return: 終了コード（要約表示時はビルド完了時の終了コード、非表示時は 0）。
    :raises BuildError: macOS以外の環境で実行した場合は BuildError を送出する。
    データ変更: 新しい実行ディレクトリを作成し、バックグラウンドプロセスを起動して `launch.json` と `latest-start.json` を書き込む。
    """
    if sys.platform != "darwin":
        raise BuildError("startはMac Studio上で実行してください")
    new_run_id: str = run_id()
    directory: Path = STATE_DIR / "runs" / new_run_id
    ensure_private_directory(directory)
    build_control.prepare(directory)

    worker_cmd: list[str] = [
        "/usr/bin/caffeinate",
        "-is",
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "run",
        args.target,
        "--run-id",
        new_run_id,
    ]
    if args.project:
        worker_cmd += ["--project", args.project]
    if args.no_update:
        worker_cmd.append("--no-update")
    if args.no_diff_window:
        worker_cmd.append("--no-diff-window")
    if args.no_transporter:
        worker_cmd.append("--no-transporter")
    if args.xcode:
        worker_cmd += ["--xcode", args.xcode]
    if args.local:
        worker_cmd += ["--local", args.local]
    if args.fix_motion:
        worker_cmd.append("--fix-motion")
    if args.no_auto_fix:
        worker_cmd.append("--no-auto-fix")

    with open(directory / "launcher.log", "ab") as launcher_log:
        proc = subprocess.Popen(
            worker_cmd,
            stdin=subprocess.DEVNULL,
            stdout=launcher_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    try:
        # 単体テスト等でPopenのモックが渡された場合はプロセステーブル照会をスキップする
        launch_identity = (
            build_control.process_table().get(proc.pid)
            if isinstance(proc, REAL_POPEN_TYPE)
            else None
        )
    except (OSError, subprocess.TimeoutExpired, build_control.ControlError):
        launch_identity = None

    write_private_json(
        directory / "launch.json",
        {
            "run_id": new_run_id,
            "pid": proc.pid,
            "identity": launch_identity,
            "target": args.target,
            "started_at": format_current_timestamp(),
            "source_mode": "local" if args.local else "git",
            "source_directory": args.local,
        },
    )
    write_private_json(STATE_DIR / "latest-start.json", {"run_id": new_run_id})
    print(f"Mac Studioに開始指示を出しました。run={new_run_id}")
    if args.local:
        print(f"入力方式: ローカルフォルダ（Git更新なし） / 対象: {args.local}")
    else:
        print("入力方式: Git / " + ("更新なし" if args.no_update else "更新取得あり"))
    if not args.local and not args.no_update:
        print("Git更新後に差分を別窓で表示します（自動表示が有効な場合）。再表示: ~/bin/animemaps-build diff-window")
    if args.target in ("ios", "both"):
        print("Xcode:", args.xcode or load_build_config().get("xcode_choice", "26.6"), "（--xcodeで今回だけ変更可）")
    print("状態確認: ~/bin/animemaps-build status")
    print("停止: ~/bin/animemaps-build stop（別Terminal、または要約をControl+Cで閉じて実行）")
    print("開始直後のログ:", directory / "launcher.log")

    current_cfg: dict[str, Any] = load_build_config()
    if not args.no_log_window and current_cfg.get("open_log_window", True):
        try:
            log_window.open_window(directory)
        except (OSError, ValueError, BuildError) as exc:
            print("ログ窓を開けませんでした。ビルド本体は継続します: " + str(exc))
            print("ログ確認: ~/bin/animemaps-build logs --follow")
    if not args.no_summary and current_cfg.get("show_build_summary", True):
        print("このTerminalにはOS別の要約を表示します。Control+Cで要約だけ終了できます。", flush=True)
        return int(build_summary.watch(directory))
    return EXIT_CODE_SUCCESS


def run_build_worker(args: argparse.Namespace) -> int:
    """排他ロック（`build.lock`）を取得してビルドワーカー（`run` または `check`）を同期実行し、完了状態を保存する。

    :param args: 解析済みのCLI引数オブジェクト。
    :return: 終了コード（成功=0、失敗=1、重複起動拒否=2、キャンセル=130）。
    :raises BuildError: `run_id` の形式が不正な場合は BuildError を送出する。
    データ変更: 実行ディレクトリ配下の状態ファイル（`worker.json`, `report.json`, `completion.json`）および成果物を生成・更新する。
    """
    resolved_run_id: str = str(args.run_id or run_id())
    if not RUN_ID_PATTERN.fullmatch(resolved_run_id):
        raise BuildError("run-idが不正です")
    directory: Path = STATE_DIR / "runs" / resolved_run_id
    ensure_private_directory(directory)
    build_control.prepare(directory)
    try:
        worker_identity = build_control.process_table().get(os.getpid())
    except (OSError, subprocess.TimeoutExpired, build_control.ControlError):
        worker_identity = None
    write_private_json(
        directory / "worker.json",
        {"run_id": resolved_run_id, "pid": os.getpid(), "identity": worker_identity},
    )

    lock_file = open(STATE_DIR / "build.lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("別の自動ビルドが実行中です。重複起動を停止しました", file=sys.stderr)
        write_private_json(
            directory / "completion.json",
            {
                "run_id": resolved_run_id,
                "status": "rejected",
                "exit_code": EXIT_CODE_REJECTED_DUPLICATE,
                "finished_at": format_current_timestamp(),
            },
        )
        lock_file.close()
        return EXIT_CODE_REJECTED_DUPLICATE

    write_private_json(STATE_DIR / "active.json", {"run_id": resolved_run_id, "pid": os.getpid()})
    runner = Runner(directory)
    builder = Builder(args, load_build_config(), runner)
    inhibitor: subprocess.Popen[bytes] | None = None
    if sys.platform == "darwin" and Path("/usr/bin/caffeinate").is_file():
        inhibitor = subprocess.Popen(
            ["/usr/bin/caffeinate", "-is", "-w", str(os.getpid())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    signal.signal(signal.SIGTERM, runner.interrupt)
    signal.signal(signal.SIGINT, runner.interrupt)
    exit_code: int = EXIT_CODE_SUCCESS
    try:
        runner.start_control()
        runner.check_cancelled()
        builder.execute()
    except (BuildError, OSError, ValueError) as exc:
        exit_code = EXIT_CODE_CANCELLED if isinstance(exc, Cancelled) else EXIT_CODE_ERROR
        builder.report["status"] = "cancelled" if isinstance(exc, Cancelled) else "failed"
        builder.report["error"] = runner.redactor.apply_redaction(str(exc))
        for details in builder.report["platforms"].values():
            if details.get("status") in ("checking", "building", "validating", "saving"):
                details["status"] = builder.report["status"]
            elif details.get("status") in ("pending", "checks_passed"):
                details["status"] = "skipped"
        runner.say("\n停止: " + str(exc))
        runner.say("検査の無効化・強制リセット・証明書再作成・ストア送信は行っていません")
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        runner.cleaning = True
        try:
            if runner.cancelled:
                runner.say("[停止] 子プロセスを終了し、一時作業領域を整理します")
                runner.stop_children()
            builder.cleanup()
        finally:
            final_status: str = str(builder.report.get("status", "failed"))
            if sys.exc_info()[0] is not None or final_status not in (
                "succeeded",
                "checks_passed",
                "failed",
                "cancelled",
            ):
                final_status = "failed"
            runner.close_control()
            if inhibitor:
                inhibitor.terminate()
                try:
                    inhibitor.wait(timeout=CAFFEINATE_STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    inhibitor.kill()
                    inhibitor.wait(timeout=CAFFEINATE_STOP_TIMEOUT_SECONDS)
            runner.log.close()
            completion_exit_code: int = (
                EXIT_CODE_SUCCESS
                if final_status in ("succeeded", "checks_passed")
                else (exit_code or EXIT_CODE_ERROR)
            )
            write_private_json(
                directory / "completion.json",
                {
                    "run_id": resolved_run_id,
                    "status": final_status,
                    "exit_code": completion_exit_code,
                    "finished_at": format_current_timestamp(),
                },
            )
            lock_file.close()
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    """CLI引数を解析し、指定されたサブコマンドへ処理を振り分けて終了コードを返す。

    :param argv: 解析するコマンドライン引数リスト（省略時は `sys.argv[1:]`）。
    :return: 実行されたサブコマンドの終了コード。
    :raises BuildError: 検証失敗・設定不備・実行エラー時は BuildError を送出する。
    データ変更: `CONFIG_DIR` および `STATE_DIR` を作成（0700）し、各サブコマンドに応じた処理を行う。
    """
    os.umask(PRIVATE_UMASK)
    parser: argparse.ArgumentParser = create_argument_parser()
    args: argparse.Namespace = parser.parse_args(argv)

    if getattr(args, "local", None):
        try:
            args.local = str(
                local_source.validate_source(
                    args.local, (STATE_DIR, CONFIG_DIR, Path(__file__).resolve().parent)
                )
            )
        except local_source.LocalSourceError as exc:
            raise BuildError(str(exc)) from exc

    ensure_private_directory(CONFIG_DIR)
    ensure_private_directory(STATE_DIR)
    ensure_private_directory(STATE_DIR / "runs")

    if args.action == "xcode":
        return handle_xcode_action(str(args.choice))
    if args.action.startswith("transporter-"):
        return handle_transporter_action(args)
    if args.action in ("diff", "diff-window"):
        return handle_diff_action(str(args.action), getattr(args, "run_id", None))
    if args.action == "log-window":
        resolved_run_id: str = str(args.run_id or load_json_file(STATE_DIR / "latest.json")["run_id"])
        if not RUN_ID_PATTERN.fullmatch(resolved_run_id):
            raise BuildError("run-idが不正です")
        return (
            EXIT_CODE_SUCCESS
            if log_window.open_window(STATE_DIR / "runs" / resolved_run_id)
            else EXIT_CODE_ERROR
        )
    if args.action == "status":
        return handle_status_action(bool(args.follow), getattr(args, "run_id", None))
    if args.action == "stop":
        try:
            return int(
                build_control.stop(
                    STATE_DIR, rid=args.run_id, force=args.force, timeout=args.timeout
                )
            )
        except build_control.ControlError as exc:
            raise BuildError(str(exc)) from exc
    if args.action == "logs":
        return handle_logs_action(bool(args.follow))
    if args.action == "start":
        return start_background_build(args)
    return run_build_worker(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (BuildError, OSError, ValueError, build_control.ControlError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_CODE_ERROR)
