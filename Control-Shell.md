# 制御シェル

taskmasterd の `taskmaster>` プロンプトと、そこで打つコマンドの設計。
状態を書き換えるのは `Controller` のループ 1 本だけ、という[並行モデル](Concurrency-Model)の上に載る。

外部依存は [`github.com/chzyer/readline`](https://github.com/chzyer/readline) v1.5.1。

## 配線

[![制御シェルの配線](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell.png)](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell.svg)

実線は実装済み、破線・グレーは未実装。太枠は goroutine で、枠の外の円筒は goroutine をまたぐ channel。

シェルまわりの goroutine は 3 本。

| | goroutine | すること |
|---|---|---|
| ① | main | `Run()` のループを回す。`Run()` が返ったら `<-exited` で ② を待ってから return |
| ② | シェル（`RunShell`） | `Readline()` で入力を待ち、要求を `events` に送り、返事を待つ |
| ③ | 見張り | `RunShell` が `rl` を作った直後に立てる。`<-done` で寝て、閉じたら `rl.Close()` を呼んで終わる |

- ③ は状態を見張るわけではない。待つのは `done` だけで、`Controller` の状態は読まない
- [並行モデル](Concurrency-Model)の watcher goroutine（プロセスごとに `cmd.Wait()` する）とは別物
- ほかに `Run()` が立てるシグナル変換 goroutine、プロセスごとの watcher、タイマーがあるが、シェルとは `events` を介してしかつながらない

- シェルは状態を読み書きしない。打たれた行を要求に組み立ててループへ送り、返事を待つだけ
- ループが終わったことは `done` で知らせ、`rl.Close()` で `Readline()` を起こす。シェルが抜けきったことは `exited` で `main` に知らせる（次節）
- 子はそれぞれ別のプロセスグループにいるので、端末の Ctrl-C を受けない

## シェルとループのつなぎ目

シェルとループの間には向きの違う channel が 3 本ある。シェルから見た型で書く。

| channel | シェルが持つ型 | 書く側 | 読む側 | 閉じるか |
|---|---|---|---|---|
| `events` | `chan<- event`（送信専用） | シェル（ほかに watcher・タイマー・シグナル変換 goroutine） | ループ | 閉じない |
| `reply` | `<-chan` 結果（受信専用） | ループ | シェル | 要求ごとに作る使い捨て |
| `done` | `<-chan struct{}`（受信専用） | ループ（`Run()` を抜けるときに `close`） | シェル、`rl.Close()` を呼ぶ側 | `close` だけで知らせる。値は送らない |

- **シェルの持つ型を片方向にする。** シェルが `events` を受信したり、`done` を `close` したりすると、コンパイルが通らない。
  `events` の `close` も、送信専用にしておけば型で禁止できる（送り手が複数いるので、誰かが閉じたあとに別の送り手が送ると panic する）
- **`done` が `chan struct{}` で `close` するのは、待つ側が複数いるから。** 1 回送っただけでは 1 か所しか受け取れない。
  閉じた channel なら、何か所から何回読んでもすぐ返る。運びたい値も無いので、要素の型はサイズ 0 の `struct{}` にする
- ほかに、シェルから `main` へ向かう `exited`（`chan struct{}`）がある。`RunShell` が return するときに閉じる。
  `done` が「止まれ」の合図なら、`exited` は「止まった」の報告。ループとはつながらないので上の表には入れていない（[`main` はシェルを join する](#main-はシェルを-join-する)）

### シェルが止まる 3 か所と、起こし方

シェルの goroutine が止まりうるのは次の 3 か所だけ。`Run()` が抜けたあと、どれで止まっていても抜けられないといけない。

| どこで止まるか | 何を待っているか | `Run()` が抜けたあと、何で起こすか |
|---|---|---|
| `events` への送信 | channel | `select` で `<-done` も一緒に見る |
| `reply` からの受信 | channel | `select` で `<-done` も一緒に見る |
| `Readline()` の中 | 端末からのキー入力（readline の内部） | channel では起こせない。`rl.Close()` を呼ぶ |

- `events` にはバッファ（64）があるので、`Run()` が抜けたあとも送信自体はたいてい通ってしまう。
  取り残されるのは、そのあとの返事待ちのほう。なので、送るときだけでなく待つときも `done` を見る
- `Readline()` はシェルの `select` の外にあるので、`done` が閉じても気づけない。
  そこでシェルの中の見張り goroutine が `<-done` を待ち、閉じたら `rl.Close()` を呼ぶ。
  これで `Readline()` が `io.EOF` を返し、シェルは次の送信の `select` で `done` が閉じていることに気づいて抜ける（[終了](#終了)）
- まとめると、channel で待っているところは `done` で起こし、`Readline()` だけは `rl.Close()` で起こす。
  `rl.Close()` は `done` の合図を readline に届けるための橋渡しになる
- `Run()` は `rl` を知らない。`Run()` がするのは `done` を閉じるところまでで、誰が `done` を見ているかは知らなくてよい。
  `rl` を `Controller` に渡すと、ループが readline に依存し、端末なしで `Run()` を動かすテストも書きにくくなる
- 見張り goroutine は `RunShell` が `rl` を作った直後に立てる。`rl` を作った関数の中で閉じるので、`rl` がシェルの外に出ない。
  `main` が `Run()` のあとに `rl.Close()` を呼ぶ案は採らない。`main` が `rl`（か、それを持つ型）を持つことになるから

### 起こさないと何が起きるか

取り残されたシェルがどうなるかは、`main` がどちらの終わりを待つかで変わる。

| `main` が待つもの | 取り残されたシェルは | 起こさないと |
|---|---|---|
| `Run()`（`main` が `Run()` を呼び、シェルは別の goroutine。今の形） | `main` が返るとプロセスごと消える | 送信・返事待ちで取り残されても実害は無い。`Readline()` の中で消えると端末が raw mode のまま残る |
| シェル（シェルを `main` で回し、`Run()` は別の goroutine） | `main` が返らない | どの 3 か所で止まっていても、taskmasterd が終わらない |

- どちらの形でも `done` と `rl.Close()` は要る。前者は端末を戻すため、後者はプロセスを終わらせるため
- 前者で raw mode が残るのは、`main` が返るとほかの goroutine の `defer` が走らないから。シェルの中に `defer rl.Close()` を書いても、`Readline()` で止まったまま消えれば呼ばれない
- `rl.Close()` を見張り goroutine に任せても、前者には同じ穴がある。`main` が `Run()` の直後に返ると、見張りが `rl.Close()` を呼ぶ前にプロセスが消えうる

### `main` はシェルを join する

taskmasterd は前者の形をとり、`main` は `Run()` が返ったあと `<-exited` でシェルが抜けきるのを待ってから返る。

```
Run() ──close(done)──▶ 見張り goroutine ──rl.Close()──▶ Readline() が返る ──▶ シェルが return ──close(exited)──▶ main が返る
```

- 待つ側に goroutine を足す必要は無い。`main` は `Run()` から戻ったあと、続けて `<-exited` で待つだけ。
  シェルから終わるとき（`quit` / Ctrl-D）も、要求として `events` に送れば shutdown → `Run()` が返る → `done` の 1 本に合流するので、`Run()` の終わりを見張る goroutine も要らない
- `exited` が閉じていれば、端末は raw mode から戻っている。`Readline()` の中身の `Operation.Runes()` は、`EnterRawMode()` の直後に `defer ExitRawMode()` を置いているから
  （[operation.go#L382-L383](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L382-L383)）。`Readline()` から戻った時点で raw mode は解けている
- `rl.Close()` は見張りとシェルの `defer` の両方から呼ばれうるが、2 回呼んでも害は無い。
  `Terminal.Close()` と `CancelableStdin.Close()` は atomic のフラグで 2 回目を素通りし、`Operation.Close()` は `select` の `default` で詰まらない
- `main` が返る時点で見張りがまだ `rl.Close()` の途中でも、raw mode はもう解けているので害は無い
- 未決: `Readline()` が `io.EOF` でも `ErrInterrupt` でもないエラーを返したとき、シェルは `quit` を送らずに抜けうる。
  そのままだと `Run()` はシェルの無いまま回り続け、`main` も `exited` を待つところまで進まない。どの出口からも `quit` を送るか、シェル無しで続けてよいとするか

## コマンドの解析は 3 段

| 段 | どこで | すること | 失敗したら |
|---|---|---|---|
| 字句 | シェル | `strings.Fields(line)` で argv に分ける。空ならプロンプトに戻る | — |
| 構文 | シェル（純関数） | `argv[0]` をディスパッチ表で引き、引数の数を確かめ、対象を `name` / `name:index` / `all` に分ける（`strings.Cut` と `strconv.Atoi`） | エラーを出してプロンプトに戻る。ループには送らない |
| 意味 | ループ | その名前があるか、index が `numprocs` の範囲内か、今の状態で受け付けるか | 返事でエラーを返す |

- **引用符は解釈しない。** 引数に空白が入ることがないから。
  program 名は設定を読む時点で英数字と `_` `.` `-` に限られ（[`validateProgramNames`](https://github.com/GawinGowin/Taskmaster/blob/4a421ab/internal/config/load.go#L13-L35)）、
  `:` を含まないので `name:index` の切れ目もあいまいにならない。先頭の `-` も弾くので、引数がオプションに見えることもない
- **`flag` パッケージは使わない。** オプションを持つコマンドが無いから。
  既定の `ExitOnError` のまま使うと、不正な 1 行で taskmasterd ごと `os.Exit(2)` する
- **意味の検査をシェル側に置かない。** 名前と `numprocs` は reload で変わる `Controller` の状態だから。
  構文の段は `Controller` を知らない純関数にしておき、「何を打っても落ちない」をテーブルテストで固定する
- ディスパッチ表（名前 → ハンドラ）から補完の木も作る。コマンド名を 2 か所に持たない

## 要求と応答

```mermaid
sequenceDiagram
    participant S as シェル
    participant E as events chan
    participant L as Run() のループ
    S->>S: Readline() → 字句 → 構文
    Note over S: 送るときも返事を待つときも、select で done を一緒に見る
    alt Run() が動いている
        S->>E: 要求{cmd, targets, reply}
        E->>L: 要求
        L->>L: 意味の検査、stop(p, by="shell") など
        L-->>S: reply に結果（コピー）
        S->>S: 結果を表示して次の Readline()
    else done が閉じている
        S->>S: 送らずに（待たずに）抜ける
    end
```

- 要求は解析済みの値で、返信 channel を同梱する。`status` が返すのは状態のスナップショットのコピー（共有すると `-race` に出る）
- シェルは送るときも返事を待つときも、`done` を一緒に見る。`Run()` が抜けたあとでは誰も受け取らないので、そうしないとシェルが取り残される（[起こさないと何が起きるか](#起こさないと何が起きるか)）
- 停止シグナルを送るのは、要求を受けたループが呼ぶ `stop()`。シェルからの停止は `by=shell` を付ける（[イベントログ](Event-Log)で予約済み）。
  停止シグナルを送るためだけのイベントは作らない
- 未決: `stop` の返事を `STOPPING` に入った時点で返すか、`STOPPED` になってから返すか。
  後者なら本家と同じだが、`stubborn` のように TERM を無視する program では、最大 `stoptime` 秒プロンプトが戻らない（その間の Ctrl-C は下の表の 2 行目）

## 終了

どこから終了を始めても、「shutdown → 全プロセスが終端状態 → `Run()` を抜ける」の 1 本に合流する。シェルは自分で終了処理をしない。

```mermaid
flowchart TD
    SIG["kill -TERM / -INT"] -->|evSignal| SD
    QUIT["quit / Ctrl-D"] -->|要求| SD
    SD["shutdown<br/>全プロセスに stop()"] --> TERM["全プロセスが終端状態<br/>Run() を抜ける"]
    TERM --> DONE["close(done)"]
    DONE --> CLOSE["見張り goroutine が rl.Close()"]
    CLOSE --> EOF["Readline() が io.EOF で返る<br/>Terminal.Close() が raw mode を戻す"]
    EOF --> EXIT["シェルは done を見て抜ける<br/>close(exited)"]
    EXIT --> JOIN["main が &lt;-exited から戻って返る"]
```

- `rl.Close()` は止まっている `Readline()` を起こす。
  `Operation.Close()` が内部の error channel に `io.EOF` を入れ（[operation.go#L438-L442](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L438-L442)）、
  待っていた `Readline()` がそれを返す。既定の stdin は `CancelableStdin` なので、読み込みの途中でも抜けられる
- この `io.EOF` は Ctrl-D のときと同じ値だが、区別しなくてよい。EOF の分岐が `quit` 要求を送ろうとしても、`done` が閉じているので送らずに抜ける
- **どの経路で抜けても端末を raw のまま残さない**、は 2 段で守る。`Readline()` は戻るときに自分で raw mode を解く（上の `Operation.Runes()` の `defer`）。
  止まったままの `Readline()` は `rl.Close()` で戻らせる。`Terminal.Close()` も最後に `ExitRawMode()` を呼ぶ（[terminal.go#L220-L230](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L220-L230)）。
  そのうえで `main` が `exited` を待つので、どちらも済む前にプロセスが消えることは無い
- 未決: stdin が端末でないとき（`< /dev/null`、`&` で起動）は最初の `Readline()` が EOF を返し、そのまま `quit` になる。それでよいか、フラグでシェルを切れるようにするか

## Ctrl-C とシグナル

readline は `Readline()` の間だけ端末を raw mode にして `ISIG` を落とす
（[term.go#L52](https://github.com/chzyer/readline/blob/v1.5.1/term.go#L52)、[operation.go#L382-L383](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L382-L383)）。
`ISIG` が落ちている間、端末ドライバは Ctrl-C を SIGINT に変えない。そのため、同じ Ctrl-C でも押したときの状態で行き先が変わる。

| いつ | 行き先 | 結果 |
|---|---|---|
| `Readline()` の中（プロンプト表示中） | 1 バイト（`0x03`）として readline が読み、`ErrInterrupt` を返す | プロンプトに戻る。ループには何も送らない |
| `Readline()` の外（返事を待っている間など） | 端末ドライバが SIGINT を送り、シグナル変換 goroutine が `evSignal` にする | 今のコードでは shutdown |
| 別の端末から `kill -INT` / `kill -TERM` | `evSignal` | shutdown |

- 子はそれぞれ別のプロセスグループにいるので、どの場合も子には SIGINT が届かない
- readline の `CaptureExitSignal()` は呼ばない。呼ぶと同じシグナルを受ける channel が 2 つになり、readline 側も勝手に `Close()` する
- readline が自分で `signal.Notify` するのは SIGWINCH（端末幅）だけ。INT / TERM / HUP はシグナル変換 goroutine だけが受ける
- 未決: `Readline()` の外で押した Ctrl-C をどうするか。SIGINT を shutdown のまま残すか、`signal.Notify` から外して shutdown を TERM と `quit` / Ctrl-D に限るか。
  後者を選ぶと、外からの `kill -INT` も効かなくなる
- 未実測: 上の表はソースを読んで書いた。実機ではまだ確かめていない

本家は supervisord と supervisorctl の 2 プロセスなので、Ctrl-C の意味がプロセスごとに 1 つに決まっている。
taskmasterd は 1 プロセスで両方を兼ねるので、そのまま借りられる前例は無い（[本家 supervisord と意図的に違えるところ](Differences-From-Supervisord)）。

| | supervisord（`-n` でフォアグラウンド） | supervisorctl のプロンプト | taskmasterd |
|---|---|---|---|
| Ctrl-C | 自分だけが SIGINT を受けて shutdown。子には各自の `stopsignal`（既定 TERM）を送る | supervisorctl だけが終わる。デーモンと子はそのまま | 上の表 |
| 子のプロセスグループ | 子ごとに `setpgrp()`（Ctrl-C に巻き込まないため） | — | 子ごとに別グループ |

## 出力

- 端末の stdout に書くのはシェルの返答だけ。イベントログは `-l` のファイルにだけ書く（[イベントログ](Event-Log)）
- ループ側から非同期に端末へ出すもの（将来の `tail -f` 相当のビュー）は `rl.Stdout()` を通す。
  `rl.Stdout()` 経由なら、プロンプトの表示中に書いても readline が行を描き直す。
  `os.Stdout` に直接書くと、プロンプトの行が崩れて、それ以降プロンプトが出てこない（実測済み）

## 補完

- 木はディスパッチ表から作る。候補はコマンド名、program 名、`name:index`
- 候補のコールバックは、Tab を押すたびに readline 内部の goroutine から同期で呼ばれる。
  ここから `Controller` のフィールドを直接読むと、reload で program が入れ替わるときに data race になる
- 未決: 候補をどこから取るか。ループに問い合わせて timeout を付けるか、ループが program の一覧が変わるたびにシェルへ押し込むか

## 図の再生成

```sh
d2 diagrams/shell.d2 diagrams/shell.svg
d2 diagrams/shell.d2 diagrams/shell.png
```
