# 制御シェル

taskmasterd の `taskmaster>` プロンプトと、そこで打つコマンドの設計。
状態を書き換えるのは `Controller` のループ 1 本だけ、という[並行モデル](Concurrency-Model)を前提にする。守る規則の一覧は[不変条件](Invariants#制御シェル)。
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
| クローズ用 | `Shell.Run()` の冒頭で起動する。`<-done` で待ち、`done` が閉じたら `NewShell` が作った stdin（`CancelableStdin`）を閉じて終了する。`rl.Close()` は呼ばない |

- クローズ用 goroutine が待つのは `done` だけで、`Controller` の状態は読まない
- [並行モデル](Concurrency-Model)の watcher goroutine（プロセスごとに `cmd.Wait()` する）とは別物
- ほかに `Run()` が起動するシグナル変換 goroutine、プロセスごとの watcher、タイマーがあるが、どれもシェルとは `events` を介してしかつながらない
- シェルは状態を読み書きしない。入力された行を要求に組み立ててループへ送り、応答を待つだけ
- ループが終わったことは `done` で知らせ、stdin を閉じて `Readline()` のブロックを解く。シェル goroutine が終了したことは `exited` で `main` に知らせる（次節）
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
| `Readline()` の中 | 端末からのキー入力（readline の内部） | channel では解けない。クローズ用 goroutine が stdin を閉じる |

- `events` にはバッファ（64）があるので、`Run()` から戻ったあとも送信自体はたいてい成功する。
  取り残されるのは、そのあとの応答待ちのほう。そのため、送るときだけでなく待つときも `done` を見る
- `Readline()` はシェルの `select` の外にあるので、`done` が閉じても気づけない。
  そこでシェル側のクローズ用 goroutine が `<-done` を待ち、閉じたら stdin を閉じる。
  これで `Readline()` が戻り、シェルは `done` が閉じていることを確かめて終了する（[終了](#終了)）
- channel で待っている箇所は `done` で、`Readline()` だけは stdin を閉じてブロックを解く。
  stdin を閉じることが、`done` の合図を readline に伝える役目を持つ
- `rl` は `NewShell` が作り、`Shell` の非公開フィールドに入れる。`rl.Close()` を呼ぶのは `Shell` の中だけで、`Run()` も `main` も `rl` に触れない。
  `main` は `controller.New` のあと、`Run()` の前に `NewShell` を呼ぶ（理由は[判断の一覧](Design-Decisions#rl-を-shell-の中に閉じ込める)）
- クローズ用 goroutine は `Shell.Run()` の冒頭で起動する。`Shell.Run()` を始める前に `done` が閉じていても、閉じた channel からの受信はすぐ戻るので、最初の `Readline()` が `io.EOF` を返す

### `main` はシェルを join する

taskmasterd は `main` が `Run()` を呼び、シェルを別の goroutine で動かす（もう一方の形と比べた理由は[判断の一覧](Design-Decisions#ブロックを解かないと何が起きるか)）。
`main` は `Run()` から戻ったあと、`<-exited` でシェル goroutine の終了を待ってから return する。

```
Run() ──close(done)──▶ クローズ用 goroutine ──stdin を閉じる──▶ Readline() が戻る ──▶ シェルが return ──close(exited)──▶ main が return
```

- 待つために goroutine を足す必要は無い。`main` は `Run()` から戻ったあと、続けて `<-exited` で待つだけ。
  シェルから終了するとき（`quit`、Ctrl-D、stdin が閉じたとき）も、要求として `events` に送れば「shutdown → `Run()` から戻る → `done` を閉じる」の 1 本に合流するので、`Run()` の終了を監視する goroutine も要らない
- `exited` が閉じていれば、端末は raw mode から戻っている。`Readline()` の中で呼ばれる `Operation.Runes()` は、`EnterRawMode()` の直後に `defer ExitRawMode()` を置いているから
  （[operation.go#L382-L383](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L382-L383)）。`Readline()` から戻った時点で raw mode は解けている
- `rl.Close()` だけを呼ぶと、端末を読む goroutine が stdin の `Read` で止まっているときに戻らない（`chzyer/readline` の issue 217「`(*Instance).Close()` hangs if there is a concurrent `(*Instance).ReadLine` call」。pty で再現）。
  `Readline()` は戻るが、`rl.Close()` の中の `Terminal.Close()` が `wg.Wait()`（[terminal.go#L228](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L228)）で、端末を読む goroutine の終了を待ち続ける。
  readline は stdin を `CancelableStdin` の上から `FillableStdin` で包んでおり、`FillableStdin.Close()`（[std.go#L194-L197](https://github.com/chzyer/readline/blob/v1.5.1/std.go#L194-L197)）が中の `CancelableStdin` を閉じないので、止まった `Read` は次のキー入力まで戻らない
- 端末を読む goroutine は、`Readline()` の外でも `Read` で止まっていることがある。Enter・Ctrl-C・Ctrl-D 以外のキーを読むと、次の `Readline()` を待たずに続けて次のキーを読む（[terminal.go#L198-L207](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L198-L207)）。
  `logs` の追従を `q` で抜けると、それ以降この goroutine は `Readline()` より 1 回先に読む。そのため `quit` で終わるときも、シェルの `defer` の `rl.Close()` が戻らない
- `NewShell` は `CancelableStdin` を自分で作って readline に渡し、`Shell` に残す（理由は[判断の一覧](Design-Decisions#stdin-を-shell-が作って閉じる)）。
  クローズ用 goroutine は、`done` が閉じたらこれを閉じる。シェルの `defer` の `Shell.close()` は、これを閉じてから `rl.Close()` を呼ぶ。
  止まっていた `Read` が `io.EOF` で戻って端末を読む goroutine が終わるので、`rl.Close()` も戻る
- `main` が待つのはシェル goroutine の `exited` だけで、クローズ用 goroutine は待たない
- `CancelableStdin.Close()` は、クローズ用 goroutine と `Shell.close()` から 2 回呼ばれることがあるが、2 回目は何もしない。最初の呼び出しの冒頭で atomic のフラグを立てるから（[std.go#L128-L133](https://github.com/chzyer/readline/blob/v1.5.1/std.go#L128-L133)）。
  `rl.Close()` を呼ぶのは、シェルの `defer` の 1 回だけ
- シェルは、どの出口から終わるときも、`done` が閉じていなければ `quit` を送ってから戻る（理由は[判断の一覧](Design-Decisions#シェルはどの出口からも-quit-を送る)）。
  `Readline()` か `follow` がエラーを返したら、`Shell.quitOn` が先に `done` を見て、閉じていなければ `quit` を送る。送る `select` では `<-done` も一緒に待つ
- readline v1.5.1 の `Readline()` が返すエラーは、`io.EOF` と `ErrInterrupt` だけ。`Operation.Runes()` は内部の error channel から受けた値を返し（[operation.go#L381-L401](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L381-L401)）、
  端末を読む goroutine が stdin の読み込みのエラーでループを抜けると、`Operation.ioloop()` が `io.EOF` を入れる（[operation.go#L123-L129](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L123-L129)）。
  そのため、Ctrl-D、パイプの stdin を読み切ったとき、端末が閉じたとき、`logs` の追従中に stdin が閉じたときのどれでも、`Readline()` は `io.EOF` を返して `quit` になる
- `io.EOF` のとき `Shell.Run()` は nil を返す。それ以外のエラーは、`quit` を送ったあとに `Shell.Run()` の戻り値にし、`main` が終了時のエラーに加える

## コマンドの解析は 3 段階

![コマンドの解析の 3 段階と、段階ごとに失敗したときの扱い](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/parse-stages.svg)

<details>
<summary>表で見る</summary>

| 段階 | どこで | すること | 失敗したら |
|---|---|---|---|
| 字句解析 | シェル | `strings.Fields(line)` で argv に分ける。空ならプロンプトに戻る | — |
| 構文解析 | シェル（純関数） | `argv[0]` をディスパッチ表で引き、引数の数を確かめ、対象を `name` / `name:index` / `all` に分ける（`strings.Cut` で分け、index は 1 バイトずつ `0`〜`9` かを見る） | エラーを出してプロンプトに戻る。ループには送らない |
| 意味解析 | ループ | 引数の数と対象の形を構文解析と同じ `checkArgs` と `checkTarget` でもう一度確かめ、その名前があるか、index が `numprocs` の範囲内か、今の状態で受け付けるかを見る | 応答でエラーを返す |

</details>

- program 名は設定を読む時点で英数字と `_` `.` `-` に限られる（`internal/config/load.go` の `validateProgram`）。`:` も先頭の `-` も含まない
- 引用符は解釈せず、index の検査に `strconv.Atoi` を使わず、`flag` パッケージも使わない。意味解析はループに置き、構文解析は `Controller` を知らない純関数にする（理由は[判断の一覧](Design-Decisions#解析で使わないもの)）
- 引数の数と対象の形の検査は、送る側（シェル）と受ける側（ループ）の両方で行う。サーバーとクライアントで同じ検証をするため。
  ループは要求の送り手を信用せず、シェル以外から届いた要求も同じ規則で弾く。弾いたときは構文エラーと同じ文面を応答で返し、その要求の処理を打ち切る
- 補完器もディスパッチ表（名前 → ハンドラ）からコマンド名を引く。コマンド名を 2 か所に持たない
- `help` は構文解析で完結し、ループに送らない
- 構文エラーと意味のエラーの文面は[シェルのコマンドと出力](Shell-Commands#解析のエラー)にそろえる

## 要求と応答

![シェルが要求を送り、ループが応答を返すまで。シェルがブロックする 3 か所](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/request-reply.svg)

- 要求は解析済みの値で、応答用の channel（`chan<- []string`）を同梱する。応答は端末に出す行の列で、ループが作る。`status` の表も、ループが `process.Table` で行にしてから返す（[スナップショット](Shell-Commands#スナップショットprocessstatus)）。シェルは受け取った行をそのまま書く
- シェルは送るときも応答を待つときも、`done` を一緒に見る。`Run()` から戻ったあとは誰も受け取らないので、そうしないとシェルが取り残される（[ブロックを解かないと何が起きるか](Design-Decisions#ブロックを解かないと何が起きるか)）
- 停止シグナルを送るのは、要求を受けたループが呼ぶ `stop()`。シェルからの停止には `by=shell` を付ける（[イベントログ](Event-Log)で予約済み）。
  停止シグナルを送るためだけのイベントは作らない
- `start` / `stop` / `restart` の応答は、遷移を 1 つ進めた直後（`STARTING` / `STOPPING` に入った時点）に返す（待たない理由は[判断の一覧](Design-Decisions#応答を待たない理由)）

## 終了

どこから終了を始めても、「shutdown → 全プロセスが終端状態 → `Run()` から戻る」の 1 本に合流する。シェルは自分で終了処理をしない。

![終了の流れ。どこから始めても shutdown に合流し、main が return するまで](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/control-shell/shutdown-flow.svg)

- クローズ用 goroutine が stdin を閉じると、ブロックしている `Readline()` が戻る。
  端末を読む goroutine の `Read` が `io.EOF` で戻ってループを抜け、`Operation.ioloop()` が内部の error channel に `io.EOF` を入れ（[operation.go#L123-L129](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L123-L129)）、
  待っていた `Readline()` がそれを返す（[`main` はシェルを join する](#main-はシェルを-join-する)）
- プロンプトで行を打ちかけていたときは、`Readline()` は `io.EOF` ではなくその行を返す。`Operation.ioloop()` は、stdin が閉じたときに編集中の行が空でなければ、Enter に置き換えて行を確定させる（[operation.go#L130-L135](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L130-L135)）。
  シェルは `Readline()` が行を返したときも、解析する前に `done` を見る。閉じていれば、その行をコマンドとして扱わず、履歴ファイル（`$HOME/.taskmaster_history`）にも書かずに捨てて終了する
- 履歴ファイルに行を書くのは `Shell.Run` で、`done` を見たあと、解析する前に `rl.SaveHistory(line)` を呼ぶ。readline の自動保存は `DisableAutoSaveHistory` で切っている。
  自動保存は、`Operation.ioloop()` が確定した行を `Readline()` に渡したあとに履歴ファイルに書くので（[operation.go#L256-L262](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L256-L262)）、stdin が閉じて確定した打ちかけの行も書く
- この `io.EOF` は Ctrl-D のときと同じ値だが、区別しなくてよい。`Shell.quitOn` は先に `done` を見るので、`quit` を送らずに終了する
- 「どの経路で終了しても端末を raw mode のまま残さない」は、`Readline()` が戻るときの `defer ExitRawMode()`（上の `Operation.Runes()`）だけで守る。
  ブロックしたままの `Readline()` は stdin を閉じて戻らせ、`main` は `exited` を待つので、`defer` が実行される前にプロセスが消えることは無い。
  `Terminal.Close()` も最後に `ExitRawMode()` を呼ぶ（[terminal.go#L220-L230](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L220-L230)）。シェルの `defer` の `rl.Close()` は、stdin が閉じて `Readline()` が戻ったあとに呼ぶので、`wg.Wait()` を抜けてここまで進む
- `rl.Close()` はシェル goroutine の `defer` からだけ呼び、`Readline()` と並行には呼ばない（理由は[判断の一覧](Design-Decisions#stdin-を-shell-が作って閉じる)）。
  テストでは raw mode に入る関数と出る関数（`FuncMakeRaw` / `FuncExitRaw`）を、readline の `RawMode` と同じく同期なしで状態を読み書きする `fakeRawMode` に差し替えている。並行に呼ぶ形に戻すと、`go test -race` が報告する
- stdin が端末でないとき（`< /dev/null`、`nohup`、ジョブ制御の無いシェルから `&` で起動したとき）は、最初の `Readline()` が `io.EOF` を返し、Ctrl-D と同じく `quit` になる
- `-noshell` を付けると、`main` は `NewShell` も `go shell.Run()` も呼ばず、`Run()` から戻ったあとも `exited` を待たない。終了を始められるのは SIGINT と SIGTERM だけになる（理由は[判断の一覧](Design-Decisions#stdin-が端末でないときはフラグでシェルを外す)）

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
| `Readline()` の外（応答を待っている間など） | 端末ドライバが SIGINT を送り、シグナル変換 goroutine が `evSignal` にする | shutdown |
| 別の端末から `kill -INT` / `kill -TERM` | `evSignal` | shutdown |

</details>

- `logs` で追従している間も `Readline()` の中なので、表の 1 行目に当たる。ただし Ctrl-C は `FuncFilterInputRune` が Enter に置き換えるので、`ErrInterrupt` ではなく空の行が返り、追従をやめてプロンプトに戻る（[`logs`](Shell-Commands#logs)）
- 子はそれぞれ別のプロセスグループにいるので、どの場合も子には SIGINT が届かない
- readline の `CaptureExitSignal()` は呼ばない。呼ぶと同じシグナルを受ける channel が 2 つになり、readline 側も自分で `Close()` を呼んでしまう
- readline が自分で `signal.Notify` するのは SIGWINCH（端末幅）だけ。INT / TERM / HUP はシグナル変換 goroutine だけが受ける
- `Readline()` の外の Ctrl-C を、外からの `kill -INT` と同じく shutdown にしている理由は[判断の一覧](Design-Decisions#readline-の外の-ctrl-c-で-shutdown-する)にある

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

候補を出す段は 4 つある。どの段も、カーソルより前の部分だけを見る。

| カーソルの前 | 候補 | 確定したあとに足すもの |
|---|---|---|
| 1 語目を打っている途中 | コマンド名 | 空白 |
| `help` のあとの 1 個目の引数 | コマンド名 | 空白 |
| 対象を取るコマンドのあとで、`:` を含まない語 | `all` と program 名 | `numprocs` が 2 以上なら何も足さない。1 なら空白 |
| `name:` のあと | `0` 〜 `numprocs - 1` | 空白 |

- index は 0 から始まる。ID と同じく `nginx:0` が 1 本目
- `numprocs` が 2 以上の program 名のあとに空白を足さないのは、続けて `:` を打てるようにするため。空白を足すと、`:` を打つ前に Backspace が要る。
  `numprocs: 1` の program は `db` と `db:0` が同じプロセスを指すので、空白を足して次の引数に進める
- `reload` / `quit` のように対象を取らないコマンドのあとでは、候補を出さない。どのコマンドが対象を取るかはディスパッチ表から引く
- `help` の引数はコマンド名なので、`help st` で Tab を押すと `start` `status` `stop` を候補に出す。`help` が取る引数は 1 個までなので、`help stop ` のあとでは候補を出さない

### readline の `PrefixCompleter` は使わない

補完器は、readline の `AutoCompleter`（`Do(line []rune, pos int) ([][]rune, int)`）を自前で実装する。`PrefixCompleter` を使わない理由は[判断の一覧](Design-Decisions#prefixcompleter-を使わない理由)。

`Do` が返す 2 つ目の値は、「候補と共通の、すでに打った部分の長さ」。`nginx:` のあとでは、`:` より後ろだけを語と見なして返す。
`nginx:` まで打った時点なら長さ 0 と `0` 〜 `11` を返し、`nginx:1` なら長さ 1 と `""` `0` `1`（`1` `10` `11` の残り）を返す。こうすると readline は `:` の後ろだけを表示し、選んだ候補をカーソルの位置に書き足す。
上の例の表示は、この形で書いた試作を疑似端末で動かして取ったもの。

### 候補の元

- 補完器は、Tab を押すたびに readline 内部の goroutine から同期的に呼ばれる。
  ここから `Controller` のフィールドを直接読むと、reload で program が入れ替わるとき data race になる
- ループは program 名と `numprocs` の組の一覧を作り、`atomic.Pointer` に入れて公開する。作り直すのは `New` と reload のときだけ。
  公開した一覧は書き換えず、変わるときは新しい一覧を作ってポインタごと差し替える。補完器は `Load()` した一覧を読むだけなので、ロックが要らない
- 候補に状態は使わない（`start` のあとに `STOPPED` のプロセスだけを出す、などはしない。理由は[判断の一覧](Design-Decisions#補完の候補に状態を使わない)）
- `numprocs` が端末の 1 画面に収まらないほど大きいと、候補が画面からあふれる。readline には bash の `Display all 100 possibilities?` に当たる確認が無い。試したのは `numprocs: 12` まで
- stdout と stderr のどちらも端末でないとき（`taskmasterd -c x.yaml > log 2>&1` やパイプ）は、補完器を readline に渡さず、Tab で補完しない。`NewShell` は、起動したときの readline の幅（`readline.GetScreenWidth()`）が 1 以上のときだけ補完器を渡す

## 図の再生成

```sh
d2 --theme 0 --dark-theme 200 --pad 20 diagrams/shell.d2 diagrams/shell.svg
# 外側の <svg> に width / height を足す。無いと、SVG を単独で開いたときに窓の幅に縮んで表示され、拡大できない
sed -i -E '1s/(viewBox="0 0 ([0-9]+) ([0-9]+)")>/\1 width="\2" height="\3">/' diagrams/shell.svg
```
