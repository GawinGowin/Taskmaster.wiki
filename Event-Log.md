# イベントログ

taskmasterd が「何が起きたか」を 1 行ずつ追記するファイルの仕様。課題文 V の「イベントをローカルファイルに記録するロギングシステム」に当たる。
何が遷移なのかは[プロセスのライフサイクル](Process-Lifecycle)、書き手を 1 本に絞る理由は[並行モデル](Concurrency-Model)。

## 決めたこと

| 論点 | 結論 | 理由 |
|---|---|---|
| 出力先 | コマンドラインフラグ `-l <path>`。既定は `taskmasterd.log`（カレントディレクトリ） | 課題の設定 13 項目に無い。設定ファイルにデーモン自身の設定を混ぜない。本家の既定も `$CWD/supervisord.log` |
| 開き方 | `O_WRONLY \| O_CREATE \| O_APPEND`、`0644`。**開けなければ子を 1 つも起動せずに終了する**（設定エラーと同じ扱い） | 動き出してから書けなくなるより、起動前に落ちるほうが分かりやすい。追記なので 2 回目の起動で前回分が消えない |
| 起動前のエラー | 設定エラー、`-l` や出力ファイルが開けない、など**子を起動する前の失敗は stderr にだけ出す**。イベントログには書かない | ログファイルがまだ開けていないかもしれない。CLI の `error:` 表示と二重には持たない |
| 形式 | `log/slog` の **TextHandler**。**自由文の属性は持たない。** `msg` は固定の語彙、データは全部 `key=value`、文字列のまま残るのは OS のエラー文（`err`）だけ | `tail -f` で読め、`grep` と機械読みが同じ形で効く。JSON が要るときはハンドラを 1 行差し替えるだけでキーは変わらない（値の見た目は変わる。[後述](#json-にしたとき)） |
| キーの名前 | 設定ファイルに同じ概念があるものは**設定のキー名をそのまま使う**（`exitcode` `startretries` `starttime` `stopsignal` `stoptime`） | 設定を書いた人がログを説明なしで読める |
| シグナルの表記 | **番号**（`signal=9` `stopsignal=15`） | 設定の `stopsignal` が番号でも書けるのと同じ語彙で、`kill -9` とも揃う。名前表を持たずに済み、死因がどのシグナルでも出せる。名前が要れば `kill -l 9` |
| 時刻 | ローカルタイムゾーン、ミリ秒（slog の既定） | 後からファイルを読んだとき何日の何時か分かる。起動からの経過秒は捨てる（`startup` の行から引ける） |
| 書き込み口 | 遷移は `to()` の 1 か所。遷移でない出来事は別の口。**どちらも書くのは `Run()` のループと、その前後の `main` だけ** | 状態を変える場所とログを書く場所が一致すれば書き漏れが無い。`Run()` を抜けたあとに書く経路を残さない（[後述](#書き手は-1-本)） |
| 標準出力 | **出さない。ファイルだけ** | 標準出力は制御シェルのもの。端末で見たいなら別端末で `tail -f` するか、`-l /dev/stderr` |
| pid | 起動直後に `spawn` 行で出し、プロセスが存在する状態から出る遷移行にも付ける | `numprocs > 1` の出力ファイルは全員で共有するので、混ざった行の pid から `name:index` を引くのはこのログの仕事。pid は OS に再利用されるので生存区間（起点と終点）が要る |
| ローテーション・レベル切り替え | やらない | 必須要件に無い |

## 行の形

slog の TextHandler の既定そのまま。`time` `level` `msg` の順で始まり、そのあとに `msg` ごとに決まった属性が決まった順で並ぶ。

```
time=2026-09-27T20:01:06.012+09:00 level=WARN msg=transition id=crashloop:0 from=RUNNING to=EXITED gen=1 pid=48213 exitcode=42 expected=false
```

- **1 行 = 1 イベント = 1 回の `write(2)`。** `O_APPEND` と合わせて、同じファイルに 2 つの taskmasterd が書いても行は壊れない（順序は混ざる）
- `msg` は 8 語（下の表）。空白を含まないので引用符が付かず、`grep msg=kill` がそのまま効く
- 値は型どおりに出る。数は裸、bool は `true` / `false`、`time.Duration` は `500ms` / `1.5s`、空白を含む文字列だけ `"..."` で囲まれる
- 無い属性は出さない（`pid=0` や `err=""` は書かない）
- シグナルは番号で出す（`signal=9` `stopsignal=15`）。`syscall.Signal` のまま渡さず `int` にする（そのまま渡すと Go の `Signal.String()` の `terminated` / `killed` になる）
- 識別子は `name:index`。`numprocs: 1` でも `healthy:0`

> [!NOTE]
> 従来の標準出力向けの桁揃え表示 `  6.03s  crashloop:0  RUNNING  → EXITED    exit 42 (expected=false)` は、ファイルには入らない。
> 桁揃えは端末で読むための見た目で、制御シェルの `tail` 相当のコマンドが同じ属性から作り直せる。

## `msg` の語彙

| `msg` | level | 属性 | いつ |
|---|---|---|---|
| `startup` | INFO | `self` `version` `config` | 設定を読み終え、子を起動する前。追記ファイルの中で「今回の起動」の区切りになり、数えるときはここで区切る |
| `transition` | INFO / WARN / ERROR（下記） | `id` `from` `to` `gen` `pid` ＋ `to` ごとの属性 | 状態が変わった |
| `spawn` | INFO | `id` `gen` `pid` | `Start()` が成功した直後。`to=STARTING` の次の行。pid ↔ `name:index` の対応の起点 |
| `kill` | WARN | `id` `gen` `pid` `signal=9` `stoptime` | `stoptime` を過ぎてもまだ `STOPPING`。続けて `STOPPING → STOPPED` の `signal=9` が来る |
| `signal` | INFO | `signal` `action` `reason` | taskmasterd 自身がシグナルを受けた。`action=shutdown`（初回の `SIGINT` / `SIGTERM`。`signal=2` / `signal=15`）、`action=ignore reason=already_shutting_down`（2 回目以降）、`action=ignore reason=not_implemented`（`SIGHUP`） |
| `signal_error` | INFO / ERROR | `id` `gen` `pid` `signal` `err` | 停止シグナルか `SIGKILL` を送れなかった。相手がもう居ない（`err="no such process"`）なら INFO、それ以外は ERROR |
| `exit` | INFO | `self` | `Run()` を抜けた。全 program が終端状態になっている |
| `reload` | INFO | （未定） | **予約。** SIGHUP / `reload` が入ったら使う。課題文が明示しているイベント。`signal` の `action=reload` と対になる |

## `transition` の属性

属性は `id` `from` `to` `gen` `pid` の順で固定し、そのあとに `to` ごとの属性が続く。

| 属性 | 付く条件 |
|---|---|
| `id` `from` `to` `gen` | 常に。`gen` は起動の代で、`Start()` のたびに 1 増える。それ以外では進まない |
| `pid` | `from` が `STARTING` / `RUNNING` / `STOPPING` のどれか、**かつ** `Process.Pid()` が 0 でないとき。状態の条件が前の代の古い pid をはじき（子が死んだあとも `Pid()` は前の代の値を返す）、`!= 0` の条件が exec の失敗をはじく（`STARTING → BACKOFF` で pid が無い） |

`to` ごとの属性。「死に方」は `exitcode`（自分で exit した）/ `signal`（シグナルで死んだ）/ `err`（exec か `wait` 自体が失敗した）の**どれか 1 つ**。

| 遷移 | `to` ごとの属性 | 例 |
|---|---|---|
| `STOPPED` / `EXITED` / `BACKOFF` / `FATAL` → `STARTING` | なし（何による起動かは `from` で分かる。`FATAL` からはシェルの `start` が入ってから） | `from=EXITED to=STARTING gen=2` |
| `STARTING → RUNNING` | `starttime` | `starttime=3` |
| `STARTING → BACKOFF` | 死に方、`retries` `startretries`、再試行するなら `delay`（上限を超えた回は付かず、同じ時刻に `→ FATAL` の行が続く） | `exitcode=1 retries=1 startretries=2 delay=500ms`、`err="fork/exec /x: no such file or directory" retries=1 startretries=3 delay=500ms` |
| `BACKOFF → FATAL` | `retries` `startretries`（**単独では出ない**。直前に `delay` の無い `STARTING → BACKOFF` が同じ時刻に出て、死に方と `pid` はそちらに載る） | `retries=3 startretries=2` |
| `BACKOFF → STOPPED` | `by` | `by=shutdown` |
| `RUNNING → EXITED` | 死に方、`expected` | `exitcode=42 expected=false`、`signal=9 expected=false`、`exitcode=0 expected=true` |
| `STARTING` / `RUNNING` → `STOPPING` | `stopsignal` `stoptime` `by` | `stopsignal=15 stoptime=10 by=shutdown` |
| `STOPPING → STOPPED` | 死に方 | `exitcode=143`、`signal=9` |

level は `to=FATAL` が ERROR、`to=BACKOFF`（起動失敗）と `to=EXITED` で `expected=false`（予期しない死）が WARN、ほかは INFO。
WARN 以上を拾えば「何かがうまくいっていない行」が全部揃う。

**再起動に専用の行は無い。** `EXITED → STARTING`（`autorestart` による）と `BACKOFF → STARTING`（起動失敗の再試行）が再起動で、
`startup` の行で区切った今回の起動の中で、`id` ごとの `to=STARTING` の行数から 1 を引けば再起動回数になる（その `id` の最新の `gen` − 1 と一致する）。
`gen` は taskmasterd を起動するたびに 1 から数え直すので、追記ファイル全体では数えない。

> [!NOTE]
> `spawn` を `→ STARTING` の行に畳まないのは、`to(STARTING)` が `Start()` の**前**に呼ばれるから。
> exec の失敗を「`STARTING` に入ったあとの起動失敗」として `BACKOFF` に流す経路（[ライフサイクル](Process-Lifecycle#起動失敗と-backoff)）を
> 変えずに pid を出すには、`Start()` の後に 1 行足すのが素直。

## 属性の辞書

| キー | 型 | 意味 | 出る行 |
|---|---|---|---|
| `id` | string | `name:index` | プロセスに関する行すべて |
| `gen` | uint | 起動の代。`Start()` のたびに増える | 同上 |
| `pid` | int | 子の pid | `spawn`、プロセスが存在する状態から出る `transition`、`kill`、`signal_error` |
| `from` / `to` | string | 7 状態の名前（`STOPPED` `STARTING` `RUNNING` `BACKOFF` `STOPPING` `EXITED` `FATAL`） | `transition` |
| `exitcode` | int | 自分で exit した終了コード | 死んだ `transition` |
| `signal` | int | シグナル番号（`9` = `SIGKILL`、`15` = `SIGTERM`）。意味は `msg` で決まる: 死因（`transition`）、送ったもの（`kill` `signal_error`）、受けたもの（`signal`） | 左記 |
| `err` | string | OS のエラー文。exec 失敗・`wait` 失敗・`kill(2)` 失敗 | `→ BACKOFF`、`→ EXITED`、`signal_error` |
| `expected` | bool | 終了コードが `exitcodes` に載っていたか。シグナル死と `err` は常に `false` | `→ EXITED` |
| `retries` / `startretries` | int | 連続した起動失敗の回数と、その上限（設定値） | `→ BACKOFF`、`→ FATAL` |
| `delay` | duration | 次の起動までの待ち時間 | `→ BACKOFF`（再試行するときだけ） |
| `starttime` | int | 起動成功と見なした稼働秒数（設定値） | `→ RUNNING` |
| `stopsignal` / `stoptime` | int / int | 送った停止シグナルの番号と、`SIGKILL` までの猶予秒数（設定値） | `→ STOPPING`、`kill`（`stoptime` のみ） |
| `by` | string | 誰が止めたか。いまは `shutdown` だけ。予約: `shell`（制御シェルの `stop`）、`reload`（設定から消えた） | `→ STOPPING`、`BACKOFF → STOPPED` |
| `action` / `reason` | string | 受けたシグナルへの対応と、無視した理由 | `signal` |
| `self` | int | taskmasterd 自身の pid。子の `pid` と別のキーにするのは、追記ファイルの中で以前の taskmasterd の番号が後の子に再利用されても `grep pid=` に混ざらないようにするため | `startup`、`exit` |
| `version` / `config` | string | taskmasterd のバージョンと設定ファイルのパス | `startup` |

## 例

`configs/taskmasterd.yaml` を起動し、しばらくして `SIGINT` を送ったときの抜粋。時刻と pid は説明用で、関係ない program は省いてある。
program の中身は[検証シナリオ](Test-Scenarios)。

```
time=2026-09-27T20:01:02.001+09:00 level=INFO msg=startup self=48200 version=dev config=configs/taskmasterd.yaml
time=2026-09-27T20:01:02.003+09:00 level=INFO msg=transition id=crashloop:0 from=STOPPED to=STARTING gen=1
time=2026-09-27T20:01:02.004+09:00 level=INFO msg=spawn id=crashloop:0 gen=1 pid=48213
time=2026-09-27T20:01:02.005+09:00 level=INFO msg=transition id=earlyexit:0 from=STOPPED to=STARTING gen=1
time=2026-09-27T20:01:02.006+09:00 level=INFO msg=spawn id=earlyexit:0 gen=1 pid=48214
time=2026-09-27T20:01:02.007+09:00 level=INFO msg=transition id=healthy:0 from=STOPPED to=STARTING gen=1
time=2026-09-27T20:01:02.008+09:00 level=INFO msg=spawn id=healthy:0 gen=1 pid=48215
time=2026-09-27T20:01:03.041+09:00 level=WARN msg=transition id=earlyexit:0 from=STARTING to=BACKOFF gen=1 pid=48214 exitcode=1 retries=1 startretries=2 delay=500ms
time=2026-09-27T20:01:03.542+09:00 level=INFO msg=transition id=earlyexit:0 from=BACKOFF to=STARTING gen=2
time=2026-09-27T20:01:03.543+09:00 level=INFO msg=spawn id=earlyexit:0 gen=2 pid=48230
time=2026-09-27T20:01:04.580+09:00 level=WARN msg=transition id=earlyexit:0 from=STARTING to=BACKOFF gen=2 pid=48230 exitcode=1 retries=2 startretries=2 delay=1s
time=2026-09-27T20:01:05.007+09:00 level=INFO msg=transition id=crashloop:0 from=STARTING to=RUNNING gen=1 pid=48213 starttime=3
time=2026-09-27T20:01:05.008+09:00 level=INFO msg=transition id=healthy:0 from=STARTING to=RUNNING gen=1 pid=48215 starttime=3
time=2026-09-27T20:01:05.582+09:00 level=INFO msg=transition id=earlyexit:0 from=BACKOFF to=STARTING gen=3
time=2026-09-27T20:01:05.583+09:00 level=INFO msg=spawn id=earlyexit:0 gen=3 pid=48244
time=2026-09-27T20:01:06.012+09:00 level=WARN msg=transition id=crashloop:0 from=RUNNING to=EXITED gen=1 pid=48213 exitcode=42 expected=false
time=2026-09-27T20:01:06.012+09:00 level=INFO msg=transition id=crashloop:0 from=EXITED to=STARTING gen=2
time=2026-09-27T20:01:06.014+09:00 level=INFO msg=spawn id=crashloop:0 gen=2 pid=48251
time=2026-09-27T20:01:06.620+09:00 level=WARN msg=transition id=earlyexit:0 from=STARTING to=BACKOFF gen=3 pid=48244 exitcode=1 retries=3 startretries=2
time=2026-09-27T20:01:06.620+09:00 level=ERROR msg=transition id=earlyexit:0 from=BACKOFF to=FATAL gen=3 retries=3 startretries=2
（略）
time=2026-09-27T20:01:13.400+09:00 level=INFO msg=signal signal=2 action=shutdown
time=2026-09-27T20:01:13.400+09:00 level=INFO msg=transition id=crashloop:0 from=RUNNING to=STOPPING gen=3 pid=48270 stopsignal=15 stoptime=10 by=shutdown
time=2026-09-27T20:01:13.401+09:00 level=INFO msg=transition id=healthy:0 from=RUNNING to=STOPPING gen=1 pid=48215 stopsignal=15 stoptime=10 by=shutdown
time=2026-09-27T20:01:13.401+09:00 level=INFO msg=transition id=stubborn:0 from=RUNNING to=STOPPING gen=1 pid=48219 stopsignal=15 stoptime=5 by=shutdown
time=2026-09-27T20:01:13.455+09:00 level=INFO msg=transition id=crashloop:0 from=STOPPING to=STOPPED gen=3 pid=48270 exitcode=143
time=2026-09-27T20:01:13.456+09:00 level=INFO msg=transition id=healthy:0 from=STOPPING to=STOPPED gen=1 pid=48215 exitcode=143
time=2026-09-27T20:01:14.100+09:00 level=INFO msg=signal signal=2 action=ignore reason=already_shutting_down
time=2026-09-27T20:01:18.402+09:00 level=WARN msg=kill id=stubborn:0 gen=1 pid=48219 signal=9 stoptime=5
time=2026-09-27T20:01:18.404+09:00 level=INFO msg=transition id=stubborn:0 from=STOPPING to=STOPPED gen=1 pid=48219 signal=9
time=2026-09-27T20:01:21.530+09:00 level=INFO msg=exit self=48200
```

`earlyexit:0` は `startretries: 2` なので 3 回目の失敗（`retries=3`）は再試行せず `delay` が付かず、そのまま `FATAL`。shutdown を掛けても `FATAL` は終端なので行は増えない。

## 読み方

ファイルは追記なので、前回までの起動の行も残っている。数えたり pid で引いたりする前に、最後の `startup` から後ろだけを切り出す。

```sh
tail -f taskmasterd.log                                          # 別端末で流し見る
tac taskmasterd.log | sed '/msg=startup/q' | tac > run.log       # 今回の起動ぶんだけ切り出す
grep -w id=healthy:0 run.log                                     # 1 プロセスの一生
grep -w pid=48213 run.log                                        # 出力ファイルで見た pid がどの name:index か（pid は再利用されるので今回の中で引く）
grep -c to=STARTING run.log                                      # 起動回数（再起動を含む）
grep -E 'level=(WARN|ERROR)' run.log                             # 何かがうまくいっていない行だけ
grep expected=false run.log                                      # 予期しない死だけ
grep to=BACKOFF run.log                                          # 起動失敗だけ
```

`id` と `pid` は `-w` を付ける。付けないと `pid=4821` が `pid=48213` に、`id=w:1` が `id=w:10` に前方一致で当たる。
`=` と `:` は単語を構成しない文字なので、`-w` で値の終わりが単語の境界になる。

## 子の出力ファイルとは別物

`stdout:` / `stderr:` で指定するファイルは**子が書く**もので、taskmasterd は 1 バイトも書かない。逆にイベントログに子の出力は入らない。
2 つのファイルをつなぐ鍵は pid。`scripts/test.sh` は `[healthy:12345]` のように自分の pid を名乗るので、
その pid を `grep -w pid=12345` で引けば `msg=spawn id=healthy:1 gen=1 pid=12345` に当たり、どの `name:index` の何代目かが分かる。
名乗らないプログラム（nginx など）の行は、この方法では引けない。

## 書き手は 1 本

ログに書くのは `Run()` のループと、その前（`startup`）と後（ファイルを閉じる）の `main` だけ。

- シグナルを受け取る goroutine は**書かない**。`SIGINT` / `SIGTERM` を `evShutdown` に変換して送るのと同じように、
  `SIGHUP` もイベントにしてループで `msg=signal` を書く。reload が入ったときの受け口もここになる
- `Run()` を抜けたら `main` がファイルを閉じる。抜けたあとに書く goroutine が居ないことが前提なので、ループの外から書く経路を作らない
- slog のハンドラは 1 行を 1 回の `Write` で書き、内部で mutex を持つ。仮に 2 本の goroutine から書いても行は混ざらない。
  守りたいのは「閉じたファイルに書かない」ことであって、行の原子性ではない

## JSON にしたとき

`slog.NewJSONHandler` に差し替えるとキーはそのままで、値の見た目だけ変わる。

| | Text | JSON |
|---|---|---|
| `time` | ミリ秒 `2026-09-27T20:18:11.251+09:00` | ナノ秒 `"2026-09-27T20:18:11.251481406+09:00"` |
| `delay`（`time.Duration`） | `500ms` | ナノ秒の整数 `500000000` |
| `signal` | `15` | `15`。どちらも `int` にしてから渡すのが前提。`syscall.Signal` のまま渡すと Text では `terminated`、JSON では `15` と、ハンドラで見た目が割れる |

## 本家 supervisord との違い

| | supervisord | taskmaster |
|---|---|---|
| 行の形 | 文。`2026-09-27 20:01:02,001 INFO spawned: 'crash' with pid 2164037` | `key=value`。`msg` は固定の語 |
| 起動成功 | `INFO success: crash entered RUNNING state, process has stayed up for > than 1 seconds (startsecs)` | `INFO msg=transition ... from=STARTING to=RUNNING starttime=1` |
| 予期しない死 | `WARN exited: crash (exit status 42; not expected)` | `WARN msg=transition ... to=EXITED exitcode=42 expected=false` |
| SIGKILL | `WARN killing 'stubborn' (2164769) with SIGKILL` | `WARN msg=kill id=stubborn:0 pid=2164769 signal=9 stoptime=5` |
| レベル | `STARTING` 中の死は WARN、`FATAL`（`gave up:`）は INFO | `→ BACKOFF` は WARN、`→ FATAL` は ERROR |
| レベル切り替え（`-e`）・ローテーション（`-y` / `-z`） | ある | 無い |

## やらないこと

- ローテーション、レベルの切り替え、標準出力へのミラー
- メール / HTTP / syslog への通知（ボーナス。`to()` から呼ぶ口を薄く保っておけば、シンクを 1 つ足すだけで済む。フィルタは `level` と `expected=false` で掛けられる）
- `reload` の属性（reload と一緒に決める）
