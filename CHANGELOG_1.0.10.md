# 1.0.10 — TransporterのネイティブAX読み取り

## 変更
- 設定・一覧取得を、System EventsのuiElements投影からmacOSネイティブのAXWindows / AXChildren / AXContentsへ変更。
- マウス位置による診断は不要。Transporterの全ウィンドウを列挙し、設定窓と一覧を区別する。
- 名前が空の設定窓は「パッケージ追加時」と別の設定ラベルがある場合だけ候補にする。
- 「選択を待機」はポップアップの現在値で検査。メニュー内の未選択の選択肢は根拠にしない。
- 一覧のAXCellに対応。行とセルの多重参照を1回にまとめ、別のビルドからボタンを借用しない。
- 取得失敗・窓の変化・要素数/深さ/時間上限は未完了扱いにする。未知の設定は通過させない。
- 同じバージョン/ビルドのデリバリ済み等の行が既にある場合、追加を止める。送信済みを準備完了と通知しない。
- 読み取り専用 `transporter-diagnose` を追加。IPA履歴なしでも使用可能。アカウント文字列・入力値・一覧の本文を表示しない。
- ネイティブ読み取りヘルパーはrunごとに固定コピー。既存の通知・IPAハッシュ照合・停止/二重通知防止を維持。
- 更新時にビルドlockだけでなくTransporter監視lockも確認。既存設定/認証情報/元ソース/IPAは変更しない。

## 変更していないこと
- 自動デリバリ、自動Verify、IPA内容の編集、設定値の変更は行わない。
- 有効化には実際の「選択を待機」の読み取りが必要。手動確認でのバイパスは設けない。
- デリバリ可の通知はAppleの検証・審査完了ではない。
- Git更新、iOS/Androidビルド、停止、差分ウィンドウ等の仕組みは維持。

## 検証範囲
Linux上で模擬AXオブジェクトによる読み取り・判定と回帰テストを実施。
ユーザー実機ログではネイティブAPIの信頼済み状態・2ウィンドウ・一覧セル/行/テーブルまで確認されたが、
**この版の全ウィンドウ走査・設定メニュー操作・IPA追加・実ボタン照合の成功は未確認**。
このパッケージをMac Studioへインストール後、まず `transporter-diagnose` を実行する。

## 参考にしたApple公式API
- AXUIElementCopyAttributeValue: https://developer.apple.com/documentation/applicationservices/1462085-axuielementcopyattributevalue
- AXUIElementCopyAttributeValues: https://developer.apple.com/documentation/applicationservices/1462060-axuielementcopyattributevalues
- Visible children: https://developer.apple.com/documentation/applicationservices/kaxvisiblechildrenattribute
- Transporter preference: https://support.apple.com/en-euro/guide/transporter-app/apda0fa9ed21/mac
