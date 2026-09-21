# クラス図

[![Taskmaster のクラス図](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/class.png)](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/class.svg)

## 読み方

| 記法 | 意味 |
|---|---|
| **◆ 合成** | 全体が消えれば部品も消える。**排他的に所有**する（部品は 1 つの全体にしか属さない） |
| **◇ 集約** | 持っているが寿命は別。**ほかと共有されうる** |
| **点線の矢印** | 依存。使うだけで持っていない |
| 破線の箱 | 標準ライブラリ |

寿命は UML の記法では表せないので、矢印のラベルに書いている（「寿命: 1 世代」など）。

## 各パートの役割

### `internal/config` — 設定を読んで検証する

YAML のデコードは**型ごとの `UnmarshalYAML`** に分かれていて、それぞれが自分の値の検証とエラー文面を持つ。

- `Load` / `LoadFrom` が**設定の唯一の入口**。デコーダの設定（未知キーの検出）も、複数ドキュメントの拒否も、program 名の検証もここを通る
- `Command` は `cmd` の文字列形式とリスト形式の両方を受ける。文字列は「引用符の検査 → 環境変数の展開 → 空白で分割」
- `EnvString` は `${VAR}` を展開する型。`Command` の要素も内部でこの型に落として展開している
- 数値・列挙型は展開しない（設定の正しさが環境依存になるため）

### `internal/process` — 子プロセスを組み立てて起動し、出力を配る

`config.Program` と index から `exec.Cmd` を組み立てる。

- `prog` は**値のコピー**。設定を再読み込みしても、走行中のプロセスは起動時の設定を見続ける
- `SysProcAttr{Setpgid: true}` で子を新しいプロセスグループのリーダーにする（後からグループ単位で止めるため）
- 環境変数は**親の環境に足す**（置き換えない）。同名キーは設定が勝つ

### `cmd/taskmasterd` — 実行ファイル

`-c` で設定ファイルのパスを受け取り、`config.Load` で読んでから監視を始める。

### `internal/controller` — 監視の中核（これから作る）

3 層のいちばん上と真ん中を置く新しいパッケージ。イベント型と `Status` / `Transition` もここに属する。
`internal/process` は下の層なので、依存は **controller → process** の一方向だけになる（逆流させない）。

| 名前 | 1 対 1 で対応するもの | 個数 |
|---|---|---|
| `Controller` | taskmasterd 全体 | 1 |
| `ProgramGroup` | 設定の program 1 エントリ（`healthy`） | program の数 |
| `Process` | 起動した OS プロセス 1 本（`healthy:0`） | `numprocs` の数 |

所有について決まっていること:

- **状態を書き換えるのは `Controller` のループ 1 本だけ**。`State` を持つのは `Process` で、
  `ProgramGroup` の状態は表示用の導出値（`numprocs` で `app:0` が RUNNING、`app:1` が BACKOFF は正しい姿）
- **`sink` の所有は `Controller` が持つ `map[宛先パス]*sink` のレジストリ**。
  `ProgramGroup` は自分のパスしか知らず重複を判定できないので、畳むのはレジストリ側。
  `ProgramGroup` が持つのはそこから引いた**ポインタ**（同じパスなら `stdout` と `stderr` が同一）
- **`view` は全体で 1 つ**。寿命が taskmasterd と同じで、宛先を差し替えるのも `Controller` 側
- `sink` と `view` は `sync.Mutex` を含むので**必ずポインタで持つ**（値コピーは `go vet` の copylocks）

### イベント — `Controller` のループの語彙

`Controller` は `events chan any` でだけ外と繋がる。イベントは値を運ぶだけで振る舞いを持たない
（`evStatusQuery` だけは返信用 channel を同梱するので、片道ではなく要求/応答）。

発生源は 4 系統で、**どれも状態を読み書きしない**。

| 発生源 | 送るもの |
|---|---|
| watcher goroutine（1 プロセスに 1 本、`Wait()` するだけ） | `evExited` |
| `time.AfterFunc`（ランタイムが専用の goroutine で呼ぶ） | `evStartTimeElapsed` / `evStopTimeout` / `evBackoffElapsed` |
| シグナル変換 goroutine | shutdown / reload |
| シェル（readline の goroutine） | コマンド / `evStatusQuery` |

watcher もタイマーも `Controller.start()` の中で**作られる**が、**送るのは `start()` が返ったあと**。
その間にプロセスが入れ替わっている可能性があるので、受け取った側が代を照合する（`gen`）。

### 記録 — 外へ渡す値

- `Status` は `status` 表示用のスナップショット。`kubectl get pods` の 1 行ぶんに近い。
  **生の状態ではなくコピー**を返信 channel で渡す（共有すると `-race` に出る）
- `Transition` は `to()` が 1 行積む状態遷移の記録。**イベントログの行とテストの検証材料が同じもの**

## この図に無いもの

制御シェル（readline とコマンド）、設定の動的リロードの差分計算、イベントログの書き出し、
umask の踏み台。名前が決まっていないので置いていないものもある
（reload とシェルコマンドのイベント、`Status` の pid / uptime / 再起動回数 / 直近終了コード）。

## 図の再生成

```sh
d2 diagrams/class.d2 diagrams/class.svg
d2 diagrams/class.d2 diagrams/class.png
```
