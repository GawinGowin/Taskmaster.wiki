# プロセスのライフサイクル

taskmasterd が子プロセス 1 つをどう扱うか。状態は 7 つで、名前は本家 supervisor と同じ（`UNKNOWN` は持たない）。
状態を持つのは `Process`（`name:index` の枠）で、書き換えるのは `Controller` のループ 1 本だけ（[並行モデル](Concurrency-Model)）。

## 状態遷移

![7 つの状態と、状態の間の遷移](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/states.svg)

| 状態 | 意味 | 終端 |
|---|---|---|
| `STOPPED` | まだ起動していない、または止めた | ○ |
| `STARTING` | 起動した。`starttime` 秒経つまでは「起動成功」と見なさない | |
| `RUNNING` | 正常稼働中 | |
| `BACKOFF` | `starttime` 未満で死んだ。待ってから再試行する | |
| `STOPPING` | 停止シグナルを送った。死ぬのを待っている | |
| `EXITED` | `RUNNING` から死んだ。期待どおりかどうかは `exitcodes` 次第 | ○ |
| `FATAL` | 起動失敗が続いたので諦めた | ○ |

「終端」は shutdown の完了判定に使う（後述）。定義は `internal/process/state.go`。

## プロセスが死んだときの判断は 4 通り

プロセスが死んだと分かったとき、そのときの状態で処理が変わる（`internal/controller/controller.go` の `Run()` の `evExited`）。

![プロセスが死んだときの状態ごとの判断と、そのあとの状態](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/death.svg)

<details>
<summary>箇条書きで見る</summary>

1. `STARTING` 中に、起動から `starttime` 未満で死んだら起動失敗。終了コードが `exitcodes` に載っていても起動失敗として扱う。`startretries` を消費するのはここだけ。起動から終了までが `starttime` 以上なら、`starttime` のタイマーのイベントより先に届いても `RUNNING` に進めてから 2 の扱いにする
2. `RUNNING` から死んだら `autorestart` で決める。`never` は再起動しない。`always` は必ず再起動する。`unexpected` は、`exitcodes` に無い終了コードか、シグナルで死んだときだけ再起動する。どの場合も一度 `EXITED` を通す
3. `STOPPING` から死んだら `STOPPED` に入り、自動では再起動しない。こちらが止めたプロセスだから。起動の予約が立っていれば、`STOPPED` に入ったあとで起動する（[シェルからの操作](#シェルからの操作)）
4. shutdown 中は何があっても再起動しない

</details>

シグナルで死んだ場合は常に「期待しない終了」。終了コードとシグナルによる死の区別は `os.ProcessState` から取る（`internal/controller/controller.go` の `death` / `isExpected`）。

> [!IMPORTANT]
> **`startretries` は「起動に失敗した」回数であって「再起動した」回数ではない。**
> 一度 `starttime` を超えて `RUNNING` に入ると失敗の数は 0 に戻るので、「起動 → 数秒後にクラッシュ」を繰り返すプロセスは
> `autorestart` の条件を満たす限り無限に再起動される。`FATAL` になるのは「`starttime` を満たせないまま失敗が
> `startretries` 回を超えたとき」だけ。本家 supervisor と同じ扱い。

## 起動失敗と backoff

起動に失敗するたびに `BACKOFF` に入り、失敗回数 × 500 ms 待ってから起動し直す（0.5 秒、1 秒、1.5 秒…と線形に伸びる）。
失敗回数が `startretries` を超えたら `FATAL`。`startretries: 3` なら起動を 4 回試して諦める。

![startretries: 3 の program が起動に失敗し続けて FATAL になるまで](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/backoff.svg)

`exec` 自体の失敗（実行ファイルが無い、権限が無い、`workingdir` が無い）も同じ経路を通る。`STARTING` に入ったあとで失敗した扱いになり、
`FATAL` には直接移らない。

実装は `internal/controller/controller.go` の `startFailed`。本家との待ち時間の違いは[本家と違えるところ](Differences-From-Supervisord)。

## 停止は 3 段階

![停止の 3 段階と、STOPPED になる時点](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/stop-timeline.svg)

<details>
<summary>箇条書きで見る</summary>

1. `stopsignal`（既定 `TERM`）をプロセスグループに送る
2. `stoptime`（既定 10 秒）待つ
3. まだ生きていたら `SIGKILL` を、これもグループに送る

</details>

子は起動時に自分のプロセスグループのリーダーになっている（`Setpgid`）ので、`kill(-pid, sig)` がそのまま「その子のプロセスグループ全体」を指し、
`sh -c` 経由などで持った孫まで届く。常にグループ宛にする理由は[本家と違えるところ](Differences-From-Supervisord)。

![停止シグナルと SIGKILL はプロセスグループ宛に送り、孫まで届く](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/process-group.svg)

`stoptime` 内に死ねば `STOPPED`。過ぎれば `SIGKILL` を送り、死んだ時点で `STOPPED`。どちらも `EXITED` ではなく `STOPPED` になる。
`BACKOFF` で待っているプロセスを止める場合はプロセスが存在しないので、再試行を取り消してそのまま `STOPPED` にする。

実装は `internal/controller/controller.go` の `stop` と `sendSignal`。
送れなかったときは `msg=signal_error` を書いて続ける（送り先がすでにいない `ESRCH` なら INFO、それ以外は ERROR）。

## shutdown（SIGINT / SIGTERM）

taskmasterd 自身が `SIGINT` か `SIGTERM` を受けると shutdown に入る（`internal/controller/controller.go` の `Run()` の `evSignal`）。

![shutdown の 3 つの手順と、全プロセスが終端状態になるまで](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/process-lifecycle/shutdown.svg)

<details>
<summary>箇条書きで見る</summary>

1. shutdown フラグを立てる。以後、死んだプロセスを再起動しない
2. すべてのプロセスを上の手順で停止する（program 名の昇順）
3. 全プロセスが終端状態（`STOPPED` / `EXITED` / `FATAL`）になったらループを抜けて終了する

</details>

ループを抜けるのは shutdown のときだけ。**全 program が自然に終わっても taskmasterd は終わらず、次のシグナルを待ち続ける**。
2 回目の `SIGINT` / `SIGTERM` は `msg=signal action=ignore reason=already_shutting_down` を書いて無視する。`SIGHUP` は shutdown ではなく
設定の再読み込み（reload）の合図で、`msg=signal action=reload` を書いて差分を適用する（[設定の再読み込み](Config-Reload)）。shutdown 中の `SIGHUP` は `action=ignore reason=already_shutting_down` を書いて無視する。

## シェルからの操作

シェルの `start` / `stop` / `restart` と、設定の再読み込み（[reload](Config-Reload)）も、上の図の遷移だけを使う。新しい状態は増やさない。

- シェルからの起動は、`retries` を 0 に戻してから `start()` を呼ぶ（理由は[判断の一覧](Design-Decisions#シェルからの起動で-retries-を-0-に戻す)）
- `restart` と、`STOPPING` 中の `start` と、設定が変わったプロセスへの reload は、プロセスに予約（`startAfterStop`）を立てる。`STOPPED` に入った時点で予約が立っていれば、外して起動する。`stop` と shutdown は予約を外す
- 予約を見るのは `STOPPING → STOPPED` の遷移だけ。`STOPPED` へのもう 1 つの入り方である `BACKOFF → STOPPED` を通るのは shutdown と `stop` と `restart` と reload で、
  shutdown と `stop` と、設定から消えたプロセスへの reload は予約を外す。`restart` と、設定が変わったプロセスへの reload は、予約を経由せずにその場で起動する
- 応答は遷移を 1 つ進めた直後に返し、`RUNNING` や `STOPPED` になるまで待たない

状態ごとに何をするかの表と、端末に出す文面は[シェルのコマンドと出力](Shell-Commands#start--stop--restart)。

## 遷移のログ

状態が変わるたびに、`-l` のファイルに `msg=transition` の行が 1 行出る。`gen=N` は何回目の起動か。
属性の意味とレベルの付け方と、起動から shutdown までの行の例は[イベントログ](Event-Log)。
