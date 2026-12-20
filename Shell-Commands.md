# シェルのコマンドと出力

`taskmaster>` で打つコマンドの文法と、応答として端末に出す文面の仕様。
シェルとループの配線、解析の 3 段階、終了の流れは[制御シェル](Control-Shell)、状態の意味は[プロセスのライフサイクル](Process-Lifecycle)にある。

本家との比較は、supervisor 4.3.0 を `configs/supervisord.conf` と、即 `exit 1` する program などを足した設定で動かし、supervisorctl の出力を取ったもの。

## コマンド一覧

![8 つのコマンドと、ループに送るかどうか](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/commands.svg)

<details>
<summary>表で見る</summary>

| コマンド | 引数 | すること | ループに送るか |
|---|---|---|---|
| `status` | 対象を 0 個以上 | 対象のスナップショットを表示する。対象が 0 個なら全プロセス | 送る |
| `start` | 対象を 1 個以上 | 起動する | 送る |
| `stop` | 対象を 1 個以上 | 停止する | 送る |
| `restart` | 対象を 1 個以上 | 停止してから起動する | 送る |
| `reload` | なし | 設定ファイルを読み直し、差分を適用する | 送る |
| `quit` | なし | shutdown を始め、シェルを終える。Ctrl-D も同じ要求を送る | 送る |
| `logs` | 対象を 0 個以上 | 対象の出力を追い続け、`q` でプロンプトに戻る。対象が 0 個なら全プロセス | 送る（ループは対象を検証し、出力を破棄する program を知らせる行を返す） |
| `help` | コマンド名を 0 個か 1 個 | 使い方を表示する | 送らない |

</details>

- `stopall` は持たない
- `help` はループに送らない。shutdown 中でも表示できる
- 端末に出す文面は英語で、ASCII だけにする
- 応答も、[出力の多重化](Output-Multiplexing)のビュー層の行と同じ `rl.Stdout()` に書く

理由は[判断の一覧](Design-Decisions#コマンドと文面)。

## 対象の書き方

![対象の書き方と、引数を左から展開する順](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/targets.svg)

<details>
<summary>表で見る</summary>

| 書き方 | 指すもの | 例 |
|---|---|---|
| `name` | その program の全プロセス（index の昇順） | `workers` は `workers:0` 〜 `workers:3` |
| `name:index` | 1 プロセス | `workers:2` |
| `all` | 全 program の全プロセス（program 名の昇順、その中は index の昇順） | |

</details>

以下、`name` と `all` を**まとめ指定**、`name:index` を**個体指定**と呼ぶ。2 つは「何もしなかったプロセスを報告するか」が違う（[start / stop / restart](#start--stop--restart)）。

- 引数は左から順にプロセスへ展開し、2 回目以降に出てきた ID は捨てる。結果の行もこの順に並ぶ。`status workers:1 workers` は `workers:1` `workers:0` `workers:2` `workers:3` の順になる。ID を持たないエラーの行は捨てず、`status nosuch nosuch` は同じエラーの行を 2 回出す。`status` だけは、エラーの行を表の後ろにまとめる（[引数を付けたとき](#引数を付けたとき)）
- 同じ ID が個体指定とまとめ指定の両方に出てきたら、最初に出てきたときの指定で扱い、2 回目以降は捨てる。
  `healthy:0` が `RUNNING` のとき、`start healthy:0 healthy` は `healthy:0: ERROR (already RUNNING)` を出し、`start healthy healthy:0` は `healthy:0` の行を出さない。
  こうすると引数を左から 1 つずつ処理し、その場でプロセスを動かせる
- ID は `numprocs: 1` でも `healthy:0` なので、`:` の無い引数は常に program を指す。本家の `name:*` は受け付けない（[本家と違えるところ](Differences-From-Supervisord)）

## 解析のエラー

構文解析で見つかるエラーはシェルが表示し、その行は丸ごとループに送らない。

![構文解析のエラーと意味解析のエラーの扱いの違い](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/errors.svg)

| 入力 | 表示 |
|---|---|
| `foo` | `foo: unknown command (type "help")` |
| `start` | `start: requires a target` の次に、`help start` の 1 行目（使い方）を出す |
| `reload now` | `reload: takes no arguments` |
| `start :0` | `":0": missing program name` |
| `start workers:` | `"workers:": missing index after ':'` |
| `start workers:x` / `workers:-1` / `workers:+1` | `"workers:x": index must be a non-negative integer` |
| `start all:0` | `"all:0": all does not take an index` |
| `help start stop` | `help: takes at most one argument` |
| 空行、空白だけの行 | 何も出さない |

- 対象の誤りは、欠けている部分ごとに文面を分ける。対象は `%q` で引用符に入れて出す（理由は[判断の一覧](Design-Decisions#解析のエラーの出し方)）

意味解析のエラー（名前が無い、index が範囲外）はループが対象ごとに返す。ほかの対象はそのまま処理する。

エラーの行は `<対象>: ERROR (<理由>)` の形にそろえる。`ERROR` は大文字で、目で探しやすい。理由の文面は次の 4 つに限る。

| 理由 | いつ |
|---|---|
| `no such program` | `name` が設定に無い |
| `no such process, numprocs is N` | `name` はあるが、index が `0` 〜 `N-1` の外にある |
| `already <STATE>` | 個体指定で、すでに目的の状態にある（下の表） |
| `shutting down` | shutdown 中に `start` / `restart` / `reload` を受けた |

## 応答を返す時点

`start` / `stop` / `restart` は、遷移を 1 つ進めた直後に応答を返す。`RUNNING` や `STOPPED` になるまで待たない。
結果を確かめたいときは `status` を打つ。

待たない理由と本家との比較は[判断の一覧](Design-Decisions#応答を待たない理由)。

## `status`

### 行の形

```
taskmaster> status
NAME          STATE      PID       UPTIME   INFO
crashloop:0   RUNNING    1072951   3s
earlyexit:0   FATAL      -         -        exit status 1
healthy:0     RUNNING    1071044   7s
healthy:1     RUNNING    1071046   7s
manual:0      STOPPED    -         -        not started
oneshot:0     EXITED     -         -        exited 0s ago
reaper:0      STARTING   1073179   2s
slowstop:0    STOPPING   1071097   7s
stubborn:0    STOPPING   1071106   7s
workers:0     RUNNING    1071107   7s
workers:1     RUNNING    1071113   7s
workers:2     RUNNING    1071123   7s
workers:3     RUNNING    1071141   7s
```

`configs/taskmasterd.yaml` で起動し、7 秒後に `stop stubborn slowstop` を打った直後の 1 回分。`fullbuf` / `noisy` / `silent` の行は省いた。

![status の出力の列](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/status-columns.svg)

<details>
<summary>箇条書きで見る</summary>

1 行目が見出し行で、そのあとに 1 プロセス 1 行が続く。列は `NAME` `STATE` `PID` `UPTIME` `INFO` の 5 つ。

- 列は `text/tabwriter` でそろえる。各列の幅は、その応答に出る値の最長 + 3 桁
- `PID` と `UPTIME` を出すのは、子が存在する状態（`STARTING` / `RUNNING` / `STOPPING`）のときだけ。それ以外は `-`
- `INFO` は切り詰めない。起動失敗の理由（`exec` のエラー文）が長いときは端末が折り返す。`INFO` が空の行は、行末の空白を削る
- 見出し行は `kubectl get` と同じく大文字で、列の位置をそろえる。本家の supervisorctl は見出し行を出さない

</details>

### 引数を付けたとき

引数を 1 つ以上付けると、その引数が指すプロセスの行だけを出す。`kubectl get pods a b` が `a` と `b` だけを出すのと同じ。
引数が 0 個のときだけ全プロセスを出す。

```
taskmaster> status healthy
NAME        STATE     PID       UPTIME   INFO
healthy:0   RUNNING   1071044   7s
healthy:1   RUNNING   1071046   7s
taskmaster> status oneshot healthy:1
NAME        STATE     PID       UPTIME   INFO
oneshot:0   EXITED    -         -        exited 0s ago
healthy:1   RUNNING   1071046   8s
taskmaster> status workers:3 nosuch healthy:5 stubborn
NAME         STATE      PID       UPTIME   INFO
workers:3    RUNNING    1071141   8s
stubborn:0   STOPPING   1071106   8s
nosuch: ERROR (no such program)
healthy:5: ERROR (no such process, numprocs is 2)
```

- 行は引数の順に並ぶ。program 名の昇順に並べ直さない。`status oneshot healthy:1` は `oneshot:0` が先に出る
- 列の幅は、その応答に出る行だけから決める。`status healthy` と `status workers:3 … stubborn` では `NAME` 列の幅が違う
- エラーの行は、表の後ろに引数の順でまとめる（理由は[判断の一覧](Design-Decisions#応答の行)）
- 引数がすべてエラーなら、見出し行と表を出さず、エラーの行だけを出す

```
taskmaster> status nosuch
nosuch: ERROR (no such program)
```

### `UPTIME` と `INFO`

`UPTIME` は、直近の起動を試みた時刻（`Process.Start()` が `cmd.Start()` を呼ぶ直前）からの経過。

![経過時間の書き方](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/uptime-format.svg)

| 状態 | `INFO` | 例 |
|---|---|---|
| `STOPPED`（一度も起動していない） | `not started` | |
| `STOPPED` / `EXITED` | 子が最後に終わった時刻からの経過 | `stopped 12s ago`、`exited 5m ago` |
| `BACKOFF` / `FATAL` | 直近の起動失敗の理由。`exec` のエラー文か、`starttime` の前に終わったときの終わり方 | `exit status 1`、`terminated by signal 9`、`fork/exec /nonexistent: no such file or directory` |
| `STARTING` / `RUNNING` / `STOPPING` | 空 | |

- `BACKOFF` から `stop` した `STOPPED` で、子が一度も終わっていない（起動が毎回 `exec` で失敗した）ときは、`INFO` も空になる
- `UPTIME` の起点は `RUNNING` に入った時刻ではなく、`cmd.Start()` の直前の時刻。本家も fork の前に `laststart` を書く（`process.py` の `spawn`）。`RUNNING` に入った直後の `UPTIME` は `starttime` に等しい

### スナップショット（`process.Status`）

ループは `status` の要求を受けると、対象のプロセスごとに `process.Status` を作り、`process.Table(sts, time.Now())` で見出し行つきの行の列にして `reply` で返す。シェルは受け取った行をそのまま `rl.Stdout()` に書く。
`Table` は `now` を引数に取る純関数なので、経過時間の書き方は `now` を固定したテーブルテストで確かめられる。

フィールドは `internal/process/state.go` の `Status`。どのフィールドを `status` のどの列にどう出すかは、`internal/process/state_test.go` の `TestTable` と `TestStatus_cells` が固定している。
`Status` を作るためのフィールド（`started` / `stopped` / `spawnErr` / `startAfterStop`）も、書くのはループだけ。
`PID` を出す条件と、`Status` に入れない型は[不変条件](Invariants#イベントログと表示)にある。

### 時刻はモノトニック時計を持ったまま渡す

`Started` / `Stopped` には `time.Now()` の値をそのまま入れ、`Table` にも `time.Now()` をそのまま渡す。Go の `time.Time` は壁時計とモノトニック時計の両方の読みを持ち、`Sub` はモノトニック時計で計算する。
途中で壁時計が戻されても、`UPTIME` や `exited 5s ago` の経過は負にならない。

モノトニック時計の読みは `Round` / `Truncate` / `In` / `Local` / `UTC` で落ちる。これらは時刻を文字列にする直前にだけ使う。

本家は壁時計しか持たないので、時計が戻ったときの補正を自前で書いている（`rpcinterface.py` の `_interpretProcessInfo`、`process.py` の `_check_and_adjust_for_system_clock_rollback`）。

## `start` / `stop` / `restart`

### 状態ごとの動作

![今の状態ごとの start / stop / restart の動作と応答の行](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/state-matrix.svg)

<details>
<summary>表で見る</summary>

| 今の状態 | `start` | `stop` | `restart` |
|---|---|---|---|
| `STOPPED` / `EXITED` / `FATAL` | `retries` を 0 に戻して起動する | 何もしない（`already <STATE>`） | `start` と同じ |
| `STARTING` / `RUNNING` | 何もしない（`already <STATE>`） | 停止シグナルを送る | 停止シグナルを送り、予約を立てる |
| `BACKOFF` | 何もしない（`already BACKOFF`） | 再試行を取り消して `STOPPED` にする | `STOPPED` にして、`retries` を 0 に戻して起動する |
| `STOPPING` | 予約を立てる | 予約があれば外す。無ければ何もしない（`already STOPPING`） | 予約を立てる |

</details>

- 予約は `startAfterStop`。`STOPPED` に入った時点で立っていれば、外してから `retries` を 0 に戻して起動する。shutdown が始まったら全プロセスの予約を外す
- シェルからの起動では `retries` を 0 に戻す（理由は[判断の一覧](Design-Decisions#シェルからの起動で-retries-を-0-に戻す)）
- シェルからの起動と停止には `by=shell` を付ける。予約による起動には予約を立てた側の `by` を付けるので、`restart` と `STOPPING` 中の `start` の予約による起動は `by=shell`（[イベントログ](Event-Log)）

### 応答の行

```
taskmaster> start manual healthy:0 nosuch
manual:0: starting (pid 48301, gen 1)
healthy:0: ERROR (already RUNNING)
nosuch: ERROR (no such program)
taskmaster> stop stubborn
stubborn:0: stopping (SIGTERM, SIGKILL in 5.0s)
taskmaster> start stubborn
stubborn:0: will start after stop
taskmaster> stop healthy
healthy:0: stopping (SIGTERM, SIGKILL in 10.0s)
healthy:1: stopping (SIGTERM, SIGKILL in 10.0s)
taskmaster> start oneshot
oneshot: nothing to start
```

行の形は、`internal/controller/request_test.go` の `TestRequest_Start` / `TestRequest_Stop` / `TestRequest_Restart` / `TestRequest_Reservation` が全部の場合について固定している。
何もしなかったプロセスは、個体指定なら `<ID>: ERROR (already <STATE>)` を出し、まとめ指定なら行を出さない。まとめ指定で 1 プロセスも対象にならなかった引数には `<引数>: nothing to <cmd>` を出す。

- `restart` はどの状態のプロセスにも何かするので、`already <STATE>` と `nothing to restart` を出さない。`BACKOFF` からの `restart` は、その場で起動するので `starting` か `spawn failed` の行になる
- 予約を外したときの行は、予約を立てたのが `restart` でも `STOPPING` 中の `start` でも `restart cancelled` になる

- `spawn failed` の行が出るのは、`Process.Start()` がエラーを返したとき（実行ファイルが無い、権限が無い、`workingdir` が無い）。
  プロセスは `STARTING` を通って `BACKOFF` に入っているので、`<STATE>` は `BACKOFF`、`startretries: 0` なら `FATAL` になる。`<理由>` は `Process.Start()` のエラー文そのままで、`status` の `INFO` にも同じ文が出る（[`UPTIME` と `INFO`](#uptime-と-info)）
- `spawn failed` には `ERROR` を付けない。`ERROR` は要求を実行しなかったときだけに使い、理由を[解析のエラー](#解析のエラー)の 4 つに限る
- `umask` を指定した program は、踏み台の exec が成功するので、実行ファイルが無くても `starting` を返す。踏み台が exec に失敗して `exit status 127` で終わり、`BACKOFF` に入るのはそのあと。
  起動後の失敗は応答に載らないので、`status` で見る（[応答を返す時点](#応答を返す時点)）
- まとめ指定の引数に `nothing to <cmd>` を出すのは、その引数が展開したプロセスのどれにも行が出ず、どれも前の引数で扱われていなかったときだけ。
  `start healthy:0 healthy` で `healthy` のプロセスが `healthy:0` だけなら、`healthy:0` は前の引数で扱われているので `healthy: nothing to start` は出さない

- シグナルは名前で出す（`SIGTERM`）。イベントログは番号で書く（`stopsignal=15`）。
  名前の表は、設定の `stopsignal` が受け付ける 7 つ（`TERM` `HUP` `INT` `QUIT` `KILL` `USR1` `USR2`）に、死因として出うる `SEGV` `ABRT` `BUS` `FPE` `ILL` `PIPE` `ALRM` を足したもので、表に無いものは `signal 31` と番号で出す

## `reload`

```
taskmaster> reload
batch: resized (2 -> 4)
newprog: added
oldprog: removed
workers: changed
11 unchanged
```

- program 名の昇順に、変わった program を 1 行ずつ `added` / `changed` / `removed` / `resized` で出し、最後に変わらなかった program の数を出す。1 つも変わらなければ `no changes` だけ出す
- `resized` は `numprocs` だけが変わった program で、行に前後の `numprocs` を出す。残る index のプロセスは再起動しない
- 設定ファイルが読めない、検証に通らない、出力先を開けないときは `reload: ERROR (<エラー文>)` を出し、何も適用しない。`<エラー文>` は起動時の設定エラーと同じ文面（`taskmasterd.yaml: line 4: unknown field "cmdd"`）
- 応答は差分を適用し始めた時点で返す。`changed` の program が止まって起動し直すのを待たない（[応答を返す時点](#応答を返す時点)）
- どのプロセスを止め、どのプロセスを起動したかは応答に出さない。`status` か、イベントログの `by=reload` の行で見る
- 本家の `update` と同じ形で、語は `available` / `changed` / `disappeared` から変えている
- 行の形は `internal/controller/reload_test.go` の `TestReload_Lines` が固定している

差分の分け方と、状態ごとに何をするかは[設定の再読み込み](Config-Reload)。

## `logs`

```
taskmaster> logs web healthy:0
web:0/4101      | ready
web:1/4102      | ready
healthy:0/40210 | tick=1
web:0/4101      ! retrying db connection
-- logs: web healthy:0 (q: back) --
```

- 対象の書き方は `status` と同じ。対象が 0 個なら全プロセス。行の形は[出力の多重化](Output-Multiplexing#ビュー層--人間が読む)のビュー層の書式
- 打った後の出力だけを出す。それより前の出力は出力ファイルで見る
- 一番下の行は案内で、プロンプトの代わりに出す。ログの行は案内の上に足され、案内は常に一番下に残る
- `q` か Ctrl-C でプロンプトに戻る。ほかのキーは何もしない。Ctrl-D も何もせず、追従中に `quit` にはならない
- 追従中に stdin が閉じると（パイプの中身を読み切った、端末が閉じた）、`quit` と同じ要求を送る
- 戻るときに打った `q` は履歴に残さない

対象はループが `status` と同じ規則で検証する。エラーがあれば、エラーの行を出して追従を始めない。

```
taskmaster> logs web nosuch
nosuch: ERROR (no such program)
taskmaster>
```

対象に出力を破棄する program（`stdout:` か `stderr:` が空）が含まれていたら、追従を始める前に知らせる。行は program ごとに 1 つ。

```
taskmaster> logs silent web
silent: stdout and stderr are discarded
web:0/4101      | tick=12
-- logs: silent web (q: back) --
```

- `stdout:` だけが空なら `stdout is discarded`、`stderr:` だけが空なら `stderr is discarded` を出す。行の形は `internal/controller/logs_test.go` の `TestRequest_Logs` が固定している
- 追従している間に reload で `numprocs` が増えると、増えたプロセスの行も出る。対象は ID の一覧ではなく、program 名と index の照合で持つ
- 追従している間に shutdown が始まると（別の端末からの `kill -TERM` など）、シェルは view への登録を外して終わる

### 追従している間も `Readline()` の中にいる

`logs` は、`Readline()` を抜けて自分で端末を読むことはしない。プロンプトを案内に差し替え、readline の `FuncFilterInputRune` で押されたキーを選り分けて、`Readline()` の中で追従する。
`q` と Ctrl-C は Enter（`CharEnter`）に置き換えて `Readline()` を戻らせ、ほかのキーは捨てる。
Esc はフィルタまで届かないので、追従をやめるキーにできない。readline の端末の層は、Esc をエスケープシーケンスの始まりとして取り込み、次のキーと合わせて読む（[terminal.go#L200-L205](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L200-L205)）。`Readline()` が戻ったら、view への登録を外してプロンプトを元に戻す。

readline の `ioloop()` は、キーの処理より先にこのフィルタを呼ぶ（[operation.go#L113-L121](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L113-L121)）。

`Readline()` を抜けない理由は[判断の一覧](Design-Decisions#logs-の追従中も-readline-から出ない)。

readline は 1 回の `Write` のたびに案内の行を描き直す。そのため、view の書く goroutine はたまった行をまとめて 1 回の `Write` で書く（[出力の多重化](Output-Multiplexing#登録)）。

## `quit` と Ctrl-D

```
taskmaster> quit
shutting down: stopping 15 processes, up to 10.0s
```

- `quit` の応答は、停止シグナルを送ったプロセスの数と、そのうち最も遅い SIGKILL までの残り時間
- 数えるのは、その `quit` で停止シグナルを送ったプロセスだけ。前から `STOPPING` のプロセスは数えず、shutdown が始まったあとの `quit` は `stopping 0 processes, up to 0.0s` を返す。そのため、taskmasterd が終わるまでの待ちは表示より長くなることがある
- Ctrl-D も `quit` と同じ要求を送り、同じ行を出す
- stdin が閉じたとき（パイプの中身を読み切った、端末が閉じた）も、Ctrl-D と同じ要求を送る
- 行を出したあと、シェルは `Readline()` を呼ばずに終了する。子が止まる様子は端末に出さない。見たければイベントログを `tail -f` する
- shutdown がシグナル（別の端末からの `kill -TERM`）で始まったときは、シェルはプロンプトを出し続ける。`status` と `stop` はそのまま使え、`start` / `restart` / `reload` は `ERROR (shutting down)` を返す

## `help`

```
taskmaster> help
status  [<target>...]  show status (all processes when no target)
start   <target>...    start processes
stop    <target>...    stop processes
restart <target>...    stop processes, then start them
reload                 reread the config file and apply the changes
quit                   stop all processes and exit (also Ctrl-D)
logs    [<target>...]  follow output of processes (q to go back)
help    [<command>]    show this list, or details of <command>

<target> is <name>, <name>:<index> or all
```

```
taskmaster> help start
start <target>...
  Start processes that are STOPPED, EXITED or FATAL.
  A STOPPING process starts after it reaches STOPPED.
  <name> and all skip processes that are already started.
  <name>:<index> reports them as an error.
  Returns when the process enters STARTING. Use status to see if it reaches RUNNING.
```

```
taskmaster> help logs
logs [<target>...]
  Follow stdout and stderr of processes (all processes when no target).
  Each line starts with <name>:<index>/<pid>, then | for stdout or ! for stderr.
  Press q or Ctrl-C to go back to the prompt.
  Output written before logs is in the output files.
```

- 一覧は 1 コマンド 1 行で、使い方と 1 行の説明を並べる
- `help <command>` の 1 行目は使い方で、`start: requires a target` のあとにも同じ行を出す
- 一覧の順、使い方、説明は、ディスパッチ表の 1 エントリ（名前・引数の数・使い方・説明・詳細）から作る。補完器が対象を候補に出すかどうかと、引数の数の検査も同じ表から引く（[補完](Control-Shell#補完)）
- `help foo` は `foo: unknown command (type "help")` を出す
- 一覧と `help start` / `help logs` の文面は `internal/controller/shell_test.go` の `TestHelpText` が、解析のエラーの文面は同じファイルの `TestParseLine` が固定している

## 未決

- `status` に何を足すか。`gen`（イベントログの行を `grep 'id=crashloop:0 .* gen=12 '` で引ける）、`EXITED` の終了コードと `exitcodes` との照合結果（本家は `EXITED   Oct 25 11:06 PM` としか出さない）、秒までの時刻（イベントログの `time=` と突き合わせられる）、`BACKOFF` / `STARTING` の `retry <n>/<startretries>` と次のタイマーまでの残り時間、予約が立っている `STOPPING` の `then start` が候補。
  どれも `Process` に、今の状態に入った時刻・次にタイマーで起きる時刻・直近の終わり方（終了コード、シグナル、`exitcodes` との照合結果）を持たせる必要がある
- `reply` を文字列の列のままにするか、`[]Status` にして整形をシェルに移すか。シェルに移すと、ループが表示の形と現在時刻に依存しなくなる。
  一方、`Table` は `now` を引数に取る純関数なので、整形のテストにループを動かす必要は今も無い。`quit` の応答の数と残り時間をシェルで作るなら `Status` が要る
- `reload` の `changed` に、どの設定項目が変わったか（`numprocs` `umask` など）を出すか。出せば再起動された理由が分かるが、`Program` の比較を項目ごとに書く必要がある
