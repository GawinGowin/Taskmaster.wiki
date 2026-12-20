# 全体像

taskmasterd は 1 つのプロセスで、設定ファイルに書いた子プロセスを起動して監視し、フォアグラウンドで制御シェル（`taskmaster>`）を出す。
このページには、部品と流れの全体と、ページとコードを読む順を書く。使い方と設定項目は [README](https://github.com/GawinGowin/Taskmaster#readme) にある。

## 部品と流れ

![taskmasterd の goroutine と、イベントが events を通って Run() のループに届く流れ、子の出力が pump から Sink と View に分かれる流れ](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/overview/components.svg)

状態を書き換えるのは `Controller.Run()` のループ 1 本だけ。シェル、シグナル変換、watcher、タイマーの各 goroutine は、起きたことを `events` に送るだけで、状態を読み書きしない（[並行モデル](Concurrency-Model)）。
ループはイベントを 1 つずつ処理し、状態を変えるたびにイベントログへ 1 行書く（[イベントログ](Event-Log)）。

シェルは打たれた行を要求にして `events` に送り、ループが要求ごとの `reply` に応答の行を返す（[制御シェル](Control-Shell)、[シェルのコマンドと出力](Shell-Commands)）。
設定ファイルは起動時と reload のときにループが読み、前の設定との差分だけを適用する（[設定の再読み込み](Config-Reload)）。

子の出力はループを通らない。子ごとの `pump` がパイプを読み、宛先パスごとに 1 つの `Sink` が出力ファイルに書く。同じ行は `View` にも渡り、`logs` で追従している間だけ端末に出る（[出力の多重化](Output-Multiplexing)）。

## 1 つのイベントが通る道

`crashloop:0`（`autorestart: unexpected`）が `RUNNING` から終了コード 42 で死んだときは、次の順に処理が進む。

1. その子の watcher goroutine で `cmd.Wait()` が戻り、`evExited{id: "crashloop:0", gen: 1, ...}` を `events` に送る
2. ループが `byID` から `Process` を引き、イベントの `gen` が `Process` の今の `gen` と一致することを確かめる
3. 状態が `RUNNING` で、42 は `exitcodes` に無いので、予期しない終了として扱う。`to()` で `EXITED` に移し、`msg=transition ... to=EXITED exitcode=42 expected=false` を書く
4. `autorestart: unexpected` なので `start()` を呼ぶ。`start()` は `gen` を 2 に進めて子を起動し、新しい watcher と `starttime` のタイマーを作る

死んだときの状態ごとの判断は[プロセスのライフサイクル](Process-Lifecycle#プロセスが死んだときの判断は-4-通り)、`gen` を照合する理由は[世代番号](Concurrency-Model#世代番号gen)にある。

## ページを読む順

1. [プロセスのライフサイクル](Process-Lifecycle)。7 つの状態と、再起動・停止・shutdown の遷移
2. [並行モデル](Concurrency-Model)。単一ライター、`events`、世代番号
3. [不変条件](Invariants)。コードを変えるときに守る規則と、それを守っているテスト
4. [設定の再読み込み](Config-Reload)
5. [制御シェル](Control-Shell)と[シェルのコマンドと出力](Shell-Commands)
6. [出力の多重化](Output-Multiplexing)
7. [イベントログ](Event-Log)
8. [クラス図](Class-Diagram)。型とパッケージの依存
9. [検証シナリオ](Test-Scenarios)。手で動かして確かめる設定と被験プロセス

なぜその形にしたかは、[判断の一覧](Design-Decisions)と[本家 supervisord と意図的に違えるところ](Differences-From-Supervisord)にある。

## コードを読む順

1. `cmd/taskmasterd/taskmasterd.go` の `run`。設定を読み、イベントログを開き、`controller.New`、`controller.NewShell`、`go shell.Run()`、`c.Run(logger)` の順に呼ぶ（`-noshell` のときは `NewShell` と `go shell.Run()` を呼ばない）
2. `internal/controller/controller.go` の `Run`。イベントの種類ごとの分岐がここにある
3. 同じファイルの `start` / `startFailed` / `stop` / `to` / `reload`
4. `internal/process/process.go` の `Start`。子を 1 本起動し、パイプと `pump` をつなぐ
5. `internal/controller/request.go` の `handleRequest` と、`internal/controller/shell.go` の `Shell.Run`
6. `internal/config/load.go` の `Load` と、`internal/config/spec.go` の `Diff`

| パッケージ | 中身 |
|---|---|
| `cmd/taskmasterd` | フラグの解析と、起動から終了までの順序 |
| `internal/config` | 設定の読み込み・検証・差分 |
| `internal/process` | 子 1 本の起動、状態の語彙（`State` / `Status`）、`pump` / `Sink` / `View` |
| `internal/controller` | `Run()` のループ、イベント、シェル、要求の処理、reload |
