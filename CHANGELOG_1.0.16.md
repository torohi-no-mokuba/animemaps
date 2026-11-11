# AnimeMaps local build 1.0.16

- 1.0.14をベースにXcode選択を拡張。
- `xcode_choice` は `26.6` または `latest`。既定は `26.6`。
- `~/bin/animemaps-build xcode 26.6` / `xcode latest` で既定値を保存。
- `start` / `check` / `run` の `--xcode 26.6|latest` でその実行だけ上書き可能。
- `latest` はMac Studioにインストール済みのXcodeのうち最高バージョンを選択。ネットからXcodeを更新・取得しない。
- `26.6` は26.6系だけを許可し、無ければ停止。
- `DEVELOPER_DIR`だけをビルド環境へ設定し、macOS全体の`xcode-select`は変更しない。
- Git、停止、Transporter、通知、IPA/AAB保存など1.0.14の機能は維持。
