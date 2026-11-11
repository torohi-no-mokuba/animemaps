# 1.0.13 — 強制停止の外部エスカレーション修正

基準: 1.0.12。Transporter起動・通知、Git差分窓、既知設定補正など既存機能は維持。

## 変更
- `stop --force`が停止要求ファイルを書くだけで終わらず、workerの通常終了を短時間待った後に外部エスカレーションする。
- worker、起動ラッパー、各ビルドコマンドの子プロセスについて、runが保存したPID・UID・開始時刻を現在のプロセス表と再照合する。
- 照合できた対象だけへSIGTERM、続いて必要な場合だけSIGKILLを送る。`pkill`、`killall`、プロセス名による一括終了は使用しない。
- workerが応答不能で完了記録を書けない場合、全対象終了とbuild lock解放を確認してから、stopクライアントが`cancelled`を記録する。
- 強制停止時も、完了済みIPA/AABと元ソースを保持する。安全なcleanupが完了しなかった可能性がある場合は、runログとprivate一時領域を残す。
- workerが既に終了しているが完了記録が無いrunも、`--force --run-id`で安全に収束できる。
- 起動ラッパーのプロセスidentityも`launch.json`へ保存する。

## 安全性
- stopクライアント自身とその親プロセスは対象外。
- stale PIDやPID再利用は、UIDと開始時刻が一致しないため信号対象外。
- 無関係な同一ユーザーのNode、Java、Gradle、Xcodeプロセスは対象外。
- 通常の`stop`は従来どおり協調停止で、外部killを行わない。

## 検証範囲
- 通常停止、親子・孫プロセス、SIGTERM無視worker、detached child、PID再利用防止、両OS途中停止、成果物保持、再実行を実プロセスで検査。
- Mac Studio実機のXcode／Gradle長時間ビルドでの強制停止は、この作成環境では未実行。
