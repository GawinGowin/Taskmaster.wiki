# クラス図

[![Taskmaster のクラス図](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/class.png)](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/class.svg)

## 読み方

| 記法 | 意味 |
|---|---|
| **◆ 合成** | 全体が消えれば部品も消える。**排他的に所有**する（部品は 1 つの全体にしか属さない） |
| **◇ 集約** | 持っているが寿命は別。**ほかと共有されうる** |
| **点線の矢印** | 依存。使うだけで持っていない |
| 破線の箱 | 標準ライブラリ |
| 破線・グレーの箱と矢印 | **未実装**。設計だけ決まっているもの |

寿命は UML の記法では表せないので、矢印のラベルに書いている（「寿命: 1 世代」など）。

## 各パートの役割

### `internal/config` — 設定を読んで検証する

YAML のデコードは**型ごとの `UnmarshalYAML`** に分かれていて、それぞれが自分の値の検証とエラー文面を持つ。

- `Load` / `LoadFrom` が**設定の唯一の入口**。デコーダの設定（未知キーの検出）も、複数ドキュメントの拒否も、program 名の検証もここを通る
- `Command` は `cmd` の文字列形式とリスト形式の両方を受ける。文字列は「引用符の検査 → 環境変数の展開 → 空白で分割」
- `EnvString` は `${VAR}` を展開する型。`Command` の要素も内部でこの型に落として展開している
- 数値・列挙型は展開しない（設定の正しさが環境依存になるため）

### `internal/process` — 子プロセスを組み立てて起動する

`config.Program` と index から `exec.Cmd` を組み立てる。`Process` は `name:index` の**枠**で、
`Start()` のたびに `exec.Cmd` を作り直す。`Process` が持つのは `*os.Process` だけで、`exec.Cmd` は `Start()` が返す `wait` 関数に
閉じ込める（watcher が 1 回だけ呼ぶ。`cmd.ProcessState` をループ側から読ませないため）。何代目の起動かを `gen` で数え、
進めるのは `start()` だけ（BACKOFF を取り消す `stop()` も進めない。残った backoff のタイマーは状態が `BACKOFF` でないので捨てられる）。起動失敗の連続回数は `retries` で数える。

- `prog` は**値のコピー**。設定を再読み込みしても、走行中のプロセスは起動時の設定を見続ける
- `SysProcAttr{Setpgid: true}` で子を新しいプロセスグループのリーダーにする（後からグループ単位で止めるため）
- 環境変数は**親の環境に足す**（置き換えない）。同名キーは設定が勝つ
- `umask` を書いた program は、`exec.Cmd` の `Path` を `/proc/self/exe` に差し替え、taskmasterd 自身を**踏み台**として起動する。
  踏み台は `main()` の冒頭で `IsSpawned` に当たり、`RunSpawn` が umask を設定してから本来のコマンドを exec する（pid はそのまま）。
  コマンドを `PATH` から探すのは親の側で、見つからなければ fork する前に失敗する
- 出力は `Start()` のたびに張る `os.Pipe()` で受ける。子には書き端を渡し、`cmd.Start()` の後で親側の書き端を閉じ、
  読み端ごとに `pump` を起こす（誰も待たない）。`pump` は読んだバイト列をそのまま `Sink` に流すだけで状態を持たない。
  宛先が nil（`stdout:` が空）ならパイプを張らず、`cmd.Stdout` を nil のまま残して `os/exec` に `/dev/null` を開かせる
- `Sink` は宛先ファイル 1 つの唯一の書き手。64 KiB 溜めて、まだ書き出していない最初の書き込みから 200ms で流す。`Close` で流してから閉じる。
  `view`（制御シェルへのプレフィックス付き出力）はまだ無い（グレーの箱）

### `cmd/taskmasterd` — 実行ファイル

`-c` で設定ファイルのパスを受け取り、`config.Load` で読む。`-l` のイベントログを `O_APPEND` で開いてから `controller.New` で組み立て
（ログが開けないときに出力ファイルを空で作らないため）、`slog.Logger`（TextHandler）を作り、`startup` の行を書いてから `Run(logger)` を回す。
抜けたら `Controller.Close()` で全 `Sink` を流して閉じ、`exit` の行を書く。閉じるのに失敗したら stderr に出して終了コード 1。

### `internal/controller`

3 層のいちばん上と真ん中。イベント型もここに属する。状態機械の語彙（`State` / `Status`）は
`internal/process` にあり、`controller` はそれを使う側。
`internal/process` は下の層なので、依存は **controller → process** の一方向だけになる（逆流させない）。

| 名前 | 1 対 1 で対応するもの | 個数 |
|---|---|---|
| `Controller` | taskmasterd 全体 | 1 |
| `ProgramGroup` | 設定の program 1 エントリ（`healthy`） | program の数 |
| `Process` | `healthy:0` という枠。OS プロセスは `Start()` ごとに作り直す | `numprocs` の数 |

所有について決まっていること:

- **状態を書き換えるのは `Controller` のループ 1 本だけ**。`State` を持つのは `Process` で、
  `ProgramGroup` の状態は表示用の導出値（`numprocs` で `app:0` が RUNNING、`app:1` が BACKOFF は正しい姿）
- `Controller` はイベントの `id` から `Process` を引く表（`byID`）を持つ。`Process` は `ProgramGroup` への逆参照を持たない

出力の層:

- **`Sink` の所有は `Controller` が持つ `map[絶対パス]*Sink` のレジストリ**（`sinkFor` が引き、無ければ開いて登録する）。
  `ProgramGroup` は自分のパスしか知らず重複を判定できないので、畳むのはレジストリ側。
  `ProgramGroup` と `Process` が持つのはそこから引いた**ポインタ**（同じパスなら `stdout` と `stderr` が同一。別 program とも共有する）
- `Sink` を閉じるのは `Controller.Close()` だけ（`New` が途中で失敗したときと、taskmasterd の終了時）
- **`view` は全体で 1 つ**（未実装）。寿命が taskmasterd と同じで、宛先を差し替えるのも `Controller` 側
- `Sink` と `view` は `sync.Mutex` を含むので**必ずポインタで持つ**（値コピーは `go vet` の copylocks）

### イベント — `Controller` のループの語彙

`Controller` は `events chan event` でだけ外と繋がる。`event` は `isEvent()` を持つだけの封印 interface で、
イベントは値を運ぶだけで振る舞いを持たない
（予定している `evStatusQuery` だけは返信用 channel を同梱するので、片道ではなく要求/応答）。

発生源は 4 系統で、**どれも状態を読み書きしない**。

| 発生源 | 送るもの |
|---|---|
| watcher goroutine（1 プロセスに 1 本、`Start()` が返す `wait()` を 1 回呼ぶだけ） | `evExited` |
| `time.AfterFunc`（ランタイムが専用の goroutine で呼ぶ） | `evStartTimeElapsed` / `evStopTimeout` / `evBackoffElapsed` |
| シグナル変換 goroutine（`Run()` が張る） | `evSignal`（INT / TERM / HUP。reload の受け口もここ） |
| シェル（readline の goroutine） | コマンド / `evStatusQuery` |

watcher と starttime のタイマーは `start()`、バックオフのタイマーは `startFailed()`、stoptime のタイマーは `stop()` の中で**作られる**
（シグナル変換 goroutine は `Run()` が張る）。届く順は保証されず、届くまでにプロセスが
入れ替わっている可能性があるので、受け取った側が代を照合する（`gen`）。処理はループ 1 本で逐次。

### 記録 — 外へ渡す値（`internal/process`）

- `Status` は `status` 表示用のスナップショット。`kubectl get pods` の 1 行ぶんに近い。
  **生の状態ではなくコピー**を返信 channel で渡す（共有すると `-race` に出る）。
  型はあるが、作る側（`snapshot()`）と返信 channel は未実装
- 状態遷移の記録は型を持たない。`to()` が `Controller` の `*slog.Logger` に属性を渡して `msg=transition` を 1 行書く。
  **イベントログの行とテストの検証材料が同じもの**。書き出し先は `-l` のファイル（[イベントログ](Event-Log)）

## この図に無いもの

制御シェル（readline とコマンド。配線は[制御シェル](Control-Shell)）、設定の動的リロードの差分計算。umask の踏み台（`IsSpawned` / `RunSpawn`）は型ではなく関数なので載せていない。名前が決まっていないので置いていないものもある（reload とシェルコマンドのイベント）。
`Status` の pid / uptime / 再起動回数 / 直近終了コードは名前未決のまま図に載せている。

## 図の再生成

```sh
d2 diagrams/class.d2 diagrams/class.svg
d2 --scale 0.9 diagrams/class.d2 diagrams/class.png   # 既定の倍率だと幅が PNG の上限（32768px）を超える
```
