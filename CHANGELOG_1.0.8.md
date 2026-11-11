# 1.0.8

- Git方式のfetch/安全な統合後に専用の差分Terminal窓を自動表示。
- 取得コミット間、更新前手元修正、更新後手元修正の3比較を分離して保存。
- Gitの成功/差分なし/競合・分岐等の失敗/停止を区別。ビルド結果とは別の表示。
- diff / diff-window / --run-id / --no-diff-window / open_git_diff_window設定を追加。
- 別窓を閉じてもビルドは停止せず、成功後も差分窓は残す。
- 機密ファイル本文の省略、キー等のマスク、制御文字対策、サイズ上限、private permissions。
- Git統合方式、停止コマンド、既知設定補正、成果物保存、従来ログ窓の自動closeは維持。
- インストール更新時に既存config/secretsを保持し、新しい既定値を後方互換で適用。
- --local / --no-update / 手動git pullには新しいGit更新差分ウィンドウを自動生成しない。
