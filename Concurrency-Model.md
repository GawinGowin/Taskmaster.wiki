# 並行モデル

taskmasterd の中で goroutine がどう分かれ、状態をどう守っているか。[クラス図](Class-Diagram)の「イベント」節の背景にあたる。

## 単一ライター

状態（`Process` の `state` / `gen` / `retries`）を書き換えるのは **`Controller.Run()` のループ 1 本だけ**。mutex は使わない。
ほかの goroutine は「起きたこと」か、シェルからの要求を `events chan event` に送るだけで、状態の読み書きはしない。

```mermaid
flowchart LR
    W["watcher goroutine<br/>（プロセスごとに 1 本）"] -->|evExited| CH(["events chan event<br/>バッファ 64"])
    T1["time.AfterFunc<br/>starttime"] -->|evStartTimeElapsed| CH
    T2["time.AfterFunc<br/>backoff"] -->|evBackoffElapsed| CH
    T3["time.AfterFunc<br/>stoptime"] -->|evStopTimeout| CH
    S["シグナル変換 goroutine<br/>SIGINT / SIGTERM / SIGHUP"] -->|evSignal| CH
    SH["シェル goroutine"] -->|evRequest| CH
    CH --> L["Run() のループ<br/>状態を書き換える唯一の場所"]
    L -->|"to()"| P["Process の state<br/>msg=transition を 1 行書く"]
    L -.->|"reply（要求ごとの channel）"| SH
```

イベントは 6 種類。値を運ぶだけで、振る舞いは持たない（[`event.go`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/event.go)）。

| イベント | 誰が送るか | 中身 |
|---|---|---|
| `evExited` | watcher goroutine | `id` / `gen` / `*os.ProcessState` / wait 自体のエラー / `wait()` から戻った直後の時刻（`when`） |
| `evStartTimeElapsed` | `start()` が設定するタイマー | `id` / `gen` |
| `evBackoffElapsed` | `startFailed()` が設定するタイマー | `id` / `gen` |
| `evStopTimeout` | `stop()` が設定するタイマー | `id` / `gen` |
| `evSignal` | `Run()` が起動するシグナル変換 goroutine | 受けたシグナル（`syscall.Signal`）。shutdown か無視かはループが決める |
| `evRequest` | シェル goroutine | 構文解析済みのコマンドと対象、応答用の channel（`reply`）。ループは応答を `reply` に 1 回だけ送る（[制御シェル](Control-Shell#要求と応答)） |

ループは `id`（`name:index`）から `Process` を引く表 `byID` を持つ。`Process` は自分の親（`ProgramGroup`）を知らない。
reload で設定から消えたプロセスも、`STOPPED` に入るまで `byID` に残す。止まるまでの `evExited` と `evStopTimeout` を引くため（[設定の再読み込み](Config-Reload#removed)）。

## 世代番号（gen）

タイマーが発火するころには、状況が変わっていることがある。対策しなければ、プロセスが死んで再起動されたあとに前の世代のタイマーが発火し、
**新しいプロセスを殺す**バグが必ず起きる。

そこで `Process` に `gen`（何回目の起動か）を持たせ、タイマーと watcher には作った時点の `gen` を持たせておく。
イベントを受け取ったループは `Process` の現在の `gen` と照合し、一致しなければそのまま捨てる。あわせて、今の状態で意味があるイベントかも確かめる
（`STARTING` でなければ `evStartTimeElapsed` は捨てる、など）。

```go
gen := p.NextGen()
time.AfterFunc(starttime, func() { c.events <- evStartTimeElapsed{id, gen} })
// ...
case evStartTimeElapsed:
    if p.Gen() != ev.gen || p.State() != process.Starting { continue } // 世代が違う。捨てる
```

`gen` を進めるのは `start()` だけ。**停止処理で進めてはいけない。**
`stop()` で進めてから停止シグナルを送ると、そのプロセスの watcher が送る `evExited` まで「世代が違う」と捨てられ、`STOPPING` から永久に抜け出せなくなる。

タイマーは取り消さない。`stoptime` の前にプロセスが死んでも `evStopTimeout` はあとから届くが、状態が `STOPPING` ではないので捨てられる。
`BACKOFF` を打ち切って `STOPPED` にしたときも同じで、残っている backoff のタイマーは状態が `BACKOFF` ではないので捨てられる。
もう一度 `BACKOFF` に戻るには `start()` を通るしかなく、そこで `gen` が進むので、古いタイマーのイベントが新しい世代のものとして扱われることも無い。

照合は `id` と `gen` の組で行うので、同じ `id` の `gen` が戻ると効かなくなる。reload で設定が変わったプロセスを、`Process` を作り直さずに spec だけ差し替えるのはこのため。作り直すと `gen` が 0 から数え直しになり、止めている途中の古い子の `evExited` が新しい子の世代と一致しうる（[設定の再読み込み](Config-Reload#プロセスを作り直さない理由)）。

この照合が効くのは、イベントに載る `gen` がタイマーを設定した時点の値だから。タイマーのクロージャの中では `p` を読まない。
`id` と `gen` は `AfterFunc` を呼ぶ前にループで取り、クロージャには値として渡す。クロージャはランタイムの goroutine で発火時に走るので、
中で `p.Gen()` を読むと発火時の `gen` が載り、照合を必ず通る。ループが書く `p.gen` を同期なしで読むので data race にもなる。
シェルの `stop` → `start` で `BACKOFF` を往復すると、前の世代の backoff のタイマーが新しい世代の `BACKOFF` 中に発火し、待ち時間を待たずに起動する。

## プロセスの終了は `cmd.Wait()` だけで検出する

プロセスごとに watcher goroutine を 1 本起動し、`Start()` が返す `wait` 関数を 1 回だけ呼んで `evExited` を送る
（[`start`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/controller.go#L210-L239)）。
「起動失敗か、期待どおりの終了か、こちらが止めたのか」の判断は watcher ではせず、ループに任せる。

- `SIGCHLD` ハンドラは書かない。Go ランタイムが子プロセスを管理していて、`signal.Notify(SIGCHLD)` はそれと干渉する。`cmd.Wait()` が `wait4` するのでゾンビも残らない
- 定期的な tick（生存確認の巡回）も持たない。`cmd.Wait()` はプロセスの終了を取りこぼさないので、tick を足しても保険にしかならない
- `/proc` の有無で生死を判定しない。ゾンビも `/proc` に残る
- `exec.Cmd` は `wait` 関数の中にだけ置き、`Process` は `*os.Process` しか持たない（[`Start`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/process/process.go#L61-L72)）。`cmd.Wait()` が書き込む `cmd.ProcessState` をループ側から読めないようにするため（読めると `-race` に出る）
- 0 以外の終了コードやシグナルによる終了は `*exec.ExitError` として返るが、それは「異常」ではないので取り除き、`evExited.err` には wait 自体の失敗だけを残す
- 終了時刻は watcher が `wait()` から戻った直後に `time.Now()` で取り、`evExited.when` に載せる。ループで取ると、ループが混んでいる間の待ち時間が終了時刻に入る

## 状態遷移は 1 か所に集める

状態を変える関数は [`to(lvl, p, next, attrs...)`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/controller.go#L194-L208) の 1 つだけ。
ここで `id` `from` `to` `gen`（と `pid`）に遷移ごとの属性を足し、`-l` のファイルに `msg=transition` の行として書く。状態機械のデバッグ出力とイベントログは同じものになる
（[イベントログ](Event-Log)）。遷移でない行（`spawn` `kill` `signal` `signal_error`）もループの中で書き、`startup` / `exit` は `Run()` の前後に `main` が書く。
ループの外の goroutine はログを書かない。

`Process.SetState` / `NextGen` / `NextRetries` は公開メソッドだが、呼んでよいのは `Controller` の決まった関数だけ。
この制約はコメントで示すだけで、型では強制しない。

## 既知の問題

- `Run()` から戻ったあともタイマーは発火する。`time.AfterFunc` を取り消していないので、shutdown 後に `evStopTimeout` などが受け手のいない channel へ送られる。バッファ（64）が埋まると、送信側の goroutine がブロックしたまま残る。`Run()` のあと `main` はすぐ終わるので実害は無いが、同じプロセスで `Run()` を何度も呼ぶ（テストなど）と影響が出る
- グループ宛の送信と pid の再利用。`kill(-pid, sig)` は pidfd を使わない。watcher が子を回収してから `evExited` が届くまでの間に `stop` / `evStopTimeout` が処理されると、再利用された pid のグループにシグナルを送りうる。その間隔は短いが 0 ではない
