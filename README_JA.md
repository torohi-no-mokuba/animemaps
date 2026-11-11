# AnimeMaps Mac Studio 自動ローカルビルド 1.0.17

## Xcodeを「インストール済み最新版」または「26.6固定」から選択

1.0.14の安全なXcode選択を維持しつつ、iOSビルドで使うXcodeを2通りから選べます。
Xcode自体の自動アップデート・自動ダウングレード、macOS全体の`xcode-select`変更は行いません。

既定値を26.6固定にする：

```bash
~/bin/animemaps-build xcode 26.6
```

既定値をMac Studioにインストール済みの最新版にする：

```bash
~/bin/animemaps-build xcode latest
```

現在の既定値：

```bash
~/bin/animemaps-build xcode status
```

その1回だけ選択を変える場合：

```bash
~/bin/animemaps-build start ios --xcode 26.6
```

```bash
~/bin/animemaps-build start ios --xcode latest
```

`both`や`--local`でも同じ`--xcode`を使用できます。`latest`はオンラインの最新版を取得する意味ではなく、**Mac StudioにすでにインストールされているXcodeの中で最も新しいバージョン**です。

---

# 1.0.13 強制停止修正・Transporter連携

起動→画面準備待ちを追加し、デリバリ準備の判定・通知再試行を修正しました。
強制サウンド／音量変更は含めません。Transporterは `TRANSPORTER_USAGE_JA.md`、強制停止は `STOP_USAGE_JA.md`、今回の変更は `CHANGELOG_1.0.13.md` を参照してください。

- 起動テスト: `~/bin/animemaps-build transporter-launch`
- 既存検査済みIPA: `~/bin/animemaps-build transporter-open`
- 状態: `~/bin/animemaps-build transporter-status`
- 通知要求済みでも、手動で準備状態を再確認して再通知: `~/bin/animemaps-build transporter-open --retry-notification`

以下の基本ビルド手順は維持しています。旧版で作られた説明のTransporter通知条件については、上記の現行説明書が優先です。

---

# AnimeMaps Mac Studio 自動ローカルビルド 1.0.10

## 1.0.10: Transporterの設定と一覧をネイティブAPIで取得

System Eventsではウィンドウ枠しか読めない実機ログに対応し、Transporterの全ウィンドウをネイティブAX APIで走査します。
マウス位置を合わせる操作は不要です。更新後は設定画面を開き、まず以下で読み取りを確認してください。

```bash
~/bin/animemaps-build transporter-diagnose
```

診断は読み取りだけで、設定変更・IPA追加・通知・送信を行いません。
「選択を待機の確認」がtrueになったら `transporter-enable` → `transporter-open` の順で既存の検査済みIPAに進めます。
設定確認できなければ停止する条件は維持します。`CHANGELOG_1.0.10.md` と `TRANSPORTER_USAGE_JA.md` を参照。
**この版のMac Studio実機テストは未実施です。自動テストは模擬AX／Linux上です。**

## 1.0.9: Transporterのデリバリ準備をMac Studioへ通知

**初期OFF・実機での画面照合は未検証です。** 初回にTransporterの「パッケージ追加時」を「選択を待機」にして、
`~/bin/animemaps-build transporter-enable` を実行します。設定をUIで確認できた場合だけ有効にします。
iOSの検査済みIPA保存後に追加要求を送り、今回の項目のデリバリボタンが有効と確認できたら通知します。
追加できたという推測だけで通知せず、判定不能はログに記録します。デリバリは自動で押しません。
通知先はMac Studioです。MacBookやChatGPTへのプッシュ通知ではありません。

操作・制限・許可設定は **TRANSPORTER_USAGE_JA.md** を参照してください。
更新時に既存の設定や元ソースを変更しません。通常ビルドコマンドはそのままです。


## 1.0.8: Git更新差分を、ログとは別ウィンドウで確認

通常のGit方式の `start` / `run` / `check` は、Git更新後に専用のTerminal窓を開きます。
これまでの元Terminalの要約・別窓の詳細ログとは別の、3つ目の表示です。
差分窓はビルド成功後も残ります。閉じる・q・Control+Cは閲覧だけを終了し、ビルドは止めません。
承認待ち機能ではありません。Gitの安全な更新が完了すれば、検査・ビルドはそのまま進みます。

表示するのは固定したコミット間の「取得変更」、更新前の「手元の追跡済み変更」、
更新後に残った「手元の追跡済み変更」です。3つを混ぜて単一の更新差分にはしません。
競合・分岐で停止した場合は取得先との比較を保存し、「Git更新未完了」と明記します。
`--local` と `--no-update` はGit更新をしないため、新しいGit更新差分を作りません。
手動の `git pull` にフックを追加するものではなく、このツール経由のGit更新が対象です。

```bash
~/bin/animemaps-build diff-window
```

直近/実行中のrunの差分を別窓で再表示します。現在のTerminalだけで表示するには：

```bash
~/bin/animemaps-build diff
```

過去のrunを指定する場合は `--run-id 実行ID` を付けます。
一度だけ自動表示を省略するには `start both --no-diff-window` を使います（差分保存は継続）。
標準の自動表示を無効化するにはconfig.jsonに `"open_git_diff_window": false` を設定します。
既存config.jsonにこのキーが無ければ、標準値trueが適用されます。インストーラーは既存設定を上書きしません。

差分表示はmacOS TerminalのAppleScript操作を使います。GUIにログインしているMac Studio側に開きます。
SSH元のMacBookに自動的に転送表示する機能ではありません。外出先では画面共有か `diff` で確認してください。
GUI操作の許可がない場合もビルドは継続し、差分テキストは保存します。
詳細な範囲・操作・機密情報の制限は **GIT_DIFF_USAGE_JA.md** を参照してください。

## 1.0.7: ビルド停止を強化

```bash
~/bin/animemaps-build stop
```

停止要求だけでなく、子プロセスと終了処理の完了を確認します。ディレクトリ移動は不要です。
1.0.17では通常の `~/bin/animemaps-build stop` 自体が、まず協調停止を待ち、それでも止まらなければrunが記録したPID・UID・開始時刻を照合して対象runだけを自動強制終了します。`--force` はこの待ち時間を短縮するためのオプションです。workerが終了済みでも、記録済みのXcode/EAS/Gradle子プロセスが残っていれば安全照合して終了します。
`both` の完了済みIPA/AABは残し、未開始のOSは実行しません。検査・補正機能は1.0.6を引き継ぎます。
詳しい操作・対象範囲・停止確認不能時の扱いは **STOP_USAGE_JA.md** を参照してください。
実行中の旧ビルドは先にその版のstopで終了し、更新してから新しいビルドを開始します。

## 1.0.6から維持：検査 → 必要箇所だけ補正 → 再検査

1.0.6では、Motion、Associated Domains、iOSでのAndroid Firebase JSON必須判定を、標準で検査・補正します。
`--fix-motion` は不要です。旧コマンドの互換性のため、付けても受け付けます。
これは既知の3項目に限定した補正です。あらゆるビルドエラーを自動的に直す機能ではありません。

| 項目 | 検査 | 補正 | 再検査 |
|---|---|---|---|
| iOS Firebase | 動的設定を構文解析し、過去と同じ全OS共通のproduction必須条件を検出 | iOS用コピーだけに「iOS以外では従来条件を検証する」条件を追加 | 構文を再解析し、iOS production設定を実際に評価 |
| Motion | iOS用の実際のExpo設定でexpo-locationのmotionUsagePermission:falseを検出 | 一意に特定できたfalseだけを用途説明に変更 | Expo設定をもう一度評価。完成IPAのNSMotionUsageDescriptionも従来どおり検査 |
| Associated Domains | app.jsonと実際のExpo設定の同一ドメイン重複を検出 | app.jsonの重複を除去。最終設定も重複する場合だけ動的設定の既存式をSetで包む | production設定が期待する配列に一致することを確認 |

問題がなければソースの書き換えはしません。元のGit作業ファイル・ローカル入力フォルダではなく、隔離したビルド用コピーだけを補正します。
Git方式の通常更新では、従来どおりGitHubからの取得・安全なfast-forward・非競合の手元修正統合を行います。この通常のGit更新と、ビルド設定補正は別工程です。

## 安全のため自動補正しないもの

- 未知のAssociated Domain、必要ドメインの欠落、期待する順序と異なる配列。未知の値を削除して通すことはしません。
- 条件式、代入、関数などから算出され、一意にfalseの設定行を特定できないMotion設定。既存の有効な用途説明は保持します。
- 別の構造やエラーメッセージを持つFirebase検査。previewの条件、Androidの検査、Mapsキー、AdMob/RevenueCat検査は変更しません。
- bundleIdentifier、Android package、EAS projectId、アカウント、証明書、依存ライブラリのバージョン。
- 本当のGit競合、バイナリ/削除/移動やステージ済み変更の衝突。

対象が複雑、補正後も不一致、またはproduction preflightが失敗する場合は、ビルドせず停止します。
補正成功はストア審査の通過保証ではありません。App Store Connect/Google Playへの送信は手動です。

## 1. インストール・更新

ビルドが動いていない状態で、Mac Studioのブラウザから `install-animemaps-build-1.0.17.sh` をbinへ保存します。

```bash
bash "$HOME/bin/install-animemaps-build-1.0.17.sh"
```

```bash
~/bin/animemaps-build --version
```

`AnimeMaps local build 1.0.13` と表示されれば更新完了です。
インストールにsudo・ネット接続は不要です。旧本体・ヘルパーはバックアップします。
既存のconfig.json・secrets.env・ソース・認証・成果物はインストール時に変更しません。
既存のconfig.jsonに今回の設定キーが無ければ、新しい標準値 `auto_fix_known_issues: true` が使われます。

## 2. Gitから取得する場合

標準リポジトリは `~/kota`、ブランチは `main`、リモートは `origin` です。
通常のstartはGit更新を行います。別途git pullをする必要はありません。
GitHub側へpushする機能はありません。

事前チェック（Git更新あり、IPA/AAB生成なし）：

```bash
~/bin/animemaps-build check both
```

チェック済みの手元の状態だけを確認（Git更新なし）：

```bash
~/bin/animemaps-build check both --no-update
```

両OSを通常ビルド：

```bash
~/bin/animemaps-build start both
```

iOSのみ：

```bash
~/bin/animemaps-build start ios
```

Androidのみ：

```bash
~/bin/animemaps-build start android
```

バージョンフォルダを明示：

```bash
~/bin/animemaps-build start both --project animemaps-mobile-0.96.2v2
```

対象はGit管理された `animemaps-mobile-x.y.z`（v2等を含む）配下の本体から選びます。
自動選択はフォルダ名で最大のバージョンです。古いフォルダ名のまま中身だけ更新する運用では、--projectで明示する方が確実です。
未コミットの追跡済み修正を保持・バックアップしてビルド用コピーに反映します。未追跡のソースを勝手に除外しません。

## 3. ローカルフォルダからビルドする場合

対象フォルダを開いたTerminalで実行します。`$PWD`は現在のフォルダです。
Git管理外のZIP展開フォルダも使えます。`package.json`、`package-lock.json`、`eas.json`、`app.json` が必要です。
検証資料だけのフォルダはビルド対象にできません。

事前チェック：

```bash
~/bin/animemaps-build check both --local "$PWD"
```

両OSビルド：

```bash
~/bin/animemaps-build start both --local "$PWD"
```

iOSのみ：

```bash
~/bin/animemaps-build start ios --local "$PWD"
```

Androidのみ：

```bash
~/bin/animemaps-build start android --local "$PWD"
```

--localではGitのfetch/pull/mergeは一切しません。元フォルダを固定コピーし、両OSに同じ入力スナップショットを使います。
OS固有の補正が違う場合は、レポートにそれぞれの差分ハッシュを記録します。
ソース・元の設定ファイルは書き換えません。IPA/AAB、レポート、SHA-256は元フォルダへ保存します。
--no-updateは設定済みGitリポジトリの更新省略です。現在のフォルダ指定には--localを使います。

## 4. 表示・ログ・結果

start時は元TerminalにiOS/Android別の要約を表示し、詳細ログを別Terminal窓に開きます。
今回は Config inspection → Known issue repair (copy only) → Config recheck の段階も表示します。
異常がなければrepair段階は飛ばします。両OSは順番に実行され、未実行側はwaitingです。
成功時は専用ログ窓だけ閉じ、失敗・中断時は残します。元Terminalは閉じません。
GUIのオートメーション許可が無い・開けない場合も、ビルドとログ保存は継続します。

```bash
~/bin/animemaps-build status
```

```bash
~/bin/animemaps-build status --follow
```

```bash
~/bin/animemaps-build logs
```

```bash
~/bin/animemaps-build logs --follow
```

```bash
~/bin/animemaps-build log-window
```

```bash
~/bin/animemaps-build stop
```

元Terminalの要約中のControl+Cは表示終了だけです。ビルドは独立プロセスで継続します。
Mac Studioのログアウト・再起動・シャットダウン・停電・ネット切断まで無効化するものではありません。

補正ログの形式： `[検査]` → 問題があるときだけ`[修正]` → `[再検査]`。
正常なら「変更なし」と表示します。補正対象コード全文や環境変数値は意図的にはログ表示しません。
レポートの`config_checks`には検出状態と再検査の完了、`source_adjustments`にはファイル名・変更種別・変更前後のSHA-256を保存します。
補正した成果物には `-configfix-` が付きます。checkで成功しても元ソースに修正を保存しないため、startでも再度同じ検査を実行します。

## 5. 必要な環境・認証

- macOS、Python 3.9以上、Git、nvm、プロジェクト指定のNode/npm。EAS CLIはeas.jsonの条件を満たす固定バージョンを選択します。
- npm ciを実行できるpackage-lock.json。独断で再生成・ライブラリのダウングレードはしません。
- 動的設定の構文解析にはプロジェクトにインストールされた@babel/parserまたはacornを使います。TypeScript設定は@babel/parserが必要です。
- iOS: Xcodeの初期設定・ライセンス、CocoaPods、Fastlane。ライセンスへ勝手に同意しません。
- Xcodeは `xcode_choice` で `26.6` または `latest` を選択します。`26.6` はXcode 26.6系、`latest` はMac Studioにインストール済みのXcodeから最も新しいものを選び、そのビルドだけ `DEVELOPER_DIR` で使用します。Xcodeの自動更新・自動ダウングレード、macOS全体の `xcode-select` 変更は行いません。
- Android: 指定Java/SDK。現在の標準値はJava 17/API 36ですが、プロジェクト更新時は要件の一致を確認してください。
- EASにアクセスできるExpoログイン、または権限を持つEXPO_TOKEN。Appleのパスワード・2FAコードをツールへ設定しないでください。
- EAS保存済みの有効な証明書・Provisioning Profile・Android署名情報。--local --non-interactive --freeze-credentialsを維持しています。

通常ビルドではAppleに対話ログインせず、保存済み署名情報を使います。期限切れ・機能変更等で更新が必要な場合は停止します。
MacのApple Account/iCloud設定と一致させる必要はなく、ツールはそれらの切替・セッション削除をしません。
本ツールはローカルビルドですが、GitHub/EASからの取得や依存関係のダウンロードにはネット接続が必要です。

Androidは `~/bin/animemaps-build-config/config.json` のfirebase_path（既定: `~/bin/animemaps-build-config/google-services.json`）の実ファイルを使用します。
存在・JSON・package名を検査し、さらにアプリ側のproduction検査を通します。iOS用の補正をAndroidコピーへ適用しません。
Google Mapsキーなど、この3項目以外のproduction必須条件はそのままです。

## 6. 保存場所・秘密情報

- ツール: `~/bin/animemaps-build-app/`
- 設定: `~/bin/animemaps-build-config/config.json`
- 任意のトークン等: `~/bin/animemaps-build-config/secrets.env`
- Git更新差分: 実行ディレクトリ内の `git-diff.txt` / `git-diff.json`（アクセス権600）
- 実行ログ・環境ファイル・補正前後のバックアップ: `~/.local/state/animemaps-build/runs/実行ID/`
- 補正前後: `config-repairs/ios/` または `config-repairs/android/`（同じ実行ディレクトリ内）
- 環境変数キャッシュ: `~/bin/animemaps-build-config/env-cache/`
- 成果物: 選択した元バージョンのフォルダ

環境ファイル・キャッシュは前版同様に平文で残ります。権限は利用ユーザー向けに制限しますが、暗号化ではありません。
補正前後バックアップにはソースが入ります。環境ファイル・ログ・差分を丸ごと共有しないでください。
ログの値マスクは補助であり、全形式の秘密情報を完全に除去する保証ではありません。
配布ZIP・インストーラーはプログラムと例・テストのみです。利用者の実際の認証情報を同梱しません。

## 7. 自動補正を意図的に使わず検査だけ行う場合

通常は不要です。問題があっても書き換えを試みず停止したい調査時だけ指定します。

```bash
~/bin/animemaps-build check both --local "$PWD" --no-auto-fix
```

設定ファイルの`auto_fix_known_issues`をfalseにしても標準自動補正を無効化できます。
旧版互換の--fix-motionは、--no-auto-fixと併用すれば明示的なMotionのみ補正になります。

## 8. 検証範囲と制限

同梱テストは一時Gitリポジトリ・実際のNode構文解析/設定評価・模擬EAS/成果物を使用しています。
ソース保護、非競合統合、未知設定の停止、再検査失敗停止、Android Firebase必須検査維持、最終IPA検査維持、設定保持更新などを確認しています。
正確な件数・結果はtest-results.txtとINSTALL_TEST_RESULTS.txtを参照してください。
実MacのTerminal GUI、実EAS/Apple/Googleアカウント、Xcode/Gradleコンパイル、ストア審査は、この作成環境では未検証です。
ネイティブiosフォルダを直接管理している構成等でプラグインが使われない場合は、設定補正だけで最終IPAへ入るとは限りません。最終IPA検査は省略しません。
AABはZIP/CRC/基本構造を検査し、bundletoolが使える場合はversionCodeも取得します。Play Consoleへの照合は行いません。

## 参照資料

- Expo local build: https://docs.expo.dev/build-reference/local-builds/
- Expo CI: https://docs.expo.dev/build/building-on-ci/
- Expo config plugins: https://docs.expo.dev/config-plugins/introduction/
- Git worktree: https://git-scm.com/docs/git-worktree

- Git diff (read-only options): https://git-scm.com/docs/git-diff
- AppleScript and Terminal: https://support.apple.com/guide/terminal/trml1003/mac
