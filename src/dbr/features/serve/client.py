"""常駐サーバーへの薄いクライアント（CLI・MCP が使う）。torch 等は import しない.

- `health()`: 0.3 秒で応答が無ければ「居ない」とみなす
- `ensure_daemon()`: 居なければ `python -m dbr.cli serve` を切り離して起こし、health が
  ok になるまで待つ（モデル読み込み込みで既定 300 秒＝START_TIMEOUT）
- `ask_remote()`: /ask に投げて `answer()` と同じ dict を返す。サーバー側の AskError は
  同じ code の AskError として投げ直す
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dbr.features.ask import AskError, AskOptions
from dbr.features.serve import (
    DEFAULT_PORT,
    ENV_NO_DAEMON,
    HOST,
    LOG_PATH,
    STATE_DIR,
)

# 居るかどうかの問い合わせ。0.3 秒だと起動直後の同期（CPU で埋め込み計算中）に応答が遅れて
# 「居ない」と誤判定し、二重起動→bind 失敗→単発へ倒れることがあった（2026-10-06 実測:
# serve.log に ConnectionAbortedError）。/health の処理自体は数 ms なので 2 秒で十分
HEALTH_TIMEOUT = 2.0
ASK_TIMEOUT = 300.0  # overview の LLM は 1 回答 37〜198 秒（v9）
# 起こした常駐が応答するまで待つ上限。90 秒だと、他のセッションが多数動いている時の起動
# （import とモデル読み込みが CPU を取り合う）を待ち切れず、最初の呼び出しが毎回失敗していた
# （2026-12-10 実測: start 行から最初の /health 応答まで 204 秒。利用ログの MCP 45 回中 9 回が
# 92〜95 秒待って daemon_unavailable）。300 秒は実測の約 1.5 倍。待ちが長くなる害は、
# `dbr ensure` を定期実行して「居ない時間」自体を減らす側で抑える（D-22）
START_TIMEOUT = 300.0
EXIT_MODEL_UNAVAILABLE = (
    5  # cli.serve が EmbedderUnavailable で返す exit code（cli.py と揃える）
)
EXIT_PORT_IN_USE = 6  # cli.serve が bind 失敗（別の常駐が先に取った）で返す exit code。これだけは待ってよい


def daemon_disabled() -> bool:
    return os.environ.get(ENV_NO_DAEMON, "") == "1"


def _url(port: int, path: str) -> str:
    return f"http://{HOST}:{port}{path}"


def _request(
    port: int, path: str, payload: Mapping[str, Any] | None, timeout: float
) -> tuple[int, dict[str, Any]]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(
        _url(port, path), data=data, headers=headers, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return int(resp.status), _loads(body)
    except urllib.error.HTTPError as exc:  # 4xx/5xx も本文を読む
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), _loads(body)


def _loads(body: str) -> dict[str, Any]:
    try:
        data = json.loads(body or "{}")
    except json.JSONDecodeError:
        return {"error": body[:200], "code": 1}
    return data if isinstance(data, dict) else {"error": "非オブジェクト", "code": 1}


def health(
    port: int = DEFAULT_PORT, *, timeout: float = HEALTH_TIMEOUT
) -> dict[str, Any] | None:
    """居れば /health の dict、居なければ None（接続拒否・タイムアウト・応答不正）."""
    try:
        status, data = _request(port, "/health", None, timeout)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return None
    if status != 200 or data.get("status") != "ok":
        return None
    return data


def ask_remote(
    question: str,
    opts: AskOptions,
    *,
    port: int = DEFAULT_PORT,
    timeout: float = ASK_TIMEOUT,
    client: str = "other",
) -> dict[str, Any]:
    """`client` は利用ログの呼び出し元（mcp / cli / cli-local / bench / other。常駐側で許可リストに落とす）."""
    status, data = _request(
        port,
        "/ask",
        {"question": question, "opts": opts.to_dict(), "client": client},
        timeout,
    )
    if status != 200:
        raise AskError(
            int(data.get("code", 1)), str(data.get("error", f"HTTP {status}"))
        )
    return data


def sync_remote(port: int = DEFAULT_PORT, *, timeout: float = 3600.0) -> dict[str, Any]:
    status, data = _request(port, "/sync", {}, timeout)
    if status != 200:
        raise RuntimeError(str(data.get("error", f"HTTP {status}")))
    return data


def stop_daemon(port: int = DEFAULT_PORT) -> bool:
    """居れば止めて True。居なければ False."""
    if health(port) is None:
        return False
    try:
        status, _ = _request(port, "/shutdown", {}, 5.0)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return False
    return status == 200


def serve_command(port: int) -> list[str]:
    """切り離して起こすコマンド。uv の仮想環境の python を使う（dbr が入っている）."""
    return [sys.executable, "-m", "dbr.cli", "serve", "--port", str(port)]


def _detached_flags() -> int:
    # Windows: 親（CLI）が終わっても生き残る。他 OS では 0（start_new_session で代替）
    return int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )


def spawn_daemon(port: int, *, popen: Callable[..., Any] = subprocess.Popen) -> Any:
    """常駐を切り離して起こす。stdout/stderr は ~/.dbr/serve.log へ."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_PATH.open("a", encoding="utf-8")
    try:
        return popen(
            serve_command(port),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=_detached_flags(),
            start_new_session=(os.name != "nt"),
            env=dict(os.environ),
        )
    finally:
        log.close()  # 子はハンドルを継承済み。親側は閉じてよい


def ensure_daemon(
    port: int = DEFAULT_PORT,
    *,
    start_timeout: float = START_TIMEOUT,
    spawn: Callable[[int], Any] = spawn_daemon,
    probe: Callable[[int], dict[str, Any] | None] = health,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
    poll_s: float = 0.5,
) -> bool:
    """居なければ起こして待つ。待ち切れなければ False（呼び手は単発経路へ倒す）.

    起こした子が終わったら、待ってよい理由は **exit 6（ポート使用中＝別のセッションが同時に
    起こした常駐が bind 済みで、まだモデルを読んでいる）** だけ。それ以外の終了（exit 5 モデル
    未取得・DSN 未設定・ループバック違反 等）は上限まで待たずにすぐ False を返す
    （2 巡目の観察 4 と追加レビューの観察 A: 許可リストにして想定外の失敗は早く落とす）。
    """
    if probe(port) is not None:
        return True
    proc = spawn(port)
    deadline = now() + start_timeout
    while now() < deadline:
        sleep(poll_s)
        if probe(port) is not None:
            return True
        poll = getattr(proc, "poll", None)
        rc = poll() if callable(poll) else None
        if rc is not None and rc != EXIT_PORT_IN_USE:
            return False  # 起動失敗。理由は ~/.dbr/serve.log
    return False


def describe_route(argv: Sequence[str]) -> str:  # pragma: no cover - 説明用
    return " ".join(argv)


__all__ = [
    "ASK_TIMEOUT",
    "HEALTH_TIMEOUT",
    "START_TIMEOUT",
    "ask_remote",
    "daemon_disabled",
    "ensure_daemon",
    "health",
    "serve_command",
    "spawn_daemon",
    "stop_daemon",
    "sync_remote",
]
