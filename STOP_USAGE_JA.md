# ビルド停止コマンド（1.0.17）

## 通常停止

Mac Studioの別Terminal、または別SSH接続から実行します。ディレクトリ移動は不要です。

```bash
~/bin/animemaps-build stop
```

1. 対象runへ協調停止要求を送ります。
2. worker自身による子プロセス終了・一時領域整理を短時間待ちます。
3. それでもEAS / Xcode / Gradleなどが残る場合、対象runが保存したPID・UID・開始時刻を現在のプロセス表と照合します。
4. 一致したworker・起動ラッパー・子孫だけへSIGTERMを送り、残った対象だけへSIGKILLを送ります。
5. build lockと対象プロセスの終了を確認して `cancelled` とします。

つまり1.0.17では、通常の `stop` だけでも止まらないビルドを自動的に収束させます。`pkill node`、`killall java`、`gradle --stop`のような一括停止は行いません。

## 早めに強制停止する

```bash
~/bin/animemaps-build stop --force
```

通常停止と安全条件は同じですが、協調停止を待つ時間を短縮します。対象run以外のNode、Java、Xcode、Gradleなどを名前だけで終了することはありません。

## run-idを指定する

```bash
~/bin/animemaps-build stop --run-id RUN_ID
```

さらに待ち時間を短縮する場合：

```bash
~/bin/animemaps-build stop --run-id RUN_ID --force
```

workerが完了記録を書いた後でも、同じrunが記録したビルド子プロセスがまだ生存していれば停止対象にできます。PID・UID・開始時刻が一致しない場合は信号を送りません。

## 確認時間を変更する

```bash
~/bin/animemaps-build stop --timeout 120
```

既定は60秒、最大600秒です。時間内に終了を確認できない場合は成功扱いにせず、run-idと確認方法を表示します。

## 状態とログ

```bash
~/bin/animemaps-build status
```

```bash
~/bin/animemaps-build logs
```

外部強制終了が必要だった場合、安全なcleanupを最後まで実行できない可能性があるため、調査用のrunログとprivate一時作業領域は残します。元ソースと、既に完成・保存されたIPA／AABは削除しません。

## 両OSビルドの途中で止めた場合

- iOS中ならiOSを中断し、未開始のAndroidは実行しません。
- iOSのIPA保存後にAndroid中なら、完成済みIPAを保持してAndroidを中断します。
- 不完全な成果物を完成品として元フォルダへ保存しません。
- Git更新やEASで消費済みのビルド番号は巻き戻しません。

## 対象範囲

このツールの `start` / `run` / `check` が開始したrunだけが対象です。Terminalから直接実行した `npx eas ...` や別ツールのビルドは対象外です。
