# AnimeMaps local build 1.0.14

- iOSローカルビルドのXcodeをメジャー26.xへ固定。
- Xcodeの自動更新・自動ダウングレードは行わない。
- 現在のxcode-selectが26.xならそのまま使用。26.xでなければ /Applications/Xcode*.app から26.xを探し、ビルドプロセスのDEVELOPER_DIRだけを設定する。
- 複数の26.xがある場合、現在選択中の26.xを優先し、それ以外では最も新しい26.xを選ぶ。
- 26.xが見つからない場合はiOSビルド前に停止し、Androidビルド設定は変更しない。
- macOS全体のxcode-select、Xcodeアプリ、ライセンス、Apple Accountは変更しない。
