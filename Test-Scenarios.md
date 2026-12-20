# 検証シナリオ

ディフェンスで試される「手動 kill」「起動失敗」「大量出力」を手で再現するための道具。公開リポジトリの 2 ファイルだけで動く。
手で動かして[イベントログ](Event-Log)を読む。

- `scripts/test.sh` — 被験プロセス。環境変数でふるまいを切り替える 1 本のスクリプト
- `configs/taskmasterd.yaml` — 機能 1 つ = program 1 つで並べた設定（12 program。`fullbuf` だけ `test.sh` ではなく python）

## 動かし方

```sh
make build
TM_ROOT=$PWD ./_output/bin/taskmasterd -c configs/taskmasterd.yaml   # イベントログは ./taskmasterd.log（-l で変えられる）
# 別の端末で
tail -f taskmasterd.log                  # 何が起きたか（イベントログ）
tail -f /tmp/tm-healthy.stdout           # 子の出力
pstree -pc $(pgrep -x taskmasterd)       # 子と孫を見る
kill -TERM $(pgrep -x taskmasterd)       # 止める（taskmasterd の端末で quit か Ctrl-D でもよい）
```

`${TM_ROOT}` はリポジトリのルート。`mise` を通していれば自動で設定される。設定の `cmd` は絶対パスで書く（`workingdir` があると相対パスはそこからの相対になる）。
止めたあと `pstree` に `test.sh` が残っていなければ、停止処理が正しく動いている。

> [!WARNING]
> 片付けは `pgrep` で pid を確かめてから `kill <pid>`。`pkill -f scripts/test.sh` は、自分のシェルや、
> 比較用に並べて動かしている本家 supervisord（下記）の子まで止めてしまう。

## 被験プロセス `test.sh`

各行で `[名前:pid]` を名乗る。起動時に pid・ppid・umask・cwd・環境変数を出すので、`umask` や `env` が効いているかもログで分かる。

```
2026-09-24T22:31:07+0900 [healthy:12345] 起動 pid=12345 ppid=12300 uid=1000 gid=1000 umask=0022
2026-09-24T22:31:07+0900 [healthy:12345] ready（ここから正常稼働）interval=2s ticks=無限
2026-09-24T22:31:09+0900 [healthy:12345] tick=2
```

| 環境変数 | 既定 | 何を変えるか | 対応する設定 |
|---|---|---|---|
| `TM_NAME` | `test` | ログに出す名前 | |
| `TM_START_DELAY` | `0` | `ready` を出すまでの秒数（この間に死ぬと起動失敗） | `starttime` |
| `TM_INTERVAL` | `1` | tick の間隔（秒） | |
| `TM_TICKS` | `0`（無限） | 何 tick で正常終了するか | `exitcodes` / `autorestart` |
| `TM_EXIT_CODE` | `0` | 正常終了時の終了コード | `exitcodes` |
| `TM_FAIL_AT` | `0`（しない） | この tick で異常終了する | `autorestart` |
| `TM_FAIL_CODE` | `42` | そのときの終了コード | `exitcodes` |
| `TM_STOP_DELAY` | `0` | 停止シグナルを受けてから終わるまでの秒数 | `stoptime` |
| `TM_IGNORE_STOP` | `0` | `1` なら停止シグナルを無視する | `stoptime` 後の SIGKILL |
| `TM_STDERR_EVERY` | `0` | N tick ごとに stderr にも書く | `stderr` |
| `TM_SPAM` | `0` | 1 tick あたり追加で出力する行数 | 大量出力 |
| `TM_PRINT_ENV` | `^(TM_\|TASKMASTER_)` | 起動時に表示する環境変数の正規表現 | `env` |

シグナルは `TERM` / `INT` / `QUIT` / `USR1` を停止として受け、`TM_STOP_DELAY` 秒の後始末をしてから `128 + シグナル番号` で終わる
（`TERM` なら 143、`USR1` なら 138）。`HUP` は「リロードした」とログに出して続ける。

## program 一覧と期待する動き

![program ごとに期待する状態の変化](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/test-scenarios/expected-states.svg)

| program | `test.sh` の設定 | 確認したいこと | 期待する見え方 |
|---|---|---|---|
| `healthy` | `numprocs: 2`、生き続ける | 基本の起動と停止 | 3 秒で `RUNNING`。shutdown で `TERM` を受けて `to=STOPPED exitcode=143` |
| `manual` | `autostart: false` | シェルから手で `start` する | 起動直後は `STOPPED` のまま。シェルの `start manual` で `STARTING` → `RUNNING` |
| `workers` | `numprocs: 4`、`umask: 077` | 多重起動と umask | 4 本が `RUNNING`。起動ログが `umask=0077`（踏み台経由） |
| `oneshot` | 8 tick で 0 終了、`autorestart: never` | 期待どおりの終了は再起動しない | `to=EXITED exitcode=0 expected=true` で止まる |
| `crashloop` | 3 tick 目（約 4 秒）に 42 で落ちる、`autorestart: unexpected` | 稼働後のクラッシュは無限に再起動 | `starttime: 3` を超えているので起動失敗にならず、`EXITED → STARTING` を繰り返す |
| `reaper` | 6 tick で 0 終了、`autorestart: always` | 正常終了でも再起動する（`oneshot` との対比） | `to=EXITED exitcode=0 expected=true` のあと `to=STARTING` を繰り返す |
| `earlyexit` | 1 tick で 1 終了、`starttime: 5`、`startretries: 2` | 起動失敗の再試行と `FATAL` | `BACKOFF` を 3 回通って 1.5 秒ほどで `FATAL` |
| `slowstop` | `stopsignal: USR1`、後始末 8 秒 | 猶予内に自力で終わる停止 | `to=STOPPING stopsignal=10` → 8 秒後に `to=STOPPED exitcode=138` |
| `stubborn` | 停止シグナルを無視、`stoptime: 5` | `stoptime` 超過の `SIGKILL` | `to=STOPPING` → 5 秒後に `msg=kill`（WARN）と `to=STOPPED signal=9` |
| `noisy` | 1 tick に 50 行 + 毎 tick stderr。`umask` を書かない唯一の program | 大量出力でファイルが詰まらないか。踏み台を通らない umask の経路 | `/tmp/tm-noisy.stdout` が伸び続ける。起動ログの `umask=` は taskmasterd を起動したシェルの値のまま |
| `silent` | `noisy` と同じ量、`stdout` / `stderr` が空 | 空は破棄 | ファイルは作られない（`/dev/null`） |
| `fullbuf` | `test.sh` ではなく `python3 -c`。8 プロセスが 100 バイト × 500 行を出力して 2 秒後に 0 終了（パイプ相手なので 8 KiB のブロックバッファ） | 1 ファイルを共有しても行が壊れない（[出力の多重化](Output-Multiplexing)） | `/tmp/tm-fullbuf.stdout` が 4000 行。設定のコメントにある `awk` で壊れた行を数えると 0 |

shutdown すると全 program を同時に停止するので、taskmasterd が終わるのは `slowstop` が終わる約 8 秒後。
遷移の読み方は[プロセスのライフサイクル](Process-Lifecycle)。

`python3 scripts/check-defense.py` は、同じ設定で taskmasterd を 3 回起動し、擬似端末越しにコマンドを打って次を確かめる。子の kill、`FATAL` からの `start`、変な入力、大量出力、`quit` / Ctrl-D / SIGTERM の 3 通りの終了（子と孫が残らないこと、端末の設定が起動前に戻ること）。先に `make build` が要り、約 1 分半かかる。

`make e2e`（`test/e2e.py`）は、taskmasterd を子プロセスとして起動し、`status` の出力とイベントログで次を確かめる。約 1 分かかり、CI でも回す。

- `all` — この設定の 12 program が全部起動する（`manual` だけは起動しない）。`noisy` の出力が 1 時間・1 日でどれだけディスクを使うかの試算を出す
- `unchanged` / `addremove` / `resize` / `cmd` / `broken` — 一時ディレクトリに 3 program の設定を書き、書き換えて reload する。変えていない program の pid が変わらないこと、program の削除と追加、`numprocs` だけの増減、`cmd` を変えると止めてから起動し直すこと、壊れた設定では今の設定のまま動き続けることを見る（[設定の再読み込み](Config-Reload)）

`make e2e E2E_ARGS='resize cmd'` でシナリオを選べる。`noisy` を長く動かして測るときは `python3 test/e2e.py --noisy-seconds 600 all`。

## 最小の例

`configs/minimal.yaml` は `./logs/` に書く 5 program の設定で、
`TM_ROOT` が要らない。`sh -c` の 5 秒ループ（`hello` / `quiet`）、`echo` 1 回（`oneshot`）、即 `exit 3`（`fails`。起動失敗として 4 回試して `FATAL`）、
`autostart: false`（`manual`）が 1 画面で見られる。全部終わっても taskmasterd は待ち続けるので、`quit` か Ctrl-D で終了する。

```sh
./_output/bin/taskmasterd -c configs/minimal.yaml
```

## 本家と並べて比べる

`configs/supervisord.conf` は同じ `test.sh` を
supervisor 4.3.0 で動かす設定（`mise` で `supervisord` が入る）。挙動の差は[本家との違い](Differences-From-Supervisord)。

```sh
supervisord -c configs/supervisord.conf
supervisorctl -c configs/supervisord.conf status
supervisorctl -c configs/supervisord.conf start crash      # 3 tick で 42 → 無限に再起動
supervisorctl -c configs/supervisord.conf start stubborn   # stop すると 5 秒後に SIGKILL
supervisorctl -c configs/supervisord.conf shutdown
```

活動ログは `logs/supervisord.log`。
