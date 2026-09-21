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

## この図に無いもの

状態機械（`State` と遷移）、イベント型、制御シェル、設定の動的リロード。別の図で扱う。

## 図の再生成

```sh
d2 diagrams/class.d2 diagrams/class.svg
d2 diagrams/class.d2 diagrams/class.png
```
