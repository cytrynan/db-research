"""bench/effect-review/transcripts.py の分類を、合成したセッション記録で確かめる.

なぜ要るか: 2026-12-10 の受入検証で、①同じターンで ask より前に開いた文書を B に数えない
②`demo.md` のヒットを `demo.md.bak` の読み取りに当てる、の 2 つの誤分類が見つかった。
報告の A / B / D の件数はこの分類で決まるので、型ごとに 1 本ずつ固定する。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

SCRIPT = (
    Path(__file__).resolve().parents[2] / "bench" / "effect-review" / "transcripts.py"
)


def _load() -> ModuleType:
    # フォルダ名にハイフンがあり import 文では読めないので、パスから読む
    spec = importlib.util.spec_from_file_location("effect_review_transcripts", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


T = _load()
HOME_DOC = "C:\\Users\\k\\.claude\\references\\demo.md"


def _user(text: str) -> dict[str, Any]:
    return {"type": "user", "message": {"content": text}}


def _use(tool_id: str, name: str, **inp: str) -> dict[str, Any]:
    return {
        "type": "assistant",
        "timestamp": "2026-11-01T00:00:00Z",
        "cwd": "C:\\Users\\k",
        "message": {
            "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": inp}]
        },
    }


def _result(tool_id: str, text: str, *, is_error: bool = False) -> dict[str, Any]:
    block = {
        "type": "tool_result",
        "tool_use_id": tool_id,
        "content": text,
        "is_error": is_error,
    }
    return {"type": "user", "message": {"content": [block]}}


def _hits(*docs: str) -> str:
    return json.dumps({"hits": [{"doc": d} for d in docs]})


def _write(tmp_path: Path, name: str, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / name
    path.write_text(
        "\n".join(
            json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _kinds(tmp_path: Path, rows: list[dict[str, Any]]) -> list[tuple[str, int | None]]:
    calls = T.collect_calls([_write(tmp_path, "s.jsonl", rows)], "2026-10-07")
    return [T.classify(c) for c in calls]


def test_reading_the_hit_after_the_result_is_a(tmp_path: Path) -> None:
    rows = [
        _user("探して"),
        _use("a1", T.ASK, question="q"),
        _result("a1", _hits("references/other.md", "references/demo.md")),
        _use("r1", "Read", file_path=HOME_DOC),
    ]
    assert _kinds(tmp_path, rows) == [("A", 2)]


def test_reading_the_same_doc_earlier_in_the_turn_is_b(tmp_path: Path) -> None:
    # ask より前に同じ文書を開いていた＝ask が無くても行き先は同じ（旧実装は D に数えていた）
    rows = [
        _user("探して"),
        _use("r1", "Read", file_path=HOME_DOC),
        _use("a1", T.ASK, question="q"),
        _result("a1", _hits("references/demo.md")),
    ]
    assert _kinds(tmp_path, rows) == [("B", None)]


def test_reading_in_parallel_with_the_ask_is_b(tmp_path: Path) -> None:
    rows = [
        _user("探して"),
        _use("a1", T.ASK, question="q"),
        _use("r1", "Read", file_path=HOME_DOC),
        _result("a1", _hits("references/demo.md")),
    ]
    assert _kinds(tmp_path, rows) == [("B", None)]


def test_a_read_in_an_earlier_turn_does_not_count(tmp_path: Path) -> None:
    rows = [
        _user("前の話"),
        _use("r1", "Read", file_path=HOME_DOC),
        _user("探して"),
        _use("a1", T.ASK, question="q"),
        _result("a1", _hits("references/demo.md")),
    ]
    assert _kinds(tmp_path, rows) == [("D", None)]


def test_a_different_file_with_the_same_prefix_is_not_the_hit(tmp_path: Path) -> None:
    # demo.md がヒット → demo.md.bak を読んでも「ヒット文書を開いた」にしない（旧実装は A に数えていた）
    rows = [
        _user("探して"),
        _use("a1", T.ASK, question="q"),
        _result("a1", _hits("references/demo.md")),
        _use("r1", "Read", file_path=HOME_DOC + ".bak"),
        _use(
            "r2", "Read", file_path=HOME_DOC + " backup"
        ),  # 空白つきの別名（評価係の指摘 4）
        _use("b1", "Bash", command="cat ~/.claude/references/demo.md-old"),
    ]
    assert _kinds(tmp_path, rows) == [("D", None)]


def test_a_path_inside_a_shell_command_counts(tmp_path: Path) -> None:
    rows = [
        _user("探して"),
        _use("a1", T.ASK, question="q"),
        _result("a1", _hits("references/demo.md")),
        _use("b1", "Bash", command="grep -n foo ~/.claude/references/demo.md | head"),
    ]
    assert _kinds(tmp_path, rows) == [("A", 1)]


def test_duplicates_window_and_failures_are_counted_without_the_question(
    tmp_path: Path,
) -> None:
    rows = [
        _user("探して"),
        _use("a1", T.ASK, question="秘密の質問"),
        _result(
            "a1",
            "Error: 常駐（dbr serve）を 47821 番で起こせませんでした",
            is_error=True,
        ),
        _use("r1", "Read", file_path=HOME_DOC),
    ]
    late = [dict(_use("a2", T.ASK, question="q"), timestamp="2026-12-09T22:00:00Z")]
    files = [
        _write(tmp_path, "one.jsonl", rows),
        _write(tmp_path, "fork.jsonl", rows),  # fork で同じ行が 2 つのファイルに入る
        _write(tmp_path, "late.jsonl", late),
    ]
    calls = T.collect_calls(files, "2026-10-07", "2026-12-09T21:16")
    assert len(calls) == 1 and calls[0]["error"] == "常駐の起動待ち超過"
    lines = T.report(calls, (0, 0))
    assert "失敗 1 回のうち、同じターンで別の手段で記録を開いた: 1" in lines
    assert not any("秘密の質問" in line for line in lines)


def test_find_transcripts_selects_by_content_and_honours_exclude(
    tmp_path: Path,
) -> None:
    projects = tmp_path / ".claude" / "projects" / "p"
    projects.mkdir(parents=True)
    _write(projects, "asked.jsonl", [_use("a1", T.ASK, question="q")])
    _write(projects, "read.jsonl", [_use("r1", "Read", file_path=HOME_DOC)])
    _write(
        projects,
        "other.jsonl",
        [_use("r2", "Read", file_path="C:\\Users\\k\\notes.md")],
    )
    _write(projects, "skipme.jsonl", [_use("a9", T.ASK, question="q")])
    asked, ref_read = T.find_transcripts(tmp_path, "skipme")
    assert [p.name for p in asked] == ["asked.jsonl"]
    assert [p.name for p in ref_read] == ["read.jsonl"]
    assert T.count_reference_sessions(ref_read + asked, "2026-10-07") == (1, 0)
