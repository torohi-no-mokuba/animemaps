# 1.0.17

- `animemaps-build stop` を強化。協調停止で収束しない場合、通常のstopでも対象runの記録を安全照合して自動的にSIGTERM → 必要時SIGKILLへ進む。
- `--force` は別の停止方式ではなく、同じ安全照合をより短い待ち時間で開始するオプションへ整理。
- workerがcompletionを書いた後にEAS / Xcode / Gradle子プロセスだけ残った場合も、PID・UID・開始時刻が一致する記録済みプロセスに限って停止可能。
- unrelatedなNode/Java/Xcode/Gradleを名前で一括停止する処理は追加していない。
- Xcode latest / 26.6選択、Git差分、Transporter、成果物保持の既存仕様は変更していない。
