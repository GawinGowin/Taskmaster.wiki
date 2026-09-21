# 現状のクラス図（As-Is）

<sup>2026-09-21 時点 / 対象コミット `7086007`。**いま実装されているものだけ**を描いている。設計上の予定は含まない。</sup>

[![Taskmaster の現状のクラス図](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/as-is-class.png)](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/as-is-class.svg)

<sup>画像をクリックすると SVG 版（拡大しても崩れない）が開く。</sup>

## 読み方

| 見た目 | 意味 |
|---|---|
| 実線の箱 | 実装済み |
| 破線・グレー | まだ無い（空ファイル、未接続） |
| 破線の矢印 | まだ繋がっていない依存 |

## いまの状態

### `internal/config` — 完成

設定ファイルを読んで検証するところまで終わっている。YAML のデコードは**型ごとの `UnmarshalYAML`** に分かれていて、それぞれが自分の値の検証とエラー文面を持つ。

- `Load` / `LoadFrom` が**設定の唯一の入口**。デコーダの設定（未知キーの検出）も、複数ドキュメントの拒否も、program 名の検証もここを通る
- `Command` は `cmd` の文字列形式とリスト形式の両方を受ける。文字列は「引用符の検査 → 環境変数の展開 → 空白で分割」
- `EnvString` は `${VAR}` を展開する型。`Command` の要素も内部でこの型に落として展開している
- 数値・列挙型は展開しない（設定の正しさが環境依存になるため）

### `internal/process` — 作成中

`config.Program` と index から `exec.Cmd` を組み立てるところまで。

- `prog` は**値のコピー**。設定を再読み込みしても、走行中のプロセスは起動時の設定を見続ける
- `SysProcAttr{Setpgid: true}` で子を新しいプロセスグループのリーダーにする（後からグループ単位で止めるため）
- 環境変数は**親の環境に足す**（置き換えない）。同名キーは設定が勝つ
- `pump.go` / `sink.go` / `spawn.go` は空ファイル

### `cmd/taskmasterd` — 設定を読むだけ

`-c` で設定を読んで表示して終わる。**まだ `internal/process` を呼んでいない**ので、プロセスは 1 つも起動しない。

## この図に無いもの

監視の中核（イベントループ・状態機械・再起動ポリシー・graceful stop）、出力の多重化（pump / sink / view）、制御シェル、設定の動的リロード。どれも設計は済んでいて未実装。

## 図の再生成

```sh
d2 diagrams/as-is-class.d2 diagrams/as-is-class.svg
d2 diagrams/as-is-class.d2 diagrams/as-is-class.png
```
