# 目次

taskmasterd の設計資料の一覧。taskmasterd は Go で書いたプログラムで、設定ファイルに書いた子プロセスを起動して監視し、フォアグラウンドで制御シェル（`taskmaster>`）を出す。
使い方と設定項目は [README](https://github.com/GawinGowin/Taskmaster#readme) にある。初めて読むなら[全体像](Overview)から読む。ページを読む順もそこに書いてある。

ページは役割で分けてある。仕組みのページには何をどの順にするかを書き、そうした理由と採らなかった案は「決めた理由」のページに集めてある。

## 全体像

- [全体像](Overview)。部品と流れの図、1 つのイベントが通る道、ページを読む順、コードを読む順

## 仕組みの説明

- [プロセスのライフサイクル](Process-Lifecycle)。子プロセス 1 つが持つ 7 つの状態と、再起動・停止・shutdown の遷移
- [並行モデル](Concurrency-Model)。goroutine の分け方、状態を書き換えるループを 1 本に限る仕組み、世代番号
- [設定の再読み込み](Config-Reload)。SIGHUP か `reload` で設定ファイルを読み直したときに、差分ごとに何をするか
- [制御シェル](Control-Shell)。シェルとループの配線、打たれた行の解析、終了の流れ
- [出力の多重化](Output-Multiplexing)。子の出力を `pump` が読み、`Sink` がファイルに、`View` が端末に渡す流れ

## 守る規則

- [不変条件](Invariants)。コードを変えるときに守る規則、破ると起きること、破ったときに失敗するテスト

## 決めた理由

- [判断の一覧](Design-Decisions)。選択肢を比べて決めた理由と、採らなかった案
- [本家 supervisord と意図的に違えるところ](Differences-From-Supervisord)。supervisor 4.3.0 と同じ点と違う点、設定項目の名前の対応

## 仕様の参照

- [イベントログ](Event-Log)。ログファイルに書く 1 行の形式、`msg` の語彙、属性、レベル
- [シェルのコマンドと出力](Shell-Commands)。`taskmaster>` で打つコマンドの文法と、端末に出す文面
- [クラス図](Class-Diagram)。型とパッケージの依存

## 手で動かして確かめる

- [検証シナリオ](Test-Scenarios)。ディフェンスで試される手動 kill・起動失敗・大量出力を再現する設定と被験プロセス
