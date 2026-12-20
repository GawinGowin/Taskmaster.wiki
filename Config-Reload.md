# 設定の再読み込み

SIGHUP かシェルの `reload` を受けたとき、taskmasterd が設定ファイルを読み直して何を変えるか。
課題文 V は「再読み込みで変更されていないプロセスを再起動してはいけない」と求めているので、差分のあるプロセスにだけ触る。
意味は本家 supervisorctl の `update` に近く、本家の SIGHUP（全プロセスを止めて起動し直す）とは違う（[本家と違えるところ](Differences-From-Supervisord)）。

状態遷移は[プロセスのライフサイクル](Process-Lifecycle)の図にあるものだけを使い、reload のための状態は足さない。
シェルに出す行は[シェルのコマンドと出力](Shell-Commands#reload)、ログの行は[イベントログ](Event-Log)。

## 流れ

SIGHUP もシェルの `reload` も、ループの中の同じ関数 `reload(by)` を通る。`by` は `signal` か `shell`。

shutdown 中かどうかは、`reload(by)` を呼ぶ前に呼び出し元が判定し、shutdown 中なら `reload(by)` を呼ばない。
SIGHUP は `evSignal` の分岐で判定し、shutdown 中なら `msg=signal signal=1 action=ignore reason=already_shutting_down` を、そうでなければ `msg=signal signal=1 action=reload` を書く。
シェルの `reload` は要求を処理する側で判定し、shutdown 中なら `reload: ERROR (shutting down)` を返す。ログは書かない。shutdown 中の `start` / `restart` と同じ扱い。
この判定を `reload(by)` の外に置く理由は[判断の一覧](Design-Decisions#shutdown-中かどうかを入口で判定する)。

`reload(by)` は次の順に処理する。

![reload(by) の 7 つの手順と、失敗しうる手順と適用する手順の境界](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/config-reload/flow.svg)

<details>
<summary>箇条書きで見る</summary>

1. 起動時に `-c` で受けたパスの設定ファイルを `config.Load` で読む
2. 今の設定と新しい設定を program ごとに比べ、5 種類に分ける（[差分の分け方](#差分の分け方)）
3. 新しい設定の出力先（`stdout` / `stderr`）を `sinkFor` で開く
4. `msg=reload` を 1 行書く
5. program 名の昇順に差分を適用する（[プロセスごとの動作](#プロセスごとの動作)）
6. `cfg` を新しい設定に替え、`order` を新しい設定の program 名の昇順で作り直す。補完の候補（program 名と `numprocs`）を作り直し、`publishNames()` で差し替える
7. 応答の行を返す。SIGHUP から呼んだときは、呼び出し元が捨てる

</details>

1〜3 のどこかで失敗したら、何も適用せずに `msg=reload` を ERROR で書き、シェルには `reload: ERROR (<エラー文>)` を返す。
失敗しうる処理（読み込み、検証、出力先を開く）は、適用より前に済ませる（[不変条件](Invariants#設定の再読み込み)）。
3 で開いた `Sink` は、失敗してもレジストリに残り、taskmasterd の終了時に閉じる（[出力の多重化](Output-Multiplexing#所有と寿命)）。

- 設定ファイルのパスは reload で変えられない。`Controller` が `New` で受けたパスを持ち続ける
- ファイルを読むのはループの中。読んでいる間に届いたイベントは channel（バッファ 64）にたまり、読み終わってから処理する
- 応答は 5 を始めた時点で返す。changed の program のプロセスが止まって起動し直すのを待たない（[応答を返す時点](Shell-Commands#応答を返す時点)）
- 1 回の reload は 1 つのイベントの処理の中で終わるので、ほかの要求から「reload の途中」の状態は見えない

## 差分の分け方

差分は program ごとに出す。program の同一性は、`Config.Programs` のキーである program 名だけで決める。
次の表の「両方」は、今の設定と新しい設定の `Programs` を指す。

![program ごとの差分の 5 種類と、種類ごとの動作](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/config-reload/diff-kinds.svg)

<details>
<summary>表で見る</summary>

| 種類 | 条件 |
|---|---|
| added | program 名が新しい設定にだけある |
| removed | program 名が今の設定にだけある |
| resized | program 名が両方にあり、`numprocs` だけが違う |
| changed | program 名が両方にあり、`numprocs` 以外のどれかが違う |
| unchanged | program 名が両方にあり、すべて同じ |

</details>

名前だけを変えた program は、旧名が removed、新名が added になる。`cmd` を書き換えても、名前が同じなら changed になる。

`config.Program` の値を `reflect.DeepEqual` で比べる。
`cmd` / `workingdir` / `stdout` / `stderr` / `env` の値の `${VAR}` はパースの時点で展開済みなので、展開後の値で比べることになる。
resized かどうかは、両方の `Numprocs` を 0 にしたコピーを比べて判定する。

`DeepEqual` が「違う」と判定するが、意味は同じ書き方が 4 つある。どれもパースの時点でそろえ、比較の側では特別扱いしない。

- `exitcodes: [0, 2]` と `[2, 0]`。`ExitCodes` の `UnmarshalYAML` が昇順に並べ替える
- `exitcodes: [0, 0, 2]` と `[0, 2]`。`ExitCodes` の `UnmarshalYAML` が並べ替えたあとで重複を除く
- `env:`（値なし、nil）と `env: {}`（空の map）。`Program` の `UnmarshalYAML` が空の `env` を nil にする
- `exitcodes:`（値なし）と、`exitcodes` を書かないとき。yaml.v3 は値が null の slice を nil にし、`ExitCodes` の `UnmarshalYAML` を呼ばない。
  `Program` の `UnmarshalYAML` は、`Decode` のあとで `Exitcodes` が nil なら既定の `[0]` に戻す。
  ほかのフィールドも値なしでは既定のままなので、値なしの意味がすべてのフィールドで「既定のまま」にそろう

`Decode` のあとで `Exitcodes` が nil になるのは、値なしで書いたときだけ。書かなければ初期値の `[0]` が残り、`ExitCodes` の `UnmarshalYAML` は `[]` でも nil でない空の slice を返す。
長さ 0 の `exitcodes` は `[]` と書いたときにしか作られないので、nil と空の slice の 2 通りの値は生じない。
`[]` は「どの終了も予期しない終了」で、本家 supervisord で `exitcodes=` を空にしたときと同じ。

差分を出すのは `config.Diff(old, new)`。program 名の昇順に並んだ `[]config.Change` を返す純関数で、`Change` は program 名、種類、前後の `numprocs` を持つ。
シェルの応答の行とイベントログの行は、どちらもこの列から作る。ループを動かさずに、2 つの設定の組から差分をテーブルテストで確かめられる。

## プロセスごとの動作

### removed

program を `groups` からすぐ外し、全プロセスに `stop(by=reload)` を呼ぶ。
`order` からは、手順 6 で新しい設定から作り直すときに外れる。1 回の reload は 1 つのイベントの処理の中で終わるので、`status` にも補完の候補にもすぐ出なくなる。

![removed の program のプロセスに対する、状態ごとの動作と byID から外す場所](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/config-reload/removed.svg)

<details>
<summary>表で見る</summary>

| 状態 | 動作 |
|---|---|
| `STARTING` / `RUNNING` | 停止シグナルを送る。`STOPPED` に入ったら `byID` から外す |
| `BACKOFF` | 再試行を取り消して `STOPPED` にし、`byID` から外す |
| `STOPPING` | 予約があれば外す。`STOPPED` に入ったら `byID` から外す |
| `STOPPED` / `EXITED` / `FATAL` | `byID` から外す |

</details>

`STOPPED` まで `byID` に残すのは、子の `evExited` と `evStopTimeout` を `byID` で引くから（先に外したときに起きることは[不変条件](Invariants#設定の再読み込み)）。

`byID` から外す場所は 2 つある。1 つは reload の中で、`stop()` を呼んだ直後に終端状態なら外す。`BACKOFF` は `stop()` で `STOPPED` になるので、`STOPPED` / `EXITED` / `FATAL` と同じくここで外れる。
もう 1 つは `evExited` の `STOPPING → STOPPED` の遷移で、そのプロセスが消えた側なら外す。
消えた側かどうかは、`STOPPED` に入った時点の `groups` で決める。`groups` にその program 名が無いか、あってもその `ProgramGroup` の `procs` にそのプロセスが無ければ、消えた側。
removed で止めている途中の program を次の reload で足し直すと、そのプロセスは新しい `ProgramGroup` に入るので、`STOPPED` に入っても `byID` に残る。
消えた側かを `groups` で見分ける理由は[判断の一覧](Design-Decisions#消えたプロセスを-groups-で見分ける)。

外したプロセスは捨てずに `retired`（`byID` から外したプロセスを ID で引く表）に移す。同じ `name:index` を足し直したときの扱いは [added / changed](#added--changed)。

shutdown の完了判定（`isAllTerminal`）は `groups` ではなく `byID` を回す。

### added / changed

新しい `numprocs` までの各 index について、プロセスの spec を新しい設定に差し替える。
`name:index` のプロセスがすでに `byID` にあれば、作らずにそれを使う。changed の program はすべてこれに当たる。
removed で止めている途中の program を次の reload で足し直したときも、これに当たる。
`byID` に無ければ `retired` から引き、`gen` 以外を作ったばかりのプロセスと同じ状態（`STOPPED`、未起動、`retries` は 0）にして `byID` に戻す。removed で終端状態まで止めてから足し直した program が、これに当たる。消す前に `EXITED` / `FATAL` だったプロセスも `STOPPED` で戻る（理由は[判断の一覧](Design-Decisions#プロセスを作り直さない理由)）。`retired` にも無ければ `STOPPED` のプロセスを作る。

![added と changed の program のプロセスに対する、状態ごとの動作](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/config-reload/added-changed.svg)

<details>
<summary>表で見る</summary>

| 状態 | 動作 |
|---|---|
| `STARTING` / `RUNNING` | 古い spec で停止シグナルを送ってから spec を差し替え、予約を立てる |
| `BACKOFF` | 再試行を取り消して `STOPPED` にし、spec を差し替え、`retries` を 0 に戻して起動する |
| `STOPPING`（予約あり） | spec を差し替える。予約はそのまま |
| `STOPPING`（予約なし） | spec を差し替える。新しい `autostart` が true なら予約を立てる |
| `STOPPED` / `EXITED` / `FATAL` | spec を差し替える。新しい `autostart` が true なら `retries` を 0 に戻して起動する |

</details>

**動いていたプロセスは `autostart` によらず新しい spec で起動し直し、止まっていたプロセスは新しい `autostart` に従う。**
動いていたプロセスとは `STARTING` / `RUNNING` / `BACKOFF` と、予約のある `STOPPING`。
作ったばかりのプロセスも `retired` から戻したプロセスも止まっているので、added は常に「止まっていた」側に入る。added と changed で規則を分けずに済む。

- 停止シグナルは spec を差し替える前に送る。`stopsignal` と `stoptime` は、止める子を起動したときの値になる
- `stop()` を呼ぶのは `STARTING` / `RUNNING` / `BACKOFF` だけにする。`stop()` は最初に予約を外すので、予約ありの `STOPPING` に呼ぶと、`shell` が立てた予約が `reload` で立て直されて `by` が変わる
- 予約を立てるのは、予約が空のときだけにする。起動するかどうかは `stop()` を呼ぶ前の状態で決め、予約か起動かは呼んだあとの状態で決める。`STARTING` / `RUNNING` は `stop()` で `STOPPING` になるので予約になり、古い子が生きているうちに新しい子を spawn しない
- 予約は `restart` と同じ `startAfterStop` で、`STOPPED` に入った時点で起動する（[プロセスのライフサイクル](Process-Lifecycle#シェルからの操作)）
- changed で `numprocs` も減ったときは、新しい `numprocs` 以上の index を removed と同じ規則で止める
- `ProgramGroup` は新しく作り、残る index の `Process` はポインタのまま移す

`Process` は一度作ったら捨てない。index が設定から消えて終端状態（`STOPPED` / `EXITED` / `FATAL`）になると `byID` から `retired` に移り、足し直すと `byID` に戻る。changed のプロセスも作り直さない（理由は[判断の一覧](Design-Decisions#プロセスを作り直さない理由)）。

### resized

`numprocs` を減らした分の index は removed と同じ規則で止め、増やした分の index は added と同じ規則で起動する。
残る index のプロセスは状態に触らず、spec だけを差し替える。違うのは `Numprocs` だけなので、子の動き方は変わらない。

`2 → 4` なら、`:0` と `:1` は同じ pid のまま動き続け、`:2` と `:3` が `autostart` に従って起動する。`4 → 2` なら `:2` と `:3` を止め、`:0` と `:1` には触らない。

![resized の program で、index ごとに起きること](https://raw.githubusercontent.com/wiki/GawinGowin/Taskmaster/diagrams/config-reload/resized.svg)

resized は added / changed と同じく、新しい `numprocs` までの各 index を `byID` から引き（無ければ `retired` から引くか作り）、新しい `ProgramGroup` に入れる。
違うのは、古い `numprocs` より小さい index に spec を差し替える規則を当てず、spec の差し替えだけをすること。
`4 → 2` で止めている途中の `:2` を、続く reload の `2 → 4` で増やし直したときも、`:2` は `byID` から引かれて使い回される。

### unchanged

何もしない。spec も差し替えない。

## 予約と `by`

reload が起動・停止したプロセスの `msg=transition` には `by=reload` を付ける。added のプロセスの起動も、`autostart` の値で起動するが `by=reload` にする。起動のきっかけは reload だから。

予約による起動の `by` は、予約を立てた側にする。そのため `startAfterStop` は、立てた側の `by`（`shell` か `reload`）を持つ文字列にする。空なら予約なし。
`restart` で立てた予約を reload が引き継いだとき（changed の program で `STOPPING`・予約あり）は、`shell` のまま残す。

## イベントログの例

```
level=INFO msg=signal signal=1 action=reload
level=INFO msg=reload by=signal added=newprog removed=oldprog resized=batch changed=workers unchanged=11
level=INFO msg=transition id=batch:2 from=STOPPED to=STARTING gen=1 by=reload
level=INFO msg=transition id=batch:3 from=STOPPED to=STARTING gen=1 by=reload
level=INFO msg=transition id=newprog:0 from=STOPPED to=STARTING gen=1 by=reload
level=INFO msg=transition id=oldprog:0 from=RUNNING to=STOPPING gen=1 pid=48230 stopsignal=15 stoptime=10 by=reload
level=INFO msg=transition id=workers:0 from=RUNNING to=STOPPING gen=2 pid=48231 stopsignal=15 stoptime=10 by=reload
level=INFO msg=transition id=oldprog:0 from=STOPPING to=STOPPED gen=1 pid=48230 signal=15
level=INFO msg=transition id=workers:0 from=STOPPING to=STOPPED gen=2 pid=48231 signal=15
level=INFO msg=transition id=workers:0 from=STOPPED to=STARTING gen=3 by=reload
```

（`time=` と `msg=spawn` の行は省いた。pid は説明用）

読めなかったときは、ERROR の 1 行だけが出る。

```
level=ERROR msg=reload by=shell err="taskmasterd.yaml: line 4: unknown field \"cmdd\""
```
