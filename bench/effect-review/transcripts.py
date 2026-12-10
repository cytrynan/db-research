"""Claude Code のセッション記録から、MCP `dbr` の `ask` が実際にどう使われたかを数える.

目的: 利用ログ（~/.dbr/usage.jsonl）は「呼ばれた回数と結果」までしか分からない。検索の効果は
「返ったヒットがその後に開かれたか」で決まるので、セッション記録（~/.claude/projects 配下の
*.jsonl）から呼び出しの前後を読む（2026-12-10 の効果の実測）。

使い方（リポ直下で。対象ファイルの絞り込みもこのスクリプトが行う。全ファイルを 1 回走査するので数分かかる）:
    uv run python bench/effect-review/transcripts.py ~ --since 2026-10-07 --until 2026-12-09T21:16 \
        --exclude-session <このスクリプトを動かしているセッションの id>

- `--since` / `--until`: 呼び出しの時刻（UTC・ISO 形式の前方一致で比べる）の下限と上限（上限は含まない）。
- `--exclude-session`: パスにこの文字列を含む記録を読まない（測定そのものの呼び出しを数えないため）。

数え方:
- 呼び出しは tool_use の id で重複を除く（セッションの fork や再開で同じ行が複数のファイルに入る）。
- このリポ（db-research）を cwd にしたセッションの呼び出しは「開発中の試験」として除く。
- 成功した探し物（ヒットあり）を 3 つに分ける。判定の範囲は同じターン（利用者の発言から次の発言まで）。
    A: 結果が返った後に、ヒットした文書（上位 5 件）を Read / Grep / Edit / シェルで開いた
    B: 結果が返る前から同じ文書を開いていた（同じターンの中で ask より前、または ask と同時。
       ask が無くても行き先は同じだった）
    D: どちらでもない（記録を開かなかった。ask は見出しだけを返すので中身は使われていない）
  A はシェルのコマンド文字列にパスが出ただけでも数えるので、上限寄りの値になる。
- 採用率の分母は「references の記録を Read したセッション」。相談以外の理由で読んだものも含む。
- 質問文は出力しない（K の実際の質問をリポや記録に写さないため）。出すのは件数だけ。
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ASK = "mcp__dbr__ask"
OPEN_TOOLS = {"Read", "Grep", "Edit", "Bash", "PowerShell", "Glob"}
WHOLE_PATH_TOOLS = {"Read", "Edit"}  # 入力の file_path がファイル 1 つを指す道具
WHOLE = "\x00"  # 「この対象はパス全体」の印（パスには現れない文字）
SELF_REPO = "db-research"
# 記録の置き場（references・memory・知見の 5 bundle）。失敗の後に別の手段で記録を開けたかの判定に使う
RECORD_PATH = re.compile(
    r"/(\.claude/references|memory|knowledge/(dev|stock|tax|scout|experiments)|\.claude/(dev|stock|tax|scout|experiments))/"
)
# 絞り込み用（バイト列のまま当てる。JSON の中の Windows パスは `\\` と 2 文字で入っている）
ASK_BYTES = b'"name":"mcp__dbr__ask"'
REF_READ_BYTES = re.compile(
    rb'"file_path":"[^"]*\.claude(?:\\\\|/)references(?:\\\\|/)'
)


def norm(text: str) -> str:
    return text.replace("\\\\", "/").replace("\\", "/").lower()


def find_transcripts(home: Path, exclude: str | None) -> tuple[list[Path], list[Path]]:
    """(ask を呼んだ記録, references を Read した記録) を、全記録の 1 回の走査で選ぶ.

    なぜ自前で絞るか: 以前は ripgrep で作った一覧ファイルを引数に取っていたが、その正規表現が
    手順に残らず、同じ集計をやり直せなかった（2026-12-10 の受入検証の指摘）。
    """
    asked: list[Path] = []
    ref_read: list[Path] = []
    for path in sorted((home / ".claude" / "projects").rglob("*.jsonl")):
        if exclude and exclude in str(path):
            continue
        has_ask = has_ref = False
        try:
            with path.open("rb") as fh:
                for line in fh:
                    has_ask = has_ask or ASK_BYTES in line
                    has_ref = has_ref or REF_READ_BYTES.search(line) is not None
                    if has_ask and has_ref:
                        break
        except OSError:
            continue
        if has_ask:
            asked.append(path)
        if has_ref:
            ref_read.append(path)
    return asked, ref_read


def blocks(line: str) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    """1 行を (行の dict, content のブロック列, 利用者の発言なら本文) に分ける。読めない行は空."""
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return {}, [], None
    if not isinstance(obj, dict):
        return {}, [], None
    content = (obj.get("message") or {}).get("content")
    if isinstance(content, str):
        return obj, [], content if obj.get("type") == "user" else None
    if not isinstance(content, list):
        return obj, [], None
    items = [b for b in content if isinstance(b, dict)]
    said = None
    if obj.get("type") == "user" and not any(
        b.get("type") == "tool_result" for b in items
    ):
        said = " ".join(str(b.get("text", "")) for b in items)
    return obj, items, said


def is_turn_start(said: str | None) -> bool:
    """利用者の新しい発言か。スキルの読み込みやハーネスの注入（< で始まる）はターンを切らない."""
    return said is not None and not said.startswith(
        ("<", "Base directory for this skill")
    )


def in_window(ts: str, since: str, until: str) -> bool:
    return ts >= since and (not until or ts < until)


def collect_calls(
    files: list[Path], since: str, until: str = ""
) -> list[dict[str, Any]]:
    """ask の呼び出しを id で重複なく集め、同じターンの中で前後に開いた対象を付ける."""
    calls: dict[str, dict[str, Any]] = {}
    for path in files:
        open_calls: list[dict[str, Any]] = []
        turn_targets: list[
            str
        ] = []  # このターンでここまでに開いた対象（ask より前の読み取りを B に数えるため）
        try:
            fh = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                obj, items, said = blocks(line)
                if is_turn_start(said):
                    open_calls = []
                    turn_targets = []
                for b in items:
                    if b.get("type") == "tool_use":
                        _on_tool_use(
                            b,
                            obj,
                            path,
                            (since, until),
                            calls,
                            open_calls,
                            turn_targets,
                        )
                    elif (
                        b.get("type") == "tool_result" and b.get("tool_use_id") in calls
                    ):
                        _on_result(b, calls[str(b["tool_use_id"])])
    return sorted(calls.values(), key=lambda c: str(c["ts"]))


def _on_tool_use(
    b: dict[str, Any],
    obj: dict[str, Any],
    path: Path,
    window: tuple[str, str],
    calls: dict[str, dict[str, Any]],
    open_calls: list[dict[str, Any]],
    turn_targets: list[str],
) -> None:
    inp = b.get("input") or {}
    if b.get("name") == ASK:
        ts = str(obj.get("timestamp") or "")
        if b["id"] in calls or not in_window(ts, *window):
            return
        call = {
            "ts": ts,
            "file": str(path),
            "dev": SELF_REPO in norm(str(obj.get("cwd") or ""))
            or SELF_REPO in norm(str(path)),
            "result": None,
            "error": "",
            "hits": [],
            "before": list(turn_targets),
            "after": [],
        }
        calls[str(b["id"])] = call
        open_calls.append(call)
        return
    if b.get("name") not in OPEN_TOOLS:
        return
    if b.get("name") in WHOLE_PATH_TOOLS:
        # 入力がファイル 1 つのパスだと分かっている道具は、パス全体で照合する（先頭の印で区別する）
        target = WHOLE + norm(str(inp.get("file_path") or ""))
    else:
        target = norm(
            " ".join(str(inp.get(k) or "") for k in ("path", "command", "pattern"))
        )
    turn_targets.append(target)
    for call in open_calls:
        call["after" if call["result"] else "before"].append(target)


def _on_result(b: dict[str, Any], call: dict[str, Any]) -> None:
    if call["result"]:
        return
    text = b.get("content")
    if isinstance(text, list):
        text = " ".join(str(x.get("text", "")) for x in text if isinstance(x, dict))
    text = str(text or "")
    if b.get("is_error") or text.startswith("Error"):
        call["result"] = "error"
        call["error"] = _error_kind(text)
        return
    call["result"] = "ok"
    try:
        call["hits"] = [str(h["doc"]) for h in json.loads(text).get("hits", [])]
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
        call["hits"] = []


def _error_kind(text: str) -> str:
    """失敗の文言を 4 種類に丸める（文言そのものは質問を含みうるので出さない）."""
    if "起こせませんでした" in text:
        return "常駐の起動待ち超過"
    if "ConnectionTimeout" in text:
        return "DB に届かない"
    if "validation error" in text:
        return "引数の誤り"
    return "文言なしの失敗"


def mentions(target: str, doc: str) -> bool:
    """target（正規化済みのパスやコマンド）に文書 doc がパスとして出てくるか.

    Read / Edit の対象（先頭に WHOLE の印）は、パスの末尾が文書と一致する時だけ当てる
    （`demo.md` を `demo.md backup` や `demo.md.bak` に当てない）。シェルのコマンドや Grep の
    パスは文字列の中から探すしかないので、直後がファイル名の続き（英数字・`.`・`-`・`_`）で
    ない出現を当たりにする（空白を含む別名のファイルは区別できない＝上限寄りの数え方）。
    """
    needle = "/" + doc.lower()
    if target.startswith(WHOLE):
        return target.endswith(needle)
    return re.search(re.escape(needle) + r"(?![\w.\-])", target) is not None


def touched_rank(call: dict[str, Any], targets: list[str]) -> int | None:
    """targets のどれかに出てくるヒット文書のうち、最上位の順位（上位 5 件まで）."""
    best: int | None = None
    for target in targets:
        for i, doc in enumerate(call["hits"][:5], start=1):
            if mentions(target, doc) and (best is None or i < best):
                best = i
    return best


def classify(call: dict[str, Any]) -> tuple[str, int | None]:
    """成功した探し物 1 件を A / B / D に分ける。A の時は開いた文書の最上位の順位も返す."""
    after, before = (
        touched_rank(call, call["after"]),
        touched_rank(call, call["before"]),
    )
    if before:
        return "B", None
    if after:
        return "A", after
    return "D", None


def count_reference_sessions(
    files: list[Path], since: str, until: str = ""
) -> tuple[int, int]:
    """references の記録を Read したセッション数と、そのうち ask も呼んだ数."""
    seen: set[str] = set()
    reads: Counter[str] = Counter()
    asked: set[str] = set()
    for path in files:
        rel = str(path)
        try:
            fh = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if "references" not in line and ASK not in line:
                    continue
                obj, items, _ = blocks(line)
                if not in_window(str(obj.get("timestamp") or ""), since, until):
                    continue
                for b in items:
                    if b.get("type") != "tool_use" or b.get("id") in seen:
                        continue
                    target = norm(str((b.get("input") or {}).get("file_path") or ""))
                    if b.get("name") == ASK:
                        seen.add(str(b["id"]))
                        asked.add(rel)
                    elif (
                        b.get("name") == "Read"
                        and "/.claude/references/" in target
                        and not target.endswith("private.md")
                    ):
                        seen.add(str(b["id"]))
                        reads[rel] += 1
    return len(reads), sum(1 for rel in reads if rel in asked)


LABELS = {
    "A": "A 結果の後にヒット文書を開いた",
    "B": "B 結果が返る前から同じ文書を開いていた",
    "D": "D 記録を開かなかった",
}


def report(calls: list[dict[str, Any]], ref_sessions: tuple[int, int]) -> list[str]:
    """集計の行を返す（質問文は入れない）."""
    real = [c for c in calls if not c["dev"] and c["result"]]
    lines = [
        f"ask の呼び出し（重複なし）: {len(calls)} / 開発中の試験を除く: {len(real)}"
        f" / セッション: {len({c['file'] for c in real})}"
    ]
    by_month = Counter((c["ts"][:7], c["result"]) for c in real)
    lines.append(f"月×結果: {dict(sorted(by_month.items()))}")
    failed = [c for c in real if c["result"] == "error"]
    lines.append(f"失敗の内訳: {dict(Counter(c['error'] for c in failed))}")
    found = [c for c in real if c["result"] == "ok" and c["hits"]]
    kinds: Counter[str] = Counter()
    ranks: list[int] = []
    for c in found:
        kind, rank = classify(c)
        kinds[LABELS[kind]] += 1
        if rank is not None:
            ranks.append(rank)
    lines.append(
        f"成功した探し物: {len(found)} → {dict(sorted(kinds.items()))} / A の順位: {sorted(ranks)}"
    )
    no_hits = sum(1 for c in real if c["result"] == "ok" and not c["hits"])
    lines.append(f"成功したがヒットなし（時点・件数の質問）: {no_hits}")
    recovered = sum(1 for c in failed if any(RECORD_PATH.search(t) for t in c["after"]))
    lines.append(
        f"失敗 {len(failed)} 回のうち、同じターンで別の手段で記録を開いた: {recovered}"
    )
    lines.append(
        f"references を Read したセッション: {ref_sessions[0]} / そのうち ask も呼んだ: {ref_sessions[1]}"
    )
    return lines


def main(argv: list[str]) -> int:
    opts = {"--since": "2026-10-07", "--until": "", "--exclude-session": ""}
    args: list[str] = []
    it = iter(argv)
    for a in it:
        if a in opts:
            opts[a] = next(it, "")
        else:
            args.append(a)
    if len(args) != 1:
        sys.stderr.write(
            "usage: transcripts.py <home> [--since D] [--until D] [--exclude-session ID]\n"
        )
        return 2
    home = Path(args[0]).expanduser()
    asked, ref_read = find_transcripts(home, opts["--exclude-session"] or None)
    sys.stdout.write(
        f"走査: ask を呼んだ記録 {len(asked)} / references を Read した記録 {len(ref_read)}\n"
    )
    calls = collect_calls(asked, opts["--since"], opts["--until"])
    ref_sessions = count_reference_sessions(ref_read, opts["--since"], opts["--until"])
    for line in report(calls, ref_sessions):
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main(sys.argv[1:]))
