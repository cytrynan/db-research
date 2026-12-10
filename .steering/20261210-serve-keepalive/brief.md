# brief: 常駐の自動起動と起動待ちの延長、効果の実測の記録（serve-keepalive）

> 段: **T2**（スキーマ変更なし・課金なし・外部ユーザーなし・外部 API なし。Windows のタスクを 1 本足す＝運用への副作用があるので受入基準と非スコープを明示）。識別子契約: 不要（タスク名・コマンド名は定数で閉じる）。
> 発端: 2026-12-10、K「検索用に今使っている db の効果はどんな感じか調べて」→ 実測の結果、効果を削っている主因が「常駐が止まっている時間」だった → K「入れて記録する」（自動起動＋起動待ち 300 秒＋測定の記録）。

## バグの記録（起動待ちの超過）
- **再現手順**: 常駐（`dbr serve`）が居ない状態で、他のセッションが多数動いている時に MCP `dbr` の `ask` か `health` を呼ぶ。
- **期待**: 常駐が自動で起き、呼び出しが答えを返す。
- **実際**: 約 93 秒後に `常駐（dbr serve）を 47821 番で起こせませんでした` で失敗する。常駐そのものはその後に起き、次の呼び出しは通る。
- **ログ原文**（`~/.dbr/serve.log`・`~/.dbr/usage.jsonl`）:
  ```
  2026-12-09T20:11:51+00:00 start pid=114216 port=47821 sync_interval=30 auto_recover=True
  2026-12-09T20:15:15+00:00 GET /health        ← 最初に応答できたのは起動の 204 秒後
  {"ts": "2026-12-09T20:13:16+00:00", "client": "mcp", "question": "(health)", "status": "daemon_unavailable", "ms": 92969.0}
  ```
- **環境**: Windows 11・Python 3.12（uv）・Claude Code のセッション 16 本が稼働中・`dbr_pg` healthy。
- **頻度**: 利用ログの MCP 45 回中 9 回（`daemon_unavailable`。どれも 92〜95 秒）。常駐が居ない状態からの最初の 1 回は、記録がある限り毎回失敗している。

## 実測で分かったこと（詳細は `docs/effect-review-20261210.md`）
- 待ちの上限 `START_TIMEOUT` は 90 秒。今回の起動は 204 秒かかった（モデルの読み込みと import が他のセッションと CPU を取り合う）。
- 常駐を自動で起こす仕組みは「最初の呼び出しが起こす」だけで、ログオン時に起こすタスクは無い。`serve.log` の同期の記録は 1,552 時間中 1,175 時間が空白（2 時間超の空白 34 回・PC の休止も含む）。
- 空白の間は索引が更新されない。今回は 76.7 時間ぶんの 37 文書が未反映で、追いつく同期に 21 分かかった。

## やること
1. `features/serve/client.py`: `START_TIMEOUT` を 90 → 300 秒。理由のコメントとユニット（実測の 204 秒で起きる常駐を待ち切れる）。
2. `cli.py`: 新コマンド `dbr ensure [--port] [--quiet]`。居れば exit 0、居なければ `ensure_daemon` で起こして待ち、起きたら exit 0、待ち切れなければ exit 1。ユニット 3 本。
3. `scripts/register-serve-task.ps1`: タスク `kuroko-dbr-serve-keepalive` を登録（ログオン時＋10 分ごと・`wscript.exe`＋`run-hidden.vbs` 経由で `.venv` の python が `-m dbr.cli ensure --quiet` を実行）。登録後に動作の文字列とトリガーの本数を読み戻して検証する。
4. 実機の故障注入 3 型（下の R3〜R5）。
5. 測定の記録: `docs/effect-review-20261210.md`（数値・測り方・限界）と、再測定できるスクリプト `bench/effect-review/`（自作 24 問・セッション記録の集計・serve.log の空白）。
6. 文書: README・decisions **D-22**・RESUME・docs/log.md。

## 実装者が決めた仕様級判断（レビューの採点基準）
- J1: **タスクに `dbr serve` を直接置かず、`dbr ensure` を新設する**。`serve` は既に居ると exit 1 を返す（10 分ごとの実行が毎回失敗に見える）。タスクが直接起こした常駐は出力が `~/.dbr/serve.log` でなくタスク側のログへ流れ、運用ログが 2 か所に割れる。`ensure` は既存の `ensure_daemon` → `spawn_daemon`（切り離し・serve.log へ）をそのまま使う。
- J2: **起動待ちは 300 秒**（実測 204 秒の約 1.5 倍）。MCP・CLI・ensure で同じ定数を使う（経路ごとに分けない）。待ちが長くなる害（常駐が居ない時の最初の呼び出しが約 5 分黙る。締め切りは確認の前に見るので、最後の 1 巡ぶん＝待ち 0.5 秒＋確認の上限 2 秒の約 2.5 秒は 300 秒を超える。確認にかかる時間を 0.01〜2.00 秒で振った仮想時計では、起こしてから最長 302.28 秒だった（評価係の測定は 302.4 秒）。最初の確認 1 回（上限 2 秒）はその外）は、J3 の自動起動で「居ない時間」自体を減らして抑える。
- J3: **タスクはログオン時＋10 分ごと**。常駐は終了ログ無しで消えることがある（原因は未特定・RESUME）。ログオン時だけでは消えた後に戻らない。10 分は「消えてから次の確認までの最長」で、復旧まではそれに起動の時間（実測 2〜3 分）が足される（最長で約 12〜15 分）。居る時の 1 回は health の問い合わせ 1 回で終わる。`MultipleInstances IgnoreNew`・実行上限 10 分（起動待ち 300 秒より長い）。
- J4: **タスクは `.venv\Scripts\python.exe -m dbr.cli ensure --quiet` を直接呼ぶ**（`uv run` を挟まない）。常駐自身が `sys.executable -m dbr.cli serve` で起きるのと同じ解決で、PATH と依存の同期に左右されない。
- J5: **`--quiet` は「既に居る」時だけ黙る**。起こした時と失敗した時は必ず 1 行出す（10 分ごとのログを「起きた事」だけにする）。
- J6: **登録スクリプトは登録後に読み戻して検証してから成功を名乗る**（`-ErrorAction Stop`・`Actions.Execute` が wscript・引数に `ensure`・トリガー 2 本）。`.ps1` は ASCII だけで書く（powershell.exe 5.1 で開いても壊れない）。
- J8（実機で判明・2026-12-10 追記）: **タスクの優先度は 4（Normal）にする**。タスクの既定は 7（Below Normal）で、`ensure` が起こす常駐はそれを引き継ぐ。優先度 7 では、CPU 100% の下で wscript → cmd → python を作るだけで 4 分かかった（手で実行した `ensure` は 6.27 秒）。登録スクリプトの検証に「優先度が 4〜6」を足した。
- J9（実機で判明・2026-12-10 追記）: **「常駐が居る・入れ替わった」の判定は `/health` の pid で行う**（`serve.log` の `start pid=` 行は使わない）。start 行はモデル読み込みの進捗表示に上書きされて消えることがある（12-09 の 2 行が消えていた）。故障注入は `scripts/tests/fault-inject-keepalive.ps1` に残す（再実行できる形）。
- J7: **K の実際の質問文はリポに書かない**（リポは private だが外部ホスティング）。記録するのは件数・割合・応答時間と、くろこが作った 24 問（正解は所在だけ）。

## 受入基準
- R1（ユニット）: `ensure_daemon` を既定の待ちで呼び、仮想時計の 204 秒目に probe が ok を返す → True。`START_TIMEOUT` を 90 に戻すとこのテストだけが FAIL する（故障注入）。
- R2（ユニット）: `dbr ensure` — 居る → exit 0（`--quiet` なら出力なし・`ensure_daemon` を呼ばない）／居ない＋起こせた → exit 0 と 1 行／起こせない → exit 1 と serve.log の案内。
- R3（実機・正常停止）: `dbr serve --stop` → `Start-ScheduledTask` → 300 秒以内に `/health` が ok・タスクの `LastTaskResult` が 0・`/health` の pid が停止前と違う・タスク終了後も常駐が生きている（`fault-inject-keepalive.ps1 -Mode stop` が PASS）。
- R4（実機・強制終了）: 常駐の python を `Stop-Process -Force` → `Start-ScheduledTask` → R3 と同じ（`-Mode kill` が PASS）。
- R5（実機・居る時）: 常駐が居る状態で `Start-ScheduledTask` → `/health` の pid が変わらない・`LastTaskResult` が 0（`-Mode up` が PASS）。
  - R3〜R5 の判定は当初「`serve.log` の `start pid=` 行」だったが、J9 の理由で `/health` の pid に改めた（2026-12-10）。
- R6: タスクの `Actions.Execute` が `wscript.exe`（窓を出さない形）。トリガーはログオン時と 10 分ごとの 2 本。優先度は 4〜6（J8）。
- R7: `bench/effect-review/` の 3 本が exit 0 で走る。`docs/effect-review-20261210.md` の数値は、スクリプトの出力から写したものと一致する。
- R8: ゲート通過（`bash scripts/gate.sh`）。既存のテストは変えない（追加のみ）。

## 非スコープ
- 常駐が終了ログ無しで消える原因の特定（今回は「消えても 10 分で戻る」で抑える）。
- 起動が 204 秒かかる原因の短縮（import とモデル読み込みの軽量化）。
- 長い空白の後の同期が重い件（今回 21 分）と、同期直後の応答の遅さ（RESUME の R3）。
- 検索の質の改善（memory の文書が外れやすい・言い換えに弱い）。今回は測って記録するだけ。
- ask を使う経路と INDEX.md を読む経路の対照実験（K の判断待ち）。
- Docker Desktop が起動しない時の復旧（2026-12-10 の再起動後に実際に起きた。常駐は居るが DB に届かない。D-21 の自動復旧は Docker 自体が動いていないと何もできない）。
- `serve.log` の行が進捗表示に上書きされて消える件の修正（今回は判定に使わないことで避けた）。
- usage.jsonl に残った今回の測定ぶん（`client: cli`・2026-12-09T20:22〜20:56 UTC の 50 行）の除去。
