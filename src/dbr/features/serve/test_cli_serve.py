"""`dbr serve` の CLI 層（ネットワーク・モデルなし）: モデル未取得は単発 ask と同じ exit 5."""

from __future__ import annotations

from typing import Any

import pytest
from typer.testing import CliRunner

import dbr.features.serve as serve_mod
import dbr.features.serve.client as client_mod
from dbr.cli import app
from dbr.shared.embed import EmbedderUnavailable
from dbr.shared.embed.offline import ONLINE_HINT

LOOPBACK_DSN = "postgresql://dbr:dbr@127.0.0.1:5432/dbr_test"


def test_serve_exits_5_with_hint_when_model_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 受入検証 2026-10-06 指摘 2: 起動時のモデル読み込み失敗が exit 1 で落ちていた
    def boom(*_a: Any, **_k: Any) -> int:
        raise EmbedderUnavailable(f"x を読み込めません: offline。{ONLINE_HINT}")

    monkeypatch.setattr(serve_mod, "serve", boom)
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: None)
    r = CliRunner().invoke(
        app, ["serve", "--port", "1", "--sync-interval", "0", "--dsn", LOOPBACK_DSN]
    )
    assert r.exit_code == 5, r.output
    assert "DBR_HF_ONLINE=1" in r.output


def test_serve_exits_6_when_port_is_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    # 別セッションの常駐が先に bind した → exit 6（client.ensure_daemon はこの番号だけ待つ）
    import errno

    def taken(*_a: Any, **_k: Any) -> int:
        raise OSError(errno.EADDRINUSE, "address already in use")

    monkeypatch.setattr(serve_mod, "serve", taken)
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: None)
    r = CliRunner().invoke(
        app, ["serve", "--port", "1", "--sync-interval", "0", "--dsn", LOOPBACK_DSN]
    )
    assert r.exit_code == 6, r.output
    assert "使用中" in r.output


def test_serve_refuses_non_loopback_dsn_before_loading_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        serve_mod, "serve", lambda *_a, **_k: pytest.fail("モデル読み込みに進んだ")
    )
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: None)
    r = CliRunner().invoke(
        app,
        ["serve", "--port", "1", "--dsn", "postgresql://dbr:dbr@example.com:5432/dbr"],
    )
    assert r.exit_code == 3, r.output


def test_ensure_is_silent_and_does_not_spawn_when_already_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 定期実行（10 分ごと）の大半はこの経路。居る時は起こす処理を呼ばず、--quiet なら何も出さない
    monkeypatch.setattr(
        client_mod, "health", lambda *_a, **_k: {"status": "ok", "pid": 4321}
    )
    monkeypatch.setattr(
        client_mod, "ensure_daemon", lambda *_a, **_k: pytest.fail("起こそうとした")
    )
    quiet = CliRunner().invoke(app, ["ensure", "--port", "1", "--quiet"])
    assert quiet.exit_code == 0 and quiet.output == ""
    loud = CliRunner().invoke(app, ["ensure", "--port", "1"])
    assert loud.exit_code == 0 and "動いています" in loud.output


class _Child:
    """起こした子の代役。rc が None なら動いている、数値ならその終了コードで終わっている."""

    def __init__(self, rc: int | None) -> None:
        self.rc = rc

    def poll(self) -> int | None:
        return self.rc


def _ensure_with_child(monkeypatch: pytest.MonkeyPatch, child: _Child | None) -> Any:
    """最初の確認は無応答 → 待った後に dbr の常駐（pid つき）が応答する、の型で ensure を呼ぶ.

    child が None なら、待ちの中で子を起こさなかった（最初の再確認で応答した）型。
    """
    answers: list[dict[str, Any] | None] = [None, {"status": "ok", "pid": 4321}]
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: answers.pop(0))
    monkeypatch.setattr(client_mod, "spawn_daemon", lambda _port: child)

    def wait(port: int, *, spawn: Any, **_k: Any) -> bool:
        if child is not None:
            spawn(port)
        return True

    monkeypatch.setattr(client_mod, "ensure_daemon", wait)
    return CliRunner().invoke(app, ["ensure", "--port", "1", "--quiet"])


def test_ensure_starts_the_daemon_and_says_so_even_when_quiet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = _ensure_with_child(monkeypatch, _Child(None))
    assert r.exit_code == 0, r.output
    assert "常駐を起こしました" in r.output  # 起こした回はログに 1 行残す


@pytest.mark.parametrize("child", [None, _Child(6)])
def test_ensure_does_not_claim_a_start_when_another_daemon_answered(
    monkeypatch: pytest.MonkeyPatch, child: _Child | None
) -> None:
    # 元から居た常駐の応答が遅れただけ（子を起こしていない）・起こした子がポート使用中（exit 6）で
    # 終わった、のどちらも exit 0 だが「起こしました」とは書かない（2026-12-10 09:31 に実際に起きた）
    r = _ensure_with_child(monkeypatch, child)
    assert r.exit_code == 0, r.output
    assert "常駐を起こしました" not in r.output
    assert "この実行が起こした常駐ではありません" in r.output


def test_ensure_exits_1_and_points_to_the_log_when_start_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # タスクの LastTaskResult が 0 以外になる＝「起こせなかった」が外から見える
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: None)
    monkeypatch.setattr(client_mod, "ensure_daemon", lambda *_a, **_k: False)
    r = CliRunner().invoke(app, ["ensure", "--port", "1", "--quiet"])
    assert r.exit_code == 1
    assert "serve.log" in r.output


def test_ensure_refuses_a_foreign_service_that_answers_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 別のサービスが同じポートで /health に {"status": "ok"} を返す（dbr の常駐なら pid が付く）。
    # これを「居る」と数えると、常駐が居ないままタスクが毎回 exit 0 で黙る（受入検証の指摘 1）
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: {"status": "ok"})
    monkeypatch.setattr(
        client_mod, "ensure_daemon", lambda *_a, **_k: pytest.fail("起こそうとした")
    )
    r = CliRunner().invoke(app, ["ensure", "--port", "1", "--quiet"])
    assert r.exit_code == 1
    assert "dbr の常駐の応答を確認できません" in r.output


def test_ensure_refuses_a_foreign_service_that_appears_during_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 最初の確認は無応答 → 待っている間に別のサービスがポートを取り、pid なしの ok を返す。
    # 待ちのループは ok だけで True を返すので、ensure が「起こしました」と exit 0 にしていた
    # （評価係の指摘 2）
    answers: list[dict[str, Any] | None] = [None, {"status": "ok"}]
    monkeypatch.setattr(client_mod, "health", lambda *_a, **_k: answers.pop(0))
    monkeypatch.setattr(client_mod, "ensure_daemon", lambda *_a, **_k: True)
    r = CliRunner().invoke(app, ["ensure", "--port", "1", "--quiet"])
    assert r.exit_code == 1
    assert "起こしました" not in r.output
    assert "dbr の常駐の応答を確認できません" in r.output
