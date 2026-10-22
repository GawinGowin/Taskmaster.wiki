# 並行モデル

taskmasterd の中で goroutine がどう分かれ、状態をどう守っているか。[クラス図](Class-Diagram)の「イベント」節の背景。

## 単一ライター

状態（`Process` の `state` / `gen` / `retries`）を書き換えるのは **`Controller.Run()` のループ 1 本だけ**。mutex は使わない。
ほかの goroutine は「起きたこと」を `events chan event` に送るだけで、状態を読みも書きもしない。

```mermaid
flowchart LR
    W["watcher goroutine<br/>（プロセスごとに 1 本）"] -->|evExited| CH(["events chan event<br/>バッファ 64"])
    T1["time.AfterFunc<br/>starttime"] -->|evStartTimeElapsed| CH
    T2["time.AfterFunc<br/>backoff"] -->|evBackoffElapsed| CH
    T3["time.AfterFunc<br/>stoptime"] -->|evStopTimeout| CH
    S["シグナル変換 goroutine<br/>SIGINT / SIGTERM / SIGHUP"] -->|evSignal| CH
    CH --> L["Run() のループ<br/>状態を書き換える唯一の場所"]
    L -->|"to()"| P["Process の state<br/>msg=transition を 1 行書く"]
```

イベントは 5 種。値を運ぶだけで振る舞いを持たない（[`event.go`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/event.go)）。

| イベント | 誰が送るか | 中身 |
|---|---|---|
| `evExited` | watcher goroutine | `id` / `gen` / `*os.ProcessState` / wait 自体のエラー |
| `evStartTimeElapsed` | `start()` が張るタイマー | `id` / `gen` |
| `evBackoffElapsed` | `startFailed()` が張るタイマー | `id` / `gen` |
| `evStopTimeout` | `stop()` が張るタイマー | `id` / `gen` |
| `evSignal` | `Run()` が張るシグナル変換 goroutine | 受けたシグナル（`syscall.Signal`）。shutdown か無視かはループが決める |

ループは `id`（`name:index`）から `Process` を引く表 `byID` を持つ。`Process` は自分の親（`ProgramGroup`）を知らない。

## 世代番号（gen）

タイマーは「発火するころには状況が変わっている」。プロセスが死んで上げ直されたあとに前の代のタイマーが発火して
**新しいプロセスを殺す**、というバグを必ず踏む。

そこで `Process` に `gen`（何代目の起動か）を持たせ、タイマーと watcher には発行時の `gen` を焼き込む。
受け取ったループは `Process` の今の `gen` と照合し、食い違えば黙って捨てる。あわせて「その状態のときにだけ意味があるイベントか」も見る
（`STARTING` でなければ `evStartTimeElapsed` は捨てる、など）。

```go
gen := p.NextGen()
time.AfterFunc(starttime, func() { c.events <- evStartTimeElapsed{id, gen} })
// ...
case evStartTimeElapsed:
    if p.Gen() != ev.gen || p.State() != process.Starting { continue } // 代が違う。捨てる
```

`gen` を進めるのは `start()` だけ。**停止処理で進めてはいけない。**
`stop()` で進めてから停止シグナルを送ると、そのプロセスの watcher が送る `evExited` まで「代が違う」と捨てられ、`STOPPING` から永久に抜けなくなる。

タイマーは取り消さない。`stoptime` の前にプロセスが死んでも `evStopTimeout` はあとから届くが、状態が `STOPPING` ではないので捨てられる。
`BACKOFF` を打ち切って `STOPPED` にしたときも同じで、残っている backoff のタイマーは状態が `BACKOFF` ではないので捨てられる。
もう一度 `BACKOFF` に戻るには `start()` を通るしかなく、そこで `gen` が進むので、古いタイマーが新しい代に化けることも無い。

## 死の回収は `cmd.Wait()` に一本化

プロセスごとに watcher goroutine を 1 本立て、`Start()` が返す `wait` 関数を 1 回だけ呼んで `evExited` を送る
（[`start`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/controller.go#L210-L239)）。
「起動失敗か、期待どおりの終了か、こちらが止めたのか」の判断は watcher ではせず、ループに任せる。

- `SIGCHLD` ハンドラは書かない。Go ランタイムが子プロセスを管理していて、`signal.Notify(SIGCHLD)` はそれと干渉する。`cmd.Wait()` が `wait4` するのでゾンビも残らない
- 定期的な tick（生存確認の巡回）も持たない。`cmd.Wait()` は死を取りこぼさないので、tick は保険以上の役割が無い
- `/proc` の存在で生死を判定しない。ゾンビは `/proc` に居る
- `exec.Cmd` は `wait` 関数の中にだけ居て、`Process` は `*os.Process` しか持たない（[`Start`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/process/process.go#L61-L72)）。`cmd.Wait()` が書き込む `cmd.ProcessState` をループ側から読めないようにするため（読めると `-race` に出る）
- 0 以外の終了コードやシグナル死は `*exec.ExitError` として返るが、それは「異常」ではないので剥がし、`evExited.err` には wait 自体の失敗だけを残す

## 遷移は 1 か所で

状態を変える口は [`to(lvl, p, next, attrs...)`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/controller.go#L194-L208) の 1 か所。
ここで `id` `from` `to` `gen`（と `pid`）に遷移ごとの属性を足し、`-l` のファイルに `msg=transition` の行として書く。状態機械のデバッグとイベントログが同じもの
（[イベントログ](Event-Log)）。遷移でない行（`spawn` `kill` `signal` `signal_error`）もループの中で書き、`startup` / `exit` は `Run()` の前後に `main` が書く。
ループの外の goroutine はログを書かない。

`Process.SetState` / `NextGen` / `NextRetries` は公開メソッドだが、呼んでよいのは `Controller` の決まった関数だけ。
いまはコメントで守っているだけで、型で強制する仕組みは無い。

## 既知の穴

- **`Run()` を抜けたあともタイマーは鳴る。** `time.AfterFunc` を取り消していないので、shutdown 後に `evStopTimeout` などが受け手のいない channel へ送られる。バッファ（64）が埋まると送信側の goroutine が残る。いまは `Run()` のあと `main` がすぐ終わるので実害は無いが、`Run()` を何度も呼ぶテストを書くときに直す
- **グループ宛の送信と pid の再利用。** `kill(-pid, sig)` は pidfd を通らない。watcher が回収してから `evExited` が届くまでの隙間に `stop` / `evStopTimeout` が走ると、再利用された pid のグループに送りうる。窓は小さいが 0 ではない
- `-race`（`make test`）で叩く `controller` のテストはまだ無い。`config` / `process` にはある
