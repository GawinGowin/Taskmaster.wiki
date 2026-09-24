# 本家 supervisord と意図的に違えるところ

<sup>ステータス: 設計の決定（一部は未実装。表の「状態」列を参照）。本家の挙動は supervisor 4.3.0 を手元で動かして確かめたもの。</sup>

「迷ったら supervisor に倣う」が課題の指示だが、**倣ってはいけない箇所**と、**倣わないと決めた箇所**がある。
どこが同じでどこが違うかを 1 枚にしておく。

## 違えるところ

| 論点 | supervisord | taskmaster | 理由 | 状態 |
|---|---|---|---|---|
| SIGHUP | **全プロセス停止 → 設定を読み直し → 全起動** | **差分適用**。消えた program は止める、増えた program は起動する、設定が変わった program だけ再起動する。変わっていない program には触らない | 課題文が「再読み込みで変更されていないプロセスを再起動してはいけない」と明示している。本家の SIGHUP をそのまま真似ると要件を落とす | 未実装（いまは SIGHUP を受けて無視） |
| `reload` コマンド | supervisord 自体を再起動する（全プロセスが一度落ちる）。差分適用は `update` | `reload` = 差分適用（本家の `update` の意味論） | 課題文の `reload` は「メインプログラムを停止せずに設定を再読み込み」。意味は本家の `update` | 未実装 |
| 設定の形式 | INI | YAML（1 ファイル 1 ドキュメント。未知のキーはエラー） | 課題は形式を任せている。付録の例が YAML | 実装済み |
| 変数の展開 | `%(ENV_X)s`、`%(here)s` など | `${VAR}`（リテラルの `$` は `$$`）。展開するのは `cmd` / `workingdir` / `stdout` / `stderr` だけで、未定義なら起動前にエラー | YAML の中で `%(...)s` は読みにくい。未定義を黙って空文字にすると `${LOGDIR}/x.log` が `/x.log` になる事故が起きる | 実装済み |
| プロセスの本数 | デーモン `supervisord` + クライアント `supervisorctl` の 2 本 | 1 本。フォアグラウンドで動き、自分で制御シェルを持つ | 課題が「デーモンである必要はない」と明示。2 本に分けるのはボーナス | シェルは未実装 |
| 停止シグナルの宛先 | `stopasgroup` / `killasgroup` で単体宛かグループ宛かを選べる（既定は単体宛） | 常にプロセスグループ宛 | `sh -c` 経由の孫を確実に止める。設定項目は増やさない | 実装済み |
| backoff の待ち時間 | 1 秒単位で線形（1, 2, 3 秒…） | 500 ms 単位で線形（0.5, 1, 1.5 秒…） | 線形であることは揃えた。単位は暫定 | 実装済み（単位は未確定） |
| ログのローテーション | `stdout_logfile_maxbytes` / `backups` | やらない | 必須要件に無い | — |
| `numprocs > 1` の出力先 | `%(process_num)02d` で 1 プロセス 1 ファイルにできる（`process_name` に含めないと設定エラー） | 設定に書いたパスを全員で共有する（`O_APPEND`） | 本家が分けたいのはローテーションが互いを消すから。ローテーションが無いなら混ざってよい。行の識別は[出力の多重化](Output-Multiplexing)のビュー層で付ける | 実装済み |
| 出力の破棄 | 未指定は `AUTO`（ログファイルを自動生成）、`NONE` で破棄 | 未指定も空もどちらも `/dev/null` に捨てる | ローテーションをしないので、勝手に作ったファイルが無限に肥大する `AUTO` は採れない | 実装済み |

## 同じにしているところ

- **状態機械の 7 状態**とその名前（`STOPPED` / `STARTING` / `RUNNING` / `BACKOFF` / `STOPPING` / `EXITED` / `FATAL`）。`UNKNOWN` だけ持たない
- **`startretries` の意味**: 起動失敗の連続回数であって再起動回数ではない。`RUNNING` に入れば 0 に戻り、`FATAL` に落ちるのは `starttime` を満たせずに失敗し続けたときだけ。上限を超えるときも一度 `BACKOFF` に入ってから `FATAL`
- **停止の 3 段**: `stopsignal` → `stoptime` 待つ → `SIGKILL`
- **`autorestart` の既定は `unexpected`**、`exitcodes` の既定は `0`。ほかの既定値（`starttime: 1` / `startretries: 3` / `stopsignal: TERM` / `stoptime: 10`）も本家と同じ
- **監視対象はデーモン化してはいけない。** どちらも `fork` + `exec` した直接の子の pid を握って生死を判定する。対象が自分で fork して親が終わると「起動直後に終了した」と誤認し、実際のプロセスは野良のまま残る

詳しくは[プロセスのライフサイクル](Process-Lifecycle)。

## 設定項目の対応

課題が要求する 13 項目と、本家のオプション名の対応。taskmaster 側の型・検証・既定値の一覧は
[README の「設定ファイル」](https://github.com/GawinGowin/Taskmaster/blob/main/README.md#設定ファイル)にある。

| 項目 | supervisord | taskmaster | 既定値 |
|---|---|---|---|
| 起動コマンド | `command` | `cmd`（文字列またはリスト。シェルは介さない） | 必須 |
| プロセス数 | `numprocs`（+ `process_name`） | `numprocs`（個体は `name:index`） | `1` |
| 起動時に立ち上げる | `autostart` | `autostart` | `true` |
| 再起動の方針 | `autorestart` = `true` / `false` / `unexpected` | `autorestart` = `always` / `never` / `unexpected` | `unexpected` |
| 期待する終了コード | `exitcodes` | `exitcodes`（スカラーでもリストでも） | `0` |
| 起動成功と見なす稼働秒数 | `startsecs` | `starttime` | `1` |
| 起動の再試行回数 | `startretries` | `startretries` | `3` |
| 正常停止のシグナル | `stopsignal` | `stopsignal`（`TERM` `HUP` `INT` `QUIT` `KILL` `USR1` `USR2`。`SIG` 付きと番号も可） | `TERM` |
| kill までの待ち秒数 | `stopwaitsecs` | `stoptime` | `10` |
| 出力 | `stdout_logfile` / `stderr_logfile` / `redirect_stderr` | `stdout` / `stderr`（同じパスなら 1 回だけ開いて両方に渡す） | `AUTO` ↔ 破棄 |
| 環境変数 | `environment` | `env`（親の環境に足す。同名は設定が勝つ） | 継承 |
| 作業ディレクトリ | `directory` | `workingdir` | 変更しない |
| umask | `umask` | `umask`（8 進。いまは検証のみで子に未適用） | 継承 |

`autorestart` の値の綴りが違うのは、課題文が `always` / `never` / `unexpected` の語で要件を書いているため。
