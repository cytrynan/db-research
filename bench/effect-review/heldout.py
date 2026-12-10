"""自作 24 問（直球 12・言い換え 12）で `dbr ask --kind find` の当たり順位を測る.

目的: リポの bench（docs/questions.md の 10 問）は語彙を質問に合わせて作った in-sample なので、
語彙を見ずに作った質問で「実際に使うとどれだけ当たるか」を別に測る（2026-12-10 の効果の実測）。

使い方（リポ直下で）:
    uv run python bench/effect-review/heldout.py bench/results/<日付>-heldout.json

- 既定の計算経路（常駐・embed_ctx・rrf_top3・boost）をそのまま通す。型だけ find に固定する。
- 正解は「どの文書か」だけ（値は書かない）。末尾が `/` の正解はそのフォルダ配下のどれでも当たり。
- 質問はくろこが索引（MEMORY.md・INDEX.md）の説明文を見て作った。正解も 1〜2 ファイルに決め打ち
  なので、別の文書で答えられる質問も「外れ」に数える（厳しめ）。
- 利用ログ ~/.dbr/usage.jsonl に client=cli として 24 行残る（`dbr usage` の集計に混ざる）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

QUESTIONS: list[tuple[str, str, list[str]]] = [
    (
        "D1",
        "TTSエンジンはどれに決めた？",
        [
            "memory/tts-engine-aivisspeech.md",
            "dev/tts-selection.md",
            "experiments/tts-selection/",
        ],
    ),
    ("D2", "Claudeのアカウントを切り替える手順", ["memory/claude-account-switch.md"]),
    ("D3", "クラウドバックアップの方針", ["memory/cloud-backup-restic.md"]),
    ("D4", "バイトの給料を集計するツールはどこ", ["memory/baito-wage-tool.md"]),
    ("D5", "PowerShellの罠の一覧", ["dev/windows-powershell.md"]),
    ("D6", "Web調査の手順と報告書式", ["dev/web-research.md"]),
    (
        "D7",
        "楽天の商品検索MCPが403を返す時の対処",
        ["dev/rakuten-mcp.md", "memory/rakuten-mcp-installed.md"],
    ),
    (
        "D8",
        "モデルの割り振りを決める道具の使い方",
        ["dev/model-router.md", "memory/model-router-tool.md"],
    ),
    ("D9", "コーヒーの抽出の記録", ["references/coffee.md"]),
    ("D10", "年収の壁の制度の説明", ["tax/nenshu-kabe-seido.md"]),
    ("D11", "所有デバイスの一覧", ["references/devices.md"]),
    ("D12", "外部技術の探索クエリの台帳", ["scout/queries.md"]),
    (
        "P1",
        "音声読み上げに使うソフトは結局どれになった",
        [
            "memory/tts-engine-aivisspeech.md",
            "dev/tts-selection.md",
            "experiments/tts-selection/",
        ],
    ),
    (
        "P2",
        "使用量の上限に当たった時に別の契約へ移る方法",
        ["memory/claude-account-switch.md"],
    ),
    (
        "P3",
        "PCが壊れた時にデータを戻せる仕組みはある？",
        ["memory/cloud-backup-restic.md"],
    ),
    ("P4", "深夜に何時間働いたか計算したい", ["memory/baito-wage-tool.md"]),
    ("P5", "Kに渡すコマンドがそのまま動かない原因", ["dev/windows-powershell.md"]),
    ("P6", "ネットで調べ物をする時は何語で調べる決まり？", ["dev/web-research.md"]),
    (
        "P7",
        "定期的に動かすジョブで黒い画面が一瞬出るのを消したい",
        ["dev/scheduled-automation.md"],
    ),
    (
        "P8",
        "大学の宿題を代わりに出してしまっていいか",
        ["memory/feedback-aogaku-no-submit.md"],
    ),
    (
        "P9",
        "外に公開してはいけない手元だけのリポジトリはどれ",
        ["memory/local-only-git-repos.md"],
    ),
    ("P10", "最近ネットで買った物の一覧", ["references/purchases.md"]),
    ("P11", "答えをすぐ教えずヒントから出す教え方の決まり", ["references/learning.md"]),
    (
        "P12",
        "記憶に嘘が混ざると禁止ルールが破られるかを測った結果",
        ["experiments/memsyco-k/", "memory/norm-enforcement-by-mechanism.md"],
    ),
]


def rank_of(docs: list[str], expected: list[str]) -> int | None:
    """正解のどれかが最初に出る順位（1 始まり）。上位に無ければ None."""
    for i, doc in enumerate(docs, start=1):
        if any(doc == e or (e.endswith("/") and doc.startswith(e)) for e in expected):
            return i
    return None


def summarize(rows: list[dict[str, object]]) -> dict[str, object]:
    """1 位・上位 3・上位 5 に入った問数と MRR（外れは 0 として平均）."""
    ranks = [r["rank"] for r in rows]
    hit = {k: sum(1 for x in ranks if isinstance(x, int) and x <= k) for k in (1, 3, 5)}
    mrr = sum(1 / x for x in ranks if isinstance(x, int)) / len(rows) if rows else 0.0
    return {
        "n": len(rows),
        "hit@1": hit[1],
        "hit@3": hit[3],
        "hit@5": hit[5],
        "mrr": round(mrr, 3),
    }


def main(out_path: str) -> int:
    repo = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    rows: list[dict[str, object]] = []
    for qid, question, expected in QUESTIONS:
        started = time.monotonic()
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "dbr.cli",
                "ask",
                question,
                "--json",
                "--kind",
                "find",
            ],
            capture_output=True,
            cwd=repo,
            env=env,
            check=False,
        )
        wall = round(time.monotonic() - started, 2)
        if proc.returncode != 0:
            sys.stderr.write(f"{qid} ask が失敗: exit {proc.returncode}\n")
            return 1
        docs = [
            h["doc"] for h in json.loads(proc.stdout.decode("utf-8")).get("hits", [])
        ]
        rank = rank_of(docs, expected)
        rows.append(
            {
                "id": qid,
                "question": question,
                "rank": rank,
                "docs": docs,
                "wall_s": wall,
            }
        )
        sys.stdout.write(f"{qid} rank={rank} {wall}s {docs[:3]}\n")
    result = {
        "all": summarize(rows),
        "direct": summarize([r for r in rows if str(r["id"]).startswith("D")]),
        "paraphrase": summarize([r for r in rows if str(r["id"]).startswith("P")]),
        "rows": rows,
    }
    Path(out_path).write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for name in ("all", "direct", "paraphrase"):
        sys.stdout.write(f"{name}: {result[name]}\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if len(sys.argv) != 2:
        sys.stderr.write("usage: heldout.py <out.json>\n")
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
