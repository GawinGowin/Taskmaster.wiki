# 出力の多重化

## 何を解決するか

単純に実装すると、`numprocs` 個の子に同じファイルの fd をそのまま渡すことになる。速い（taskmasterd の処理が一度も入らない）が、書き手が複数になるので行が壊れる。

フルバッファで出力するプログラムを 8 プロセス × 500 行で実測した結果は次のとおり（速度の列は、下の「スループット」節の 1 プロセスでの実測値）。

| 方式 | 破損した行 | 速度 |
|---|---|---|
| fd 直結・共有ファイル | 4 / 4000 | 407 MB/s |
| 多重化してからファイルへ | 0 / 4000 | 186.8 MB/s |

taskmasterd 本体でも、`configs/taskmasterd.yaml` の `fullbuf`（python・8 プロセス × 100 バイト × 500 行、1 ファイル共有）を 5 回ずつ実行して確かめた。
破損した行は、fd 直結の版で 5 回とも 14 / 4000、多重化した版で 5 回とも 0 / 4000 だった。

fd 直結では `write(2)` が 8264 バイト（改行の 1 バイト手前）で区切られ、その間に別プロセスの 8 KiB が丸ごと入る。多重化すると書き手が 1 つになるので、この破損は原理上起きない。代わりに速度が半分になる。

![fd 直結と多重化の比較。書き手の数と、行が壊れるかどうか](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/direct-vs-mux.svg)

1 プロセスで実行したとき、ファイルに残るバイト列は fd 直結のときと一致する（`cmp` で確認済み）。多重化はバイトを足しも削りもしない。複数プロセスでは壊れなくなるだけで、内容は変わらない。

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

## 所有と寿命

![Controller から pipe までの所有の入れ子と、それぞれの寿命](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/ownership.svg)

`app:0` が死んで再起動されると、`pipe` / `pump` / `cmd` はすべて捨てて作り直す（寿命は 1 世代）。一方 `sink` は開いたままなので、再起動の前後で同じファイルへの追記が続く。

`sink` を Process に持たせると、`numprocs` 個の `sink` が同じファイルに書き込み、書き手が複数に戻って行が壊れる。`sink` を Process より上の層に置くのはこのため。所有するのは `Controller` の `map[宛先パス]*sink`。`ProgramGroup` は自分のパスしか知らず重複を判定できないので、同じパスを 1 つにまとめるのはレジストリ側で、`ProgramGroup` はそこから引いたポインタを持つ（同じパスなら `stdout` と `stderr` は同一）。

`sink` は途中では閉じず、taskmasterd が終わるときに 1 つずつ `Close` する（残りをフラッシュしてから閉じる）。途中で閉じない理由は 2 つある。fd は 11 program × 2 = 22 本（`configs/taskmasterd.yaml` の 12 program のうち、`silent` は破棄なので `sink` を持たない）で、`ulimit -n` に比べれば無視できる。また、参照カウントで管理すると pump の寿命管理が Controller に入り込み、「所有者は 1 つ」という原則が崩れる。

reload で program が消えても、出力先が変わっても、それまでの `sink` は閉じない。消えた program の子は `STOPPING` の間も書き続けるので、閉じてよい時点を知るには子と pump が全部終わったことを数える必要があり、参照カウントと同じ問題になる。
reload の前後で `ProgramGroup` が作り直されても、同じパスなら同じ `sink` を引くので、`numprocs` だけを増やした program の既存のプロセスと新しいプロセスは 1 つの `sink` に書く（[設定の再読み込み](Config-Reload)）。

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

理由は、読むのが機械だから。構造化出力の前にプレフィックスを付けると、形式が壊れて元に戻せない。

```log
{"level":"info","msg":"started","port":8080}          ← jq で読める
app:0/12345 | {"level":"info","msg":"started",...}    ← 読めない
```

プレフィックスを取り除くには、取り除く側が書式を知っている必要がある。そのため、一度壊すと戻せない。docker がコンテナごとのログ（json-file なら 1 行ずつ JSON で包む）にプレフィックスを入れず、compose の `[alpha-1]` は CLI が端末に出力する時点で付けているのも同じ理由。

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
- 登録の関数は、登録を外す関数を返す。外すと、view は一覧から登録を消して channel を閉じ、書く goroutine が終わる。送るのも閉じるのも mutex の中なので、閉じた channel に送ることはない

</details>

登録ごとに channel と goroutine を分けるのは、宛先の 1 つが止まっても、ほかの宛先を巻き込まないため。書く goroutine を view 全体で 1 本にすると、止まった宛先への `Write` から戻らない間、ほかの宛先にも行が届かない。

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

- ユーザーが `stdout:` で指定したファイルには、プレフィックスも時刻も足さない（[ファイル層](#ファイル層--機械が読む)）。形式を持ったファイルが欲しければ、別にもう 1 本書くことになる
- `numprocs` 個のプロセスが 1 つの `sink` に書くので、ユーザーのファイルからは `web:0` と `web:1` の行を見分けられない

そのため、ファイルを読む形には 2 通りしか無く、どちらも採らない。

| 案 | 採らない理由 |
|---|---|
| ユーザーの出力ファイルを読む（本家と同じ） | `name:index/pid` のプレフィックスが作れない。`logs web` で `numprocs` 個のプロセスを追っても、どの行がどのプロセスのものか分からない |
| Process ごとに、形式を持った 2 本目のファイルを書いて読む（kubernetes と同じ） | ディスクへの書き込みが 2 倍になる。ローテーション、置き場所の設定、program が消えたときの後片付けが要る。`logs web` で 4 プロセスを追うには、4 本のファイルを時刻の順に並べ直す必要がある |

ファイルを挟む形で得られるのは、読み手が遅くても、ファイルに残っている間は行を捨てずに遅れて追いつけること、過去の行を出せること、読み手を別のプロセスにできることの 3 つ。
kubernetes がファイルを挟むのは、`kubectl` が別のマシンにいて、読むのが kubelet という別のプロセスだから。taskmaster ではシェルと監視が同じプロセスにあり、過去の行は出さないと決めているので、効くのは行を捨てないことだけになる。
`logs` の追従中は Ctrl+S が XOFF にならないので（[バックプレッシャー](#バックプレッシャー)）、行を捨てる場面はもともと少ない。そのために 2 本目のファイルとローテーションを持つより、メモリの上で view から直接渡すほうが部品が少ない。

## 破棄（`stdout:` が空）のときは pipe を作らない

`stdout` / `stderr` が未指定なら出力を捨てるが、パイプを作って読み捨てるのではなく、`/dev/null` を子に直接渡す。捨てるためだけに goroutine と read システムコールのコストを払い続けるのは無駄。`/dev/null` ならカーネルが捨てるので、親の処理は一度も入らない。

| 設定 | 子に渡すもの | pump | sink |
|---|---|---|---|
| パス指定 | `os.Pipe()` の書き端 | 1 本 | 宛先パスごとに 1 つ |
| 空（破棄） | `/dev/null`（`cmd.Stdout` を nil のまま残し、`os/exec` に開かせる） | 無し | 無し |

ビュー層のためにもパイプは作らない。そのため、破棄する program の出力は `logs` にも出ない。
追従しても何も出ないと、子が何も書いていないのか、破棄しているのかを見分けられない。そこで `logs` の対象に破棄する program が含まれていたら、追従を始める前に `silent: stdout is discarded` のような行を出す（[シェルのコマンドと出力](Shell-Commands#logs)）。

fd を閉じたまま渡してはいけない。閉じた fd への `write(2)` は `EBADF` になって子が 0 以外で終了し、`autorestart: unexpected` による意図しない再起動が起きる。さらに fd 1 が空いたまま exec すると、子が最初に開いたファイルが fd 1 に割り当てられ、標準出力の内容がそのファイルに混入する。

## バックプレッシャー

パイプの容量は 65536 バイト。pump が読まなければ、子は `write(2)` でブロックする。つまり、taskmasterd が子の実行を止めてしまうことがある。

ただし、詰まる原因は流量ではなく、宛先が止まることにある。ファイル層は 186.8 MB/s を処理できるので、秒間数十 kB という普通のログには 4 桁の余裕がある。危ないのは端末の XOFF（Ctrl+S）や、読むのをやめた attach クライアント。これらは 0 B/s なので、出力量が少なくても 64 KiB たまった時点でブロックする。

制御シェルの `logs` で追従している間は、readline が端末を raw mode にして `IXON` を落としている（[term.go#L50](https://github.com/chzyer/readline/blob/v1.5.1/term.go#L50)）。そのため Ctrl+S は XOFF にならず、1 バイトとして readline に届く。
`logs` の宛先が詰まるのは、端末が描画より速く出力を受けたとき（`noisy` など）になる。どの程度の流量で詰まるかは未計測。

そこで、**ビュー層が詰まったら子を止めずにビューへの出力を捨てる**（`[... N lines dropped]` を出す）。正とするのはファイル層（イベントをファイルに記録するのは課題の必須要件）で、ビューは人間が見るための補助。遅い端末のせいで監視対象が止まるのは、supervisor の役割に反する。
docker の log driver の `mode=non-blocking` も同じ考え方で、コンテナごとのバッファ（既定 1 MB）があふれたら新しい行を捨てる。docker の既定は `blocking` で、ドキュメントは「アプリケーションの書き込みを止めるより、捨てるほうが望ましいことが多い」と書く（[Configure logging drivers](https://docs.docker.com/engine/logging/configure/)）。
`kubectl logs` はこの比較に当たらない。ランタイムがファイルに書き、kubelet がそれを読むので、読み手の遅れはファイルが吸収し、書き手は止まらない（[ファイルを読み出さない理由](#ファイルを読み出さない理由)）。遅れた読み手がローテーションで消えた行を読めるかは確かめていない。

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
> pump をイベントループに統合してはいけない。ループが 1 つのイベントの処理で詰まると、64 KiB 書いた子から順に、すべての子が `write` でブロックする。pump は独立した goroutine とし、宛先の `sink` だけを mutex で守る。

## スループット

1 行 88 バイト（改行込み）× 100 万行（88 MB）を 1 プロセスで出力したときの実測値は次のとおり。

![方式ごとのスループット（MB/s）](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/output-multiplexing/throughput.svg)

| 方式 | 速度 | 備考 |
|---|---|---|
| fd 直結 | 407 MB/s | 子が直接 write する。taskmasterd の処理は一度も入らない |
| 多重化・行ごとに `write(2)` | 44.5 MB/s | 9 倍遅い。システムコールが 100 万回 |
| 多重化・`ReadSlice` に変更 | 50.1 MB/s | 読み側はボトルネックではなかった |
| 多重化・64 KiB バッファ + 200ms flush | 186.8 MB/s | 採用。fd 直結との残りの差 2.2 倍は read+write のコピーの分。計測時のフラッシュ条件は idle（最後の書き込みから 200ms）だった |

宛先ごとの書き手は `sink` 1 つだけなので、行単位の原子性をシステムコールで保証する必要がない。だから行ごとの `write(2)` はやめて、バッファ + 200ms のフラッシュにする。200ms は、最後の書き込みからではなく、**まだ書き出していない最初の書き込みから**数える。最後の書き込みから数える（idle）と、200ms より短い間隔で書き続ける子の出力は、64 KiB たまるまでファイルに出ない。

## 棄却した案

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

## 実装上の落とし穴

実装でつまずく点が 2 つあり、どちらもテストで固定している。

1. `Cmd.Stdout` に `io.Writer` を渡すと、`Wait()` が孫の終了まで待つ。`*os.File`（パイプの書き端）を渡す。実測で 2.002s 対 0.001s
2. `Start()` の後で親側の書き端を閉じる。閉じないと書き端の参照が親に残り、子がすべて死んでもパイプに EOF が届かず、pump がいつまでも終わらない

`quit` の完了判定に pump の終了を含めないのも同じ理由による。孫が fd を開いたままだと EOF は届かない（3 秒で打ち切って確認）。プロセスグループごと `SIGKILL` すれば 0.051s で回収される。

## まだ決めていないこと

- `sink` レジストリのキー。キーは `filepath.Abs`（`Clean` 込み）にした文字列。`a.log` と `./a.log` は 1 つになるが、シンボリックリンク越しに同じファイルを指された場合は別のキーになる（`O_APPEND` なので上書きはしない）。相対パスは taskmasterd の作業ディレクトリが基準
- 子が自分で死んだとき、読み端を閉じるか。孫が書き端を開いたまま残ると、`autorestart` のたびに読み端と `pump` が 2 本ずつ増えていく。本家 supervisord は reap したあと 1 回読み切ってから読み端を閉じる
- `↵`（partial）をイベントログにも残すか
