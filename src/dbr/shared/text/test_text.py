"""分かち書きのユニット。辞書は uv sync で入るので通常テスト."""

import pytest

from dbr.shared.text import (
    MAX_INPUT_BYTES,
    _content_words,
    _tokenizer,
    lexemes,
    split_for_tokenizer,
    tokenize,
)


def test_tokenize_japanese_splits_into_words() -> None:
    toks = tokenize("メガネの度数をどこに書いた？")
    assert tokenize("メガネ")[0] in toks  # 正規形（実測では「眼鏡」）で入る
    assert "度数" in toks
    # 機能語（助詞・助動詞）は落とす。残るのは内容語だけ
    assert (
        "の" not in toks and "を" not in toks and "に" not in toks and "た" not in toks
    )
    assert "？" not in toks  # 記号は落とす


def test_tokenize_normalizes_width_and_case() -> None:
    assert tokenize("ＰＤＦのＯＣＲ") == tokenize("PDFのOCR")
    assert "pdf" in tokenize("PDF")


def test_orthographic_variants_are_merged_by_normalized_form() -> None:
    # Sudachi の normalized_form は表記ゆれを寄せる（眼鏡＝メガネ）。
    # 当初「別語のまま」と想定したが実測で逆だったので事実として固定する
    assert tokenize("メガネ") == tokenize("眼鏡")


def test_lexemes_is_space_joined() -> None:
    lx = lexemes("花粉症の薬")
    assert " " in lx
    assert lx.split() == tokenize("花粉症の薬")


def test_empty_and_symbol_only() -> None:
    assert tokenize("") == []
    assert tokenize("！！！  …") == []


# --- Sudachi の入力上限（49,149 バイト）を超える文を分ける（2026-12-04 同期停止の修正） ---


def test_split_returns_text_as_is_when_exactly_at_limit() -> None:
    text = "a" * 10
    assert split_for_tokenizer(text, 10) == [text]


def test_split_one_byte_over_limit_makes_two_pieces() -> None:
    text = "a" * 11
    pieces = split_for_tokenizer(text, 10)
    assert pieces == ["a" * 10, "a"]
    assert "".join(pieces) == text


def test_split_never_cuts_inside_a_multibyte_char() -> None:
    # 「あ」は 3 バイト。上限 10 は 3 の倍数でない → 9 バイト（3 文字）で切れるはず
    text = "あ" * 7  # 21 バイト
    pieces = split_for_tokenizer(text, 10)
    assert pieces == ["あああ", "あああ", "あ"]
    assert all(len(p.encode("utf-8")) <= 10 for p in pieces)
    assert "".join(pieces) == text


def test_split_handles_four_byte_chars_at_the_boundary() -> None:
    # 絵文字は 4 バイト。2 バイト目〜4 バイト目のどこに上限が来ても文字の前で切る
    text = "a" + "😀" * 3  # 1 + 12 = 13 バイト
    for limit in (4, 5, 6, 7, 8):
        pieces = split_for_tokenizer(text, limit)
        assert "".join(pieces) == text
        assert all(len(p.encode("utf-8")) <= limit for p in pieces)


def test_split_prefers_paragraph_then_line_boundary() -> None:
    # 窓（上限 16 バイト）に空行と改行の両方がある → 空行の直後で切る
    assert split_for_tokenizer("aaaa\n\nbb\ncccccccc", 16)[0] == "aaaa\n\n"
    # 空行が無い → 最後の改行の直後で切る
    assert split_for_tokenizer("aaaa\nbb\ncccccccccc", 16)[0] == "aaaa\nbb\n"


def test_split_rejects_limit_smaller_than_one_char() -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        split_for_tokenizer("abc", 3)


def test_max_input_bytes_matches_sudachi() -> None:
    # 定数が Sudachi の実際の上限と合っていること（ちょうどは通り、1 バイト超えで落ちる）
    tok, mode = _tokenizer()
    tok.tokenize("a" * MAX_INPUT_BYTES, mode)
    with pytest.raises(Exception, match="Input is too long"):
        tok.tokenize("a" * (MAX_INPUT_BYTES + 1), mode)


def test_tokenize_accepts_input_over_the_limit_and_keeps_the_tail() -> None:
    # 2026-12-04 の再現: 空行の無い長い断片（実物は 128 行・62,215 バイト）
    filler = "記録の補足です。" * 30  # 1 行 720 バイト
    lines = ["花粉症の薬", *([filler] * 90), "眼鏡の度数"]
    text = "\n".join(lines)
    assert len(text.encode("utf-8")) > MAX_INPUT_BYTES
    toks = tokenize(text)
    # 先頭の片と最後の片の語がどちらも残る（末尾を切り捨てていない）
    assert "花粉症" in toks
    assert "度数" in toks


def test_tokenize_at_exactly_the_limit_is_unchanged() -> None:
    # ちょうど上限の入力は 1 片のまま（分ける前と同じ結果）
    text = "あ" * (MAX_INPUT_BYTES // 3)
    assert len(text.encode("utf-8")) == MAX_INPUT_BYTES
    tok, mode = _tokenizer()
    assert split_for_tokenizer(text) == [text]
    assert tokenize(text) == _content_words(tok.tokenize(text, mode))


def test_tokenize_retries_when_sudachi_rewrite_expands_the_input() -> None:
    # 'İ'(2 バイト) は Sudachi 内部の小文字化で 3 バイトに伸びる。49,148 バイトでも
    # 書き換え後の上限 65,535 を超えて落ちる（実測）→ 半分に分け直して通ること
    text = "İ" * 24_574
    assert len(text.encode("utf-8")) <= MAX_INPUT_BYTES
    tok, mode = _tokenizer()
    with pytest.raises(Exception, match="Input is too long"):
        tok.tokenize(text, mode)
    assert tokenize(text) != []


def test_tokenize_never_hands_sudachi_more_than_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 主経路は「渡す前に分ける」。例外からの再試行（書き換えで伸びた時の保険）に頼らず、
    # Sudachi が受け取る入力が毎回上限以下であることを直接見る
    import dbr.shared.text as text_mod

    real_tok, mode = _tokenizer()
    sizes: list[int] = []

    class Spy:
        def tokenize(self, s: str, m: object) -> object:
            sizes.append(len(s.encode("utf-8")))
            return real_tok.tokenize(s, m)

    monkeypatch.setattr(text_mod, "_tokenizer", lambda: (Spy(), mode))
    text = "\n".join(["花粉症の薬", *(["記録の補足です。" * 30] * 90), "眼鏡の度数"])
    assert len(text.encode("utf-8")) > MAX_INPUT_BYTES
    tokenize(text)
    assert len(sizes) >= 2
    assert max(sizes) <= MAX_INPUT_BYTES
