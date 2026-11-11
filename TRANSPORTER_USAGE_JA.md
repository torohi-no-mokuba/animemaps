# Transporter起動・検査済みIPA追加・デリバリ準備通知（1.0.12）

## 今回の更新

1.0.10を基に更新。見送りとなった1.0.11の強制サウンド・音量変更は含めません。
通知バナーと通常の通知音はmacOSの設定に従います。

**Mac Studio実機での今回の更新の動作は未検証です。** 状態判定、失敗時の扱い、起動待ち、通知再試行はLinux上の模擬API／実際の一時IPA・状態ファイルでテストしています。Mac StudioのGUIログイン、アクセシビリティ、通知許可が必要です。

## 更新

ビルドおよびTransporter監視を停止し、終了を確認してから実行します。

```bash
bash "$HOME/bin/install-animemaps-build-1.0.12.sh"
```

```bash
~/bin/animemaps-build --version
```

既存のconfig.json、secrets.env、transporter.json、Git、元ソース、IPA／AABを上書き・削除しません。元のツールプログラムはpreviousに退避します。

## 起動フェーズ

Transporterの起動と、GUIを読み取れる状態の確認が独立した工程になりました。

1. IPAを付けずにTransporterだけを起動します。すでに起動中なら同じアプリを使用します。
2. Native AXで、読み取り可能な通常画面（パッケージ追加ボタン）または設定窓を確認します。
3. 同じPIDで2回連続して確認した後に設定確認へ進みます。
4. 起動直後の空ウィンドウ、一時的な画面取得エラーは一定時間待って再試行します。
5. 設定窓の開閉も固定0.8秒／0.5秒の待機ではなく、画面の切替完了を待ちます。

起動待ちは約90秒を目安に上限を設けています。進行中のmacOS API呼び出しには別途タイムアウトがあるため、終了まで数十秒加わる場合があります。ログインやダイアログは自動操作しません。権限がない場合や設定を確認できない場合はIPAを追加しません。

起動だけを試すコマンドです。IPA追加・送信・通知は行いません。

```bash
~/bin/animemaps-build transporter-launch
```

## 初回有効化

Mac StudioでTransporterにログインし、設定 →「パッケージ追加時」→「選択を待機」にします。
「検証してデリバリ」にはしません。

```bash
~/bin/animemaps-build transporter-enable
```

このコマンドでも最初に起動待ちを行います。設定を読み取り、正しい場合だけ有効化します。テスト通知を要求します。設定値の自動変更はしません。

通知テスト単体:

```bash
~/bin/animemaps-build transporter-test
```

テスト通知はデリバリ可能を意味しません。macOSが通知要求を受け付けたことと、バナーが実際に表示されたことは別です。通知設定・集中モードなどによって表示されない場合があります。音量やミュートは変更しません。

## 自動ビルド後の動作

```bash
~/bin/animemaps-build start both
```

または、アプリ本体フォルダで:

```bash
~/bin/animemaps-build start both --local "$PWD"
```

連携は既存の有効／無効設定を引き継ぎます。iOS成功・IPA検査・保存後に、

**起動待ち →「選択を待機」を確認 → 今回のIPAを追加 → 今回のデリバリボタンを2回確認 → 通知**

と進みます。bothのAndroidビルドは通知監視とは独立して継続します。
check、Androidのみ、--no-transporterでは自動連携しません。

本ツールはデリバリ／検証ボタンをクリックせず、ストアへの送信APIも呼びません。「選択を待機」の確認後にユーザーが設定を変更するなど、外部からの操作まで防ぐ保証はありません。

## 完成済みIPAで再試行（再ビルド不要）

```bash
~/bin/animemaps-build transporter-open
```

このツールの実行レポートにある、SHA-256・Bundle ID・バージョン・ビルド番号が一致した検査済みIPAだけを使用します。フォルダから「最新らしいIPA」を探しません。

追加前には同じビルドがなく、ツールがそのIPAのopen要求を正常に出したことを記録した場合、同じ実行の再試行でもその履歴を引き継ぎます。新しく追加された一意のアプリ名＋バージョン＋ビルド番号の項目を照合できます。履歴がない既存項目をアプリ名だけで判断しません。同じビルドの送信済み履歴・複数一致は停止します。

以前の版で「通知試行済み」ファイルだけが残り通知要求に失敗していた場合は、永久に通知を抑止せず再試行します。

## 通知が届かない場合

```bash
~/bin/animemaps-build transporter-status
```

主な状態:

| 状態 | 意味 |
| --- | --- |
| queued | 監視開始待ち |
| launching | Transporter起動・画面準備待ち |
| checking_preferences | 起動確認後、選択を待機の設定確認中 |
| waiting | IPA追加要求後の対象・ボタン確認中。未確認の理由を表示 |
| notifying | 対象ビルドの有効なボタンを確認し、通知要求中 |
| notification_retry | 通知要求に失敗。UIを再確認して再試行中 |
| notification_failed | 通知要求が3回失敗。IPAは保存済み |
| notification_uncertain | 通知応答が時間切れ。二重通知防止のため自動再送せず停止 |
| ready_notification_requested | macOSへの通知要求成功。バナーの表示自体は未確認 |
| notification_already_attempted | 同じIPAで以前に通知要求成功済み |
| unavailable / not_confirmed | 画面・設定・権限等を確認できず通知しなかった |
| cancelled | 監視停止 |

通知要求の明確な失敗は、毎回デリバリ可能状態を再確認して最大3回試行します。タイムアウト時は送信済みの可能性があるため、自動再送しません。

通知要求成功済み、または応答不明だったが画面に通知が出なかった場合に、ユーザーの操作でそのIPAを再確認し再通知するコマンドです。

```bash
~/bin/animemaps-build transporter-open --retry-notification
```

この指定でも設定確認・IPA照合・ボタン有効性確認は省略しません。送信済みのビルドにはデリバリ準備通知を出しません。macOS側で遅れて前回の通知が出た場合、手動再試行により通知が重複する可能性はあります。

特定の実行を指定するときは各コマンドに --run-id 実行ID を付けられます（transporter-open/status/stop/check）。

## 読み取り診断

Transporterの現在の画面だけを調べます。起動、設定変更、IPA追加、通知は行いません。

```bash
~/bin/animemaps-build transporter-diagnose
```

対象IPAと現在の画面を照合します。保存済みの自動追加履歴がある場合だけ、名前＋バージョン＋ビルド番号の照合を使用します。

```bash
~/bin/animemaps-build transporter-check
```

## 誤判定を避ける条件

- 正しいIPAであることを追加前・通知前にもハッシュで確認。
- 1つのアプリ項目内のバージョンとビルド番号で照合。別行のデリバリボタンは流用しない。
- 同じ識別情報が複数ある、ボタンが無効／非表示、対象が検証・送信中／送信済み、ログイン・ダイアログ、画面取得不完全なら通知しない。
- 可視性の判定を修正。AXRows/AXContentsにだけ存在する要素をAXVisibleChildrenに含まれないという理由だけで非表示にしない。AXVisibleRowsがある場合は行の可視性を優先。明示的に非表示の行は通知しない。
- 閉じたメニューなど対象ボタンと無関係な非表示の子要素だけで、可視のデリバリボタンを非表示と判定しない。
- AXLabel、末尾の省略記号、同じバージョンが画像のアクセシビリティラベルに重複している場合、バージョンと括弧内ビルド番号が別フィールドになっている場合の照合を追加。
- 監視中の一時的な読取りエラーは再試行。最大約20分で未確認として終了。
- 成功した同一IPAの通知は通常再送しない。--retry-notificationは明示的な再送指示。

## 停止・無効化

監視だけを停止します。ビルドやTransporter本体、ユーザーが手動で開始したデリバリは止めません。

```bash
~/bin/animemaps-build transporter-stop
```

今後の連携も無効にします。

```bash
~/bin/animemaps-build transporter-disable
```

ビルド停止コマンドも従来どおり使えます。

```bash
~/bin/animemaps-build stop
```

## 保存とプライバシー

各runに transporter-status.json、transporter-notification.json、transporter-handoff.json、transporter.log が残ります。設定・状態・IPAメタデータの必要部分のみ記録します。画面全文や入力欄の値はログへ書きません。ログとrunフォルダを無確認で公開しないでください。

## 参考資料

Apple AXVisibleChildren（AXChildrenの部分集合。AXRows／AXContentsとは区別）:
https://developer.apple.com/documentation/applicationservices/kaxvisiblechildrenattribute

Apple 通知表示:
https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/DisplayNotifications.html

Apple Transporter「パッケージ追加時」の設定:
https://support.apple.com/ja-jp/guide/transporter-app/apda0fa9ed21/mac
