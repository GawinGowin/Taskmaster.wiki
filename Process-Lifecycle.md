# プロセスのライフサイクル

<sup>ステータス: 実装済み（コード [953ec73](https://github.com/GawinGowin/Taskmaster/tree/953ec73)、2026-09-24 時点）。制御シェルからの手動 `start` / `stop` と、SIGHUP による設定の再読み込みは未実装。</sup>

taskmasterd が子プロセス 1 本をどう扱うか。状態は 7 つで、名前は本家 supervisor と同じ（`UNKNOWN` は持たない）。
状態を持つのは `Process`（`name:index` の枠）で、書き換えるのは `Controller` のループ 1 本だけ（[並行モデル](Concurrency-Model)）。

## 状態遷移

```mermaid
stateDiagram-v2
    [*] --> STOPPED
    STOPPED --> STARTING: autostart（起動時）
    STARTING --> RUNNING: starttime 秒生き延びた
    STARTING --> BACKOFF: その前に死んだ／exec に失敗した（起動失敗）
    BACKOFF --> STARTING: 待ち時間が過ぎた
    BACKOFF --> FATAL: 失敗が startretries 回を超えた
    BACKOFF --> STOPPED: shutdown（再試行の取り消し）
    RUNNING --> EXITED: 死んだ
    EXITED --> STARTING: autorestart の条件に合った
    STARTING --> STOPPING: shutdown
    RUNNING --> STOPPING: shutdown
    STOPPING --> STOPPED: 死んだ（stoptime を過ぎていれば SIGKILL 後）
```

| 状態 | 意味 | 終端 |
|---|---|---|
| `STOPPED` | まだ起動していない、または止めた | ○ |
| `STARTING` | 起動した。`starttime` 秒経つまでは「起動成功」と見なさない | |
| `RUNNING` | 正常稼働中 | |
| `BACKOFF` | `starttime` 未満で死んだ。待ってから再試行する | |
| `STOPPING` | 停止シグナルを送った。死ぬのを待っている | |
| `EXITED` | `RUNNING` から死んだ。期待どおりかどうかは `exitcodes` 次第 | ○ |
| `FATAL` | 起動失敗が続いて諦めた | ○ |

「終端」は shutdown の完了判定に使う（後述）。定義は [`state.go`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/process/state.go#L8-L26)。

## 判断の分かれ目は 4 つ

プロセスが死んだと分かったとき、そのときの状態で処理が変わる（[`Run()` の `evExited`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L92-L133)）。

1. **`STARTING` 中に死んだら「起動失敗」。** 終了コードが `exitcodes` に載っていても起動失敗として扱う。`startretries` はここでだけ消費される
2. **`RUNNING` から死んだら `autorestart` で決める。** `never` は上げ直さない。`always` は必ず上げ直す。`unexpected` は `exitcodes` に無い終了コードか、シグナルで死んだときだけ上げ直す。どの場合も一度 `EXITED` を通す
3. **`STOPPING` から死んだら上げ直さない。** こちらの指示で止めたのだから
4. **shutdown 中は何があっても上げ直さない**

シグナルで死んだ場合は常に「期待しない終了」。終了コードとシグナル死の区別は `os.ProcessState` から取る（[`describe` / `isExpected`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L306-L325)）。

> [!IMPORTANT]
> **`startretries` は「起動に失敗した」回数であって「再起動した」回数ではない。**
> 一度 `starttime` を超えて `RUNNING` に入ると失敗の数は 0 に戻るので、「起動 → 数秒後にクラッシュ」を繰り返すプロセスは
> `autorestart` の条件を満たす限り無限に上げ直される。`FATAL` に落ちるのは「`starttime` を満たせないまま失敗が
> `startretries` 回を超えたとき」だけ。本家 supervisor と同じ意味論。

## 起動失敗と backoff

起動失敗のたびに `BACKOFF` に入り、失敗回数 × 500 ms 待ってから起動し直す（0.5 秒、1 秒、1.5 秒…と線形に伸びる）。
失敗回数が `startretries` を超えたら `FATAL`。`startretries: 3` なら起動を 4 回試して諦める。

`exec` 自体の失敗（実行ファイルが無い、権限が無い、`workingdir` が無い）も同じ経路を通る。`STARTING` に入ったあとで失敗した扱いになり、
`FATAL` に直行はしない。

500 ms という単位は暫定値（本家は 1 秒単位）。実装は [`startFailed`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L203-L217)。

## 停止は 3 段

1. `stopsignal`（既定 `TERM`）を**プロセスグループ**に送る
2. `stoptime`（既定 10 秒）待つ
3. まだ生きていたら **`SIGKILL`** を、これもグループに送る

グループ宛にするのは、`sh -c` 経由などで孫を持つプログラムでも一族ごと止めるため。子は起動時に自分のプロセスグループのリーダーになっている
（`Setpgid`）ので、`kill(-pid, sig)` がそのまま「その子の一族」を指す。本家は `stopasgroup` / `killasgroup` で単体宛かグループ宛かを選べるが、
taskmaster は常にグループ宛（設定項目を増やさない）。

`stoptime` 内に死ねば `STOPPED`。過ぎれば `SIGKILL` を送り、死んだ時点で `STOPPED`。どちらも `EXITED` ではなく `STOPPED` になる。
`BACKOFF` で待っているプロセスを止める場合はプロセスが存在しないので、再試行を取り消してそのまま `STOPPED`。

実装は [`stop`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L219-L238) と
[`sendSignal`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L249-L261)。
送り先がすでに居ない（`ESRCH`）ときはその旨を出して続ける。

## shutdown（SIGINT / SIGTERM）

taskmasterd 自身が `SIGINT` か `SIGTERM` を受けると shutdown に入る（[`Run()`](https://github.com/GawinGowin/Taskmaster/blob/953ec73/internal/controller/controller.go#L54-L79)）。

1. shutdown フラグを立てる。以後、死んだプロセスを上げ直さない
2. すべてのプロセスに上の停止を掛ける（program 名の昇順）
3. 全プロセスが終端状態（`STOPPED` / `EXITED` / `FATAL`）になったらループを抜けて終了する

ループを抜けるのは shutdown のときだけ。**全 program が自然に終わっても taskmasterd は終わらず、次のシグナルを待ち続ける**。
2 回目の `SIGINT` / `SIGTERM` は `already shutting down` と出して無視する。`SIGHUP` は受け取るが、設定の再読み込みは未実装なので
`ignored` と出して何もしない。

## 遷移のログ

状態が変わるたびに 1 行、標準出力に出る（ファイルへの書き出しは未実装）。左から、起動からの経過秒、`name:index`、遷移、理由。
`gen=N` は何代目の起動か。

```
  0.00s  healthy:0    STOPPED  → STARTING  gen=1
  3.00s  healthy:0    STARTING → RUNNING
  4.01s  crashloop:0  RUNNING  → EXITED    exit 42 (expected=false)
  4.01s  crashloop:0  EXITED   → STARTING  gen=2
  0.04s  earlyexit:0  STARTING → BACKOFF   retry (1/2) exit 1
  1.62s  earlyexit:0  BACKOFF  → FATAL     retries exceed: exit 1
 11.02s  stubborn:0   RUNNING  → STOPPING  sent terminated, kill in 5s
 16.03s  stubborn:0   STOPPING → STOPPED   expected stop (signal killed)
```

（時刻は説明用。各 program の中身は[検証シナリオ](Test-Scenarios)）

## 未実装

- 制御シェルからの `start` / `stop` / `restart`（`FATAL` から手動で復帰する経路を含む）
- SIGHUP と `reload` による設定の再読み込み（[本家との違い](Differences-From-Supervisord)）
- `umask` の適用（いまは設定の検証だけ）
- 遷移ログのファイル出力
