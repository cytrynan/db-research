"""日本語の分かち書き（SudachiPy）。取り込みと検索が**同じ関数**を使う.

- NFKC 正規化 → Sudachi split mode C → normalized_form を小文字化
  （normalized_form は「メガネ」→「眼鏡」のように表記ゆれを寄せる。実測 2026-09-29）
- 記号・空白だけのトークンは落とす
- 辞書の読み込みは重いので tokenizer はプロセスで 1 回だけ作る
- Sudachi の入力上限（UTF-8 で 49,149 バイト）を超える文は、段落 → 行 → 文字の境界で
  分けてから片ごとに分かち書きし、語をつなぐ（末尾を捨てない＝後半も全文検索に載る）
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from typing import Any

SUDACHI_DICT = "sudachidict_core"
# 索引・検索語から落とす品詞（Sudachi の品詞大分類）
FUNCTION_POS = frozenset({"助詞", "助動詞", "補助記号", "記号", "空白"})

# Sudachi が 1 回の tokenize で受け付ける入力の上限（UTF-8 のバイト数）。
# sudachi.rs の u16::MAX / 4 * 3 = 49,149。超えると SudachiError "Input is too long"。
# 実測（2026-12-04・sudachipy 0.7.0）: 49,149 は通り 49,150 で落ちる。同日、空行の無い
# 128 行の断片（dev/agent-orchestration.md・62,215 バイト）でこれを踏み、常駐の同期が
# references の次の dev で毎回止まって DB-UNREACHABLE.flag が消えなくなった
MAX_INPUT_BYTES = 49_149
# 切る位置の優先順（前ほど意味の切れ目として自然）。どれも ASCII なので、その直後で
# 切れば UTF-8 の多バイト文字の途中にはならない
_SEPARATORS = (b"\n\n", b"\n")
# 1 文字は UTF-8 で最大 4 バイト。これ未満の上限では 1 文字も入らない片が出る
_MIN_PIECE_BYTES = 4


class TokenizerUnavailable(Exception):
    """Sudachi 辞書が使えない（uv sync 未実行など）."""


@lru_cache(maxsize=1)
def _tokenizer() -> tuple[Any, Any]:
    try:
        from sudachipy import dictionary, tokenizer
    except ImportError as exc:  # pragma: no cover - 環境依存
        raise TokenizerUnavailable(str(exc)) from exc
    try:
        # `.create()` は DeprecationWarning（→ `.tokenizer()`。sudachipy 0.6 系）
        tok = dictionary.Dictionary(
            dict=SUDACHI_DICT.removeprefix("sudachidict_")
        ).tokenizer()
    except Exception as exc:  # pragma: no cover - 環境依存
        raise TokenizerUnavailable(f"{SUDACHI_DICT}: {exc}") from exc
    return tok, tokenizer.Tokenizer.SplitMode.C


def dict_version() -> str:
    """測定結果 JSON に記録する辞書名（再現性のため）."""
    try:
        from importlib.metadata import version

        return f"{SUDACHI_DICT}=={version(SUDACHI_DICT.replace('_', '-'))}"
    except Exception:  # pragma: no cover
        return SUDACHI_DICT


def split_for_tokenizer(text: str, max_bytes: int = MAX_INPUT_BYTES) -> list[str]:
    """text を UTF-8 で max_bytes 以下の片に分ける（Sudachi の入力上限を守るため）.

    上限以下ならそのまま 1 片で返す（＝既存の索引・検索語は変わらない）。超える時は
    窓（max_bytes）の中で最後の段落の切れ目（空行）、無ければ最後の改行の直後で切り、
    どちらも無ければ文字の境界で切る（多バイト文字の途中では切らない）。区切り文字は
    前の片に残すので `"".join(結果) == text`。
    """
    if max_bytes < _MIN_PIECE_BYTES:
        raise ValueError(f"max_bytes は {_MIN_PIECE_BYTES} 以上: {max_bytes}")
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return [text]
    pieces: list[str] = []
    start = 0
    while len(data) - start > max_bytes:
        cut = _cut_point(data, start, max_bytes)
        pieces.append(data[start : start + cut].decode("utf-8"))
        start += cut
    pieces.append(data[start:].decode("utf-8"))
    return pieces


def _cut_point(data: bytes, start: int, max_bytes: int) -> int:
    """data[start:] の先頭から何バイト目で切るか（1〜max_bytes・必ず文字の境界）."""
    window = data[start : start + max_bytes]
    for sep in _SEPARATORS:
        i = window.rfind(sep)
        if i >= 0:
            return i + len(sep)
    # 区切りが無い: 窓の直後の位置から、継続バイト（0b10xxxxxx）でない所まで戻る。
    # data[start + max_bytes] は呼び手の条件（残りが max_bytes 超）で必ず存在する
    cut = max_bytes
    while data[start + cut] & 0xC0 == 0x80:
        cut -= 1
    return cut


def _is_input_too_long(exc: Exception) -> bool:
    # sudachipy.errors.SudachiError は import せずに名前で見る（辞書が無い環境でも
    # このモジュールを読めるように、sudachipy の import は _tokenizer の中だけにしている）
    return type(exc).__name__ == "SudachiError" and "Input is too long" in str(exc)


def tokenize(text: str) -> list[str]:
    tok, mode = _tokenizer()
    # NFKC: 全角英数・半角カナを畳む（検索語と索引で同じ関数を使うので片側だけ違わない）
    # 上限の判定は Sudachi に実際に渡す文字列（NFKC 後）のバイト数で行う
    normalized = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for piece in split_for_tokenizer(normalized):
        out.extend(_tokenize_piece(tok, mode, piece))
    return out


def _tokenize_piece(tok: Any, mode: Any, piece: str) -> list[str]:
    """1 片を分かち書きし、索引に入れる語だけを返す.

    Sudachi は入力を内部で書き換えた（小文字化など）後にも 65,535 バイトの上限を持つ。
    書き換えで伸びる文字（例: U+0130 'İ' 2 バイト → 'i̇' 3 バイト）が多いと、49,149 バイト
    以下の片でも落ちる（2026-12-04 実測: 'İ' × 24,574 = 49,148 バイトで "was 65536"）。
    その時だけ片を半分の上限で分け直して再試行する。
    """
    try:
        morphemes = tok.tokenize(piece, mode)
    except Exception as exc:
        half = len(piece.encode("utf-8")) // 2
        if not _is_input_too_long(exc) or half < _MIN_PIECE_BYTES:
            raise
        return [
            word
            for sub in split_for_tokenizer(piece, half)
            for word in _tokenize_piece(tok, mode, sub)
        ]
    return _content_words(morphemes)


def _content_words(morphemes: Any) -> list[str]:
    out: list[str] = []
    for m in morphemes:
        surface = m.normalized_form().lower().strip()
        if not surface:
            continue
        # 機能語（助詞・助動詞・記号）は索引しない。AND 検索だと「の」「に」「た」が
        # 入るだけで該当断片がほぼ無くなる（2026-09-29 初回 bench: fts recall@5=0.20）
        if m.part_of_speech()[0] in FUNCTION_POS:
            continue
        # 記号・空白だけのトークンは索引しない
        if all(unicodedata.category(ch)[0] in {"P", "Z", "C", "S"} for ch in surface):
            continue
        out.append(surface)
    return out


def lexemes(text: str) -> str:
    """tsvector に渡す空白区切りの語列."""
    return " ".join(tokenize(text))
