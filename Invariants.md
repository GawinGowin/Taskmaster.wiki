# 不変条件

taskmasterd のコードを変えるときに守る規則と、破ったときに起きること。仕組みの説明はリンク先のページにある。

「守っているもの」の列は、規則を破ったときに失敗するテストか、コンパイルや `go vet` で止める仕組み。「なし」の規則は、破っても何も失敗しない。テストは `make test`（`go test -race ./...`）で走る。

## 状態とイベント

[並行モデル](Concurrency-Model)と[プロセスのライフサイクル](Process-Lifecycle)の前提。

| 規則 | 破ると | 守っているもの |
|---|---|---|
| 状態（`Process` の `state` / `gen` / `retries` / spec、`Controller` の `groups` / `byID` / `retired` / `cfg`）を書き換えるのは `Controller.Run()` のループだけ | 同期なしの読み書きになり、data race になる | `-race`。`Process.SetState` / `NextGen` / `NextRetries` は公開メソッドで、呼んでよい関数はコメントで示すだけ |
| `gen` を進めるのは `start()` だけ | `stop()` で進めると、止めた子の `evExited` が世代違いとして捨てられ、`STOPPING` から抜けない | `TestRequest_RestartStartsNextGen` |
| タイマーと watcher のイベントには、設定した時点の `id` と `gen` を値で載せる。タイマーのクロージャの中で `p` を読まない | 発火した時点の `gen` が載って照合を必ず通る。前の世代の backoff のタイマーが、新しい世代の `BACKOFF` を待たずに起動させる。`p.gen` を読むのも data race になる | `TestRequest_StopBackoffThenStart` |
| イベントを受けたループは、`gen` と今の状態を照合し、合わなければ捨てる。タイマーは取り消さない | 前の世代のタイマーが新しい子を止める。`stop` したあとに届いた `starttime` のタイマーが、`STOPPING` を `RUNNING` にする | `TestRequest_StopWhileStarting`、`TestBubble_StopStaysStopped` |
| タイマー・watcher・シグナル変換 goroutine は `Controller.post` で送り、`done` も一緒に待つ。シグナル変換 goroutine は `done` が閉じたら抜ける | `Run()` から戻ったあとに発火したタイマーが、バッファ（64）の埋まった `events` への送信で止まったまま残る。`signal.Stop` は channel を閉じないので、`range` で回すとシグナル変換 goroutine が受信で止まったまま残る | `TestBubble_TimersAfterRunReturns`、`TestRun_SignalGoroutineExits` |
| `exec.Cmd` は `Start()` が返す `wait` 関数の中にだけ置く。`Process` は `*os.Process` しか持たない | `cmd.Wait()` が書く `cmd.ProcessState` をループが読み、data race になる | `Process` に `exec.Cmd` のフィールドが無い |
| 子の終了は watcher の `cmd.Wait()` だけで知る。`SIGCHLD` を `signal.Notify` しない | Go ランタイムが持つ子の管理と干渉する | なし |
| `STARTING` で届いた `evExited` は、起動から終了まで（`evExited.when` − 起動した時刻）を `starttime` と比べ、`starttime` 以上なら `RUNNING` に進めてから処理する | `starttime: 0` ですぐ終わるプロセスが、`evExited` が `evStartTimeElapsed` より先に届いたときだけ起動失敗になる。`startretries: 0` なら `FATAL` になる | `TestExited_BeforeStartTimeElapsed` |
| 状態を変える関数は `to()` だけにし、遷移の行もそこで書く。`retired` から戻すときの `Process.Renew()` だけは、`process.New` と同じ作り直しとして扱い、行を書かない | イベントログに出ない遷移ができる | なし |

## 設定の再読み込み

[設定の再読み込み](Config-Reload)の前提。

| 規則 | 破ると | 守っているもの |
|---|---|---|
| 失敗しうる処理（読み込み、検証、出力先を開く）を、差分の適用より前に終える | 一部の program だけが新しい設定になった状態が残る | `TestReload_BadConfigAppliesNothing` |
| changed / resized の program と、止めている途中で足し直した program のプロセスは、`Process` を作り直さず spec を差し替える | `gen` が 0 から数え直しになり、古い子の `evExited` が新しい子の世代と一致する。生きている子を起動失敗として扱う | `TestReload_ReaddWhileStopping`、`TestReload_ChangedRestartsRunning` |
| 設定から消えたプロセスは、`STOPPED` に入るまで `byID` に残す。shutdown の完了判定（`isAllTerminal`）は `groups` ではなく `byID` を回す | `stoptime` を過ぎても `SIGKILL` を送らない。`quit` で `Run()` が先に戻り、子が ppid=1 で残る | `TestReload_RemovedStopsBeforeForgetting` |
| 設定から消えて `byID` から外したプロセスは捨てずに `retired` に残し、同じ `name:index` を足し直したらそれを `byID` に戻す | `gen` が 0 から数え直しになり、前の代が設定した `starttime` / `stoptime` / backoff のタイマーのイベントが新しい子の世代と一致する。新しい子が `starttime` を待たずに `RUNNING` になり、`stop` すると `stoptime` を待たずに `SIGKILL` を送られる | `TestReload_ReaddAfterStopped` |
| `retired` から戻したプロセスは、`gen` 以外を作ったばかりのプロセスと同じ状態（`STOPPED`、未起動、`retries` は 0）にする | 消す前の `EXITED` / `FATAL` と起動失敗の文言が、足し直した program の `status` に出る。`autostart: false` なら `start` するまでそのまま残る | `TestReload_ReaddAfterTerminal` |
| 動いている子への停止シグナルは、spec を差し替える前に送る | 止める子に、新しい設定の `stopsignal` / `stoptime` を当てる | `TestReload_ChangedRestartsRunning` |
| reload が `stop()` を呼ぶのは `STARTING` / `RUNNING` / `BACKOFF` だけにし、予約は空のときだけ立てる | シェルの `restart` が立てた予約が立て直され、起動の行の `by` が `shell` から `reload` に変わる | `TestReload_ChangedKeepsShellReservation` |

## 出力

[出力の多重化](Output-Multiplexing)の前提。

| 規則 | 破ると | 守っているもの |
|---|---|---|
| 宛先パス 1 つに書く `Sink` は 1 つにし、`Controller` のレジストリ（`sinkFor`）から引く。`Process` に `Sink` を持たせない | 書き手が複数になり、`numprocs` 個のプロセスが共有するファイルで行が壊れる | `TestSinkFor_SamePathSameSink`、`TestNew_SharesSinks` |
| `Sink` を閉じるのは `Controller.Close()` だけで、taskmasterd の終了まで閉じない | reload で消えた program の子が `STOPPING` の間に出す行が、閉じた `Sink` への書き込みになる | なし |
| `pump` は view に待たない送信で行を渡し、宛先に直接書かない。`pump` をループに統合しない | 宛先かループが止まると `pump` がパイプを読まなくなる。64 KiB たまった子が `write(2)` で止まる | `TestView_WriteDoesNotBlock`、`TestView_StalledDestinationDoesNotBlockOthers` |
| `ReadSlice` が返したスライスは、channel に送る前にコピーする | 次の読み込みで上書きされ、書く goroutine が別の行を出す | `TestView_CopiesLine` |
| 登録を外したあとは、channel に残っていた行を宛先に書かない | `q` でプロンプトに戻ったあと、最大 1024 行が次のコマンドの入力や応答に混ざって出る | `TestView_UnregisterWhileStalled` |
| `Cmd.Stdout` / `Stderr` にはパイプの書き端の `*os.File` を渡し、`cmd.Start()` のあとで親側の書き端を閉じる | `io.Writer` を渡すと、`Wait()` が孫の終了まで戻らない。書き端を閉じ忘れると EOF が届かず、再起動のたびに fd と `pump` が 2 本ずつ増える | `TestStart_ClosesPipes` |
| 出力を破棄するときは `cmd.Stdout` を nil のまま残し、`os/exec` に `/dev/null` を開かせる。nil の `*os.File` を入れない | 子に閉じた fd が渡る。書き込みに失敗した子が 0 以外で終わり、`autorestart: unexpected` で再起動される | `TestBuildCmd_LeavesOutputNil`、`TestStart_Discard` |
| `Sink` と `View` はポインタで持つ | 中の `sync.Mutex` がコピーされる | `go vet` の copylocks |

## 制御シェル

[制御シェル](Control-Shell)の前提。

| 規則 | 破ると | 守っているもの |
|---|---|---|
| ループは `evRequest` の `reply` に 1 回だけ送る。`reply` が nil なら送らない | 応答が無ければシェルが待ち続ける。nil の channel に送るとループが止まる | `TestRequest_EveryCommandReplies`、`TestRequest_NilReply` |
| シェルは `events` への送信と `reply` の受信で、`done` も一緒に待つ | `Run()` から戻ったあと、シェルが取り残される | `TestShell_DoneWhileSending`、`TestShell_DoneWhileWaitingReply` |
| `done` が閉じたら、クローズ用 goroutine が stdin（`CancelableStdin`）を閉じて `Readline()` を戻らせる。`main` は `Run()` のあと `exited` を待つ | `Readline()` の中でプロセスが消え、端末が raw mode のまま残る | `TestShell_DoneWhileReading`、`TestShell_DoneBeforeAnyLine`、`TestShell_DoneWhileFollowing` |
| `done` が閉じたあとに `Readline()` が返した行は、コマンドとして扱わず、履歴ファイルにも書かずに捨てる | shutdown が始まったときにプロンプトで打ちかけていた行が、コマンドとして解析される。`help` なら一覧を出し、ほかのコマンドなら受け手のいない `events` に要求を積む。履歴ファイルに書くと、次に起動したときに上キーで Enter を押していない行が出る | `TestShell_DoneDropsPartialLine`、`TestShell_DoneKeepsPartialLineOutOfHistory` |
| `rl.Close()` は、シェル goroutine が `Readline()` から戻ったあとにだけ呼ぶ。クローズ用 goroutine からは呼ばない | `Terminal.Close()` の `ExitRawMode()` と `Readline()` の `EnterRawMode()` が、readline の `RawMode.state` を同期なしで読み書きする | `-race`、`TestShell_DoneWhileReading`、`TestShell_DoneBeforeAnyLine`、`TestShell_DoneWhileFollowing` |
| シェルが終わるときは、`done` が閉じていなければ `quit` を送ってから戻る（Ctrl-D、stdin が閉じたとき、`logs` の追従中に stdin が閉じたとき） | シェルの無いまま `Run()` が回り続け、`main` が `exited` を待つところまで進まない。止めるには `kill -TERM` が要る | `TestShell_EOFSendsQuit`、`TestShell_EOFWhileFollowingSendsQuit`。`done` が閉じていたら送らないことは `TestShell_DoneWhileReading`、`TestShell_DoneBeforeAnyLine`、`TestShell_DoneWhileFollowing` |
| `Shell.close()` は、`NewShell` が readline に渡した `CancelableStdin` を閉じてから `rl.Close()` を呼ぶ | 端末を読む goroutine が stdin の `Read` で止まっていると、`rl.Close()` が次のキー入力まで戻らない。`logs` の追従を `q` で抜けたあとの `quit` で、taskmasterd が終わらなくなる | なし |
| 引数の数の検査（`checkArgs`）と対象の形の検査（`checkTarget`）は、シェルとループの両方で行う | シェル以外から届いた要求の不正な対象を、ループがそのまま処理する。引数付きの `quit` で shutdown が始まる | `TestParseLine`、`TestCheckTarget`、`TestRequest_BadArgs`、`TestRequest_BadTarget` |
| 補完器は `Controller` のフィールドを読まず、ループが `atomic.Pointer` で公開した一覧を読む。公開した一覧は書き換えず、新しい一覧に差し替える | reload と Tab が重なると data race になる | `-race`、`TestReload_Names` |
| 起動したときの readline の幅が 1 以上のときだけ、補完器を readline に渡す | stdout と stderr のどちらも端末でないと幅は -1 になり、Tab で候補を 2 つ以上出すと readline v1.5.1 が `bytes.Repeat` に負の数を渡して panic する。taskmasterd が shutdown を通らずに落ち、子が残る | `TestShell_TabWithoutWidth` |
| readline の `CaptureExitSignal()` を呼ばない | 同じシグナルを受ける channel が 2 つになり、readline も自分で `Close()` を呼ぶ | なし |

## イベントログと表示

[イベントログ](Event-Log)と[シェルのコマンドと出力](Shell-Commands)の前提。

| 規則 | 破ると | 守っているもの |
|---|---|---|
| イベントログを書くのは `Run()` のループと、その前（`startup`）と後（`exit`）の `main` だけ | `Run()` から戻ったあと、`main` が閉じたファイルに誰かが書く | なし |
| シグナルは `int` にしてから slog に渡す | TextHandler では `terminated` / `killed` の名前になり、JSON では番号になる | なし |
| `transition` の `pid` は、`from` が `STARTING` / `RUNNING` / `STOPPING` で `Pid()` が 0 でないときだけ付ける。`status` の `PID` も、子が存在する状態のときだけ出す | 前の世代の pid が出る。`status` に出た古い pid を `kill` すると、OS が再利用した別のプロセスに当たる | `TestStatus_cells` |
| 時刻はモノトニック時計の読みを持ったまま渡す。`Round` / `Truncate` / `In` / `Local` / `UTC` は文字列にする直前にだけ使う | 壁時計が戻ると、`UPTIME` と `exited 5s ago` が負になる | なし |
| `Status` にポインタ・スライス・map・channel・interface を入れない | ループの外へ出た値が、ループの持つ状態と同じものを指す | なし |
