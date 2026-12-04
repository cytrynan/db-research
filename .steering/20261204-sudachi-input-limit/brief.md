# brief: 長い断片で同期が SudachiError で止まる件の修正（sudachi-input-limit）

> 段: **T1**（スキーマ変更なし・課金なし・外部ユーザーなし・外部 API なし）。識別子契約: 不要。
> 発端: 2026-12-01 から Docker Desktop が止まって同期できず `DB-UNREACHABLE.flag` が立った。2026-12-04 に別セッションが Docker Desktop を起こして DB 接続は戻ったが、同期が SudachiError で止まり続け、フラグが消えなかった（起動元セッションからの依頼）。

## バグの記録
- **再現手順**: 正本 `C:\Users\meer0\.agents\knowledge\dev\agent-orchestration.md` がある状態で `uv run dbr sync`（または常駐の定期同期）。
- **期待**: 7 bundle の同期が最後まで通り、同期成功で `~/.dbr/DB-UNREACHABLE.flag` が消える。
- **実際**: references の直後（dev の取り込み中）に例外で止まる。後続の dev・memory・stock・tax・scout・experiments は更新されず、フラグも残る（`/health` は `db_unreachable: true`）。
- **ログ原文**（`~/.dbr/serve.log`）:
  ```
  2026-12-04T04:54:24+00:00 sync references: 追加 0 / 更新 6 / 削除 0 / 変更なし 15 / 除外 1 / 失敗 0 / 埋め込み plain 154 ctx 154 / 要約の再構築 changed / 49.6s
  2026-12-04T04:54:27+00:00 sync error SudachiError: "Error during tokenization": Input is too long, it can't be more than 49149 bytes, was 62215
  2026-12-04T14:14:58+00:00 sync error SudachiError: "Error during tokenization": Input is too long, it can't be more than 49149 bytes, was 62215
  ```
- **環境**: Windows 11・sudachipy 0.7.0・sudachidict-core 20260723.1・Python 3.12（uv）・`dbr_pg` healthy。
- **頻度**: 毎回（常駐の起動直後と 30 分ごとの同期のすべて）。

## 特定した原因（実測）
- 7 bundle の全断片について、取り込みと同じ関数（`iter_markdown` → `parse` → `split` → `context_for`）で Sudachi に渡す文字列（`見出し\n文脈\n本文` の NFKC 後）のバイト数を測った。上限超えは **1 件だけ: dev `agent-orchestration.md` の断片 #52 ＝ 62,215 バイト（128 行・空行 0）**。ログの `was 62215` と一致。
- 断片化（`chunker.split`）は「文字数/2 のトークン近似で 800 を超えたら空行で分ける」ので、空行の無い節は 1 断片のまま残る。20 KB 超の断片は他に 11 件（最大 43,980 バイト・dev `customer-support-handover-records-sources.md`）＝上限に近いものがほかにもある。
- Sudachi の上限は 2 段あった（合成文字列で実測）: ①元の入力 49,149 バイト（49,149 は通り 49,150 で落ちる。かな 16,383 字＝49,149 は通り 16,384 字＝49,152 で落ちる） ②内部の書き換え（小文字化など）の後 65,535 バイト（'İ' × 24,574＝49,148 バイトが "can't be more than 65535 bytes, was 65536" で落ちる）。

## やったこと
- `shared/text.tokenize` で、NFKC 後の文を `split_for_tokenizer` で 49,149 バイト以下の片に分けてから片ごとに分かち書きし、語をつなぐ。切る位置は窓の中の最後の空行 → 最後の改行 → 文字の境界（継続バイトを戻る）。区切りは前の片に残し `"".join(片) == 元の文`。
- 上限以下の入力は 1 片のまま＝既存の索引・検索語は変わらない（`reindex` 不要）。
- ②に当たった片だけ、半分の上限で分け直して再試行する（例外名 `SudachiError` と文言 "Input is too long" で判定。sudachipy は `_tokenizer` の中でだけ import する既存方針に合わせた）。

## 実装者が決めた仕様級判断
- J1: **切り捨てでなく分割**。末尾を捨てると 62 KB の断片の後半 13 KB が全文検索から消える。
- J2: 断片化（chunker）は変えない。断片の境界が変わると埋め込み・fact・summary の作り直しになり、測定値（bench v10〜v11）の前提が変わるため。長すぎる断片の問題は別単位（下の「残り」）。
- J3: 判定は Sudachi に実際に渡す文字列（NFKC 後）のバイト数で行う。

## 振り返り（2026-12-04・kuroko/claude-opus-5-5）
- **検証**: `text` のテスト 16 passed（既存 5＋新規 11）。ゲート `bash scripts/gate.sh` 306 passed・cov 92.26%・GATE OK。
- **故障注入**: ①分けない → spy のテスト（Sudachi に渡る入力が毎回上限以下）だけが FAIL ②文字の境界に戻らない → 多バイトの 2 本が FAIL ③再試行なし → 書き換えのテストが FAIL ④空行・改行を優先しない → 優先のテストが FAIL ⑤＝①＋③（修正前と同じ）→ 実障害と同じ `SudachiError … was 64921` で 3 本 FAIL。復元後 16 passed。
- **実データ**: 修正前の常駐（pid 49888）の `/health` は `db_unreachable: true`・14:14:57 UTC の同期も同じ SudachiError。常駐を止めて修正後のコードで起こし直す（pid 68696）と、起動直後の同期が 7 bundle 通って `sync ok 272.8s`（dev 追加 3・更新 17・失敗 0）、フラグが自動で消えた。続けて手で `uv run dbr sync`（常駐経由）→ exit 0・`sync ok 9.3s`。MCP `health` は `db_unreachable: false`・`last_sync.error: null`。断片 #52 は DB に入り、先頭行の語 79/79・末尾行の語 36/36 が lexemes にある（後半を捨てていない）。
- **止まった点 1**: 故障注入①（分けない）で新テストが 1 本も落ちなかった。書き換え用の「半分に分け直す」再試行が上限超えの例外も拾って肩代わりしたため。主経路の分割を守るテストが無かったので、Sudachi に渡るバイト数を spy で直接見るテストを足した。**保険の経路があると、主経路を外してもテストが通る**。主経路は結果でなく入力の側で見る。
- **止まった点 2**: `dbr serve --stop` の直後に `ensure_daemon()` で起こすと、13 秒で False（子が exit 6 以外で終了・serve.log に start 行なし）。1 分後に同じ呼び出しで起きた（観測 1 回・原因は未切り分け。旧常駐の終了待ちと重なった可能性）。

## 残り（この単位の外）
- 長い断片はそのまま残る。埋め込みモデル（e5-small）は先頭 512 トークンしか読まないので、62 KB の断片の大半は埋め込みに載っていない。空行の無い節を行単位でも分ける chunker の改修は、断片の境界が変わり bench の再測定が要るので別単位。
- 1 文書の例外で同期全体が止まる（取り込みが文書ごとに捕まえるのは `FrontmatterError` だけ）。文書単位で失敗に数えて先へ進む形にするかは別単位。
- 同期が DB 以外の理由で失敗し続けても、前の DB 停止で立ったフラグは同期が成功するまで残り、文言は「DB に接続できません」のまま（今回 12-04 の状態）。
