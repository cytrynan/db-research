---
type: Decision Record
description: 本リポで決まったことの台帳（新しい順・1決定=1行）。経緯は各 ideas/ メモと会話ログ、判断の根拠は「理由」列
generated: { by: kuroko/claude-fable-5-1, at: 2026-10-13T11:10:00+09:00 }
# verified は D-17〜D-20 の追記で内容が実質変わったため外した（2026-10-13）。K 確認後に付け直す
status: stable
---

# 決定台帳

> 決定は追記のみ。覆したときは行を消さず **status: 撤回** にして、新しい行を上に足す。

## 2026-09-29（キックオフ）

| # | 決定 | 理由 | 状態 |
|---|---|---|---|
| D-22 | **常駐は Windows のタスク `kuroko-dbr-serve-keepalive` が保つ**（ログオン時＋10 分ごとに `dbr ensure --quiet`。居れば何もしない・居なければ起こす。`wscript.exe`＋`run-hidden.vbs` 経由・優先度 4・登録と検証は `scripts/register-serve-task.ps1`）。**起動待ち `START_TIMEOUT` は 90 → 300 秒**（MCP・CLI・ensure 共通） | K 指示 2026-12-10「入れて記録する」。実測（[effect-review-20261210.md](effect-review-20261210.md)）: 実利用 40 回中 13 回が失敗し、うち 7 回が起動待ちの超過。起動は 204 秒かかり 90 秒では待ち切れない。同期の記録は 1552 時間中 1175 時間が空白。タスクの既定の優先度 7 は常駐に引き継がれ、CPU 100% の下でプロセスの生成だけに 4 分かかったので 4 にした。故障注入 3 型（居る・正常停止・強制終了）は `scripts/tests/fault-inject-keepalive.ps1` で PASS | 有効 |
| D-21 | **DB に届かない時は常駐が自動復旧する**（`docker inspect` → running/paused は restart/unpause・exit≠0 は start・**exit 0＝手で止めた時は触らない**。成功判定は `SELECT 1`・10 分に 1 回・`--no-auto-recover` で無効）。打つのは inspect/restart/unpause/start の 4 つだけ・コンテナ名は定数 | K 指示 2026-10-13「自動復旧も進めて」。D-20 の検知だけでは次に人が座るまで直らない（10-08〜13 は 3 日）。`restart: unless-stopped` は exit しか救わず、「稼働中なのに応答しない」型（実測の故障型）には常駐側から打つしかない。手動停止を起こさないのは K の意思（メンテ・退避）を上書きしないため。Docker 自体の停止は対象外（`docker-desktop-recover` スキル） | 有効 |
| D-20 | **利用ログ `~/.dbr/usage.jsonl` に質問文と上位ヒットを書く**（1 要求 1 行・呼び出し元 mcp/cli/cli-local・型・応答時間・結果。断片本文は書かない。集計 `dbr usage`）。**DB に届かない状態は `~/.dbr/DB-UNREACHABLE.flag` で外に出す**（同期の DB 接続失敗 2 回連続 or ask の接続失敗で書き、同期成功で消す。SessionStart フックが拾う）。`dbr_pg` は `restart: unless-stopped` | K 指示 2026-10-13「改善に使用するためにログをしっかり取る」。実測: 7 日間の MCP 呼び出し 11 回のうち ask 成功 2 回・10-11 以降は全部 `ConnectionTimeout`、DB は 10-08 から応答せず 10-13 まで誰も気づかず（serve.log は経路名だけで、使われ方も失敗も読めなかった）。ログの置き場は正本 `references/` と同じローカル境界（リポ外・restic 対象外）。自動復旧は故障注入で検証してから置く規範に従い別単位 | 有効 |
| D-19 | **同期は `dbr sync` に一本化する**（bundle → 正本フォルダの台帳 `bundle_roots()`・取り込み → 正本から消えた文書の削除（prune）→ 埋め込み plain/ctx → 変更があった bundle、または要約が陳腐化している bundle だけ fact と summary を作り直す）。常駐が起動直後と 30 分ごとに実行する | 2026-10-05 時点で最終取り込みが 09-29 のまま 26 ファイルが古かった（鮮度の仕組みが無かった）。実測（2026-10-06）: 7 bundle 初回 450 秒（埋め込み 2,042 断片×2）、無変更の再実行 2.3 秒。「変更なしなら作り直さない」だけだと途中で落ちた回の fact/summary が古いまま残るので、要約の陳腐化（`stale_summaries`）でも作り直す（実装係の指摘） | 有効 |
| D-18 | **埋め込みモデルを持つ常駐プロセス（`dbr serve`・127.0.0.1 固定・既定 47821）を置き、`dbr ask` と MCP はそこへ問い合わせる**。居なければ自動で起こす。`--no-daemon` / `DBR_NO_DAEMON=1` で単発。**HF Hub への問い合わせは既定で切る**（`HF_HUB_OFFLINE=1`・`DBR_HF_ONLINE=1` で解除） | 2026-10-05 実測: `ask` 1 回 25〜29 秒のうちモデル読み込みが約 20 秒・Hub 確認が約 7 秒。常駐後（2026-10-06・K の PC・5 回連続）: count 0.87〜1.08 秒→軽量化後 0.46〜0.51 秒 / find 0.94〜1.03→0.56〜0.58 / asof 1.02〜1.11→0.59〜0.62 / overview 1.05〜1.25→0.67〜0.71（うち CLI 起動が約 0.9 秒）。初回の自動起動込み 24.5 秒。D-13「ローカルのみ」を通信面でも守る。受入検証（2026-10-06）の回収で CLI 起動を軽量化し count は 0.46〜0.51 秒 × 5（温まった状態）。同期直後の数回は 2 秒台で原因未特定＝基準の扱いは K 判断（RESUME 3） | 有効 |
| D-17 | **語彙に当たらない質問は ① 探し物として検索する（`ask` 層のフォールバック）**。判定器 `classify` は `unknown` を返し続け、回答に「探し物として検索（推定）」と `kind_fallback: true` を明示する。PRD F2 の「不明として止まる」を置き換える | K 指示 2026-10-06（実用化の 4 点）。2026-10-05 実測で語彙外の探し物 2 問が 2 問とも exit 2 で止まり、PRD の例文「Codex の起動で PATH の罠は何だった？」も通らなかった。20 問の型判定は不変（判定器を変えないため） | 有効 |
| D-16 | **質問の語から対象 bundle を推定し、① と ④ の証拠を boost（推定 bundle の文書スコアを (1+w)=2 倍・w=1.0）で優先する**（`ask` と overview の既定。filter は同点だが、推定が外れた時に他 bundle が残らないので採らない。bundle 名の明示は推定より優先） | v10: ① 0.90/0.861 → **1.00/0.883**（Q08 9→3 位）、④ の期待文書 Q19 1/4→2/4・Q20 0/1→1/1。語彙は閉じたリスト（固有名詞・両義語は入れない）。技術語→dev・方針語→memory の枝は bench に質問が無く未測定＝**暫定**（2026-09-30）。**2026-10-03 受入検証で追記**: 数値は in-sample（語彙は bench の質問を見ながら作った。Q08 の 9→3 位は「家に」1 語に依存）。w=1.0 は測った格子 {0.5, 1.0, 2.0} の中での最小。boost 1.0 でも上位 5 は推定 bundle だけになったので、推定が外れた時の被害は未測定。部分一致の誤推定あり（「専門家の」→ references 等）。詳細は bench-results v10「受入検証」節 | 有効（暫定） |
| D-15 | **④ 全体の回答層にローカル LLM（`Qwen/Qwen2.5-1.5B-Instruct`・CPU・貪欲デコード）を配線し、`--llm` 指定時だけ使う（既定は抽出型のまま）**。LLM に渡すのは要約階層から取った証拠だけ（断片本文は渡さない）。回答の根拠外の言及（ファイル名・数値）を機械検出し、2 回生成の一致を記録する | v9〜v9c で 6 回答とも根拠外 0（検出器改訂後も）・2 回一致・37〜198 秒。ただし判断の質は低く（Q20 は bundle と文書を混同）、証拠の上位 5 文書が dev/ に寄る＝**④ の弱点は証拠の切り方**。**K 採点（2026-09-30）: 抽出型 Q19 5・Q20 5／LLM Q19 4・Q20 3＝抽出型で足りる。LLM 層は配線を残して保留**。次は証拠の bundle 絞り込み。外部 API は不使用（D-13 と同じ境界・2026-09-30） | 有効（K 採点済み） |
| D-14 | **① 探し物の既定＝embed_ctx（文脈付き埋め込み単体）＋文書集約 rrf_top3**（`ask` の既定。recall@5 0.90 / MRR 0.861・v8）。並べ直し（cross-encoder）は既定にしない。`embed_ctx_rerank` は rerank_top 既定 20 で残し、別の並べ直し器の比較に使う | 集約 rrf_top3 は損なしで MRR +0.054（Q09 2→1・Q08 14→9）。並べ直し（rrf_top3）は rerank_top 20〜50 で recall@5 1.00 を出すが Q08 の 1 問で稼ぎ、Q02 を 2〜4 位・Q06 を 3〜7 位（10 のときだけ 1 位）に下げ、MRR はどの窓幅でも 0.811 以下＝mmarco-mMiniLMv2 は日本語の言い換えで e5 より弱い。`ask` の既定は bench と同じ 500 断片で集約する（受入検証 R4(a) で修正）。N=10 の 1 問差なので**暫定**（`docs/bench-results.md` v8・2026-09-29） | 有効（暫定） |
| D-13 | **埋め込みはまずローカルモデルだけで始める**（sentence-transformers・CPU・`intfloat/multilingual-e5-small` 384次元）。外部 API はローカルで測定の土台ができてから比較対象として足す | 数値の再現性を先に固める。個人データ（references）もローカルなら D-5 の範囲で取り込める（K承認 2026-09-29） | 有効 |
| D-12 | **素の OKF v0.2 とくろこ拡張（description 必須・type 閉じた語彙・metadata ネスト・valid 独自キー）の両方を取り込み、検索品質と正答率で比較して良い方を採用する** | くろこの記録法は OKF の改良版。どちらが検索に効くかは測らないと分からない。差があれば recording.md へ還流 | 有効 |
| D-11 | **検索品質を最優先 KPI にする**。方式5段（埋め込み／全文／ハイブリッド／＋文脈付与／＋リランキング）を recall@5・recall@20・MRR で比較 | RAG の答えの質はほぼ検索の質で決まる（K指示） | 有効 |
| D-10 | **有効期間を OKF とは別に持たせる**。記録側は独自キー `valid: { from, to }`、DB 側は有効時間（`valid_from`/`valid_to`）＋記録時間（`recorded_at`）の2本（バイテンポラル）。旧事実は消さず `valid_to` を閉じる | OKF の `generated.at`/`verified.at` は記録時間のみで、「その時点ではどうだったか」に答えられない。OKF は未知キーを拒否しないので規約内 | 有効 |
| D-9 | **OKF フォルダが正本、DB は捨てて作り直せる派生の索引**。フロントマターは `jsonb` 丸ごと保存＋よく使うキーだけ列化 | OKF の設計思想（`cat` で読める・git で差分）を壊さない。スキーマを何度変えても安全 | 有効 |
| D-8 | 研究の題材データは、まず個人データを含まない OKF 群 `C:\Users\meer0\.agents\knowledge\` から始める | 実物の OKF データで、外部への持ち出し制約に触れない | 有効 |
| D-7 | **研究テーマ＝「質問の型（探し物／数える／時点／全体）で振り分ける検索基盤」を PostgreSQL 上に作る**。RAG 単体の研究ではない | RAG は上位N件を拾う構造のため、数える・時点・全体の質問に構造的に答えられない（動画「RAGのその先」。数値は Anthropic の Contextual Retrieval 記事で裏取り済み） | 有効 |
| D-6 | 最初の一歩は **K が実際に出しそうな質問を20問集めて4型に振り分ける** | 力を入れる型をデータで決める（思い込みで「探し物」に偏らせない） | 有効 |
| D-5 | **K の個人データは手元の PostgreSQL（Docker）のみ。Supabase を含む外部ホスティングには一切載せない** | `~/.claude/CLAUDE.md` §0 の境界と同じ | 有効 |
| D-4 | **Supabase は「将来、会社で使えたらいい」程度の参考枠。研究の制約にしない**。機能差が無いときだけ Supabase 対応の拡張・設定を優先 | 個人データを載せない以上、互換性を強制する理由が無い。会社向け転用の可能性だけ残す | 有効 |
| D-4a | ~~研究中も「Supabase で動く範囲」に限る（バージョン・拡張・設定値）~~ | D-4/D-5 により不要になった | **撤回**（同日） |
| D-3 | スキーマ変更は SQL マイグレーションファイルで管理（管理画面で直接いじらない） | どの PostgreSQL でも同じ DB を作り直せる。移行時は同じファイルを流すだけ | 有効 |
| D-2 | 技術スタック＝Python 3.12＋uv／ruff／mypy strict／pytest。DB＝PostgreSQL＋pgvector（Docker） | テンプレ標準の Python スタック。DB は D-5 の帰結 | 有効 |
| D-1 | リポは `claude-code-template` から作成、`cytrynan/db-research`（private）。名前は `db-research` のまま | `~/.claude/CLAUDE.md` §6 の既定。実用が視野に入っても「研究」の名で意味が通る | 有効 |

## 未決（次に決めること）
- 外部埋め込み API を比較対象に足す時期と、その際 `references/` 本文を送ってよいか（ローカルのみで先行＝D-13）
- 質問20問の収集（D-6）
- Attested Computation（OKF v0.2）を「数値の定義を1枚」として採用するか（再検討条件に該当）
- 全文検索の方式（PostgreSQL 標準の `tsvector` か、拡張か）＝日本語の分かち書きをどうするか

## 参照
- 方向づけメモ: [ideas/20260929-research-direction.md](ideas/20260929-research-direction.md)
- 一次資料: Anthropic「Introducing Contextual Retrieval」 https://www.anthropic.com/news/contextual-retrieval
- 二次資料: 海外Yパパラジオ「RAGのその先」（2026-09-02）
- Supabase 公式（制約の確認に使用）: roles-superuser / custom-postgres-extensions / free-project-pausing / pricing / migrating-to-supabase/postgres
