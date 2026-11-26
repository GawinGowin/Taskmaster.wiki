# 制御シェル

taskmasterd の `taskmaster>` プロンプトと、そこで打つコマンドの設計。
状態を書き換えるのは `Controller` のループ 1 本だけ、という[並行モデル](Concurrency-Model)を前提にする。
各コマンドの引数と、端末に出す文面は[シェルのコマンドと出力](Shell-Commands)にある。

外部依存は [`github.com/chzyer/readline`](https://github.com/chzyer/readline) v1.5.1。

## 配線

![制御シェルの配線](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell.svg)

太枠は goroutine、枠の外の円筒は goroutine をまたぐ channel を表す。

シェルに関わる goroutine は 3 本ある。

| goroutine | すること |
|---|---|
| main | `Run()` のループを実行する。`Run()` から戻ったら、`<-exited` でシェル goroutine の終了を待ってから return する |
| シェル（`Shell.Run`） | `Readline()` で入力を待ち、要求を `events` に送り、応答を待つ |
| クローズ用 | `Shell.Run()` の冒頭で起動する。`<-done` で待ち、`done` が閉じたら `rl.Close()` を呼んで終了する |

- クローズ用 goroutine が待つのは `done` だけで、`Controller` の状態は読まない
- [並行モデル](Concurrency-Model)の watcher goroutine（プロセスごとに `cmd.Wait()` する）とは別物
- ほかに `Run()` が起動するシグナル変換 goroutine、プロセスごとの watcher、タイマーがあるが、どれもシェルとは `events` を介してしかつながらない
- シェルは状態を読み書きしない。入力された行を要求に組み立ててループへ送り、応答を待つだけ
- ループが終わったことは `done` で知らせ、`rl.Close()` で `Readline()` のブロックを解く。シェル goroutine が終了したことは `exited` で `main` に知らせる（次節）
- 子はそれぞれ別のプロセスグループにいるので、端末の Ctrl-C を受けない

## シェルとループの間の channel

シェルとループは、向きの異なる 3 本の channel でつながる。型はシェル側から見たものを書く。

![シェルとループの間の 3 本の channel と、シェルから main へ向かう exited](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/channels.svg)

<details>
<summary>表で見る</summary>

| channel | シェル側の型 | 送信側 | 受信側 | 閉じるか |
|---|---|---|---|---|
| `events` | `chan<- event`（送信専用） | シェル（ほかに watcher・タイマー・シグナル変換 goroutine） | ループ | 閉じない |
| `reply` | `<-chan` 結果（受信専用） | ループ | シェル | 要求ごとに作り、使い捨てる |
| `done` | `<-chan struct{}`（受信専用） | ループ（`Run()` から戻るときに `close`） | シェル、クローズ用 goroutine | `close` だけで知らせる。値は送らない |

</details>

- シェル側の channel の型は片方向にする。シェルが `events` から受信したり、`done` を `close` したりするコードはコンパイルが通らない。
  `events` の `close` も、送信専用にしておけば型で禁止できる（送り手が複数いるので、誰かが閉じたあとに別の送り手が送ると panic する）
- `done` を `chan struct{}` にして `close` で知らせるのは、待つ側が複数あるから。値を 1 回送るだけでは 1 か所しか受け取れない。
  閉じた channel からは、何か所から何回読んでもすぐに戻る。運ぶ値も無いので、要素の型はサイズ 0 の `struct{}` にする
- ほかに、シェルから `main` へ向かう `exited`（`chan struct{}`）がある。`Shell.Run()` が return するときに閉じる。
  `done` が「止まれ」の合図なら、`exited` は「止まった」の報告。ループとはつながらないので上の表には入れていない（[`main` はシェルを join する](#main-はシェルを-join-する)）

### シェルがブロックする 3 か所と、その解除

シェル goroutine がブロックしうる箇所は次の 3 つだけ。`Run()` から戻ったあとは、どこでブロックしていても終了できなければならない。

| どこでブロックするか | 何を待っているか | `Run()` から戻ったあと、どうブロックを解くか |
|---|---|---|
| `events` への送信 | channel | `select` で `<-done` も一緒に見る |
| `reply` からの受信 | channel | `select` で `<-done` も一緒に見る |
| `Readline()` の中 | 端末からのキー入力（readline の内部） | channel では解けない。`rl.Close()` を呼ぶ |

- `events` にはバッファ（64）があるので、`Run()` から戻ったあとも送信自体はたいてい成功する。
  取り残されるのは、そのあとの応答待ちのほう。そのため、送るときだけでなく待つときも `done` を見る
- `Readline()` はシェルの `select` の外にあるので、`done` が閉じても気づけない。
  そこでシェル側のクローズ用 goroutine が `<-done` を待ち、閉じたら `rl.Close()` を呼ぶ。
  これで `Readline()` が `io.EOF` を返し、シェルは次の送信の `select` で `done` が閉じていることに気づいて終了する（[終了](#終了)）
- channel で待っている箇所は `done` で、`Readline()` だけは `rl.Close()` でブロックを解く。
  `rl.Close()` は、`done` の合図を readline に伝える役目を持つ
- `Run()` は `rl` を知らない。`Run()` がするのは `done` を閉じるところまでで、誰が `done` を見ているかは知らなくてよい。
  `rl` を `Controller` に渡すと、ループが readline に依存し、端末なしで `Run()` を動かすテストも書きにくくなる
- `rl` は `NewShell` が作り、`Shell` の非公開フィールドに入れる。`main` は `*Shell` を持つが `rl` には触れず、`rl.Close()` を呼ぶのは `Shell` の中だけ。
  `main` が `Run()` のあとに `rl.Close()` を呼ぶ案は採らない。`main` が `rl` に触れる経路が要るから
- `NewShell` を `Shell.Run()` と分けて `main` で先に呼ぶのは、readline の初期化が失敗しうるから。`controller.New` のあと `Run()` の前に呼べば、autostart で子を起動する前にエラーで終われる
- クローズ用 goroutine は `Shell.Run()` の冒頭で起動する。`Shell.Run()` を始める前に `done` が閉じていても、閉じた channel からの受信はすぐ戻るので、最初の `Readline()` が `io.EOF` を返す

### ブロックを解かないと何が起きるか

取り残されたシェルがどうなるかは、`main` が `Run()` とシェルのどちらの終了を待つかで変わる。

| `main` が待つもの | 取り残されたシェルは | ブロックを解かないと |
|---|---|---|
| `Run()`（`main` が `Run()` を呼び、シェルは別の goroutine。taskmasterd はこちら） | `main` が return するとプロセスごと消える | 送信・応答待ちで取り残されても実害は無い。`Readline()` の中で消えると端末が raw mode のまま残る |
| シェル（シェルを `main` で実行し、`Run()` は別の goroutine） | `main` が return しない | 3 か所のどこでブロックしていても、taskmasterd が終わらない |

- どちらの形でも `done` と `rl.Close()` は要る。前者は端末を raw mode から戻すため、後者はプロセスを終わらせるため
- 前者で raw mode が残るのは、`main` が return するとほかの goroutine の `defer` が実行されないから。シェルの中に `defer rl.Close()` を書いても、`Readline()` でブロックしたまま消えれば呼ばれない
- `rl.Close()` をクローズ用 goroutine に任せても、前者には同じ問題がある。`main` が `Run()` の直後に return すると、クローズ用 goroutine が `rl.Close()` を呼ぶ前にプロセスが消えうる

### `main` はシェルを join する

taskmasterd は前者の形をとる。`main` は `Run()` から戻ったあと、`<-exited` でシェル goroutine の終了を待ってから return する。

```
Run() ──close(done)──▶ クローズ用 goroutine ──rl.Close()──▶ Readline() が戻る ──▶ シェルが return ──close(exited)──▶ main が return
```

- 待つために goroutine を足す必要は無い。`main` は `Run()` から戻ったあと、続けて `<-exited` で待つだけ。
  シェルから終了するとき（`quit` / Ctrl-D）も、要求として `events` に送れば「shutdown → `Run()` から戻る → `done` を閉じる」の 1 本に合流するので、`Run()` の終了を監視する goroutine も要らない
- `exited` が閉じていれば、端末は raw mode から戻っている。`Readline()` の中で呼ばれる `Operation.Runes()` は、`EnterRawMode()` の直後に `defer ExitRawMode()` を置いているから
  （[operation.go#L382-L383](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L382-L383)）。`Readline()` から戻った時点で raw mode は解けている
- クローズ用 goroutine の `rl.Close()` は、端末から読んでいる最中に呼ぶと戻らない（`chzyer/readline` の issue 217「`(*Instance).Close()` hangs if there is a concurrent `(*Instance).ReadLine` call」。pty で再現）。
  `Readline()` は戻るが、`rl.Close()` の中の `Terminal.Close()` が `wg.Wait()`（[terminal.go#L228](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L228)）で、端末を読む goroutine の終了を待ち続ける。
  その goroutine は stdin の `Read` で止まっていて、次のキー入力まで戻らない。
  readline は stdin を `CancelableStdin` の上から `FillableStdin` で包んでおり、`FillableStdin.Close()`（[std.go#L194-L197](https://github.com/chzyer/readline/blob/v1.5.1/std.go#L194-L197)）が中の `CancelableStdin` を閉じないから
- そのため `main` はクローズ用 goroutine を待たない。待つのはシェル goroutine の `exited` だけ。クローズ用 goroutine は `rl.Close()` の中で止まったまま、プロセスの終了とともに消える。
  pty の上で `configs/minimal.yaml` を動かし、SIGTERM を送ると 0.03 秒で終了コード 0 で終わった
- `rl.Close()` はシェルの `defer` からも呼ばれるが、2 回目はすぐに戻る。`Terminal.Close()` は最初の呼び出しの冒頭で atomic のフラグを立てているので、1 回目が `wg.Wait()` で止まっていても、2 回目は何もせずに戻る。
  `Operation.Close()` は `select` の `default` でブロックせず、`FillableStdin.Close()` が閉じる `io.Pipe` は 2 回閉じてもよい
- 未決: `Readline()` が `io.EOF` でも `ErrInterrupt` でもないエラーを返したとき、シェルは `quit` を送らずに終了しうる。
  そのままだと `Run()` はシェルの無いまま動き続け、`main` も `exited` を待つところまで進まない。どの出口からも `quit` を送るか、シェル無しで続けてよいとするか

## コマンドの解析は 3 段階

![コマンドの解析の 3 段階と、段階ごとに失敗したときの扱い](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/parse-stages.svg)

<details>
<summary>表で見る</summary>

| 段階 | どこで | すること | 失敗したら |
|---|---|---|---|
| 字句解析 | シェル | `strings.Fields(line)` で argv に分ける。空ならプロンプトに戻る | — |
| 構文解析 | シェル（純関数） | `argv[0]` をディスパッチ表で引き、引数の数を確かめ、対象を `name` / `name:index` / `all` に分ける（`strings.Cut` で分け、index は 1 バイトずつ `0`〜`9` かを見る） | エラーを出してプロンプトに戻る。ループには送らない |
| 意味解析 | ループ | 対象の形を構文解析と同じ `checkTarget` でもう一度確かめ、その名前があるか、index が `numprocs` の範囲内か、今の状態で受け付けるかを見る | 応答でエラーを返す |

</details>

- 引用符は解釈しない。引数に空白が入ることは無いから。
  program 名は設定を読む時点で英数字と `_` `.` `-` に限られ（[`validateProgramNames`](https://github.com/GawinGowin/Taskmaster/blob/4a421ab/internal/config/load.go#L13-L35)）、
  `:` を含まないので `name:index` の区切りも曖昧にならない。先頭の `-` も拒否するので、引数がオプションに見えることもない
- index の検査に `strconv.Atoi` は使わない。`Atoi` は `+1` と `-1` も受け付けるので、`workers:+1` が `workers:1` として通ってしまう
- `flag` パッケージは使わない。オプションを持つコマンドが無いから。
  既定の `ExitOnError` のまま使うと、不正な 1 行で taskmasterd ごと `os.Exit(2)` する
- 意味解析をシェル側に置かない。名前と `numprocs` は reload で変わる `Controller` の状態だから。
  構文解析は `Controller` を知らない純関数にしておき、「何を打っても落ちない」ことをテーブルテストで固定する
- 対象の形の検査は、送る側（シェル）と受ける側（ループ）の両方で行う。サーバーとクライアントで同じ検証をするため。
  ループは要求の送り手を信用せず、シェル以外から届いた要求も同じ規則で弾く。弾いたときは構文エラーと同じ文面を応答で返し、その要求の処理を打ち切る
- 補完器もディスパッチ表（名前 → ハンドラ）からコマンド名を引く。コマンド名を 2 か所に持たない
- `help` は構文解析で完結し、ループに送らない。文面をディスパッチ表から作れて、`Controller` の状態を読まないから
- 構文エラーと意味のエラーの文面は[シェルのコマンドと出力](Shell-Commands#解析のエラー)にそろえる

## 要求と応答

![シェルが要求を送り、ループが応答を返すまで。シェルがブロックする 3 か所](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/request-reply.svg)

- 要求は解析済みの値で、応答用の channel（`chan<- []string`）を同梱する。応答は端末に出す行の列で、ループが作る。`status` の表も、ループが `process.Table` で行にしてから返す（[スナップショット](Shell-Commands#スナップショットprocessstatus)）。シェルは受け取った行をそのまま書く
- シェルは送るときも応答を待つときも、`done` を一緒に見る。`Run()` から戻ったあとは誰も受け取らないので、そうしないとシェルが取り残される（[ブロックを解かないと何が起きるか](#ブロックを解かないと何が起きるか)）
- 停止シグナルを送るのは、要求を受けたループが呼ぶ `stop()`。シェルからの停止には `by=shell` を付ける（[イベントログ](Event-Log)で予約済み）。
  停止シグナルを送るためだけのイベントは作らない
- `start` / `stop` / `restart` の応答は、遷移を 1 つ進めた直後（`STARTING` / `STOPPING` に入った時点）に返す。
  `STOPPED` まで待つと、`stubborn` のように TERM を無視する program では最大 `stoptime` 秒プロンプトが戻らず、その間の Ctrl-C は[Ctrl-C とシグナル](#ctrl-c-とシグナル)の表の 2 行目に当たる（[応答を返す時点](Shell-Commands#応答を返す時点)）

## 終了

どこから終了を始めても、「shutdown → 全プロセスが終端状態 → `Run()` から戻る」の 1 本に合流する。シェルは自分で終了処理をしない。

![終了の流れ。どこから始めても shutdown に合流し、main が return するまで](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/shutdown-flow.svg)

- `rl.Close()` はブロックしている `Readline()` を戻らせる。
  `Operation.Close()` が内部の error channel に `io.EOF` を入れ（[operation.go#L438-L442](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L438-L442)）、
  待っていた `Readline()` がそれを返す。stdin の読み込みは止まらないが、`Readline()` は error channel を見て戻る（`rl.Close()` 自体は戻らない。[`main` はシェルを join する](#main-はシェルを-join-する)）
- この `io.EOF` は Ctrl-D のときと同じ値だが、区別しなくてよい。EOF の分岐が `quit` 要求を送ろうとしても、`done` が閉じているので送らずに終了する
- 「どの経路で終了しても端末を raw mode のまま残さない」は、`Readline()` が戻るときの `defer ExitRawMode()`（上の `Operation.Runes()`）だけで守る。
  ブロックしたままの `Readline()` は `rl.Close()` で戻らせ、`main` は `exited` を待つので、`defer` が実行される前にプロセスが消えることは無い。
  `Terminal.Close()` も最後に `ExitRawMode()` を呼ぶ（[terminal.go#L220-L230](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L220-L230)）が、端末を読んでいる最中の `rl.Close()` は `wg.Wait()` で止まるので、そこまで進まない
- `rl.Close()` が、シェル goroutine が `Readline()` を始めた直後（`EnterRawMode()` から `KickRead()` までの間）に呼ばれると、端末を読む goroutine がまだ読み始めていないので `wg.Wait()` がすぐ戻る。
  このとき `Terminal.Close()` の `ExitRawMode()` と `Readline()` の `EnterRawMode()` が `RawMode.state` を同期なしで読み書きし、`go test -race` が報告する（3 回に 1 回）。
  どちらの順で実行されても、最後に `Readline()` の `defer` が raw mode を戻すので、端末は元に戻る。
  テストでは raw mode に入る関数と出る関数（`FuncMakeRaw` / `FuncExitRaw`）を何もしない関数に差し替えているので、この報告は出ない。端末で動かす経路には同じ race が残る
- 未決: stdin が端末でないとき（`< /dev/null`、`&` で起動）は最初の `Readline()` が EOF を返し、そのまま `quit` になる。それでよいか、フラグでシェルを無効にできるようにするか

## Ctrl-C とシグナル

readline は `Readline()` の間だけ端末を raw mode にして `ISIG` を落とす
（[term.go#L52](https://github.com/chzyer/readline/blob/v1.5.1/term.go#L52)、[operation.go#L382-L383](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L382-L383)）。
`ISIG` が落ちている間、端末ドライバは Ctrl-C を SIGINT に変えない。そのため、同じ Ctrl-C でも押したときの状態で行き先が変わる。

![Ctrl-C を押したのが Readline() の中か外かで変わる行き先](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/ctrl-c.svg)

<details>
<summary>表で見る</summary>

| いつ | 行き先 | 結果 |
|---|---|---|
| `Readline()` の中（プロンプト表示中） | 1 バイト（`0x03`）として readline が読み、`ErrInterrupt` を返す | プロンプトに戻る。ループには何も送らない |
| `Readline()` の外（応答を待っている間など） | 端末ドライバが SIGINT を送り、シグナル変換 goroutine が `evSignal` にする | shutdown（下の未決を参照） |
| 別の端末から `kill -INT` / `kill -TERM` | `evSignal` | shutdown |

</details>

- `logs` で追従している間も `Readline()` の中なので、表の 1 行目に当たる。ただし Ctrl-C は `FuncFilterInputRune` が Enter に置き換えるので、`ErrInterrupt` ではなく空の行が返り、追従をやめてプロンプトに戻る（[`logs`](Shell-Commands#logs)）
- 子はそれぞれ別のプロセスグループにいるので、どの場合も子には SIGINT が届かない
- readline の `CaptureExitSignal()` は呼ばない。呼ぶと同じシグナルを受ける channel が 2 つになり、readline 側も自分で `Close()` を呼んでしまう
- readline が自分で `signal.Notify` するのは SIGWINCH（端末幅）だけ。INT / TERM / HUP はシグナル変換 goroutine だけが受ける
- 未決: `Readline()` の外で押した Ctrl-C をどうするか。SIGINT を shutdown のまま残すか、`signal.Notify` から外して shutdown を TERM と `quit` / Ctrl-D に限るか。
  後者を選ぶと、外からの `kill -INT` も効かなくなる

本家は supervisord と supervisorctl の 2 プロセスなので、Ctrl-C の意味がプロセスごとに 1 つに決まっている。
taskmasterd は 1 プロセスで両方を兼ねるので、そのまま借りられる前例は無い（[本家 supervisord と意図的に違えるところ](Differences-From-Supervisord)）。

| | supervisord（`-n` でフォアグラウンド） | supervisorctl のプロンプト | taskmasterd |
|---|---|---|---|
| Ctrl-C | 自分だけが SIGINT を受けて shutdown。子には各自の `stopsignal`（既定 TERM）を送る | supervisorctl だけが終わる。デーモンと子はそのまま | 上の表 |
| 子のプロセスグループ | 子ごとに `setpgrp()`（Ctrl-C に巻き込まないため） | — | 子ごとに別グループ |

## 出力

- 端末の stdout に書くのは、シェルの応答と、`logs` で追従している間のビュー層の行だけ。イベントログは `-l` のファイルにだけ書く（[イベントログ](Event-Log)）
- ビュー層の行は、シェルが `logs` で view に登録した `rl.Stdout()` に、登録ごとの goroutine が書く（[出力の多重化](Output-Multiplexing#登録)）。
  `rl.Stdout()` 経由なら、プロンプトの表示中に書いても readline が行を描き直す。
  `os.Stdout` に直接書くと、プロンプトの行が崩れて、それ以降プロンプトが出てこない（実測済み）

## 補完

`name:` まで打ったら、その program の index を候補に出す。`db` と `front` が `numprocs: 1`、`nginx` が `numprocs: 12` のとき、Tab を押すと次のようになる。

```
taskmaster> start <Tab>
all    db     front  nginx
taskmaster> start ng<Tab>
taskmaster> start nginx            ← 空白を足さない
taskmaster> start nginx:<Tab>
0   1   2   3   4   5   6   7   8   9   10  11
taskmaster> start nginx:1<Tab>
1   10  11
taskmaster> start db<Tab>
taskmaster> start db               ← 空白を足す
```

候補を出す段は 3 つある。どの段も、カーソルより前の部分だけを見る。

| カーソルの前 | 候補 | 確定したあとに足すもの |
|---|---|---|
| 1 語目を打っている途中 | コマンド名 | 空白 |
| 対象を取るコマンドのあとで、`:` を含まない語 | `all` と program 名 | `numprocs` が 2 以上なら何も足さない。1 なら空白 |
| `name:` のあと | `0` 〜 `numprocs - 1` | 空白 |

- index は 0 から始まる。ID と同じく `nginx:0` が 1 本目
- `numprocs` が 2 以上の program 名のあとに空白を足さないのは、続けて `:` を打てるようにするため。空白を足すと、`:` を打つ前に Backspace が要る。
  `numprocs: 1` の program は `db` と `db:0` が同じプロセスを指すので、空白を足して次の引数に進める
- `reload` / `quit` のように対象を取らないコマンドのあとでは、候補を出さない。どのコマンドが対象を取るかはディスパッチ表から引く

### readline の `PrefixCompleter` は使わない

補完器は、readline の `AutoCompleter`（`Do(line []rune, pos int) ([][]rune, int)`）を自前で実装する。`PrefixCompleter` では次の 2 つができないから。

- `PcItem` と `PcItemDynamic` は、候補の末尾に必ず空白を足す（[complete_helper.go#L66-L72](https://github.com/chzyer/readline/blob/v1.5.1/complete_helper.go#L66-L72)、[#L86-L87](https://github.com/chzyer/readline/blob/v1.5.1/complete_helper.go#L86-L87)）。`nginx` のあとに空白が入る
- `PrefixCompleter` は語を空白でしか区切らないので、`nginx:` の続きを候補にするには `nginx:0` 〜 `nginx:11` を丸ごと返すことになる。
  readline は候補を「打った部分 + 候補の残り」で表示するので（[complete.go#L201](https://github.com/chzyer/readline/blob/v1.5.1/complete.go#L201)、[#L222-L223](https://github.com/chzyer/readline/blob/v1.5.1/complete.go#L222-L223)）、80 桁の端末では `nginx:0    nginx:1 …` が 2 行に並ぶ

`Do` が返す 2 つ目の値は、「候補と共通の、すでに打った部分の長さ」。`nginx:` のあとでは、`:` より後ろだけを語と見なして返す。
`nginx:` まで打った時点なら長さ 0 と `0` 〜 `11` を返し、`nginx:1` なら長さ 1 と `""` `0` `1`（`1` `10` `11` の残り）を返す。こうすると readline は `:` の後ろだけを表示し、選んだ候補をカーソルの位置に書き足す。
上の例の表示は、この形で書いた試作を疑似端末で動かして取ったもの。

### 候補の元

- 補完器は、Tab を押すたびに readline 内部の goroutine から同期的に呼ばれる。
  ここから `Controller` のフィールドを直接読むと、reload で program が入れ替わるとき data race になる
- ループは program 名と `numprocs` の組の一覧を作り、`atomic.Pointer` に入れて公開する。作り直すのは `New` と reload のときだけ。
  公開した一覧は書き換えず、変わるときは新しい一覧を作ってポインタごと差し替える。補完器は `Load()` した一覧を読むだけなので、ロックが要らない
- 候補に状態は使わない（`start` のあとに `STOPPED` のプロセスだけを出す、などはしない）。状態は 1 秒に何回も変わるので、`atomic.Pointer` で公開するには向かない
- `numprocs` が端末の 1 画面に収まらないほど大きいと、候補が画面からあふれる。readline には bash の `Display all 100 possibilities?` に当たる確認が無い。試したのは `numprocs: 12` まで

## 図の再生成

```sh
d2 --theme 0 --dark-theme 200 --pad 20 diagrams/shell.d2 diagrams/shell.svg
```
