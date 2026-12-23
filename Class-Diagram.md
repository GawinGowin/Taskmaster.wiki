# クラス図

![Taskmaster のクラス図](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/class.svg)

## 読み方

| 記法 | 意味 |
|---|---|
| ◆ 合成 | 全体が消えれば部品も消える。排他的に所有する（部品は 1 つの全体にしか属さない） |
| ◇ 集約 | 持っているが寿命は別。ほかと共有されうる |
| 点線の矢印 | 依存。使うだけで持っていない |
| 破線の箱 | 標準ライブラリ |

寿命は UML の記法では表せないので、矢印のラベルに書いている（「寿命: 1 世代」など）。

## 各パートの役割

### `internal/config` — 設定を読んで検証する

YAML のデコードは型ごとの `UnmarshalYAML` に分かれていて、それぞれが自分の値の検証とエラー文面を持つ。

- `Load` / `LoadFrom` が設定の唯一の入口。デコーダの設定（未知キーの検出）も、複数ドキュメントの拒否も、program 名の検証もここを通る
- `Diff` は 2 つの設定を program ごとに比べ、`Change`（program 名、added / removed / resized / changed / unchanged、前後の `numprocs`）の列を program 名の昇順で返す純関数。比較は `reflect.DeepEqual` で、意味が同じで値が違う書き方（`exitcodes` の並び、空の `env`、値なしの `exitcodes`）は `UnmarshalYAML` がそろえておく（[設定の再読み込み](Config-Reload#差分の分け方)）
- `Command` は `cmd` の文字列形式とリスト形式の両方を受け付ける。文字列は「引用符の検査 → 環境変数の展開 → 空白で分割」の順に処理する
- `EnvString` は `${VAR}` を展開する型で、`workingdir` / `stdout` / `stderr` と `env` の値をこの型で持つ。`Command` の要素も、内部でこの型に変換して展開している
- 数値・列挙型は展開しない（設定の正しさが環境に依存するようになるため）

### `internal/process` — 子プロセスを組み立てて起動する

`config.Program` と index から `exec.Cmd` を組み立てる。`Process` は `name:index` の枠で、
`Start()` のたびに `exec.Cmd` を作り直す。`Process` が持つのは `*os.Process` だけで、`exec.Cmd` は `Start()` が返す `wait` 関数の中に
閉じ込める（watcher が 1 回だけ呼ぶ。`cmd.ProcessState` をループ側から読ませないため）。何回目の起動かを `gen` で数え、
進めるのは `start()` だけ（BACKOFF を取り消す `stop()` も進めない。残った backoff のタイマーは状態が `BACKOFF` でないので捨てられる）。起動失敗の連続回数は `retries` で数える。

- `prog` は値のコピー。差し替えるのは reload の `SetSpec` だけで、動いているプロセスは停止シグナルを送ってから差し替える。1 つの子は、起動したときの設定のまま終わる
- `SysProcAttr{Setpgid: true}` で子を新しいプロセスグループのリーダーにする（後からグループ単位で止めるため）
- 環境変数は親の環境に追加する（置き換えない）。同名のキーは設定の値を優先する
- `umask` を書いた program は、`exec.Cmd` の `Path` を `/proc/self/exe` に差し替え、taskmasterd 自身を踏み台として起動する。
  踏み台として起動された taskmasterd は `main()` の冒頭の `IsSpawned` で判定され、`RunSpawn` が umask を設定してから本来のコマンドを exec する（pid はそのまま）。
  コマンドを `PATH` から探すのは親の側で、見つからなければ fork する前に失敗する
- 出力は `Start()` のたびに作る `os.Pipe()` で受ける。子には書き端を渡し、`cmd.Start()` の後で親側の書き端を閉じ、
  読み端ごとに `pump` を起動する（終了は誰も待たない）。`pump` は読んだバイト列をそのまま `Sink` に書き込み、同じ行を `View` にも渡す。状態は持たない。
  `View` に渡す行の出どころ（name、index、pid、stderr かどうか）は、`Start()` が `Source` にして `pump` に渡す。pid は世代ごとに変わるが、`pump` の寿命は 1 世代なので起動時に決まる
  宛先が nil（`stdout:` が空）ならパイプを作らず、`cmd.Stdout` を nil のまま残して `os/exec` に `/dev/null` を開かせる
- `Sink` は宛先ファイル 1 つにつき唯一の書き手。64 KiB までためて、まだ書き出していない最初の書き込みから 200ms でフラッシュする。`Close` はフラッシュしてから閉じる。
  制御シェルへ出力するときは、`View` に登録した宛先ごとの goroutine が `name:index/pid` のプレフィックスを付ける（[出力の多重化](Output-Multiplexing#登録)）

### `cmd/taskmasterd` — 実行ファイル

`-c` で設定ファイルのパスを受け取り、`config.Load` で読む。`-l` のイベントログを `O_APPEND` で開いてから `controller.New(*cfgPath, cfg)` で組み立て
（ログが開けないときに出力ファイルを空で作らないため）、`controller.NewShell` で制御シェルを作る（`logs` で登録するために `c.View()` も渡す）。readline の初期化が失敗したら、開いた `Sink` を閉じて、子を起動する前に終わる。`-noshell` のときはシェルを作らず、以下のシェルの起動と `<-shell.Exited()` も飛ばす。
`slog.Logger`（TextHandler）を作って `startup` の行を書き、`go shell.Run()` でシェルを起動してから `Run(logger)` を実行する。
`Run()` から戻ったら `<-shell.Exited()` でシェルの終了を待ち（[制御シェル](Control-Shell#main-はシェルを-join-する)）、`Controller.Close()` で全 `Sink` をフラッシュして閉じ、`exit` の行を書く。閉じるのに失敗したら stderr に出力し、終了コード 1 で終わる。

### `internal/controller`

3 層のいちばん上と真ん中。イベント型もここに属する。状態機械の語彙（`State` / `Status`）は
`internal/process` にあり、`controller` はそれを使う側。
`internal/process` は下の層なので、依存は controller → process の一方向だけになる（逆向きの依存は作らない）。

| 名前 | 1 対 1 で対応するもの | 個数 |
|---|---|---|
| `Controller` | taskmasterd 全体 | 1 |
| `ProgramGroup` | 設定の program 1 エントリ（`healthy`） | program の数 |
| `Process` | `healthy:0` という枠。OS プロセスは `Start()` ごとに作り直す | `numprocs` の数 |

所有については次のように決めている。

- 状態を書き換えるのは `Controller` のループ 1 本だけ。`State` を持つのは `Process` で、
  `ProgramGroup` の状態は表示用の導出値（`numprocs` で `app:0` が RUNNING、`app:1` が BACKOFF という組み合わせも正しい状態）
- `Controller` はイベントの `id` から `Process` を引く表（`byID`）を持つ。`Process` は `ProgramGroup` への逆参照を持たない
- reload で設定から消えたプロセスは、`ProgramGroup` から外れたあとも終端状態（`STOPPED` / `EXITED` / `FATAL`）になるまで `byID` に残る。この間、そのプロセスを持つのは `byID` だけになる。終端状態になると `byID` から `retired` に移り、足し直されるまで `retired` だけが持つ
- `Controller` は `-c` のパスを持ち、reload のたびにそのパスから読み直す。reload は changed / resized / added の program の `ProgramGroup` を作り直し、残る index の `Process` をポインタのまま移す

出力の層については次のとおり。

- `Sink` を所有するのは、`Controller` が持つ `map[絶対パス]*Sink` のレジストリ（`sinkFor` が引き、無ければ開いて登録する）。
  `ProgramGroup` は自分のパスしか知らず重複を判定できないので、同じパスを 1 つにまとめるのはレジストリ側。
  `ProgramGroup` と `Process` が持つのは、そこから引いたポインタ（同じパスなら `stdout` と `stderr` が同一。別の program とも共有する）
- `Sink` を閉じるのは `Controller.Close()` だけ（`New` が途中で失敗したとき、`NewShell` が失敗したとき、taskmasterd の終了時）
- `View` は全体で 1 つ。`controller.New` が作り、寿命は taskmasterd と同じ。`Process` は `New` で受け取ったポインタを持ち、reload の `SetSpec` では変えない
- `View` は宛先を持たない。宛先はシェルが `logs` のたびに `Register` で渡し、追従をやめるときに外す。登録は `View` が一覧で持ち、1 つずつ channel と書く goroutine を持つ
- `Sink` と `View` は `sync.Mutex` を含むので、必ずポインタで持つ（値でコピーすると `go vet` の copylocks に引っかかる）

### イベント — `Controller` のループの語彙

`Controller` は `events chan event` でだけ外部とつながる。`event` は `isEvent()` を持つだけの封印 interface で、
イベントは値を運ぶだけで振る舞いを持たない
（シェルが送る `evRequest` だけは応答用の channel を同梱するので、片道ではなく要求/応答になる）。

発生源は 4 系統で、どれも状態を読み書きしない。

| 発生源 | 送るもの |
|---|---|
| watcher goroutine（1 プロセスに 1 本、`Start()` が返す `wait()` を 1 回呼ぶだけ） | `evExited` |
| `time.AfterFunc`（ランタイムが専用の goroutine で呼ぶ） | `evStartTimeElapsed` / `evStopTimeout` / `evBackoffElapsed` |
| シグナル変換 goroutine（`Run()` が起動する） | `evSignal`（INT / TERM / HUP。reload の合図もここで受ける） |
| シェル（readline の goroutine） | `evRequest`（`help` 以外のコマンド） |

watcher と starttime のタイマーは `start()`、backoff のタイマーは `startFailed()`、stoptime のタイマーは `stop()` の中で作る
（シグナル変換 goroutine は `Run()` が起動する）。届く順は保証されず、届くまでにプロセスが
入れ替わっている可能性があるので、受け取った側が世代（`gen`）を照合する。処理はループ 1 本で逐次に行う。

### 記録 — 外へ渡す値（`internal/process`）

- `Status` は `status` 表示用のスナップショット。`kubectl get pods` の 1 行に近い。
  ループが `status` の要求を受けたときに、`Process` の getter（`ID()` / `State()` / `Gen()` / `Pid()` / `Started()` / `Stopped()` / `SpawnErr()`）から組み立て、`Table(sts, now)` で見出し行つきの行の列にしてから応答用の channel で渡す。
  ループの外へ出るのは文字列だけなので、ループと共有する部分は残らない
- `Status` はポインタ・スライス・map・channel・interface を持たない。
  フィールドの意味と、`status` の列への対応は[シェルのコマンドと出力](Shell-Commands#スナップショットprocessstatus)
- 状態遷移の記録は型を持たない。`to()` が `Controller` の `*slog.Logger` に属性を渡して `msg=transition` を 1 行書く。
  イベントログの行が、そのままテストの検証材料になる。書き出し先は `-l` のファイル（[イベントログ](Event-Log)）

## この図に無いもの

制御シェル（readline とコマンド。配線は[制御シェル](Control-Shell)）は載せていない。umask の踏み台（`IsSpawned` / `RunSpawn`）は型ではなく関数なので載せていない。

## 図の再生成

原本は `diagrams/class.puml`（[PlantUML](https://plantuml.com/ja/)）。Docker で SVG にする。

```sh
# イメージは v1.2026.10 に固定する。日本語のフォントが入っていないので、ホストのフォントを渡す
docker run --rm -i --network none -v /usr/share/fonts:/usr/share/fonts:ro \
  plantuml/plantuml@sha256:2cf2f097652701319e29b9e6a809e68d4ddb06fbeeb696705c097da8fa6d0507 \
  -tsvg -pipe < diagrams/class.puml > diagrams/class.svg
```
