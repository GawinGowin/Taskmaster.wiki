# 制御シェル

taskmasterd の `taskmaster>` プロンプトと、そこで打つコマンドの設計。
状態を書き換えるのは `Controller` のループ 1 本だけ、という[並行モデル](Concurrency-Model)の上に載る。

外部依存は [`github.com/chzyer/readline`](https://github.com/chzyer/readline) v1.5.1。

## 配線

[![制御シェルの配線](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell.png)](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/shell.svg)

実線は実装済み、破線・グレーは未実装。

- シェルは状態を読み書きしない。打たれた行を要求に組み立ててループへ送り、返事を待つだけ
- ループが終わったことは `done` で知らせ、`rl.Close()` で `Readline()` を起こす（次節）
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

### シェルが止まる 3 か所と、起こし方

シェルの goroutine が止まりうるのは次の 3 か所だけ。`Run()` が抜けたあと、どれで止まっていても抜けられないといけない。

| どこで止まるか | 何を待っているか | `Run()` が抜けたあと、何で起こすか |
|---|---|---|
| `events` への送信 | channel | `select` で `<-done` も一緒に見る |
| `reply` からの受信 | channel | `select` で `<-done` も一緒に見る |
| `Readline()` の中 | 端末からのキー入力（readline の内部） | channel では起こせない。`rl.Close()` を呼ぶ |

- `events` にはバッファ（64）があるので、`Run()` が抜けたあとも送信自体はたいてい通ってしまう。
  永久に止まるのは、そのあとの返事待ちのほう。なので、送るときだけでなく待つときも `done` を見る
- `Readline()` はシェルの `select` の外にあるので、`done` が閉じても気づけない。
  そこで `<-done` を待つ誰か（`main` か、シェルの中の見張り goroutine）が `rl.Close()` を呼ぶ。
  これで `Readline()` が `io.EOF` を返し、シェルは次の送信の `select` で `done` が閉じていることに気づいて抜ける（[終了](#終了)）
- まとめると、channel で待っているところは `done` で起こし、`Readline()` だけは `rl.Close()` で起こす。
  `rl.Close()` は `done` の合図を readline に届けるための橋渡しになる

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
- シェルは送るときも返事を待つときも、`done` を一緒に見る。`Run()` が抜けたあとでは誰も受け取らないので、そうしないと永久に止まる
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
    DONE --> CLOSE["rl.Close()"]
    CLOSE --> EOF["Readline() が io.EOF で返る<br/>Terminal.Close() が raw mode を戻す"]
    EOF --> EXIT["シェルは done を見て抜ける"]
```

- `rl.Close()` は止まっている `Readline()` を起こす。
  `Operation.Close()` が内部の error channel に `io.EOF` を入れ（[operation.go#L438-L442](https://github.com/chzyer/readline/blob/v1.5.1/operation.go#L438-L442)）、
  待っていた `Readline()` がそれを返す。既定の stdin は `CancelableStdin` なので、読み込みの途中でも抜けられる
- この `io.EOF` は Ctrl-D のときと同じ値だが、区別しなくてよい。EOF の分岐が `quit` 要求を送ろうとしても、`done` が閉じているので送らずに抜ける
- **どの経路で抜けても端末を raw のまま残さない**、は `Terminal.Close()` が最後に `ExitRawMode()` を呼ぶこと（[terminal.go#L220-L230](https://github.com/chzyer/readline/blob/v1.5.1/terminal.go#L220-L230)）に頼る。
  したがって `rl.Close()` は、どの経路でも必ず 1 回は呼ぶ
- 未決: `rl.Close()` を呼ぶのは `main`（`Run()` が返ったあと）か、シェルの中で `<-done` を待つ goroutine か。`rl` を作った側に置く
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
