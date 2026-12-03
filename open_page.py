#!/usr/bin/env python3
"""Reopen the live board in a browser without touching the running match.

This script only discovers the port of the arena that is already running and
opens its page. It never starts, resets, or modifies a game.
"""
from __future__ import annotations

import json
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT_FILE = ROOT / "port.txt"


def saved_port() -> int | None:
    try:
        p = int(PORT_FILE.read_text(encoding="utf-8").strip())
        return p if 0 < p < 65536 else None
    except (OSError, ValueError):
        return None


def is_our_server(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/state", timeout=0.8
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
        return bool(data.get("ok")) and str(data.get("root") or "") == str(ROOT)
    except Exception:
        return False


def main() -> int:
    candidates: list[int] = []
    remembered = saved_port()
    if remembered:
        candidates.append(remembered)
    candidates.extend(p for p in range(8765, 8790) if p not in candidates)

    for port in candidates:
        if is_our_server(port):
            url = f"http://127.0.0.1:{port}/"
            print(f"Live board found on port {port}")
            print(f"Opening: {url}")
            webbrowser.open(url)
            return 0

    print("No running arena server was found on this computer.")
    print("Please start it first with the start button (start bat file).")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
