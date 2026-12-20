# 判断の一覧

選択肢を比べて決めたことと、その理由と、採らなかった案。各ページには何をするかを書き、選択肢を比べて決めた理由はここに集める。
本家 supervisord と比べて決めたことは[本家と違えるところ](Differences-From-Supervisord)、破るとバグになる規則は[不変条件](Invariants)にある。

## プロセスの監視

### 子の終了を wait だけで検出する

子の終了は、watcher が `cmd.Wait()` から戻ることだけで知る（[並行モデル](Concurrency-Model#プロセスの終了は-cmdwait-だけで検出する)）。

- `SIGCHLD` ハンドラは書かない。Go ランタイムが子プロセスを管理していて、`signal.Notify(SIGCHLD)` はそれと干渉する。`cmd.Wait()` が `wait4` するのでゾンビも残らない
- 定期的な tick（生存確認の巡回）も持たない。`cmd.Wait()` はプロセスの終了を取りこぼさないので、tick を足しても保険にしかならない
- `/proc` の有無で生死を判定しない。ゾンビも `/proc` に残る

### STARTING で届いた終了を経過時間で判断する

`starttime` のタイマーの `evStartTimeElapsed` と watcher の `evExited` は別々の goroutine から届くので、ループに届く順は決まらない。`starttime: 0` ですぐ終わるプロセスでは、`evExited` が先に届くことがある。
届いた順で決めると、`starttime` を満たして終わったプロセスが、届く順しだいで起動失敗になり、`startretries: 0` なら `FATAL` になる。
そこで `STARTING` で `evExited` を受けたら、watcher が載せた終了時刻（`evExited.when`）と起動した時刻の差を `starttime` と比べる（[ライフサイクル](Process-Lifecycle#プロセスが死んだときの判断は-4-通り)）。本家 supervisord の `Subprocess.finish()` も、終了したときに経過時間を `startsecs` と比べる。

### シェルからの起動で retries を 0 に戻す

- シェルからの起動で `retries` を 0 に戻すのは、`retries` が自動の再試行の連続失敗を数えるものだから。
  戻さないと、`BACKOFF` で 3 回失敗したところを `stop` し、あとで `start` したとき、1 回目の失敗で `startretries: 3` を超えて `FATAL` になる

## 設定の再読み込み

### shutdown 中かどうかを入口で判定する

SIGHUP とシェルの `reload` は、shutdown 中かどうかを `reload(by)` を呼ぶ前に判定する（[設定の再読み込み](Config-Reload#流れ)）。
判定を `reload(by)` の中に置かないのは、shutdown 中の出力先が入口ごとに違い（SIGHUP はイベントログ、シェルは応答）、`reload(by)` の中で `by` によって分けることになるから。

### 消えたプロセスを groups で見分ける

`STOPPED` に入ったプロセスが設定から消えた側かは、その時点の `groups` で決める（[removed](Config-Reload#removed)）。
消した時点でプロセスに印を付ける方式にしないのは、足し直したときに印を外す処理が要るから。`groups` で見れば、足し直しの側で何もしなくて済む。

### プロセスを作り直さない理由

changed のプロセスを作り直すと、新しい `Process` の `gen` は 0 から数え直しになる。
古い `app:0`（gen 1）に停止シグナルを送った直後に新しい `app:0` を作って起動すると、新しいほうも gen 1 の `STARTING` になる。
古い子が死んで届く `evExited{id: "app:0", gen: 1}` は新しいプロセスとの照合を通り、新しい子は生きているのに起動失敗として扱われる（[世代番号](Concurrency-Model#世代番号gen)）。

`Process` を使い回せば、1 つの ID の `gen` は reload をまたいでも増え続ける。
古い子の `evExited` は、`STOPPING` の間に同じ `gen` で届いて `STOPPED` への遷移になり、予約による起動で `gen` が 1 つ進む。

設定から消えて終端状態（`STOPPED` / `EXITED` / `FATAL`）になったプロセスも捨てずに `retired` に残し、同じ `name:index` を足し直したら使い回す（[removed](Config-Reload#removed)）。
捨てると、足し直したときに作り直すことになり、`gen` が 0 から数え直しになる。
止めるときに設定したタイマーは取り消さないので、`app:0`（gen 1、`stoptime: 10`）を消すと、子がすぐ死んで `STOPPED` に入っても、`evStopTimeout{id: "app:0", gen: 1}` は 10 秒後に届く。
それまでに足し直した新しい `app:0` も gen 1 なので、それを `stop` して `STOPPING` にしていると、新しい子は `stoptime` を待たずに `SIGKILL` を送られる。
`starttime` と backoff のタイマーでも同じことが起きる。

作り直したプロセスに、消す前の `gen` だけを引き継ぐ案は採らなかった。`process.New` か `Process` に `gen` の初期値を渡す口が要る。`Process` を使い回す規則を `byID` から外したあとにも広げれば、変更は `Controller` の中で済む。

`retired` から戻すときは、`gen` 以外を作ったばかりのプロセスと同じ状態（`STOPPED`、未起動）にする。
消した時点の状態のまま戻す案は採らなかった。`cmd` の誤りで `FATAL` になった program を消し、`cmd` を直して `autostart: false` で足し直すと、`status` に前の代の `FATAL` と起動失敗の文言が出る。
本家 supervisord は足し直した program のプロセスを作り直すので、足し直した直後は `STOPPED` で未起動になる。`gen` が続くこと以外は、これと同じになる。

戻すときに、消す前の状態から `STOPPED` への遷移の行は書かない。作ったばかりのプロセスも、`STOPPED` への行を書かずに始まる。そのため、足し直したプロセスの最初の行は `from=STOPPED` になり、足し直したことはその前の `msg=reload` の行の `added` で分かる（[状態遷移](Event-Log#状態遷移)）。
`FATAL → STOPPED` などの行を `by=reload` で書く案は採らなかった。状態遷移図とイベントログの表に、足し直したときにしか通らない遷移が 2 本（`EXITED → STOPPED` と `FATAL → STOPPED`）増える。本家も、作り直したプロセスの状態を状態の変化のイベントを出さずに `STOPPED` で始め、program を足したことだけを `ProcessGroupAddedEvent` で知らせる。

## 制御シェル

### rl を Shell の中に閉じ込める

- `Run()` は `rl` を知らない。`Run()` がするのは `done` を閉じるところまでで、誰が `done` を見ているかは知らなくてよい。
  `rl` を `Controller` に渡すと、ループが readline に依存し、端末なしで `Run()` を動かすテストも書きにくくなる
- `rl` は `NewShell` が作り、`Shell` の非公開フィールドに入れる。`main` は `*Shell` を持つが `rl` には触れず、`rl.Close()` を呼ぶのは `Shell` の中だけ。
  `main` が `Run()` のあとに `rl.Close()` を呼ぶ案は採らない。`main` が `rl` に触れる経路が要るから
- `NewShell` を `Shell.Run()` と分けて `main` で先に呼ぶのは、readline の初期化が失敗しうるから。`controller.New` のあと `Run()` の前に呼べば、autostart で子を起動する前にエラーで終われる

### ブロックを解かないと何が起きるか

取り残されたシェルがどうなるかは、`main` が `Run()` とシェルのどちらの終了を待つかで変わる。

| `main` が待つもの | 取り残されたシェルは | ブロックを解かないと |
|---|---|---|
| `Run()`（`main` が `Run()` を呼び、シェルは別の goroutine。taskmasterd はこちら） | `main` が return するとプロセスごと消える | 送信・応答待ちで取り残されても実害は無い。`Readline()` の中で消えると端末が raw mode のまま残る |
| シェル（シェルを `main` で実行し、`Run()` は別の goroutine） | `main` が return しない | [3 か所](Control-Shell#シェルがブロックする-3-か所とその解除)のどこでブロックしていても、taskmasterd が終わらない |

- どちらの形でも、`done` と、`Readline()` を戻らせる手段（クローズ用 goroutine が stdin を閉じる）は要る。前者は端末を raw mode から戻すため、後者はプロセスを終わらせるため
- 前者で raw mode が残るのは、`main` が return するとほかの goroutine の `defer` が実行されないから。シェルの中に `defer rl.Close()` を書いても、`Readline()` でブロックしたまま消えれば呼ばれない
- `Readline()` を戻らせるのをクローズ用 goroutine に任せても、前者には同じ問題がある。`main` が `Run()` の直後に return すると、クローズ用 goroutine が stdin を閉じる前にプロセスが消えうる

### stdin を Shell が作って閉じる

`NewShell` は `readline.NewCancelableStdin(os.Stdin)` を自分で作って `Config.Stdin` に渡す。クローズ用 goroutine は `done` が閉じたらそれを閉じ、シェルの `defer` の `Shell.close()` はそれを閉じてから `rl.Close()` を呼ぶ（[`main` はシェルを join する](Control-Shell#main-はシェルを-join-する)）。

- stdin を閉じるのは、端末を読む goroutine が stdin の `Read` で止まっていると、`rl.Close()` が戻らないから。
  `CancelableStdin.Close()` は内部の `stop` channel を閉じ、待っていた `Read` は `io.EOF` を返す（[std.go#L107-L133](https://github.com/chzyer/readline/blob/v1.5.1/std.go#L107-L133)）
- 自分で作るのは、readline に作らせると参照が手元に残らないから。readline は `Config.Stdin` が nil なら `CancelableStdin` を作るが、すぐに `FillableStdin` で包んで `Config.Stdin` を置き換える（[readline.go#L100-L104](https://github.com/chzyer/readline/blob/v1.5.1/readline.go#L100-L104)）。
  `rl.Close()` が閉じるのは外側の `FillableStdin` だけ
- クローズ用 goroutine で `rl.Close()` を呼ぶ案は採らない。`rl.Close()` の中の `Terminal.Close()` は `ExitRawMode()` で `RawMode.state` を読み、シェル goroutine の `Readline()` の `EnterRawMode()` は同じ `state` に書く。
  readline v1.5.1 の `RawMode` には排他が無く（[utils.go#L264-L278](https://github.com/chzyer/readline/blob/v1.5.1/utils.go#L264-L278)）、2 つが並ぶと `go test -race` が報告した。
  stdin を閉じるだけなら、`CancelableStdin.Close()` は atomic のフラグと channel の `close` だけなので、並行に呼んでよい
- `rl.Close()` だけを呼び、戻らなければ放置する案は採らない。この案でも、`Readline()` の最中に SIGTERM で終わるときは、`main` がクローズ用 goroutine を待たないので終わる。
  `logs` の追従を `q` で抜けたあとに `quit` で終わるときは、シェル goroutine の `defer` の `rl.Close()` が止まり、`exited` が閉じないので `main` も return しない
- 2026-12-19 に pty で試すと、stdin を閉じない版では `logs healthy` → `q` → `quit` のあと 8 秒待っても終わらず、閉じる版では 0.1 秒以内に終わった。追従中に SIGTERM を送ったときも 0.1 秒以内に終わった

### シェルはどの出口からも quit を送る

シェルが終わるときは、`done` が閉じていなければ `quit` を送る（[`main` はシェルを join する](Control-Shell#main-はシェルを-join-する)）。

- readline v1.5.1 では、Ctrl-D と stdin が閉じたことを `Readline()` の戻り値で見分けられない。どちらも `io.EOF` になる。
  プロンプトで stdin が閉じたときは、Ctrl-D と同じ扱いで `quit` になる。`logs` の追従中だけ扱いを変えると、同じ「stdin が閉じた」で、プロンプトにいたか追従中だったかによって動作が分かれる
- シェル無しで監視を続ける案は採らない。どこでも続けるには、Ctrl-D でも `quit` にしないことになる。続けた taskmasterd を止めるには `kill -TERM` が要る
- 2026-12-19 に pty で試すと、追従中に `quit` を送らない版では、端末を閉じても、パイプの stdin を読み切っても、4 秒待って taskmasterd は終わらなかった。送る版では、どちらも 0.1 秒以内に終わった
- stdin が端末でないときに起動してすぐ終わる動作も、この判断から来る。シェル無しで監視を続けるには `-noshell` を付ける（[stdin が端末でないときはフラグでシェルを外す](#stdin-が端末でないときはフラグでシェルを外す)）

### stdin が端末でないときはフラグでシェルを外す

stdin が端末でなくても、シェルは端末のときと同じく stdin を読み、読み切ったら `quit` を送る（[シェルはどの出口からも quit を送る](#シェルはどの出口からも-quit-を送る)）。
`< /dev/null` で起動したとき、`nohup` で起動したとき、ジョブ制御の無いシェル（スクリプトの中など）から `&` で起動したときは、最初の `Readline()` が `io.EOF` を返すので、起動してすぐに shutdown する。
シェル無しで監視を続けたいときは `-noshell` を付ける。`main` はシェルを作らず、SIGINT か SIGTERM を受けて `Run()` から戻るまで待つ（[終了](Control-Shell#終了)）。

- 既定の動作は変えない。`printf 'status\nquit\n' | taskmasterd` のように、パイプでコマンドを流して終わらせる使い方がそのまま使える
- 2026-12-20 に `configs/minimal.yaml` で試すと、`< /dev/null` では 0.17 秒、擬似端末の上の `nohup` では 0.07 秒で、どちらもイベントログに `msg=cmd cmd=quit` を書いて終わった。
  `-noshell` を付けて `< /dev/null` で起動すると、3 秒後も子が動いており、SIGTERM で終了コード 0 で終わった。擬似端末の上で `-noshell` を付けて Ctrl-C を送ると、`msg=signal signal=2` を書いて終わった

| 案 | 採らない理由 |
|---|---|
| stdin が端末でなければ、フラグ無しでシェルを外す | パイプでコマンドを流す使い方ができなくなる。stdin を読み切っても終わらないので、止めるのに `kill -TERM` が要る |
| フラグを設けず、今の動作のままにする | stdin が `/dev/null` になる起動方法（`nohup`、systemd の既定）では、起動してすぐに終わる。避けるには `tail -f /dev/null \| taskmasterd` のように、閉じない stdin をつなぐ必要がある |
| stdin を読み切ったら、`quit` を送らずにシェルだけを終える | `Readline()` の戻り値では Ctrl-D と stdin が閉じたことを見分けられないので、Ctrl-D でも `quit` しなくなる |

### 解析で使わないもの

- 引用符は解釈しない。引数に空白が入ることは無いから。
  program 名は設定を読む時点で英数字と `_` `.` `-` に限られ（`internal/config/load.go` の `validateProgram`）、
  `:` を含まないので `name:index` の区切りも曖昧にならない。先頭の `-` も拒否するので、引数がオプションに見えることもない
- index の検査に `strconv.Atoi` は使わない。`Atoi` は `+1` と `-1` も受け付けるので、`workers:+1` が `workers:1` として通ってしまう
- `flag` パッケージは使わない。オプションを持つコマンドが無いから。
  既定の `ExitOnError` のまま使うと、不正な 1 行で taskmasterd ごと `os.Exit(2)` する
- 意味解析をシェル側に置かない。名前と `numprocs` は reload で変わる `Controller` の状態だから。
  構文解析は `Controller` を知らない純関数にしておき、「何を打っても落ちない」ことをテーブルテストで固定する

### PrefixCompleter を使わない理由

補完器は readline の `AutoCompleter` を自前で実装する（[補完](Control-Shell#補完)）。`PrefixCompleter` では次の 2 つができないから。

- `PcItem` と `PcItemDynamic` は、候補の末尾に必ず空白を足す（[complete_helper.go#L66-L72](https://github.com/chzyer/readline/blob/v1.5.1/complete_helper.go#L66-L72)、[#L86-L87](https://github.com/chzyer/readline/blob/v1.5.1/complete_helper.go#L86-L87)）。`nginx` のあとに空白が入る
- `PrefixCompleter` は語を空白でしか区切らないので、`nginx:` の続きを候補にするには `nginx:0` 〜 `nginx:11` を丸ごと返すことになる。
  readline は候補を「打った部分 + 候補の残り」で表示するので（[complete.go#L201](https://github.com/chzyer/readline/blob/v1.5.1/complete.go#L201)、[#L222-L223](https://github.com/chzyer/readline/blob/v1.5.1/complete.go#L222-L223)）、80 桁の端末では `nginx:0    nginx:1 …` が 2 行に並ぶ

### 補完の候補に状態を使わない

- 候補に状態は使わない（`start` のあとに `STOPPED` のプロセスだけを出す、などはしない）。状態は 1 秒に何回も変わるので、`atomic.Pointer` で公開するには向かない

### Readline の外の Ctrl-C で shutdown する

`Readline()` の外で押した Ctrl-C は、外からの `kill -INT` と同じく shutdown させる（[Ctrl-C とシグナル](Control-Shell#ctrl-c-とシグナル)）。

シェルが `Readline()` の外にいるのは、要求をループに送ってから応答を受け取るまでの間だけ。
`start` / `stop` / `restart` は遷移を 1 つ進めた直後に応答を返すので（[応答を待たない理由](#応答を待たない理由)）、この間に子の状態が変わるのを待つ時間は含まれない。
待つのをやめるつもりで Ctrl-C を押す場面は、`stubborn` の `stop` のような数秒の待ちがあって初めて生まれる。

SIGINT で shutdown しない案は、どれも子の停止を壊すか、外からの `kill -INT` を効かなくする。

| 案 | 採らない理由 |
|---|---|
| `signal.Notify` から SIGINT を外す | 受け手のいない SIGINT では、Go のランタイムがプログラムを終わらせる（[os/signal の「Default behavior of signals in Go programs」](https://pkg.go.dev/os/signal#hdr-Default_behavior_of_signals_in_Go_programs)）。子に `stopsignal` を送らないまま taskmasterd だけが消え、子が残る |
| `signal.Ignore(syscall.SIGINT)` で無視する | 無視の設定は `exec` を越えて子に引き継がれる。Go 1.27.3 で `signal.Ignore(syscall.SIGINT)` のあとに起動した `sh` は、`/proc/self/status` が `SigIgn: 0000000000000002`（SIGINT のビット）だった。SIGINT のハンドラを自分で設定しない子は、`stopsignal: INT` で止まらなくなる。別の端末からの `kill -INT` も効かなくなる |
| シェルが `Readline()` の外にいる間だけ SIGINT を無視する | 端末の Ctrl-C と、別の端末からの `kill -INT` を区別できない。`start` の処理中に起動した子は、SIGINT を無視した状態で始まる |

## シェルのコマンドと出力

### コマンドと文面

- `stopall` は持たない。`stop all` と同じ動作に 2 つ目の名前を付けることになり、`start` と `restart` にだけ `all` 版が無い理由も説明できなくなる
- `help` はループに送らない。文面はディスパッチ表から作れて、`Controller` の状態を読まないから。shutdown 中でも表示できる
- 端末に出す文面は英語で、ASCII だけにする。列を揃えるときにバイト数と表示幅が一致する。日本語を混ぜると 1 文字が 2 桁を占め、`len()` で幅を数えられない
- 応答も `rl.Stdout()` に書く。非同期の出力（[出力の多重化](Output-Multiplexing)のビュー層）と書き込み口を 1 つにそろえる

### 解析のエラーの出し方

構文解析で見つかったエラーのある行は、丸ごとループに送らない（[解析のエラー](Shell-Commands#解析のエラー)）。`stop healthy workers:x` で `healthy` だけが止まると、打った人はどこまで実行されたかを確かめる手間を負う。

- 対象の誤りは、欠けている部分ごとに文面を分ける。`invalid target` の 1 種類にまとめると、打った人が `:` の前と後ろのどちらが悪いかを自分で見比べることになる
- 対象は `%q` で引用符に入れて出す。`workers:` の末尾の `:` のように、文面の区切りと紛れる文字が見分けられる

意味解析のエラーは対象ごとに返し、ほかの対象はそのまま処理する。本家も同じで、`status test nosuch` は `nosuch: ERROR (no such process)` を出したうえで `test` の行も出す（実測）。本家はエラーの行を表の前に出す。

### 応答を待たない理由

`start` / `stop` / `restart` は、遷移を 1 つ進めた直後に応答を返す（[応答を返す時点](Shell-Commands#応答を返す時点)）。

本家の supervisorctl は待つ。実測では、`start stubborn` は `startsecs` の 1 秒後に `stubborn: started` を返し、
`stop stubborn` は `stopwaitsecs` の 5 秒後に `stubborn: stopped` を返した。即 `exit 1` する program の `start` は `FATAL` になるまで 2 秒待ち、`ERROR (spawn error)` を返した。

![stop stubborn の応答を返す時点の比較](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell-commands/reply-timing.svg)

taskmasterd が待たない理由は 2 つある。

1 つ目は Ctrl-C の行き先。応答を待つ間、シェルは `Readline()` の外にいる。そこで押した Ctrl-C は端末ドライバが SIGINT に変え、taskmasterd 全体が shutdown する（[Ctrl-C とシグナル](Control-Shell#ctrl-c-とシグナル)）。
`stubborn` の `stop` で 5 秒待たされ、待つのをやめるつもりで Ctrl-C を押すと、全 program が止まる。本家は supervisorctl だけが終わるので、待たせても失うものが少ない。

2 つ目はループの構造。待つには、ループが `reply` を目的の状態になるまで持ち続け、遷移のたびに照合する必要がある。
目的の状態に着かない場合（`start` した program を `reload` が消した、shutdown が始まった）にも、誰かが `reply` に答えなければシェルが取り残される。

### 応答の行

- `status` のエラーの行を表の後ろにまとめるのは、表の途中にエラーの行を挟むと、列のそろった行が分断されて読みにくいから。kubectl も見つからなかった名前のエラーを表とは別に出す
- `STOPPING` 中の `start` を予約にするのは、`stop` の直後に `start` を打つと `stubborn` のような program では `stoptime` の間ずっと受け付けられないから。予約にしておけば打ち直さなくてよい
- `spawn failed` に `ERROR` を付けないのは、要求は実行され、プロセスはこのあと自動の再試行に入るから。`ERROR` は要求を実行しなかったときだけに使い、理由を[解析のエラー](Shell-Commands#解析のエラー)の 4 つに限る
- まとめ指定で何もしなかったプロセスに行を出さないのは本家と同じ。実測では、`stop all` は `STOPPED` だった `stubborn` に触れず、止めた 2 つだけを `crash: stopped` `test: stopped` と出した。
  本家の `rpcinterface.py` は `make_allfunc` に `isRunning` / `isNotRunning` を渡し、対象を先に絞っている
- 個体指定でエラーにするのは、打った人がそのプロセスを名指ししているから。`start all` で動いているプロセスを毎回エラーとして並べると、本当のエラーが埋もれる
- シグナルを名前で出すのは、シェルの読み手に `kill -l` を引かせないため。イベントログは番号で書く（[イベントログで決めたこと](#イベントログで決めたこと)）。
- `resized` を `changed` と別の語にするのは、残る index のプロセスを再起動しないから。再起動したかどうかを応答で見分けられる。
- 本家の `update` と同じ形で、語は `available` / `changed` / `disappeared` から変えている。`available` は本家では「読んだが、まだ追加していない」を意味し、taskmaster の `reload` は読んだ時点で追加まで済ませるから
- `help` の一覧に使い方と説明を並べるのは、本家の `help` がコマンド名だけを段組みで並べ、使い方を見るには `help <topic>` をもう一度打たせるから。

### logs

- エラーのある対象で追従を始めないのは、追従を始めてから出したエラーの行は、ログの行に押し流されて読めなくなるから。
- 破棄を知らせるのは、何も出ないときに、子が何も書いていないのか、破棄しているのかを見分けられるようにするため。

### logs の追従中も Readline から出ない

`logs` は `Readline()` の中で追従する（[`logs`](Shell-Commands#logs)）。

`Readline()` の中にいる理由は 3 つある。

1 つ目は Ctrl-C。`Readline()` の間は端末が raw mode で `ISIG` が落ちているので、Ctrl-C は SIGINT にならず、1 バイトとして readline に届く（[Ctrl-C とシグナル](Control-Shell#ctrl-c-とシグナル)）。
追従をやめるつもりで押した Ctrl-C で、taskmasterd 全体が shutdown することはない。

2 つ目は描き直し。ログの行を `rl.Stdout()` に書くと、readline が案内の行を消してからログの行を書き、案内を描き直す。

3 つ目は stdin。readline は端末を読む goroutine を持ち、`bufio.Reader` で先読みする（[terminal.go#L132](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L132)）。
`Readline()` の外で自分で stdin を読むと、この goroutine が先に読んだバイトと取り合いになる。

### シェルのコマンドで採らなかった案

| 案 | 採らない理由 |
|---|---|
| `start` / `stop` が `RUNNING` / `STOPPED` まで待つ（本家の動作） | 待つ間の Ctrl-C で taskmasterd 全体が shutdown する（[応答を待たない理由](#応答を待たない理由)） |
| 起動の失敗を `ERROR (spawn error)` で返す（本家の文面） | 要求は実行されていて、プロセスは自動の再試行に入っている。`ERROR` の理由が 5 つになり、「要求を実行しなかった」という `ERROR` の意味がぼやける |
| 重複した ID は、個体指定が 1 回でもあれば個体指定として扱う | 全引数を展開し終わるまでプロセスを動かせず、展開・実行・行の組み立ての 3 段に分かれる。効くのは同じプロセスを 1 回の要求で 2 通りに書いたときだけ |
| program ごとの集計行（`workers  3/4 RUNNING`）を出す | `numprocs` のプロセスは ID 順で隣り合うので、行を数えれば分かる。集計行と各行の 2 か所に同じ事実が出る |
| 本家の `name:*` を受け付ける | `name` だけで program 全体を指せる。同じものを 2 通りに書けると、補完の候補も 2 倍になる |
| 状態に色を付ける | 端末でない出力先（`script` での記録、テストの比較）にエスケープシーケンスが混ざる |
| `status` を JSON でも出す | 出力を読むのは人間だけ。機械が読む記録はイベントログが担う |
| `logs` を全画面にする（k9s のログの画面のように、alternate screen でスクロールと検索を持つ） | TUI のライブラリが端末と stdin を握り、readline と取り合う。追従の間は readline を閉じて作り直すことになる。遡って読むのは端末のスクロールバックで足りる |
| `logs` を Ctrl-C だけで止める（本家の `tail -f` と `fg`） | `Readline()` の外で追従すると、Ctrl-C は SIGINT になり、taskmasterd 全体が shutdown する。本家は supervisorctl だけが終わるので困らない |
| `logs` の対象にエラーがあっても、正しい対象だけで追従する | エラーの行がログの行に押し流され、打った人は一部の対象が抜けていることに気づかない |

## 出力の多重化

### O_APPEND や mutex では防げない

fd 直結のまま行の破損を防ぐ方法は、2 つあるように見える。どちらも使えない。

mutex には、置く場所が無い。共有ファイルの fd を子の標準出力に渡した時点で、書き手は `numprocs` 個の子プロセスになり、taskmasterd は `write(2)` の経路に一度も入らない（fd 直結が 407 MB/s 出るのはそのため）。ロックを取るべき主体が親側に存在しない。ロックを効かせるには、子が書き込みのたびに `flock(2)`（ファイルへの助言ロック）を取る必要がある。それは任意のユーザープログラムを書き換えるということで、supervisor が監視対象に要求できることではない。

O_APPEND が保証するのは、行の原子性とは別のもの。この追記モードが保証するのは「末尾へのシークと書き込みが 1 回の `write(2)` として不可分に行われる」ことであって、「1 行が 1 回の `write(2)` に収まる」ことではない。間に入った 8 KiB も、途中で区切られた 8264 バイトも、どちらも不可分に追記されていて、1 バイトも失われていない。それでも行は壊れる。固定長 99 バイト（改行を除く）の行を 8 プロセスで出力させると、O_APPEND 付きの共有 fd では次のようになる。

```log
name=p00 seq=0000328 XXXXXXXXXX…（68 文字で切れた）…name=p01 seq=0000001 XXXXXXXXXX…
```

O_APPEND が防ぐのは上書きで、行の原子性は保証しない。

1 行 = 1 回の `write(2)` にできれば追記モードだけで防げるが、それには子のバッファリングを変えるしかない。`setvbuf(3)` を使うには子のソースを書き換える必要があり、`stdbuf(1)`（実体は `LD_PRELOAD` によるライブラリの差し込み）は、静的リンクされたバイナリや、libc の stdio を通らない Go のバイナリには効かない。任意のプログラムを監視する以上、監視対象のバッファリングの仕方を前提にした設計は採れない。

多重化を選んだ理由はもう 1 つある。パイプを持たないと taskmasterd は子の出力を一度も読まないので、ビュー層のプレフィックスも attach も作れない。多重化は破損への対策であり、出力を taskmasterd に通すための仕組みでもある。

> [!NOTE]
> 採用した案の `sink` も O_APPEND で開くが、目的が違う。並行書き込みの問題は「書き手を 1 つに絞る」ことで解決しており、O_APPEND は logrotate のような外部の書き手に備えた保険。

### sink を途中で閉じない

`sink` は taskmasterd が終わるまで閉じず、reload で program が消えても閉じない（[所有と寿命](Output-Multiplexing#所有と寿命)）。

途中で閉じない理由は 2 つある。fd は 11 program × 2 = 22 本（`configs/taskmasterd.yaml` の 12 program のうち、`silent` は破棄なので `sink` を持たない）で、`ulimit -n` に比べれば無視できる。また、参照カウントで管理すると pump の寿命管理が Controller に入り込み、「所有者は 1 つ」という原則が崩れる。

消えた program の子は `STOPPING` の間も書き続けるので、閉じてよい時点を知るには子と pump が全部終わったことを数える必要があり、参照カウントと同じ問題になる。

### ファイル層にプレフィックスを入れない

ファイル層にプレフィックスを入れないのは、読むのが機械だから。構造化出力の前にプレフィックスを付けると、形式が壊れて元に戻せない。

```log
{"level":"info","msg":"started","port":8080}          ← jq で読める
app:0/12345 | {"level":"info","msg":"started",...}    ← 読めない
```

プレフィックスを取り除くには、取り除く側が書式を知っている必要がある。そのため、一度壊すと戻せない。docker がコンテナごとのログ（json-file なら 1 行ずつ JSON で包む）にプレフィックスを入れず、compose の `[alpha-1]` は CLI が端末に出力する時点で付けているのも同じ理由。

### 登録ごとに channel と goroutine を分ける

登録ごとに channel と goroutine を分けるのは、宛先の 1 つが止まっても、ほかの宛先を巻き込まないため。書く goroutine を view 全体で 1 本にすると、止まった宛先への `Write` から戻らない間、ほかの宛先にも行が届かない。

### ファイルを読み出さない理由

`logs` は、出力ファイルを読んで追うこともできる。本家 supervisord と kubernetes はそうしている。docker の既定の log driver も、コンテナごとのファイルに書く。taskmaster がそうしないのは、ユーザーが指定する出力ファイルを子が書いたバイト列のまま残すことと、`numprocs` 個のプロセスが 1 つのファイルに書くことの 2 つによる。

本家 supervisord の `supervisorctl tail -f` は、program の `stdout_logfile` を読む（[http.py#L737-L756](https://github.com/Supervisor/supervisor/blob/4.3.0/supervisor/http.py#L737-L756)）。
0.1 秒ごとにファイルの大きさを見て増えた分を返し、inode が変わったらローテーションされたとみなして開き直す（[http.py#L637-L689](https://github.com/Supervisor/supervisor/blob/4.3.0/supervisor/http.py#L637-L689)）。
ファイルの中身は子が書いたバイト列そのままなので、1 回の `tail -f` で追えるのは 1 プロセスの 1 ストリームだけで、行に出どころは付かない。

kubernetes では、kubelet がコンテナランタイムに書き出し先を CRI で伝え、ランタイムがそこに書く。既定の置き場所は `/var/log/pods` の下（[Logging Architecture](https://kubernetes.io/docs/concepts/cluster-administration/logging/)）。
ファイルのパスは `<namespace>_<pod 名>_<pod の UID>/<コンテナ名>/<再起動回数>.log` で、コンテナの 1 回の起動ごとに 1 ファイルになる（[kuberuntime/helpers.go](https://github.com/kubernetes/kubernetes/blob/master/pkg/kubelet/kuberuntime/helpers.go) の `BuildPodLogsDirectory` と `buildContainerLogsPath`）。
`kubectl logs` を受けたノードの kubelet は、このファイルを直接読んで返す。読めるのは最新のファイルだけで、ローテーションは既定で 10 MiB × 5 ファイル（同じページ）。

docker の既定の log driver（json-file）も、1 ファイルに 1 コンテナの出力だけを書き、1 行ごとに `stream`（stdout か stderr）と `time` を付けた JSON にする（[JSON File logging driver](https://docs.docker.com/engine/logging/drivers/json-file/)）。

kubernetes と docker のファイルは、書き手が 1 つのコンテナだけで、出どころはパスで分かる。ファイルを持つのはランタイムなので、形式も自由に決められる。taskmaster の出力ファイルはどちらにも当たらない。

- ユーザーが `stdout:` で指定したファイルには、プレフィックスも時刻も足さない（[ファイル層](Output-Multiplexing#ファイル層--機械が読む)）。形式を持ったファイルが欲しければ、別にもう 1 本書くことになる
- `numprocs` 個のプロセスが 1 つの `sink` に書くので、ユーザーのファイルからは `web:0` と `web:1` の行を見分けられない

そのため、ファイルを読む形には 2 通りしか無く、どちらも採らない。

| 案 | 採らない理由 |
|---|---|
| ユーザーの出力ファイルを読む（本家と同じ） | `name:index/pid` のプレフィックスが作れない。`logs web` で `numprocs` 個のプロセスを追っても、どの行がどのプロセスのものか分からない |
| Process ごとに、形式を持った 2 本目のファイルを書いて読む（kubernetes と同じ） | ディスクへの書き込みが 2 倍になる。ローテーション、置き場所の設定、program が消えたときの後片付けが要る。`logs web` で 4 プロセスを追うには、4 本のファイルを時刻の順に並べ直す必要がある |

ファイルを挟む形で得られるのは、読み手が遅くても、ファイルに残っている間は行を捨てずに遅れて追いつけること、過去の行を出せること、読み手を別のプロセスにできることの 3 つ。
kubernetes がファイルを挟むのは、`kubectl` が別のマシンにいて、読むのが kubelet という別のプロセスだから。taskmaster ではシェルと監視が同じプロセスにあり、過去の行は出さないと決めているので、効くのは行を捨てないことだけになる。
`logs` の追従中は Ctrl+S が XOFF にならないので（[バックプレッシャー](Output-Multiplexing#バックプレッシャー)）、行を捨てる場面はもともと少ない。そのために 2 本目のファイルとローテーションを持つより、メモリの上で view から直接渡すほうが部品が少ない。

### 破棄に /dev/null を渡す

パイプを作って読み捨てないのは、捨てるためだけに goroutine と read システムコールのコストを払い続けることになるから。

### ビュー層が詰まったら捨てる

正とするのはファイル層（イベントをファイルに記録するのは課題の必須要件）で、ビューは人間が見るための補助。遅い端末のせいで監視対象が止まるのは、supervisor の役割に反する。
docker の log driver の `mode=non-blocking` も同じ考え方で、コンテナごとのバッファ（既定 1 MB）があふれたら新しい行を捨てる。docker の既定は `blocking` で、ドキュメントは「アプリケーションの書き込みを止めるより、捨てるほうが望ましいことが多い」と書く（[Configure logging drivers](https://docs.docker.com/engine/logging/configure/)）。
`kubectl logs` はこの比較に当たらない。ランタイムがファイルに書き、kubelet がそれを読むので、読み手の遅れはファイルが吸収し、書き手は止まらない（[ファイルを読み出さない理由](#ファイルを読み出さない理由)）。遅れた読み手がローテーションで消えた行を読めるかは確かめていない。

### スループット

1 行 88 バイト（改行込み）× 100 万行（88 MB）を 1 プロセスで出力したときの実測値は次のとおり。

![方式ごとのスループット（MB/s）](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/throughput.svg)

| 方式 | 速度 | 備考 |
|---|---|---|
| fd 直結 | 407 MB/s | 子が直接 write する。taskmasterd の処理は一度も入らない |
| 多重化・行ごとに `write(2)` | 44.5 MB/s | 9 倍遅い。システムコールが 100 万回 |
| 多重化・`ReadSlice` に変更 | 50.1 MB/s | 読み側はボトルネックではなかった |
| 多重化・64 KiB バッファ + 200ms flush | 186.8 MB/s | 採用。fd 直結との残りの差 2.2 倍は read+write のコピーの分。計測時のフラッシュ条件は idle（最後の書き込みから 200ms）だった |

宛先ごとの書き手は `sink` 1 つだけなので、行単位の原子性をシステムコールで保証する必要がない。だから行ごとの `write(2)` はやめて、バッファ + 200ms のフラッシュにする。200ms は、最後の書き込みからではなく、**まだ書き出していない最初の書き込みから**数える。最後の書き込みから数える（idle）と、200ms より短い間隔で書き続ける子の出力は、64 KiB たまるまでファイルに出ない。

### quit の完了判定に pump の終了を含めない

`quit` の完了判定に pump の終了を含めない。孫が fd を開いたままだと EOF は届かない（3 秒で打ち切って確認）。プロセスグループごと `SIGKILL` すれば 0.051s で回収される。

### 出力の多重化で採らなかった案

| 案 | 棄却の理由 |
|---|---|
| ファイルにもプレフィックスを入れる | 構造化出力（NDJSON）が壊れ、取り除くには書式の知識が要るので元に戻せない |
| `bufio.Scanner` で行を読む | 64 KiB 超の行で `token too long` になり、その行が丸ごと消える（実測で 0 バイト）。しかもそこで止まり、その先を一切読まない |
| 行ごとに `write(2)` する | 書き手が 1 つなので原子性は不要。fd 直結比で 9 倍、採用案比で 4 倍遅い |
| stdout と stderr を 1 本のパイプにまとめる | 設定で別のパスを指定できる以上、分ける必要がある。ビューの種別表示（`!`）も失われる |
| `Cmd.WaitDelay` で打ち切る | 正常終了でも `ErrWaitDelay` が返りうるので、終了ステータスの解釈に例外が増える |
| プレフィックスを `[name-pid]` にする | program 名に `-` を含むことが多く、分解できない。pid は再起動で変わり、OS に再利用される |
| ビューに常に出す | `noisy` のような program が動いていると、プロンプトと応答が読めない。対象を絞る手段も別に要る |
| view が宛先を 1 つだけ持つ | 制御シェルの端末だけなら足りるが、attach の接続ごとに宛先が増える。一覧で持っても、コードはほとんど増えない |
| 書く goroutine を view 全体で 1 本にする | 止まった宛先への `Write` から戻らない間、ほかの宛先にも行が届かない |
| `[... N lines dropped]` を行が抜けた位置に正確に出す | 送れなかったとき、次に送る行の前に印を送る。印が送れなければその行も捨てて数え続ける必要があり、`pump` 側の処理が増える。数行のずれは読む人が困らない |
| 一定の間隔で `[... N lines dropped]` を出す | タイマーの goroutine が増え、印の位置もずれる |
| 登録する前の出力も出す（Process ごとのリングバッファ） | 複数の Process の行を時刻の順に並べ直すには、行ごとに通し番号が要る。過去の出力はファイル層で読める |
| 登録する前の出力も出す（全体で 1 つのリングバッファ） | 順序は保てるが、出力の多い program の行が、ほかの program の行をバッファから押し出す |
| `logs` で出力ファイルを読む（本家 supervisord と kubernetes の形） | ユーザーのファイルからは出どころが分からず、Process ごとに 2 本目のファイルを持つとローテーションと後片付けが要る（[ファイルを読み出さない理由](#ファイルを読み出さない理由)） |
| プレフィックスの幅を、登録したときの対象で固定する | reload で長い名前の program が増えると、その行だけ列がずれる。広げるだけの規則なら、reload を気にしなくてよい |
| 破棄する program にもビューのためにパイプを作る | 捨てるためだけに goroutine と read のコストを払わない、という破棄の理由が崩れる |

## イベントログ

### イベントログで決めたこと

| 論点 | 結論 | 理由 |
|---|---|---|
| 出力先 | コマンドラインフラグ `-l <path>`。既定は `taskmasterd.log`（カレントディレクトリ） | 課題の設定 13 項目に無い。設定ファイルにデーモン自身の設定を混ぜない。本家の既定も `$CWD/supervisord.log` |
| 開き方 | `O_WRONLY \| O_CREATE \| O_APPEND`、`0644`。開けなければ子を 1 つも起動せずに終了する（設定エラーと同じ扱い） | 動き出してから書けなくなるより、起動前に失敗するほうが分かりやすい。追記なので 2 回目の起動で前回分が消えない |
| 起動前のエラー | stderr にだけ出す。イベントログには書かない | ログファイルをまだ開けていない場合がある。CLI の `error:` 表示と二重には持たない |
| 形式 | `log/slog` の TextHandler。`msg` は固定の語彙、データは全部 `key=value`、文字列のまま残るのは OS のエラー文（`err`）だけ | `tail -f` で読めて、`grep` でもプログラムからの読み取りでも同じ形で扱える。JSON が要るときはハンドラを 1 行差し替えるだけ（[JSON にしたとき](#json-にしたとき)） |
| キーの名前 | 設定ファイルに同じ概念があるものは設定のキー名をそのまま使う（`exitcode` `startretries` `starttime` `stopsignal` `stoptime`） | 設定を書いた人がログを説明なしで読める |
| シグナルの表記 | 番号 | 設定の `stopsignal` が番号でも書けるのと同じ語彙で、`kill -9` とも揃う。名前表を持たずに済み、死因がどのシグナルでも出せる |
| 時刻 | ローカルタイムゾーン、ミリ秒（slog の既定） | 後からファイルを読んだとき何日の何時か分かる。起動からの経過秒は捨てる（`startup` の行から引ける） |
| レベル | `→ FATAL` と失敗した `reload` は ERROR、`→ BACKOFF` と `expected=false` の `→ EXITED` と `kill` は WARN | WARN 以上を拾うだけで「何かがうまくいっていない行」が全部揃うようにする |
| 書き込む場所 | 遷移は `to()` の 1 か所。遷移でない出来事は別の箇所で書く。どちらも書くのは `Run()` のループと、その前後の `main` だけ | 状態を変える場所とログを書く場所が一致すれば書き漏れが無い（[書き手は 1 本](#書き手は-1-本)） |
| 標準出力 | 出さない。ファイルだけ | 標準出力は制御シェルのもの。端末で見たいなら別端末で `tail -f` するか、`-l /dev/stderr` |
| pid | `spawn` 行で出し、プロセスが存在する状態から出る遷移行にも付ける | `numprocs > 1` の出力ファイルは全プロセスで共有するので、混ざった行の pid から `name:index` を引くのはこのログの仕事。pid は OS に再利用されるので生存区間（起点と終点）が要る |
| `self` | 自分の pid は `pid` ではなく `self` | 追記ファイルの中で以前の taskmasterd の pid が後の子に再利用されても `grep pid=` に混ざらない |
| ローテーション・レベル切り替え | やらない | 必須要件に無い |

### 実装上の約束

- 1 行 = 1 イベント = 1 回の `write(2)`。`O_APPEND` と合わせて、同じファイルに 2 つの taskmasterd が書いても行は壊れない（順序は混ざる）
- `msg` は空白を含まないので引用符が付かず、`grep msg=kill` がそのまま使える。値は型どおりに出る（数は引用符なし、bool は `true` / `false`、`time.Duration` は `500ms` / `1.5s`、空白を含む文字列だけ `"..."`）
- `spawn` を `→ STARTING` の行にまとめないのは、`to(STARTING)` が `Start()` の前に呼ばれるから。
  exec の失敗を「`STARTING` に入ったあとの起動失敗」として `BACKOFF` に移す経路（[ライフサイクル](Process-Lifecycle#起動失敗と-backoff)）を変えずに pid を出すには、`Start()` の後に 1 行足すのがいちばん単純
- 従来の標準出力向けの桁揃え表示 `  6.03s  crashloop:0  RUNNING  → EXITED    exit 42 (expected=false)` は、ファイルには入らない。
  桁揃えは端末で読むための見た目で、制御シェルの `tail` 相当のコマンドが同じ属性から作り直せる
- シグナルを `int` にすることと、`pid` を付ける条件は[不変条件](Invariants#イベントログと表示)

### 書き手は 1 本

ログに書くのは `Run()` のループと、その前（`startup`）と後（`exit`。そのあとファイルを閉じる）の `main` だけ。

- シグナルを受け取る goroutine はログを書かない。`SIGINT` / `SIGTERM` / `SIGHUP` をすべて `evSignal{syscall.Signal}` に変換して送るだけで、
  `action` / `reason` を決めて `msg=signal` を書くのはループ。reload の合図もここで受ける
- `Run()` から戻ったら `main` がファイルを閉じる。戻ったあとに書く goroutine がいないことが前提なので、ループの外から書く経路を作らない
- slog のハンドラは 1 行を 1 回の `Write` で書き、内部で mutex を持つ。仮に 2 本の goroutine から書いても行は混ざらない。
  守りたいのは「閉じたファイルに書かない」ことであって、行の原子性ではない

### JSON にしたとき

`slog.NewJSONHandler` に差し替えるとキーはそのままで、値の見た目だけ変わる。

| | Text | JSON |
|---|---|---|
| `time` | ミリ秒 `2026-09-27T20:18:11.251+09:00` | ナノ秒 `"2026-09-27T20:18:11.251481406+09:00"` |
| `delay`（`time.Duration`） | `500ms` | ナノ秒の整数 `500000000` |
| `signal` | `15` | `15`。どちらも `int` にしてから渡すのが前提。`syscall.Signal` のまま渡すと Text では `terminated`、JSON では `15` と、ハンドラによって見た目が異なる |

### やらないこと

- ローテーション、レベルの切り替え、標準出力へのミラー
- メール / HTTP / syslog への通知（ボーナス。`to()` から呼ぶ部分を小さく保っておけば、出力先を 1 つ足すだけで済む。フィルタは `level` と `expected=false` で掛けられる）
