# 出力の多重化

守る規則の一覧は[不変条件](Invariants#出力)、選んだ理由と採らなかった案は[判断の一覧](Design-Decisions#出力の多重化)。

## 何を解決するか

単純に実装すると、`numprocs` 個の子に同じファイルの fd をそのまま渡すことになる。速い（taskmasterd の処理が一度も入らない）が、書き手が複数になるので行が壊れる。

フルバッファで出力するプログラムを 8 プロセス × 500 行で実測した結果は次のとおり（速度の列は、[スループット](Design-Decisions#スループット)の 1 プロセスでの実測値）。

| 方式 | 破損した行 | 速度 |
|---|---|---|
| fd 直結・共有ファイル | 4 / 4000 | 407 MB/s |
| 多重化してからファイルへ | 0 / 4000 | 186.8 MB/s |

taskmasterd 本体でも、`configs/taskmasterd.yaml` の `fullbuf`（python・8 プロセス × 100 バイト × 500 行、1 ファイル共有）を 5 回ずつ実行して確かめた。
破損した行は、fd 直結の版で 5 回とも 14 / 4000、多重化した版で 5 回とも 0 / 4000 だった。

fd 直結では `write(2)` が 8264 バイト（改行の 1 バイト手前）で区切られ、その間に別プロセスの 8 KiB が丸ごと入る。多重化すると書き手が 1 つになるので、この破損は原理上起きない。代わりに速度が半分になる。

![fd 直結と多重化の比較。書き手の数と、行が壊れるかどうか](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/direct-vs-mux.svg)

1 プロセスで実行したとき、ファイルに残るバイト列は fd 直結のときと一致する（`cmp` で確認済み）。多重化はバイトを足しも削りもしない。複数プロセスでは壊れなくなるだけで、内容は変わらない。

`O_APPEND` や mutex で防げない理由は[判断の一覧](Design-Decisions#o_append-や-mutex-では防げない)。

## 経路

taskmasterd が `os.Pipe()` を所有し、子には書き端を渡す。`pump` は読み端を 1 本ずつ読み、2 つの層へ書き込む。

![子の出力が pipe と pump を通り、ファイル層の sink とビュー層の view に届く経路](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/path.svg)

この図で見るべきは、各段の数が変わる箇所。

<details>
<summary>表で見る</summary>

| | 数 | 単位 |
|---|---|---|
| pipe | `numprocs` × 2 | Process × ストリーム |
| `pump` | `numprocs` × 2 | Process × ストリーム |
| ファイル層 `sink` | 2 | 宛先パスごとに 1 つ（program 1 つの stdout / stderr が別パスなら 2） |
| ビュー層 `view` | 1 | 全体 |

</details>

`numprocs × 2` から `2` に減るところで出力が合流し、ここから先は宛先ごとに書き手が 1 つになる。破損がゼロになるのはこのため。`1` に減るのがビュー層で、プレフィックスを付けるのはここだけ。

mutex が要るのは `sink` と `view` の側（複数の `pump` が同じ宛先に書き込む）で、`pump` 自体は状態を持たない。

`sink` は 64 KiB までため、まだ書き出していない最初の書き込みから 200ms でフラッシュする（行ごとに `write(2)` しない理由は[判断の一覧](Design-Decisions#スループット)）。

## 所有と寿命

![Controller から pipe までの所有の入れ子と、それぞれの寿命](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/ownership.svg)

`app:0` が死んで再起動されると、`pipe` / `pump` / `cmd` はすべて捨てて作り直す（寿命は 1 世代）。一方 `sink` は開いたままなので、再起動の前後で同じファイルへの追記が続く。

`sink` は Process より上の層に置く（[不変条件](Invariants#出力)）。所有するのは `Controller` の `map[宛先パス]*sink`。`ProgramGroup` は自分のパスしか知らず重複を判定できないので、同じパスを 1 つにまとめるのはレジストリ側で、`ProgramGroup` はそこから引いたポインタを持つ（同じパスなら `stdout` と `stderr` は同一）。

`sink` は途中では閉じず、taskmasterd が終わるときに 1 つずつ `Close` する（残りをフラッシュしてから閉じる）。途中で閉じない理由は[判断の一覧](Design-Decisions#sink-を途中で閉じない)。

reload で program が消えても、出力先が変わっても、それまでの `sink` は閉じない。reload の前後で `ProgramGroup` が作り直されても、同じパスなら同じ `sink` を引くので、`numprocs` だけを増やした program の既存のプロセスと新しいプロセスは 1 つの `sink` に書く（[設定の再読み込み](Config-Reload)）。

## 2 層の書式

同じ `pump` が両方の層に書き込むが、書式は宛先ごとに違う。

![同じ 1 行を、ビュー層とファイル層がどう書くか](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/two-layers.svg)

### ビュー層 — 人間が読む

view は、シェルの `logs` で登録された間だけ、対象の行を出す（[登録](#登録)）。何も登録されていなければ、行は捨てる。
制御シェルが登録する宛先は `rl.Stdout()`。プロンプトの表示中に書いても readline が行を描き直す（[制御シェルの出力](Control-Shell#出力)）。

```
name:index/pid  <sep>  行
                 │
                 ├─ "|" … stdout
                 └─ "!" … stderr
```

```log
app:0/4063964 | 2026-09-12T16:51:47+0900 [app:4063964] ready（ここから正常稼働）interval=2s ticks=無限
app:1/4063965 | 2026-09-12T16:51:47+0900 [app:4063965] tick=1
app:1/4063965 ! 2026-09-12T16:51:47+0900 [app:4063965] tick=3 これは stderr への出力
```

- `:` で name と index を、`/` で pid を区切る。`-` は使わない（`web-server-4037010` を分解できない）
- pid を載せると、孫の出力を見分けられる。行の中で子が自分の pid を名乗っている場合（`test.sh` の `log()` は `[NAME:PID]` を名乗る）、それが左端の pid と食い違えば孫の出力だと分かる。fd 直結が持っていた識別能力を、ここで取り戻せる
- 16 KiB で区切った塊には、末尾に `↵`（行が続いている印）を付ける。改行で終わらないまま EOF になった最後の断片にも付ける
- プレフィックス `name:index/pid` は、その登録でそれまでに出した最長のプレフィックスに合わせて空白で埋める。長いものが来たら幅を広げ、縮めない。
  pid の桁数も変わるので、program 名の長さだけで合わせても区切りの列はそろわない。reload で長い名前の program が増えても、幅を決め直す処理は要らない。幅が広がった行の前後だけ、区切りの列がずれる

```log
web:0/4101      | ready
web:1/4102      | ready
workers:3/41050 | start
web:0/4101      | tick=1
```

### ファイル層 — 機械が読む

プレフィックスは入れず、プログラムが書いたバイト列をそのまま残す。

```log
2026-09-12T16:51:47+0900 [app:4063964] tick=1
2026-09-12T16:51:47+0900 [app:4063965] tick=1
```

プレフィックスを入れない理由は[判断の一覧](Design-Decisions#ファイル層にプレフィックスを入れない)。

## 登録

view は全部の `pump` から行を受け取るが、宛先は持たない。宛先は、見たい側が対象と `io.Writer` を渡して登録する。
制御シェルの `logs` は、追従を始めるときに `rl.Stdout()` を登録し、`q` でプロンプトに戻るときに外す（[シェルのコマンドと出力](Shell-Commands#logs)）。

![view は対象に合う登録の channel に行を送るだけで、登録ごとの goroutine が宛先に書く](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/registrations.svg)

<details>
<summary>箇条書きで見る</summary>

- view は登録を一覧で持つ。登録は 1 つずつ、容量 1024 行の channel、宛先に書く goroutine、捨てた行の数を持つ
- `pump` は `Sink` に書いたあと、同じ行を出どころ（name、index、pid、stderr かどうか）と一緒に view に渡す。pid は世代ごとに変わるが、`pump` の寿命は 1 世代なので、起動時に決まる
- view は mutex の中で、対象に合う登録の channel に行のコピーを送るだけで、ブロックしない。送れなければ、その行を捨てて、その登録の捨てた数を 1 増やす
- 書く goroutine は、channel にたまった行をまとめて整形し、1 回の `Write` で宛先に書く
- 登録の関数は、登録を外す関数を返す。外すと、view は一覧から登録を消して channel を閉じる。書く goroutine は、閉じた channel に残った行を読み切ってから終わる。送るのも閉じるのも mutex の中なので、閉じた channel に送ることはない
- 書く goroutine は、外したあとに channel に残っていた行を宛先に書かずに捨てる。外した時点で宛先の `Write` に入っていた 1 回分は止めないので、シェルではその 1 回分だけがプロンプトに戻ったあとに出る

</details>

登録ごとに channel と goroutine を分ける（理由は[判断の一覧](Design-Decisions#登録ごとに-channel-と-goroutine-を分ける)）。

![出力の経路で、どこがどこを待ちうるか。長く待ちうるのは子から pump と、書く goroutine から宛先の両端だけで、間を channel の待たない送信で切っている。切らずに pump が宛先に直接書くと、宛先が止まったときに子まで止まる](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/waits.svg)

<details>
<summary>箇条書きで見る</summary>

- 子プロセスは、パイプに 64 KiB（65536 バイト）たまると、pump が読むまで `write(2)` で待つ
- pump は、ほかの pump と登録の操作が view の mutex を離すのを待つ。mutex の中では channel に送るだけなので短い
- pump は channel を待たない。容量 1024 行が埋まっていたら、その行を捨てて dropped を 1 増やす
- 書く goroutine は、channel に行が来るまで待つ。待つのはこの goroutine だけ
- 書く goroutine は、宛先の `Write` から戻るまで待つ。端末が描画より速く出力を受けると長くなる
- pump は、同じ宛先パスに書くほかの pump を待つ。ファイル層は 186.8 MB/s を処理できる
- シェルの `Register` と、登録を外す関数が view の mutex を取る。書く goroutine はこの mutex を取らないので、宛先が止まっていても外せる
- Controller のループと pump の間に、待つ関係は無い。pump はループを通らない
- 長く待ちうるのは、子プロセスから pump と、書く goroutine から宛先の 2 か所だけで、その間を channel の待たない送信で切っている。宛先が止まっても、止まるのはその登録の書く goroutine までで、pump と子プロセスには届かない
- channel で切らずに pump が宛先に直接書くと、宛先が止まったときに pump が `Write` から戻らず、パイプを読まなくなる。パイプに 64 KiB たまると、子プロセスが `write(2)` で止まる

</details>

整形も書く goroutine がする。プレフィックスの幅を登録ごとに持つので、view の mutex の中では整形できない。

`ReadSlice` が返すスライスは `bufio.Reader` の内部のバッファを指していて、次の読み込みで上書きされる。channel に送る前にコピーする。

対象は ID の一覧ではなく、name と index の照合で持つ。`logs web` で追従している間に reload で `web` の `numprocs` が増えると、増えたプロセスの行も出る。

登録する前の出力は出さない。過去の出力はファイル層にある。

## 破棄（`stdout:` が空）のときは pipe を作らない

`stdout` / `stderr` が未指定なら出力を捨てるが、パイプを作って読み捨てるのではなく、`/dev/null` を子に直接渡す。`/dev/null` ならカーネルが捨てるので、親の処理は一度も入らない。

| 設定 | 子に渡すもの | pump | sink |
|---|---|---|---|
| パス指定 | `os.Pipe()` の書き端 | 1 本 | 宛先パスごとに 1 つ |
| 空（破棄） | `/dev/null`（`cmd.Stdout` を nil のまま残し、`os/exec` に開かせる） | 無し | 無し |

ビュー層のためにもパイプは作らない。そのため、破棄する program の出力は `logs` にも出ない。
追従しても何も出ないと、子が何も書いていないのか、破棄しているのかを見分けられない。そこで `logs` の対象に破棄する program が含まれていたら、追従を始める前に `silent: stdout is discarded` のような行を出す（[シェルのコマンドと出力](Shell-Commands#logs)）。

fd を閉じたまま渡さない（[不変条件](Invariants#出力)）。fd 1 が空いたまま exec すると、子が最初に開いたファイルが fd 1 に割り当てられ、標準出力の内容がそのファイルに混入する。

## バックプレッシャー

パイプの容量は 65536 バイト。pump が読まなければ、子は `write(2)` でブロックする。つまり、taskmasterd が子の実行を止めてしまうことがある。

ただし、詰まる原因は流量ではなく、宛先が止まることにある。ファイル層は 186.8 MB/s を処理できるので、秒間数十 kB という普通のログには 4 桁の余裕がある。危ないのは端末の XOFF（Ctrl+S）や、読むのをやめた attach クライアント。これらは 0 B/s なので、出力量が少なくても 64 KiB たまった時点でブロックする。

制御シェルの `logs` で追従している間は、readline が端末を raw mode にして `IXON` を落としている（[term.go#L50](https://github.com/chzyer/readline/blob/v1.5.1/term.go#L50)）。そのため Ctrl+S は XOFF にならず、1 バイトとして readline に届く。
`logs` の宛先が詰まるのは、端末が描画より速く出力を受けたとき（`noisy` など）になる。どの程度の流量で詰まるかは未計測。

そこで、**ビュー層が詰まったら子を止めずにビューへの出力を捨てる**（`[... N lines dropped]` を出す。理由は[判断の一覧](Design-Decisions#ビュー層が詰まったら捨てる)）。

詰まったことは、登録の channel に送れないことで知る。channel の容量は 1024 行で、1 行は最大 16 KiB なので、1 つの登録がためる量は最悪で 16 MiB、100 バイトの行なら約 100 KB になる。

`[... N lines dropped]` は、書く goroutine が出す。書く前に捨てた数を 0 に戻して読み（`atomic.Int64` の `Swap(0)`）、0 でなければ印を 1 行書いてから行を書く。
印の位置は、行が抜けた位置から数行ずれることがある。印がないと、子が本当に行を飛ばしたのか、ビューが捨てたのかを見分けられない。

```log
web:0/4101 | tick=10
web:0/4101 | tick=11
[... 342 lines dropped]
web:0/4101 | tick=354
```

> [!CAUTION]
> pump をイベントループに統合しない（[不変条件](Invariants#出力)）。

## 実装上の落とし穴

`Cmd.Stdout` に渡す値と、親側の書き端を閉じる時点は[不変条件](Invariants#出力)にある。

## まだ決めていないこと

- `sink` レジストリのキー。キーは `filepath.Abs`（`Clean` 込み）にした文字列。`a.log` と `./a.log` は 1 つになるが、シンボリックリンク越しに同じファイルを指された場合は別のキーになる（`O_APPEND` なので上書きはしない）。相対パスは taskmasterd の作業ディレクトリが基準
- 子が自分で死んだとき、読み端を閉じるか。孫が書き端を開いたまま残ると、`autorestart` のたびに読み端と `pump` が 2 本ずつ増えていく。本家 supervisord は reap したあと 1 回読み切ってから読み端を閉じる
- `↵`（partial）をイベントログにも残すか
