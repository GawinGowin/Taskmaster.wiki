# イベントログ

taskmasterd が「何が起きたか」を 1 行ずつ追記するファイルの仕様。課題文 V の「イベントをローカルファイルに記録するロギングシステム」に当たる。
何が遷移なのかは[プロセスのライフサイクル](Process-Lifecycle)、書き手を 1 本に絞る理由は[並行モデル](Concurrency-Model)。

- ファイルは `taskmasterd.log`（カレントディレクトリ）。`-l <path>` で変えられる。追記なので前回の起動の行も残る
- 標準出力には出さない。端末で見たいなら別の端末で `tail -f` する
- 起動前のエラー（設定エラー、ログファイルが開けない など）はこのファイルではなく stderr に出る。ログファイルが開けなければ子を 1 つも起動せずに終了する
- 実装は [`controller.go`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/internal/controller/controller.go)、`startup` / `exit` は [`taskmasterd.go`](https://github.com/GawinGowin/Taskmaster/blob/0afb70c/cmd/taskmasterd/taskmasterd.go#L79-L85)

## レベルと、見るべき行

> [!IMPORTANT]
> **WARN 以上を抜き出せば「何かがうまくいっていない行」がすべて揃う。** `grep -E 'level=(WARN|ERROR)'`

| level | 行 | 何が起きたか |
|---|---|---|
| **ERROR** | `msg=transition` `to=FATAL` | 起動を諦めた。シェルで `start` するまで再び起動しない |
| **ERROR** | `msg=signal_error`（`err` が `no such process` 以外） | 停止シグナルか `SIGKILL` を送れなかった |
| **ERROR** | `msg=reload`（`err` あり） | 設定ファイルを読めなかった、検証に通らなかった、出力先を開けなかった。何も適用していない |
| **WARN** | `msg=transition` `to=BACKOFF` | 起動に失敗した。`delay` があれば再試行、無ければ直後に `→ FATAL` |
| **WARN** | `msg=transition` `to=EXITED` `expected=false` | 動いていたプロセスが予期せず死んだ |
| **WARN** | `msg=kill` | `stoptime` を過ぎても止まらないので `SIGKILL` を送った |
| INFO | 上記以外すべて | 正常な流れ |

## 行の形

```
time=2026-09-27T20:01:06.012+09:00 level=WARN msg=transition id=crashloop:0 from=RUNNING to=EXITED gen=1 pid=48213 exitcode=42 expected=false
```

行は `time` `level` `msg` で始まり、その後ろには `msg` ごとに決まった属性が決まった順序で並ぶ（`log/slog` の TextHandler）。

![イベントログの 1 行の形](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/event-log/line-anatomy.svg)

- `msg` は固定の 9 語（[下の表](#msg-の語彙)）。自由文は無い
- `id` は `name:index`。`numprocs: 1` でも `healthy:0`
- シグナルは番号（`signal=9` `stopsignal=15`）。名前が要れば `kill -l 9`
- 無い属性は出さない（`pid=0` や `err=""` は書かない）
- 時刻はローカルタイムゾーン、ミリ秒

## `msg` の語彙

| `msg` | level | いつ | 属性 |
|---|---|---|---|
| `startup` | INFO | 設定を読み終え、子を起動する前。今回の起動の区切りになる | `self` `version` `config` |
| `transition` | [遷移ごと](#状態遷移) | 状態が変わった | `id` `from` `to` `gen` `pid` ＋ 遷移ごとの属性 |
| `spawn` | INFO | `Start()` が成功した直後（`to=STARTING` の次の行）。pid ↔ `name:index` の対応の起点 | `id` `gen` `pid` |
| `kill` | **WARN** | `stoptime` を過ぎてもまだ `STOPPING`。続けて `STOPPING → STOPPED` の `signal=9` が来る | `id` `gen` `pid` `signal=9` `stoptime` |
| `signal` | INFO | taskmasterd 自身がシグナルを受けた（[下記](#signal-の-action)） | `signal` `action` `reason` |
| `cmd` | INFO | シェルから shutdown の要求を受けた（[下記](#cmd-の-action)） | `cmd` `action` `reason` |
| `signal_error` | INFO / **ERROR** | 停止シグナルか `SIGKILL` を送れなかった。相手がもういない（`err="no such process"`）なら INFO、それ以外は ERROR | `id` `gen` `pid` `signal` `err` |
| `exit` | INFO | `Run()` から戻った。全 program が終端状態 | `self` |
| `reload` | INFO / **ERROR** | `SIGHUP` かシェルの `reload` で設定を読み直し、差分を出した。続けて差分を適用した `transition` の行（`by=reload`）が来る。読めなかったときは ERROR で、何も適用しない（[設定の再読み込み](Config-Reload)） | `by` `added` `removed` `resized` `changed` `unchanged`。失敗は `by` `err` |

### signal の action

| 受けたシグナル | `action` | `reason` |
|---|---|---|
| 初回の `SIGINT` / `SIGTERM`（`signal=2` / `signal=15`） | `shutdown` | — |
| 2 回目以降の `SIGINT` / `SIGTERM` | `ignore` | `already_shutting_down` |
| shutdown 中でないときの `SIGHUP`（`signal=1`） | `reload` | — |
| shutdown 中の `SIGHUP` | `ignore` | `already_shutting_down` |

### cmd の action

`cmd` は受けた要求の名前で、`quit` と Ctrl-D のどちらも `cmd=quit` になる。

| 受けた要求 | `action` | `reason` |
|---|---|---|
| shutdown 中でないときの `quit` | `shutdown` | — |
| shutdown 中の `quit`（`SIGINT` / `SIGTERM` で shutdown が始まったあと） | `ignore` | `already_shutting_down` |

シグナルでも `quit` でも、shutdown を始めるのは最初の 1 回だけになる。`msg=signal action=shutdown` のあとに `quit` を入れると `msg=cmd cmd=quit action=ignore` が出る。

## 状態遷移

`msg=transition` の行。どの遷移の行も `id` `from` `to` `gen` `pid` で始まり、そのあとに下の表の属性が続く。
`pid` は子プロセスが存在していた状態（`STARTING` / `RUNNING` / `STOPPING`）から出るときだけ付く。

「死に方」は `exitcode`（自分で exit した）、`signal`（シグナルで死んだ）、`err`（exec か `wait` 自体が失敗した）のどれか 1 つ。

![状態遷移ごとの msg=transition の行のレベル](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/event-log/transition-levels.svg)

| 遷移 | level | 追加の属性 | 例 |
|---|---|---|---|
| `STOPPED` / `EXITED` / `BACKOFF` / `FATAL` → `STARTING` | INFO | シェルからの起動なら `by` | `from=EXITED to=STARTING gen=2`、`from=FATAL to=STARTING gen=5 by=shell` |
| `STARTING → RUNNING` | INFO | `starttime` | `starttime=3` |
| `STARTING → BACKOFF` | **WARN** | 死に方、`retries` `startretries`、再試行するなら `delay` | `exitcode=1 retries=1 startretries=2 delay=500ms` |
| `BACKOFF → FATAL` | **ERROR** | `retries` `startretries` | `retries=3 startretries=2` |
| `RUNNING → EXITED`（予期した終了） | INFO | 死に方、`expected=true` | `exitcode=0 expected=true` |
| `RUNNING → EXITED`（予期しない死） | **WARN** | 死に方、`expected=false` | `exitcode=42 expected=false`、`signal=9 expected=false` |
| `STARTING` / `RUNNING` → `STOPPING` | INFO | `stopsignal` `stoptime` `by` | `stopsignal=15 stoptime=10 by=shutdown` |
| `STOPPING → STOPPED` | INFO | 死に方 | `exitcode=143`、`signal=9` |
| `BACKOFF → STOPPED` | INFO | `by` | `by=shutdown` |

> [!NOTE]
> `→ FATAL` は単独では出ない。必ず `delay` の無い `STARTING → BACKOFF`（WARN）と同じ時刻に 2 行セットで出る。
> 死に方と `pid` は `BACKOFF` の行のほうに載る。

再起動を表す専用の行は無い。`EXITED → STARTING`（`autorestart`）と `BACKOFF → STARTING`（起動失敗の再試行）が再起動にあたる。数え方は[読み方](#読み方)。

## 例

`configs/taskmasterd.yaml` で起動し、しばらくして `SIGINT` を送ったときの抜粋。時刻と pid は説明用で、関係ない program は省いてある。
program の中身は[検証シナリオ](Test-Scenarios)。

![「例」のログを、プロセスごとの状態の横棒に並べた図](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/event-log/example-timeline.svg)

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

WARN / ERROR の行だけを追うと、この起動で起きた問題は次の 3 つだと分かる。

- `earlyexit:0` が 3 回起動に失敗し、`startretries: 2` を超えたので `FATAL`（3 回目は `delay` が無く、同じ時刻に `→ FATAL` が続く）
- `crashloop:0` が `exitcode=42` で予期せず死んだ（直後に `autorestart` で再起動）
- `stubborn:0` が shutdown の `SIGTERM` で止まらず、5 秒後に `SIGKILL` された

shutdown しても、`FATAL` は終端状態なので `earlyexit:0` の行は増えない。

## 読み方

ファイルは追記なので、前回までの起動の行も残っている。数えたり pid で引いたりする前に、**最後の `startup` から後ろだけを切り出す**。

```sh
tail -f taskmasterd.log                                          # 別の端末で見る
tac taskmasterd.log | sed '/msg=startup/q' | tac > run.log       # 今回の起動ぶんだけ切り出す
grep -E 'level=(WARN|ERROR)' run.log                             # 何かがうまくいっていない行だけ
grep -w id=healthy:0 run.log                                     # 1 プロセスの全履歴
grep -w pid=48213 run.log                                        # 出力ファイルで見た pid がどの name:index か
grep -c to=STARTING run.log                                      # 起動回数（再起動を含む）
grep expected=false run.log                                      # 予期しない死だけ
grep to=BACKOFF run.log                                          # 起動失敗だけ
```

> [!WARNING]
> `id` と `pid` には `-w` を付ける。付けないと `pid=4821` が `pid=48213` に、`id=w:1` が `id=w:10` に前方一致でヒットする。

再起動回数は、今回の起動の中で `id` ごとの `to=STARTING` の行数 − 1（その `id` の最新の `gen` − 1 と一致する）。
`gen` は taskmasterd を起動するたびに 1 から数え直すので、追記ファイル全体では数えない。

### 子の出力ファイルとの対応

`stdout:` / `stderr:` で指定するファイルは子が書くもので、taskmasterd は 1 バイトも書かない。逆にイベントログに子の出力は入らない。
2 つのファイルを対応づける手がかりは pid。`scripts/test.sh` は `[healthy:12345]` のように自分の pid を名乗るので、
その pid を `grep -w pid=12345` で引けば `msg=spawn id=healthy:1 gen=1 pid=12345` に当たり、どの `name:index` の何回目の起動かが分かる。
名乗らないプログラム（nginx など）の行は、この方法では引けない。

## 属性の辞書

| キー | 型 | 意味 | 出る行 |
|---|---|---|---|
| `id` | string | `name:index` | プロセスに関する行すべて |
| `gen` | uint | 起動の世代。`Start()` のたびに 1 増え、それ以外では進まない | 同上 |
| `pid` | int | 子の pid | `spawn`、プロセスが存在する状態から出る `transition`、`kill`、`signal_error` |
| `from` / `to` | string | 7 状態の名前（`STOPPED` `STARTING` `RUNNING` `BACKOFF` `STOPPING` `EXITED` `FATAL`） | `transition` |
| `exitcode` | int | 自分で exit した終了コード | 死んだ `transition` |
| `signal` | int | シグナル番号（`9` = `SIGKILL`、`15` = `SIGTERM`）。意味は `msg` で決まり、死因（`transition`）、送ったもの（`kill` `signal_error`）、受けたもの（`signal`）のどれか | 左記 |
| `err` | string | OS のエラー文（exec 失敗・`wait` 失敗・`kill(2)` 失敗）か、設定エラーの文 | `→ BACKOFF`、`→ EXITED`、`signal_error`、`reload` |
| `expected` | bool | 終了コードが `exitcodes` に載っていたか。シグナル死と `err` は常に `false` | `→ EXITED` |
| `retries` / `startretries` | int | 連続した起動失敗の回数と、その上限（設定値） | `→ BACKOFF`、`→ FATAL` |
| `delay` | duration | 次の起動までの待ち時間 | `→ BACKOFF`（再試行するときだけ） |
| `starttime` | int | 起動成功と見なした稼働秒数（設定値） | `→ RUNNING` |
| `stopsignal` / `stoptime` | int / int | 送った停止シグナルの番号と、`SIGKILL` までの猶予秒数（設定値） | `→ STOPPING`、`kill`（`stoptime` のみ） |
| `by` | string | 遷移の行では、誰が起動したか、誰が止めたか。`shutdown`（taskmasterd の終了）、`shell`（制御シェルの `start` / `stop` / `restart`）、`reload`（設定の再読み込みで足した、変えた、消した）。起動の予約による起動には、予約を立てた側の値を付ける。起動時の autostart、autorestart、backoff の再試行には付けない。`reload` の行では、reload を始めたもの（`signal` か `shell`） | `→ STARTING`、`→ STOPPING`、`BACKOFF → STOPPED`、`reload` |
| `added` / `removed` / `resized` / `changed` | string | 差分の種類ごとの program 名。昇順にカンマで区切る（`added=a,b`）。その種類が無ければ属性ごと出さない | `reload` |
| `unchanged` | int | 変わらなかった program の数。0 でも出す | `reload` |
| `cmd` | string | シェルから受けた要求の名前。`quit` と Ctrl-D のどちらも `quit` | `cmd` |
| `action` / `reason` | string | 受けたシグナルや要求への対応と、無視した理由 | `signal`、`cmd` |
| `self` | int | taskmasterd 自身の pid | `startup`、`exit` |
| `version` / `config` | string | taskmasterd のバージョンと設定ファイルのパス | `startup` |

---

## 設計メモ

ここから下は「なぜこうしたか」と実装上の約束。ログを読むだけなら要らない。

### 決めたこと

| 論点 | 結論 | 理由 |
|---|---|---|
| 出力先 | コマンドラインフラグ `-l <path>`。既定は `taskmasterd.log`（カレントディレクトリ） | 課題の設定 13 項目に無い。設定ファイルにデーモン自身の設定を混ぜない。本家の既定も `$CWD/supervisord.log` |
| 開き方 | `O_WRONLY \| O_CREATE \| O_APPEND`、`0644`。開けなければ子を 1 つも起動せずに終了する（設定エラーと同じ扱い） | 動き出してから書けなくなるより、起動前に失敗するほうが分かりやすい。追記なので 2 回目の起動で前回分が消えない |
| 起動前のエラー | stderr にだけ出す。イベントログには書かない | ログファイルをまだ開けていない場合がある。CLI の `error:` 表示と二重には持たない |
| 形式 | `log/slog` の TextHandler。`msg` は固定の語彙、データは全部 `key=value`、文字列のまま残るのは OS のエラー文（`err`）だけ | `tail -f` で読めて、`grep` でもプログラムからの読み取りでも同じ形で扱える。JSON が要るときはハンドラを 1 行差し替えるだけ（[後述](#json-にしたとき)） |
| キーの名前 | 設定ファイルに同じ概念があるものは設定のキー名をそのまま使う（`exitcode` `startretries` `starttime` `stopsignal` `stoptime`） | 設定を書いた人がログを説明なしで読める |
| シグナルの表記 | 番号 | 設定の `stopsignal` が番号でも書けるのと同じ語彙で、`kill -9` とも揃う。名前表を持たずに済み、死因がどのシグナルでも出せる |
| 時刻 | ローカルタイムゾーン、ミリ秒（slog の既定） | 後からファイルを読んだとき何日の何時か分かる。起動からの経過秒は捨てる（`startup` の行から引ける） |
| レベル | `→ FATAL` と失敗した `reload` は ERROR、`→ BACKOFF` と `expected=false` の `→ EXITED` と `kill` は WARN | WARN 以上を拾うだけで「何かがうまくいっていない行」が全部揃うようにする |
| 書き込む場所 | 遷移は `to()` の 1 か所。遷移でない出来事は別の箇所で書く。どちらも書くのは `Run()` のループと、その前後の `main` だけ | 状態を変える場所とログを書く場所が一致すれば書き漏れが無い（[後述](#書き手は-1-本)） |
| 標準出力 | 出さない。ファイルだけ | 標準出力は制御シェルのもの。端末で見たいなら別端末で `tail -f` するか、`-l /dev/stderr` |
| pid | `spawn` 行で出し、プロセスが存在する状態から出る遷移行にも付ける | `numprocs > 1` の出力ファイルは全プロセスで共有するので、混ざった行の pid から `name:index` を引くのはこのログの仕事。pid は OS に再利用されるので生存区間（起点と終点）が要る |
| `self` | 自分の pid は `pid` ではなく `self` | 追記ファイルの中で以前の taskmasterd の pid が後の子に再利用されても `grep pid=` に混ざらない |
| ローテーション・レベル切り替え | やらない | 必須要件に無い |

### 実装上の約束

- 1 行 = 1 イベント = 1 回の `write(2)`。`O_APPEND` と合わせて、同じファイルに 2 つの taskmasterd が書いても行は壊れない（順序は混ざる）
- `msg` は空白を含まないので引用符が付かず、`grep msg=kill` がそのまま使える。値は型どおりに出る（数は引用符なし、bool は `true` / `false`、`time.Duration` は `500ms` / `1.5s`、空白を含む文字列だけ `"..."`）
- シグナルは `syscall.Signal` のまま渡さず `int` にする。そのまま渡すと Go の `Signal.String()` の `terminated` / `killed` になる
- `transition` の `pid` は、`from` が `STARTING` / `RUNNING` / `STOPPING` のどれかで、かつ `Process.Pid()` が 0 でないときだけ付ける。
  状態の条件で前の世代の古い pid を除外し（子が死んだあとも `Pid()` は前の世代の値を返す）、`!= 0` の条件で exec の失敗を除外する（`STARTING → BACKOFF` で pid が無い）
- `spawn` を `→ STARTING` の行にまとめないのは、`to(STARTING)` が `Start()` の前に呼ばれるから。
  exec の失敗を「`STARTING` に入ったあとの起動失敗」として `BACKOFF` に移す経路（[ライフサイクル](Process-Lifecycle#起動失敗と-backoff)）を変えずに pid を出すには、`Start()` の後に 1 行足すのがいちばん単純
- 従来の標準出力向けの桁揃え表示 `  6.03s  crashloop:0  RUNNING  → EXITED    exit 42 (expected=false)` は、ファイルには入らない。
  桁揃えは端末で読むための見た目で、制御シェルの `tail` 相当のコマンドが同じ属性から作り直せる

### 書き手は 1 本

ログに書くのは `Run()` のループと、その前（`startup`）と後（`exit`。そのあとファイルを閉じる）の `main` だけ。

- シグナルを受け取る goroutine はログを書かない。`SIGINT` / `SIGTERM` / `SIGHUP` をすべて `evSignal{syscall.Signal}` に変換して送るだけで、
  `action` / `reason` を決めて `msg=signal` を書くのはループ。reload の合図もここで受ける
- `Run()` から戻ったら `main` がファイルを閉じる。戻ったあとに書く goroutine がいないことが前提なので、ループの外から書く経路を作らない
- slog のハンドラは 1 行を 1 回の `Write` で書き、内部で mutex を持つ。仮に 2 本の goroutine から書いても行は混ざらない。
  守りたいのは「閉じたファイルに書かない」ことであって、行の原子性ではない

### JSON にしたとき

`slog.NewJSONHandler` に差し替えるとキーはそのままで、値の見た目だけ変わる。

| | Text | JSON |
|---|---|---|
| `time` | ミリ秒 `2026-09-27T20:18:11.251+09:00` | ナノ秒 `"2026-09-27T20:18:11.251481406+09:00"` |
| `delay`（`time.Duration`） | `500ms` | ナノ秒の整数 `500000000` |
| `signal` | `15` | `15`。どちらも `int` にしてから渡すのが前提。`syscall.Signal` のまま渡すと Text では `terminated`、JSON では `15` と、ハンドラによって見た目が異なる |

### 本家 supervisord との違い

| | supervisord | taskmaster |
|---|---|---|
| 行の形 | 文。`2026-09-27 20:01:02,001 INFO spawned: 'crash' with pid 2164037` | `key=value`。`msg` は固定の語 |
| 起動成功 | `INFO success: crash entered RUNNING state, process has stayed up for > than 1 seconds (startsecs)` | `INFO msg=transition ... from=STARTING to=RUNNING starttime=1` |
| 予期しない死 | `WARN exited: crash (exit status 42; not expected)` | `WARN msg=transition ... to=EXITED exitcode=42 expected=false` |
| SIGKILL | `WARN killing 'stubborn' (2164769) with SIGKILL` | `WARN msg=kill id=stubborn:0 pid=2164769 signal=9 stoptime=5` |
| レベル | `STARTING` 中の死は WARN、`FATAL`（`gave up:`）は INFO | `→ BACKOFF` は WARN、`→ FATAL` は ERROR |
| レベル切り替え（`-e`）・ローテーション（`-y` / `-z`） | ある | 無い |

### やらないこと

- ローテーション、レベルの切り替え、標準出力へのミラー
- メール / HTTP / syslog への通知（ボーナス。`to()` から呼ぶ部分を小さく保っておけば、出力先を 1 つ足すだけで済む。フィルタは `level` と `expected=false` で掛けられる）
