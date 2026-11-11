# 1.0.9
- Mac Studioに限定した、明示有効化型Transporter連携を追加。
- 検査済みIPAの保存後、別プロセスで設定を確認・IPA追加要求・準備状態を監視。Androidビルドは継続。
- バージョン／ビルド番号／同じ項目の有効なデリバリボタンを照合し、2回連続確認後にローカル通知を要求。
- 不明なUI構造、設定未確認、権限不足、他IPA、停止要求では準備完了通知を出さない。
- 自動アップロードなし。「選択を待機」をUIで読めない場合はIPAを渡さない。検証・デリバリ操作を実装しない。
- transporter-enable/disable/test/open/status/stop/check と --no-transporter を追加。
- 旧設定・元ソース・成果物を保持。既存のGit差分、停止、既知設定補正は維持。
- この環境での実Transporter／通知バナー／Xcode／Gradle／Apple署名の実機検証は未実施。
