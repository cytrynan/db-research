"""~/.dbr/serve.log から「同期が止まっていた時間」を数える.

目的: 常駐（dbr serve）は 30 分ごとに同期を記録する。記録の空白は「常駐が居なかった」か
「PC が休止していた」時間で、どちらの間も索引は更新されない（2026-12-10 の効果の実測）。
自動起動（D-22）を入れた後に同じスクリプトで測り直し、空白が減ったかを比べる。

使い方:
    uv run python bench/effect-review/serve_log_gaps.py [serve.log のパス] [--since D] [--until D]

- `--since` / `--until`: 同期の時刻（UTC・ISO 形式の前方一致で比べる）の下限と上限（上限は含まない）。
  2026-12-10 の報告の数値は `--until 2026-12-09T21:16` で再現する。

- 空白＝連続する同期の記録（ok / error）の間が 2 時間を超えた区間。同期間隔 30 分の 4 倍で、
  1〜2 回の取りこぼしを空白に数えないための値。
- 常駐の停止と PC の休止はこのログからは区別できない。
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from datetime import datetime
from itertools import pairwise
from pathlib import Path

SYNC_LINE = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\+00:00 sync (ok|error)(?: (\w+))?"
)
GAP_HOURS = 2.0


def read_syncs(
    path: Path, since: str | None, until: str | None = None
) -> list[tuple[datetime, str, str]]:
    """同期の記録を (時刻, ok|error, 例外名) で返す。tqdm の出力などの非 UTF-8 行は読み飛ばす."""
    out: list[tuple[datetime, str, str]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = SYNC_LINE.match(line)
            if (
                m
                and (since is None or m.group(1) >= since)
                and (until is None or m.group(1) < until)
            ):
                out.append(
                    (datetime.fromisoformat(m.group(1)), m.group(2), m.group(3) or "")
                )
    return out


def main(argv: list[str]) -> int:
    bounds: dict[str, str | None] = {"--since": None, "--until": None}
    for name in bounds:
        if name in argv:
            i = argv.index(name)
            bounds[name] = argv[i + 1]
            argv = argv[:i] + argv[i + 2 :]
    path = Path(argv[0]) if argv else Path.home() / ".dbr" / "serve.log"
    syncs = read_syncs(path, bounds["--since"], bounds["--until"])
    if len(syncs) < 2:
        sys.stderr.write("同期の記録が 2 件未満です\n")
        return 1
    span_h = (syncs[-1][0] - syncs[0][0]).total_seconds() / 3600
    gaps = [
        (a[0], b[0], (b[0] - a[0]).total_seconds() / 3600)
        for a, b in pairwise(syncs)
        if (b[0] - a[0]).total_seconds() > GAP_HOURS * 3600
    ]
    gap_h = sum(g[2] for g in gaps)
    errors = Counter(kind for _, status, kind in syncs if status == "error")
    w = sys.stdout.write
    w(
        f"期間: {syncs[0][0].isoformat()} 〜 {syncs[-1][0].isoformat()} UTC（{span_h:.0f} 時間）\n"
    )
    w(
        f"同期: ok {sum(1 for s in syncs if s[1] == 'ok')} / error {sum(errors.values())} {dict(errors)}\n"
    )
    w(
        f"空白（{GAP_HOURS:.0f} 時間超）: {len(gaps)} 回・計 {gap_h:.0f} 時間・期間の {gap_h / span_h * 100:.0f}%\n"
    )
    for start, end, hours in sorted(gaps, key=lambda g: -g[2])[:6]:
        w(f"  {hours:6.1f} 時間  {start.isoformat()} → {end.isoformat()}\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main(sys.argv[1:]))
