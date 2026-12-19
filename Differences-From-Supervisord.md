# 本家 supervisord と意図的に違えるところ

「迷ったら supervisor に倣う」が課題の指示だが、倣ってはいけない箇所と、倣わないと決めた箇所がある。
同じ点と違う点をこのページにまとめる。本家の挙動は supervisor 4.3.0 を手元で動かして確かめたもの。

## 違えるところ

![SIGHUP を受けたときの、本家 supervisord と taskmaster の違い](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/differences/sighup.svg)

| 論点 | supervisord | taskmaster | 理由 |
|---|---|---|---|
| SIGHUP | 全プロセス停止 → 設定を読み直し → 全起動 | 差分適用。消えた program は止める、増えた program は起動する、設定が変わった program だけ再起動する。変わっていない program には触らない | 課題文が「再読み込みで変更されていないプロセスを再起動してはいけない」と明示している。本家の SIGHUP をそのまま真似ると要件を満たせない |
| `reload` コマンド | supervisord 自体を再起動する（全プロセスが一度停止する）。差分適用は `update` | `reload` = 差分適用（本家の `update` と同じ動作） | 課題文の `reload` は「メインプログラムを停止せずに設定を再読み込み」。意味は本家の `update` |
| 設定が変わった program（`update` / `reload`） | group を止めて消し、追加し直す。起動するのは `autostart=true` のプロセスだけ。止まるまで待ってから応答を返す | 動いていたプロセスは新しい設定で起動し直し、止まっていたプロセスは `autostart` に従う。`Process` は作り直さない。止まるのを待たずに応答を返す | 手で `start` した `autostart: false` の program が、設定を直しただけで止まったままにならない。`Process` を作り直さないのは `gen` を数え直さないため（[判断の一覧](Design-Decisions#プロセスを作り直さない理由)） |
| `numprocs` だけが変わった program | 設定が変わった program と同じ扱い。group 全体を止めて起動し直す | 増やした index を起動し、減らした index を止める。残る index には触らない | 課題文の「変更されていないプロセスを再起動してはいけない」を、program 単位ではなくプロセス単位で守る |
| 設定の形式 | INI | YAML（1 ファイル 1 ドキュメント。未知のキーはエラー） | 課題は形式を任せている。付録の例が YAML |
| 変数の展開 | `%(ENV_X)s`、`%(here)s` など | `${VAR}`（リテラルの `$` は `$$`）。展開するのは `cmd` / `workingdir` / `stdout` / `stderr` / `env` の値で、未定義なら起動前にエラー | YAML の中で `%(...)s` は読みにくい。未定義を黙って空文字にすると `${LOGDIR}/x.log` が `/x.log` になる事故が起きる |
| プロセスの本数 | デーモン `supervisord` + クライアント `supervisorctl` の 2 本 | 1 本。フォアグラウンドで動き、自分で制御シェルを持つ | 課題が「デーモンである必要はない」と明示。2 本に分けるのはボーナス |
| 停止シグナルの宛先 | `stopasgroup` / `killasgroup` で単体宛かグループ宛かを選べる（既定は単体宛） | 常にプロセスグループ宛 | `sh -c` 経由の孫を確実に止める。設定項目は増やさない |
| backoff の待ち時間 | 1 秒単位で線形（1, 2, 3 秒…） | 500 ms 単位で線形（0.5, 1, 1.5 秒…） | 線形であることは揃えた。単位は暫定 |
| ログのローテーション | `stdout_logfile_maxbytes` / `backups` | やらない | 必須要件に無い |
| `numprocs > 1` の出力先 | `%(process_num)02d` で 1 プロセス 1 ファイルにできる（`process_name` に含めないと設定エラー） | 設定に書いたパスを全プロセスで共有する。書くのは taskmasterd の中の 1 つの `sink` だけなので行は混ざらない（`O_APPEND`） | 本家がファイルを分けるのは、ローテーションが互いのファイルを消してしまうから。ローテーションが無いなら混ざってよい。行の識別は[出力の多重化](Output-Multiplexing)のビュー層で付ける |
| `start` / `stop` の応答 | `RUNNING`（`startsecs` 後）／`STOPPED` になるまで待ってから返す | `STARTING` ／ `STOPPING` に入った直後に返す | 待つ間の Ctrl-C は SIGINT として届き、taskmasterd 全体が shutdown する。本家は supervisorctl だけが終わる（[判断の一覧](Design-Decisions#応答を待たない理由)） |
| program 全体の指定 | `name:*`（`status workers` は `no such process`） | `name` | ID が常に `name:index` なので、`:` の無い引数は program を指すと決められる |
| `status` の表 | 見出し行が無い。`BACKOFF` / `FATAL` は `Exited too quickly` | 1 行目に見出し行（`NAME STATE PID UPTIME INFO`）を出す。`BACKOFF` / `FATAL` の `INFO` は終わり方（`exit status 1`、`terminated by signal 9`）か `exec` のエラー文 | 起動失敗の理由が、ログを開かずに分かる（[`status`](Shell-Commands#status)） |
| `STOPPING` 中の `start` | 受け付けない | 予約し、`STOPPED` に入ったら起動する | `stop` の直後に `start` を打っても、`stoptime` が過ぎるまで打ち直さずに済む |
| 出力の破棄 | 未指定は `AUTO`（ログファイルを自動生成）、`NONE` で破棄 | 未指定も空もどちらも `/dev/null` に捨てる | ローテーションをしないので、自動で作ったファイルが際限なく大きくなる `AUTO` は採れない |
| 子の出力を端末で追う | `tail -f <name> [stdout\|stderr]`。supervisord が出力ファイルを 0.1 秒ごとに読み、増えた分を返す。1 プロセスの 1 ストリームだけで、行に出どころは付かない。Ctrl-C で止める | `logs [<target>...]`。ファイルを読まず、`pump` から view に渡った行をメモリの上で受け取る。複数のプロセスをまとめて追え、行に `name:index/pid` が付く。`q` で戻る | 出力ファイルは `numprocs` 個のプロセスが共有するので、読み出しても出どころが分からない（[判断の一覧](Design-Decisions#ファイルを読み出さない理由)）。Ctrl-C で止める形にしないのは、`Readline()` の外の Ctrl-C が taskmasterd 全体を shutdown させるから（[`logs`](Shell-Commands#logs)） |

## イベントログ

| | supervisord | taskmaster |
|---|---|---|
| 行の形 | 文。`2026-09-27 20:01:02,001 INFO spawned: 'crash' with pid 2164037` | `key=value`。`msg` は固定の語 |
| 起動成功 | `INFO success: crash entered RUNNING state, process has stayed up for > than 1 seconds (startsecs)` | `INFO msg=transition ... from=STARTING to=RUNNING starttime=1` |
| 予期しない死 | `WARN exited: crash (exit status 42; not expected)` | `WARN msg=transition ... to=EXITED exitcode=42 expected=false` |
| SIGKILL | `WARN killing 'stubborn' (2164769) with SIGKILL` | `WARN msg=kill id=stubborn:0 pid=2164769 signal=9 stoptime=5` |
| レベル | `STARTING` 中の死は WARN、`FATAL`（`gave up:`）は INFO | `→ BACKOFF` は WARN、`→ FATAL` は ERROR |
| レベル切り替え（`-e`）・ローテーション（`-y` / `-z`） | ある | 無い |

## 同じにしているところ

- 状態機械の 7 状態とその名前（`STOPPED` / `STARTING` / `RUNNING` / `BACKOFF` / `STOPPING` / `EXITED` / `FATAL`）。`UNKNOWN` だけ持たない
- `startretries` は、再起動回数ではなく起動失敗の連続回数を表す。`RUNNING` に入れば 0 に戻り、`FATAL` になるのは `starttime` を満たせずに失敗し続けたときだけ。上限を超えるときも、一度 `BACKOFF` に入ってから `FATAL` になる
- 停止は 3 段階（`stopsignal` → `stoptime` 待つ → `SIGKILL`）
- `env`（本家は `environment`）の値で参照できるのは、`taskmasterd`（本家は `supervisord`）自身の環境変数だけ。同じ `env` に書いたほかのキーは参照できず、`TM_A: x` と `TM_B: "${TM_A}"` を並べても `TM_B` は `taskmasterd` の `TM_A` の値になる。同じ `env` の中を参照させると、展開の順番と循環参照の扱いを決めなければならなくなる
- `autorestart` の既定は `unexpected`、`exitcodes` の既定は `0`。ほかの既定値（`starttime: 1` / `startretries: 3` / `stopsignal: TERM` / `stoptime: 10`）も本家と同じ
- 監視対象はデーモン化してはいけない。どちらも `fork` + `exec` した直接の子の pid を持ち、それで生死を判定する。対象が自分で fork して親が終了すると「起動直後に終了した」と誤認し、実際のプロセスは管理されないまま残る

詳しくは[プロセスのライフサイクル](Process-Lifecycle)。

## 設定項目の対応

課題が要求する 13 項目と、本家のオプション名の対応。taskmaster 側の型・検証・既定値の一覧は
[README の「設定ファイル」](https://github.com/GawinGowin/Taskmaster/blob/main/README.md#設定ファイル)にある。

| 項目 | supervisord | taskmaster | 既定値 |
|---|---|---|---|
| 起動コマンド | `command` | `cmd`（文字列またはリスト。シェルは介さない） | 必須 |
| プロセス数 | `numprocs`（+ `process_name`） | `numprocs`（個体は `name:index`） | `1` |
| taskmasterd の起動時に起動する | `autostart` | `autostart` | `true` |
| 再起動の方針 | `autorestart` = `true` / `false` / `unexpected` | `autorestart` = `always` / `never` / `unexpected` | `unexpected` |
| 期待する終了コード | `exitcodes` | `exitcodes`（スカラーでもリストでも） | `0` |
| 起動成功と見なす稼働秒数 | `startsecs` | `starttime` | `1` |
| 起動の再試行回数 | `startretries` | `startretries` | `3` |
| 正常停止のシグナル | `stopsignal` | `stopsignal`（`TERM` `HUP` `INT` `QUIT` `KILL` `USR1` `USR2`。`SIG` 付きと番号も可） | `TERM` |
| kill までの待ち秒数 | `stopwaitsecs` | `stoptime` | `10` |
| 出力 | `stdout_logfile` / `stderr_logfile` / `redirect_stderr` | `stdout` / `stderr`（同じパスなら 1 回だけ開いて両方に渡す） | `AUTO` ↔ 破棄 |
| 環境変数 | `environment` | `env`（親の環境に追加する。同名なら設定の値を優先する） | 継承 |
| 作業ディレクトリ | `directory` | `workingdir` | 変更しない |
| umask | `umask` | `umask`（8 進。子にだけ効く。taskmasterd 自身を踏み台に再 exec して設定する） | 継承 |

`autorestart` の値の綴りが違うのは、課題文が `always` / `never` / `unexpected` の語で要件を書いているため。
