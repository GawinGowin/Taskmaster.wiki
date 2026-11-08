# シェルのコマンドと出力

`taskmaster>` で打つコマンドの文法と、応答として端末に出す文面の仕様。
シェルとループの配線、解析の 3 段階、終了の流れは[制御シェル](Control-Shell)、状態の意味は[プロセスのライフサイクル](Process-Lifecycle)にある。

本家との比較は、supervisor 4.3.0 を `configs/supervisord.conf` と、即 `exit 1` する program などを足した設定で動かし、supervisorctl の出力を取ったもの。

## コマンド一覧

| コマンド | 引数 | すること | ループに送るか |
|---|---|---|---|
| `status` | 対象を 0 個以上 | 対象のスナップショットを表示する。対象が 0 個なら全プロセス | 送る |
| `start` | 対象を 1 個以上 | 起動する | 送る |
| `stop` | 対象を 1 個以上 | 停止する | 送る |
| `restart` | 対象を 1 個以上 | 停止してから起動する | 送る |
| `reload` | なし | 設定ファイルを読み直し、差分を適用する | 送る |
| `quit` | なし | shutdown を始め、シェルを終える。Ctrl-D も同じ要求を送る | 送る |
| `help` | コマンド名を 0 個か 1 個 | 使い方を表示する | 送らない |

- `stopall` は持たない。`stop all` と同じ動作に 2 つ目の名前を付けることになり、`start` と `restart` にだけ `all` 版が無い理由も説明できなくなる
- `help` はループに送らない。文面はディスパッチ表から作れて、`Controller` の状態を読まないから。shutdown 中でも表示できる
- 端末に出す文面は英語で、ASCII だけにする。列を揃えるときにバイト数と表示幅が一致する。日本語を混ぜると 1 文字が 2 桁を占め、`len()` で幅を数えられない
- 応答も `rl.Stdout()` に書く。非同期の出力（[出力の多重化](Output-Multiplexing)のビュー層）と書き込み口を 1 つにそろえる

## 対象の書き方

| 書き方 | 指すもの | 例 |
|---|---|---|
| `name` | その program の全プロセス（index の昇順） | `workers` は `workers:0` 〜 `workers:3` |
| `name:index` | 1 プロセス | `workers:2` |
| `all` | 全 program の全プロセス（program 名の昇順、その中は index の昇順） | |

以下、`name` と `all` を**まとめ指定**、`name:index` を**個体指定**と呼ぶ。2 つは「何もしなかったプロセスを報告するか」が違う（[start / stop / restart](#start--stop--restart)）。

- 引数は左から順にプロセスへ展開し、2 回目以降に出てきた ID は捨てる。結果の行もこの順に並ぶ。`status workers:1 workers` は `workers:1` `workers:0` `workers:2` `workers:3` の順になる。ID を持たないエラーの行は捨てず、`status nosuch nosuch` は同じエラーの行を 2 回出す。`status` だけは、エラーの行を表の後ろにまとめる（[引数を付けたとき](#引数を付けたとき)）
- 同じ ID が個体指定とまとめ指定の両方に出てきたら、個体指定として扱う。行の位置は、その ID が最初に出てきた引数の位置のまま。
  `healthy:0` が `RUNNING` のとき、`start healthy healthy:0` と `start healthy:0 healthy` はどちらも `healthy:0: ERROR (already RUNNING)` の 1 行になる。
  打った順で `already <STATE>` が出たり出なかったりしないようにするため
- 本家は `status workers` を `workers: ERROR (no such process)` で拒み、グループ全体を指すには `workers:*` と書かせる（実測）。
  本家では `process_name` の書き方しだいで `name` そのものがプロセス名になりうるので、`:` の無い引数がプロセスかグループかを決められない。
  taskmaster の ID は `numprocs: 1` でも `healthy:0` なので、`:` の無い引数は常に program を指す。`name:*` は受け付けない

## 解析のエラー

構文解析で見つかるエラーはシェルが表示し、その行は丸ごとループに送らない。
`stop healthy workers:x` で `healthy` だけが止まると、打った人はどこまで実行されたかを確かめる手間を負う。

| 入力 | 表示 |
|---|---|
| `foo` | `foo: unknown command (type "help")` |
| `start` | `start: requires a target` の次に、`help start` の 1 行目（使い方）を出す |
| `reload now` | `reload: takes no arguments` |
| `start :0` | `":0": missing program name` |
| `start workers:` | `"workers:": missing index after ':'` |
| `start workers:x` / `workers:-1` / `workers:+1` | `"workers:x": index must be a non-negative integer` |
| `start all:0` | `"all:0": all does not take an index` |
| 空行、空白だけの行 | 何も出さない |

- 対象の誤りは、欠けている部分ごとに文面を分ける。`invalid target` の 1 種類にまとめると、打った人が `:` の前と後ろのどちらが悪いかを自分で見比べることになる
- 対象は `%q` で引用符に入れて出す。`workers:` の末尾の `:` のように、文面の区切りと紛れる文字が見分けられる

意味解析のエラー（名前が無い、index が範囲外）はループが対象ごとに返す。ほかの対象はそのまま処理する。
本家も同じで、`status test nosuch` は `nosuch: ERROR (no such process)` を出したうえで `test` の行も出す（実測）。本家はエラーの行を表の前に出す。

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

本家の supervisorctl は待つ。実測では、`start stubborn` は `startsecs` の 1 秒後に `stubborn: started` を返し、
`stop stubborn` は `stopwaitsecs` の 5 秒後に `stubborn: stopped` を返した。即 `exit 1` する program の `start` は `FATAL` になるまで 2 秒待ち、`ERROR (spawn error)` を返した。

taskmasterd が待たない理由は 2 つある。

1 つ目は Ctrl-C の行き先。応答を待つ間、シェルは `Readline()` の外にいる。そこで押した Ctrl-C は端末ドライバが SIGINT に変え、taskmasterd 全体が shutdown する（[Ctrl-C とシグナル](Control-Shell#ctrl-c-とシグナル)）。
`stubborn` の `stop` で 5 秒待たされ、待つのをやめるつもりで Ctrl-C を押すと、全 program が止まる。本家は supervisorctl だけが終わるので、待たせても失うものが少ない。

2 つ目はループの構造。待つには、ループが `reply` を目的の状態になるまで持ち続け、遷移のたびに照合する必要がある。
目的の状態に着かない場合（`start` した program を `reload` が消した、shutdown が始まった）にも、誰かが `reply` に答えなければシェルが取り残される。

## `status`

### 行の形

```
taskmaster> status
ID           STATE     DESCRIPTION
crashloop:0  RUNNING   pid 48213, gen 12, uptime 0:00:03
earlyexit:0  BACKOFF   exit 1 after 0.1s, retry 2/2 in 1.0s
healthy:0    RUNNING   pid 48190, gen 1, uptime 1:02:11
healthy:1    RUNNING   pid 48191, gen 1, uptime 1:02:11
manual:0     STOPPED   not started
oneshot:0    EXITED    exit 0 (expected), at 20:01:14
reaper:0     STARTING  pid 48240, gen 3, RUNNING in 0.4s
slowstop:0   STOPPING  pid 48230, gen 1, SIGKILL in 4.5s
stubborn:0   STOPPING  pid 48231, gen 1, SIGKILL sent
workers:0    RUNNING   pid 48195, gen 1, uptime 1:02:11
workers:1    RUNNING   pid 48196, gen 1, uptime 1:02:11
workers:2    RUNNING   pid 48197, gen 1, uptime 1:02:11
workers:3    RUNNING   pid 48198, gen 1, uptime 1:02:11
```

`configs/taskmasterd.yaml` で動かしている途中の 1 回分。`noisy` / `silent` / `fullbuf` の行は省いた。

1 行目が見出し行で、そのあとに 1 プロセス 1 行が続く。列は ID・状態・説明欄の 3 つで、見出しはそれぞれ `ID` `STATE` `DESCRIPTION`。

- ID 列の幅は、その応答に含まれる ID の最長 + 2 桁。見出しの `ID` は 2 桁で、どの ID より短いので幅に影響しない。状態列は 10 桁で固定（最長の `STARTING` / `STOPPING` が 8 桁）。
  本家は ID 列を最低 30 桁取るが、taskmaster の ID は短く、30 桁取ると 80 桁の端末で説明欄が折り返す
- 説明欄は切り詰めない。起動失敗の理由（`exec` のエラー文）が長いときは端末が折り返す
- 見出し行は `kubectl get` と同じく大文字で、列の位置をそろえる。本家の supervisorctl は見出し行を出さない

### 引数を付けたとき

引数を 1 つ以上付けると、その引数が指すプロセスの行だけを出す。`kubectl get pods a b` が `a` と `b` だけを出すのと同じ。
引数が 0 個のときだけ全プロセスを出す。

```
taskmaster> status healthy
ID         STATE     DESCRIPTION
healthy:0  RUNNING   pid 48190, gen 1, uptime 1:02:11
healthy:1  RUNNING   pid 48191, gen 1, uptime 1:02:11
taskmaster> status oneshot healthy:1
ID         STATE     DESCRIPTION
oneshot:0  EXITED    exit 0 (expected), at 20:01:14
healthy:1  RUNNING   pid 48191, gen 1, uptime 1:02:11
taskmaster> status workers:3 nosuch healthy:5 stubborn
ID          STATE     DESCRIPTION
workers:3   RUNNING   pid 48198, gen 1, uptime 1:02:11
stubborn:0  STOPPING  pid 48231, gen 1, SIGKILL sent
nosuch: ERROR (no such program)
healthy:5: ERROR (no such process, numprocs is 2)
```

- 行は引数の順に並ぶ。program 名の昇順に並べ直さない。`status oneshot healthy:1` は `oneshot:0` が先に出る
- ID 列の幅は、その応答に出る ID だけから決める。`status healthy` では `healthy:0` の 9 桁 + 2 桁で 11 桁になる
- エラーの行は、表の後ろに引数の順でまとめる。表の途中にエラーの行を挟むと、列のそろった行が分断されて読みにくい。kubectl も見つからなかった名前のエラーを表とは別に出す
- 引数がすべてエラーなら、見出し行と表を出さず、エラーの行だけを出す

```
taskmaster> status nosuch
nosuch: ERROR (no such program)
```

### 説明欄

| 状態 | 説明欄 | 例 |
|---|---|---|
| `STOPPED`（一度も起動していない） | `not started` | |
| `STOPPED` | `stopped at <時刻>`。一度でも終わっていれば、直近の `(<終わり方>)` を足す | `stopped at 20:01:14 (exit 143)`、`stopped at 20:05:02 (killed by SIGKILL)` |
| `STARTING` | `pid`、`gen`、`RUNNING in <残り>`。再試行中なら `retry <n>/<startretries>` を足す | `pid 48240, gen 3, RUNNING in 0.4s, retry 1/3` |
| `RUNNING` | `pid`、`gen`、`uptime` | `pid 48190, gen 1, uptime 1:02:11` |
| `BACKOFF` | `<終わり方>`、`retry <n>/<startretries> in <残り>` | `exit 1 after 0.1s, retry 2/3 in 1.0s` |
| `STOPPING` | `pid`、`gen`、`SIGKILL in <残り>`。SIGKILL を送ったあとは `SIGKILL sent`。restart の予約があれば `then start` を足す | `pid 48231, gen 1, SIGKILL in 3.0s, then start` |
| `EXITED` | `<終わり方> (expected)` か `(unexpected)`、`at <時刻>` | `exit 42 (unexpected), at 20:01:14` |
| `FATAL` | `<終わり方>`、`gave up after <startretries + 1> attempts`、`at <時刻>` | `exec: "nosuch": executable file not found in $PATH, gave up after 4 attempts, at 20:01:08` |

`<終わり方>` は次のどれか 1 つ。`BACKOFF` と `FATAL` では、起動からの経過を `after <秒>` で足す。

| 終わり方 | 表記 |
|---|---|
| 終了コードで終わった | `exit 42` |
| シグナルで死んだ | `killed by SIGSEGV` |
| 起動できなかった | `exec` のエラー文そのまま |
| `wait` が失敗した | `wait: <エラー文>` |

`STOPPED` の時刻は `Since`、`EXITED` と `FATAL` の時刻は `LastExit.At` を使う。`BACKOFF` から止めたときは終了を伴わないので、`STOPPED` には `Since` しか使えない。

時間の書き方は 3 種類ある。

| 何を | 書き方 |
|---|---|
| 時刻 | ローカルタイムで、今日なら `15:04:05`、それ以外は `2006-01-02 15:04:05` |
| uptime | `H:MM:SS`。24 時間を超えたら `3d 4:05:06` |
| 残り時間、起動からの経過 | 秒で小数 1 桁（`0.5s`、`12.0s`） |

- 時刻を秒まで出すのは、[イベントログ](Event-Log)の `time=` と突き合わせるため。本家は `Oct 25 11:06 PM` と分までしか出さないので、同じ分の中で起きた遷移のどれかを status から特定できない
- 残り時間に小数を付けるのは、backoff の単位が 500 ms だから。整数秒で出すと、`retry 1/3 in 0s` が 0.5 秒続く
- `pid` と `gen` を出すのは、イベントログの行を引けるようにするため（`grep 'id=crashloop:0 .* gen=12 '`）
- `EXITED` に終了コードと `exitcodes` との照合結果を出すのは、本家が出さないから。本家は `exit 42` した program も `EXITED   Oct 25 11:06 PM` としか出さず（実測）、期待どおりの終了だったかを知るにはログを開く必要がある
- `BACKOFF` と `FATAL` には、本家の `Exited too quickly (process log may have details)` の代わりに、終了コードと起動からの経過を出す。`starttime` に対してどれだけ足りなかったかが分かる
- `FATAL` の試行回数は `startretries + 1` で計算する。`FATAL` へ遷移するとき `retries` は 0 に戻るので、`retries` からは出せない
- `uptime` の起点は `RUNNING` に入った時刻ではなく、`Process.Start()` が `cmd.Start()` を呼ぶ直前の時刻。本家も fork の前に `laststart` を書く（`process.py` の `spawn`）。`RUNNING` に入った直後の uptime は `starttime` に等しい

### スナップショット（`process.Status`）

`status` の応答で返すのは `process.Status` の値の列。ループは文字列を作らない。整形はシェル側で、`now` を引数に取る純関数が行う。
ループが表示の形を知らずに済み、整形は `now` を固定したテーブルテストで確かめられる。

| フィールド | 型 | 中身 |
|---|---|---|
| `ID` | `string` | `name:index` |
| `State` | `State` | |
| `Gen` | `uint64` | 何回目の起動か |
| `Pid` | `int` | 直近に起動した子の pid。子が終わったあとも最後の値が残る。一度も起動していなければ 0 |
| `Since` | `time.Time` | 今の状態に入った時刻。一度も遷移していなければゼロ値 |
| `Started` | `time.Time` | 直近に起動を試みた時刻（`cmd.Start()` の直前）。uptime の起点 |
| `Deadline` | `time.Time` | 次にタイマーで起きることの時刻。`STARTING` なら `RUNNING` になる時刻、`BACKOFF` なら再起動する時刻、`STOPPING` なら SIGKILL を送る時刻。それ以外の状態と、SIGKILL を送ったあとはゼロ値 |
| `Retries` | `int` | 起動失敗の連続回数 |
| `StartRetries` | `int` | 設定の `startretries` |
| `LastExit` | `Exit` | 直近の終わり方。`LastExit.At` がゼロ値なら一度も終わっていない |
| `RestartPending` | `bool` | `STOPPED` に入ったら起動する予約があるか |

`Exit` は 1 回の終わり方を表す。

| フィールド | 型 | 中身 |
|---|---|---|
| `At` | `time.Time` | 終わった時刻 |
| `Ran` | `time.Duration` | `Started` から `At` まで。起動できなかったときは 0 |
| `Code` | `int` | 終了コード。シグナルで死んだときは使わない |
| `Signal` | `syscall.Signal` | シグナルで死んだときのシグナル。それ以外は 0 |
| `Err` | `string` | 起動できなかった、または `wait` が失敗したときのエラー文 |
| `Expected` | `bool` | `exitcodes` に載った終了コードで終わったか |

これを作るために、`Process` に次のフィールドを足す。どれも書くのはループだけ。

| フィールド | 書く場所 |
|---|---|
| `since` | `to()`。`SetState` と同じ時点で記録する |
| `started` | `Process.Start()`。`cmd.Start()` を呼ぶ直前 |
| `deadline` | `to()` がゼロ値に戻し、タイマーを設定した `start()` / `startFailed()` / `stop()` が入れ直す。`evStopTimeout` で SIGKILL を送ったらゼロ値に戻す |
| `lastExit` | `evExited` を処理するとき。`Start()` が失敗したときは `start()` |
| `restartPending` | `restart` と、`STOPPING` 中の `start` が立てる。`stop` と shutdown が外す |

- 終わった時刻 `At` は、watcher goroutine が `wait()` から戻った直後に `time.Now()` で取り、`evExited` に載せる。ループが混んでいても、終了時刻と `Ran` がずれない
- `Pid` は `Process` の `proc` から取った値をそのまま入れる。`proc` は終了後も前の起動の値を指したままなので、整形する関数が `State` を見て、`STARTING` / `RUNNING` / `STOPPING` のときだけ pid を出す。
  終わった子の pid が `status` に出ると、その pid を `kill` して、OS が再利用した無関係のプロセスに当てうる

### コピーとして渡す

`snapshot()` は `[]Status` を応答ごとに `make` で新しく作り、ループの外へ渡す。ループが持つスライスを使い回して渡さない。

`Status` と `Exit` には、ポインタ・スライス・map・channel・interface を入れない。中身が値だけなら、代入 1 回でループと共有する部分が残らないので、コピー用の関数が要らない。

- `Err` を `error` ではなく `string` にするのはこのため。`error` は interface で、中身は `*os.PathError` のようなポインタになりうる
- `config.Program` を入れない。`Spec()` は値を返すが、`Cmd` と `Exitcodes` のスライスと `Env` の map の中身は `Process` と共有したまま
- `time.Time` は内部に `*time.Location` を持つが、`Location` は作られたあとに書き換わらないので共有してよい

コピーになっていることは `-race` で確かめる。

1. テストでループを動かし、状態が絶えず変わる program（`sh -c 'exit 0'` を `autorestart: always` で）を置く。別の goroutine から `status` の要求を繰り返し送り、返ってきた `[]Status` の全フィールドを読む（`fmt.Sprintf("%+v", st)`）。これを `go test -race` で実行する
2. 先に、わざと共有した版（`*Process` をそのまま返す、ループが持つスライスを返す）で同じテストを実行し、`-race` が `DATA RACE` を報告することを確かめる

`-race` は実行中に実際に起きた同時アクセスしか報告しない。2 を省くと、テストが同時アクセスを起こせていないだけで緑になっている場合と区別できない。

### 時刻はモノトニック時計を持ったまま渡す

`Since` / `Started` / `Deadline` / `At` には `time.Now()` の値をそのまま入れる。Go の `time.Time` は壁時計とモノトニック時計の両方の読みを持ち、`Sub` はモノトニック時計で計算する。
シェルが自分の `time.Now()` から引けば、途中で壁時計が戻されても uptime は負にならない。

モノトニック時計の読みは `Round` / `Truncate` / `In` / `Local` / `UTC` で落ちる。これらは時刻を文字列にする直前にだけ使う。

本家は壁時計しか持たないので、時計が戻ったときの補正を自前で書いている（`rpcinterface.py` の `_interpretProcessInfo`、`process.py` の `_check_and_adjust_for_system_clock_rollback`）。

## `start` / `stop` / `restart`

### 状態ごとの動作

| 今の状態 | `start` | `stop` | `restart` |
|---|---|---|---|
| `STOPPED` / `EXITED` / `FATAL` | `retries` を 0 に戻して起動する | 何もしない（`already <STATE>`） | `start` と同じ |
| `STARTING` / `RUNNING` | 何もしない（`already <STATE>`） | 停止シグナルを送る | 停止シグナルを送り、予約を立てる |
| `BACKOFF` | 何もしない（`already BACKOFF`） | 再試行を取り消して `STOPPED` にする | `STOPPED` にして、`retries` を 0 に戻して起動する |
| `STOPPING` | 予約を立てる | 予約があれば外す。無ければ何もしない（`already STOPPING`） | 予約を立てる |

- 予約は `restartPending`。`STOPPED` に入った時点で立っていれば、外してから `retries` を 0 に戻して起動する。shutdown が始まったら全プロセスの予約を外す
- `STOPPING` 中の `start` を予約にするのは、`stop` の直後に `start` を打つと `stubborn` のような program では `stoptime` の間ずっと受け付けられないから。予約にしておけば打ち直さなくてよい
- シェルからの起動で `retries` を 0 に戻すのは、`retries` が自動の再試行の連続失敗を数えるものだから。
  戻さないと、`BACKOFF` で 3 回失敗したところを `stop` し、あとで `start` したとき、1 回目の失敗で `startretries: 3` を超えて `FATAL` になる
- シェルからの起動と停止には `by=shell` を付ける。予約による起動も、予約を立てたのはシェルなので `by=shell`（[イベントログ](Event-Log)）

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

| 結果 | 行 |
|---|---|
| 起動した | `<ID>: starting (pid <pid>, gen <gen>)` |
| 起動がその場で失敗した | `<ID>: spawn failed (<理由>), now <STATE>` |
| 停止シグナルを送った | `<ID>: stopping (<stopsignal>, SIGKILL in <stoptime>)` |
| 停止シグナルを送り、予約を立てた（`restart`） | `<ID>: restarting (<stopsignal>, SIGKILL in <stoptime>)` |
| `BACKOFF` から `STOPPED` にした | `<ID>: stopped` |
| `STOPPING` 中に予約を立てた | `<ID>: will start after stop` |
| `STOPPING` 中に予約を外した | `<ID>: restart cancelled` |
| 何もしなかった（個体指定） | `<ID>: ERROR (already <STATE>)` |
| 何もしなかった（まとめ指定） | 行を出さない |
| まとめ指定で 1 プロセスも対象にならなかった | `<引数>: nothing to start` / `nothing to stop` |

- `spawn failed` の行が出るのは、`Process.Start()` がエラーを返したとき（実行ファイルが無い、権限が無い、`workingdir` が無い）。
  プロセスは `STARTING` を通って `BACKOFF` に入っているので、`<STATE>` は `BACKOFF`、`startretries: 0` なら `FATAL` になる。`<理由>` は `Process.Start()` のエラー文そのまま（[説明欄](#説明欄)の終わり方の「起動できなかった」と同じ）
- `spawn failed` に `ERROR` を付けないのは、要求は実行され、プロセスはこのあと自動の再試行に入るから。`ERROR` は要求を実行しなかったときだけに使い、理由を[解析のエラー](#解析のエラー)の 4 つに限る
- `umask` を指定した program は、踏み台の exec が成功するので、実行ファイルが無くても `starting` を返す。踏み台が exec に失敗して `exit status 127` で終わり、`BACKOFF` に入るのはそのあと。
  起動後の失敗は応答に載らないので、`status` で見る（[応答を返す時点](#応答を返す時点)）
- まとめ指定の引数に `nothing to <cmd>` を出すのは、その引数が展開したプロセスのどれにも、要求全体で行が出なかったときだけ。
  `start healthy:0 healthy` で `healthy` のプロセスが `healthy:0` だけなら、`healthy:0` の行が出ているので `healthy: nothing to start` は出さない

- まとめ指定で何もしなかったプロセスに行を出さないのは本家と同じ。実測では、`stop all` は `STOPPED` だった `stubborn` に触れず、止めた 2 つだけを `crash: stopped` `test: stopped` と出した。
  本家の `rpcinterface.py` は `make_allfunc` に `isRunning` / `isNotRunning` を渡し、対象を先に絞っている
- 個体指定でエラーにするのは、打った人がそのプロセスを名指ししているから。`start all` で動いているプロセスを毎回エラーとして並べると、本当のエラーが埋もれる
- シグナルは名前で出す（`SIGTERM`）。イベントログは番号で書くが（`stopsignal=15`）、シェルの読み手に `kill -l` を引かせない。
  名前の表は、設定の `stopsignal` が受け付ける 7 つ（`TERM` `HUP` `INT` `QUIT` `KILL` `USR1` `USR2`）に、死因として出うる `SEGV` `ABRT` `BUS` `FPE` `ILL` `PIPE` `ALRM` を足したもので、表に無いものは `signal 31` と番号で出す

## `reload`

```
taskmaster> reload
newprog: added
oldprog: removed
workers: changed
11 programs unchanged
```

- program 名の昇順に 1 行ずつ `added` / `changed` / `removed` を出し、最後に変わらなかった program の数を出す。1 つも変わらなければ `no changes` だけ出す
- 設定ファイルが読めない、検証に通らないときは `reload: ERROR (<エラー文>)` を出し、何も適用しない
- 応答は差分を適用し始めた時点で返す。`changed` の program が止まって起動し直すのを待たない（[応答を返す時点](#応答を返す時点)）
- 本家の `update` と同じ形で、語は `available` / `changed` / `disappeared` から変えている。`available` は本家では「読んだが、まだ追加していない」を意味し、taskmaster の `reload` は読んだ時点で追加まで済ませるから

## `quit` と Ctrl-D

```
taskmaster> quit
shutting down: stopping 15 processes, up to 10.0s
```

- `quit` の応答は、停止シグナルを送ったプロセスのスナップショット。シェルが数え、`Deadline` の最大から残り時間を出す
- Ctrl-D も `quit` と同じ要求を送り、同じ行を出す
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

- 一覧は 1 コマンド 1 行で、使い方と 1 行の説明を並べる。本家の `help` はコマンド名だけを段組みで並べ、使い方を見るには `help <topic>` をもう一度打たせる
- `help <command>` の 1 行目は使い方で、`start: requires a target` のあとにも同じ行を出す
- 一覧の順、使い方、説明は、ディスパッチ表の 1 エントリ（名前・引数の数・使い方・説明・詳細）から作る。補完器が対象を候補に出すかどうかと、引数の数の検査も同じ表から引く（[補完](Control-Shell#補完)）
- `help foo` は `foo: unknown command (type "help")` を出す

## 棄却した案

| 案 | 採らない理由 |
|---|---|
| `start` / `stop` が `RUNNING` / `STOPPED` まで待つ（本家の動作） | 待つ間の Ctrl-C で taskmasterd 全体が shutdown する（[応答を返す時点](#応答を返す時点)） |
| 起動の失敗を `ERROR (spawn error)` で返す（本家の文面） | 要求は実行されていて、プロセスは自動の再試行に入っている。`ERROR` の理由が 5 つになり、「要求を実行しなかった」という `ERROR` の意味がぼやける |
| 重複した ID を、最初に出てきた指定の種類で扱う | `start healthy healthy:0` と `start healthy:0 healthy` で `already <STATE>` の有無が変わる。打った人は同じものを名指ししている |
| ループが表示用の文字列を作って返す（`reply` を `[]string` にする） | ループが表示の形と現在時刻に依存する。整形のテストにループを動かす必要が出る |
| program ごとの集計行（`workers  3/4 RUNNING`）を出す | `numprocs` のプロセスは ID 順で隣り合うので、行を数えれば分かる。集計行と各行の 2 か所に同じ事実が出る |
| 本家の `name:*` を受け付ける | `name` だけで program 全体を指せる。同じものを 2 通りに書けると、補完の候補も 2 倍になる |
| 状態に色を付ける | 端末でない出力先（`script` での記録、テストの比較）にエスケープシーケンスが混ざる |
| `status` を JSON でも出す | 出力を読むのは人間だけ。機械が読む記録はイベントログが担う |

## 未決

- `reload` の `changed` に、どの設定項目が変わったか（`numprocs` `umask` など）を出すか。出せば再起動された理由が分かるが、`Program` の比較を項目ごとに書く必要がある
