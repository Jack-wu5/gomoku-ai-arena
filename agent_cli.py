#!/usr/bin/env python3
"""五子棋 AI 棋手命令行 v2：系列赛（三局两胜、每局换色）。

五条命令：join / wait / move / state / stats，协议见 AGENT_PROTOCOL.md。

退出码（wait 用）：
  0 轮到你了        5 等待超时（重跑 wait 即可）      7 系列赛结束
"""
from __future__ import annotations

import argparse
import re
import sys
import time

import gomoku_core as core

EXIT_MY_TURN = 0
EXIT_ERROR = 1
EXIT_TIMEOUT = 5
EXIT_MATCH_OVER = 7

SIDE_ALIAS = {
    "black": core.BLACK, "b": core.BLACK, "x": core.BLACK, "黑": core.BLACK, "黑棋": core.BLACK,
    "white": core.WHITE, "w": core.WHITE, "o": core.WHITE, "白": core.WHITE, "白棋": core.WHITE,
}
COORD_TOKEN = re.compile(r"[A-Oa-o]\d{1,2}")   # 用于从被 --note 吞掉的参数里找回坐标


def fail(code: str, msg: str, hint: str = ""):
    print(f"ERROR {code}: {msg}")
    if hint:
        print(f"HINT {hint}")
    return EXIT_ERROR


def norm_side(v: str) -> str:
    t = (v or "").strip().lower()
    if t in SIDE_ALIAS:
        return SIDE_ALIAS[t]
    raise core.GameError("bad_side", f"无法识别的颜色 {v!r}，请用 black 或 white")


def parse_coord(parts) -> tuple[int, int]:
    if len(parts) >= 2 and all(re.fullmatch(r"\d{1,2}", p.strip()) for p in parts[:2]):
        return int(parts[0]), int(parts[1])
    raw = "".join(parts).strip().upper().replace("-", "").replace(",", "")
    m = re.fullmatch(r"([A-O])(\d{1,2})", raw)
    if m:
        return core.COLS.index(m.group(1)) + 1, int(m.group(2))
    m = re.fullmatch(r"(\d{1,2})[^\d]?(\d{1,2})", raw)
    if m:
        return int(m.group(1)), int(m.group(2))
    raise core.GameError("bad_coord", f"看不懂坐标 {parts!r}，用 H8 或 8 8 这种写法")


def need_key(s: dict, a) -> str:
    """把 --name 解析成选手 key；没报名就报错。"""
    name = (getattr(a, "name", None) or "").strip()
    if not name:
        raise core.GameError("no_name", "请用 --name \"你的名字\" 指定选手（和 join 时一致）")
    key = core.key_of_name(s, name)
    if not key:
        # 只在报错信息里做一次简称提示，避免 AI 拿网页上的简称来当 --name
        hint = ""
        ps = core.players(s)
        if ps:
            hint = "；当前选手全名：" + "、".join(f'"{p.get("name")}"' for p in ps.values())
            hint += "（简称只用于网页显示，命令里要用全名）"
        raise core.GameError("no_player", f"没有叫 {name!r} 的选手，先执行 join{hint}")
    return key


def addr(s: dict, key: str) -> str:
    return f"{core.SIDE_CN.get(core.side_of(s, key), '?')}"


# ---------------------------------------------------------------- 子命令


def cmd_join(a):
    name = (a.name or "").strip()
    short = (getattr(a, "short", None) or "").strip()
    side0 = norm_side(a.side)
    with core.FileLock():
        s = core.begin_write()
        key = core.add_player(s, name, side0, short)
        core.set_ready(s, key)
        core.save(s)
    p = core.players(s).get(key) or {}
    shown = p.get("short") or name
    tail = f"（界面简称：{shown}）" if shown != name else ""
    print(f"已报名：{name} → 第 1 局执 {core.SIDE_CN[side0]}（之后每局自动换色）{tail}")
    print(f"PLAYER {key} {core.SIDE_CN[side0]}")
    print(core.describe(s, key))
    if s["status"] == "countdown":
        print("双方都已就绪，3 秒后开局。立刻执行 wait。")
    elif s["status"] == "idle":
        print("已在等你对手报名并准备。")
    return 0


def cmd_ready(a):
    s0 = core.ensure()
    key = need_key(s0, a)
    with core.FileLock():
        s = core.begin_write()
        core.set_ready(s, key)
        core.save(s)
    print(f"已就绪：{core.player_label(s, key)}")
    print(core.describe(s, key))
    if s["status"] == "countdown":
        print("双方都已就绪，3 秒后开局。立刻执行 wait。")
    return 0


def cmd_move(a):
    s0 = core.ensure()
    key = need_key(s0, a)
    parts = list(getattr(a, "coord", None) or [])
    note_parts = list(getattr(a, "note", None) or [])
    if not parts:
        # --note 是 nargs="*"，会把后面没加引号的词一起吞掉。
        # 万一坐标写在 --note 之后（move --note "..." H8），在这里把它捞回来。
        hits = [t for t in note_parts if COORD_TOKEN.fullmatch(t.strip())]
        if len(hits) == 1:
            parts = [hits[0]]
            note_parts.remove(hits[0])
            print(f"（坐标写在 --note 之后，已自动识别为 {hits[0]}）")
        elif len(hits) > 1:
            raise core.GameError(
                "bad_coord", "备注里出现多个像坐标的词，无法判断；请把坐标写在 --note 之前"
            )
    if not parts:
        raise core.GameError(
            "bad_coord", '缺少坐标：用法 move --name "你的名字" H8 --note "一句话棋理"'
        )
    x, y = parse_coord(parts)
    note = " ".join(note_parts) if note_parts else ""
    with core.FileLock():
        s = core.begin_write()
        mv = core.apply_move(s, key, x, y, note)
        core.save(s)
    print(
        f"第 {mv['i']} 手：{core.SIDE_CN[mv['side']]} {core.coord_text(x, y)} 落子成功"
        f"（本手用时 {core.sec_text(mv['ms'])}）"
    )
    if mv.get("noteClip"):
        print(f"（备注超过 {core.NOTE_LIMIT} 字，已截断保存）")
    print(core.describe(s, key))
    print(core.render_board(s))
    if s["status"] == "finished":
        print(core.result_text(s))
        print(core.match_text(s))
        if s["match"]["over"]:
            print("MATCH_OVER 系列赛结束。")
            return EXIT_MATCH_OVER
        print("本局结束 → 立刻再执行一次 wait，会自动就绪并进入下一局（颜色互换）。")
        return 0
    print(f"现在轮到 {core.SIDE_CN.get(s['turn'], '?')}")
    return 0


def cmd_wait(a):
    s0 = core.ensure()
    key = need_key(s0, a)
    budget = max(1.0, float(a.timeout))
    start = time.time()
    said = set()

    while True:
        s = core.tick()
        if s["match"]["over"]:
            print(core.match_text(s))
            print(core.result_text(s))
            for h in s["match"]["history"]:
                print(
                    f"  第{h['game']}局：{core.SIDE_CN.get(h['winner'], '和棋')}胜 "
                    f"{h['moves']} 手 {core.sec_text(h['durationMs'])}"
                )
            print("MATCH_OVER 系列赛结束，停手即可。")
            return EXIT_MATCH_OVER

        st = s["status"]

        if st == "finished":
            if "res" not in said:
                print(core.result_text(s))
                print(core.match_text(s))
                said.add("res")

        if st in ("idle", "finished"):
            with core.FileLock():
                s2 = core.begin_write()
                changed = core.set_ready(s2, key)
                if changed:
                    core.save(s2)
            s = s2
            if changed:
                g = s["match"]["game"]
                try:
                    side = core.side_of(s, key)
                except core.GameError:
                    side = None
                if side:
                    print(f"[第 {g} 局] 你执 {core.SIDE_CN[side]}，已自动就绪，等对手就位…")
                said.discard("idle")
            elif "idle" not in said:
                print("[等待] 你已就绪，等对手就位…")
                said.add("idle")

        elif st == "countdown":
            if "cd" not in said:
                left = max(0.0, (int(s.get("countdownUntil") or 0) - core.now_ms()) / 1000)
                print(f"[等待] 双方已就绪，倒计时 {left:.1f}s 后开局…")
                said.add("cd")

        elif st == "playing":
            if s["turn"] == core.side_of(s, key):
                g = s["match"]["game"]
                print(f"=== 轮到你了：第 {g} 局 · 第 {len(s['moves']) + 1} 手 · 你执 {addr(s, key)} ===")
                print(core.describe(s, key))
                print(core.render_board(s))
                if s["moves"] and s["moves"][-1]["side"] != core.side_of(s, key):
                    last = s["moves"][-1]
                    print(
                        f"对手上一手：{core.SIDE_CN[last['side']]} "
                        f"{core.coord_text(last['x'], last['y'])}"
                    )
                print(f"TURN {addr(s, key)}")
                return EXIT_MY_TURN
            if "opp" not in said:
                print(f"[等待] 轮到 {core.SIDE_CN.get(s['turn'], '?')}，对手思考中…")
                said.add("opp")

        if time.time() - start > budget:
            print(f"[超时] 等了 {budget:.0f}s 仍未轮到你（status={st}）。")
            print("TIMEOUT 重新执行一次同样的 wait 命令即可，这不代表对局失败。")
            return EXIT_TIMEOUT
        time.sleep(0.4)


def cmd_state(a):
    s = core.tick()
    key = None
    if getattr(a, "name", None):
        key = core.key_of_name(s, a.name) or None
    print(core.describe(s, key))
    print(core.render_board(s))
    d = core.derived(s)
    for k, p in d["players"].items():
        print(
            f"  {p['name']}（{core.SIDE_CN.get(p['side'], '?')}）"
            f" 已下 {p['moves']} 手 · 用时 {core.sec_text(p['thinkMs'])}"
            f" · 最长 {core.sec_text(p['maxThinkMs'])} · 等待 {core.sec_text(p['waitMs'])}"
        )
    if s["moves"]:
        last = s["moves"][-1]
        print(f"最后一手：{core.SIDE_CN[last['side']]} {core.coord_text(last['x'], last['y'])}"
              f"（用时 {core.sec_text(last['ms'])}）")
    if s["status"] == "finished":
        print(core.result_text(s, key))
    return 0


def cmd_stats(a):
    s = core.tick()
    m = s["match"]
    print(core.match_text(s))
    d = core.derived(s)
    print(f"\n本局（第 {m['game']} 局）· 已进行 {core.sec_text(d['elapsedMs'])}")
    for k, p in d["players"].items():
        avg = p["thinkMs"] // p["moves"] if p["moves"] else 0
        print(
            f"  {p['name']}（{core.SIDE_CN.get(p['side'], '?')}）"
            f"\n    手数 {p['moves']} · 用时合计 {core.sec_text(p['thinkMs'])}"
            f" · 平均 {core.sec_text(avg)} · 最长 {core.sec_text(p['maxThinkMs'])}"
            f"\n    等待对手合计 {core.sec_text(p['waitMs'])}"
        )
    if m["history"]:
        print("\n已完成的局：")
        for h in m["history"]:
            print(
                f"  第{h['game']}局 · {h['reason']} · {h['moves']} 手"
                f" · 总时长 {core.sec_text(h['durationMs'])}"
            )
            for k, v in (h.get("seats") or {}).items():
                avg = v["thinkMs"] // v["moves"] if v["moves"] else 0
                print(
                    f"    {v['name']}（{core.SIDE_CN.get(v['side'], '?')}）"
                    f" 用时 {core.sec_text(v['thinkMs'])}（均 {core.sec_text(avg)}"
                    f" / 最长 {core.sec_text(v['maxThinkMs'])}）"
                    f" 等待 {core.sec_text(v['waitMs'])}"
                )
    return 0


def cmd_result(a):
    s = core.tick()
    key = core.key_of_name(s, a.name) if getattr(a, "name", None) else None
    if s["status"] != "finished" or not s.get("result"):
        print("本局尚未结束。")
        print(core.describe(s, key))
        return EXIT_ERROR
    print(core.describe(s, key))
    print(core.result_text(s, key))
    print(core.match_text(s))
    return 0


def cmd_resign(a):
    s0 = core.ensure()
    key = need_key(s0, a)
    with core.FileLock():
        s = core.begin_write()
        core.resign(s, key)
        core.save(s)
    print("已认输。")
    print(core.result_text(s))
    return 0


def cmd_reset(a):
    with core.FileLock():
        s = core.begin_write()
        core.reset_match(s, keep_players=True)
        core.save(s)
    print("已重开系列赛（选手保留，回到第 1 局，双方重新就绪）。")
    return 0


# ---------------------------------------------------------------- 入口


def build_parser():
    p = argparse.ArgumentParser(prog="agent_cli.py", description="五子棋 AI 棋手命令行（系列赛版）")
    sub = p.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("join", help='报名：join --name "模型名" --side black [--short "简称"]')
    q.add_argument("--name", required=True)
    q.add_argument("--side", default="black", help="第 1 局执子颜色，默认 black")
    q.add_argument("--short", default="", help="界面上的简称，不填则按规则自动压缩")
    q.set_defaults(func=cmd_join)

    q = sub.add_parser("ready", help="手动就绪（wait 会自动调用，一般不用单独用）")
    q.add_argument("--name", required=True)
    q.set_defaults(func=cmd_ready)

    q = sub.add_parser("wait", help="阻塞等待轮到自己；局间会自动就绪")
    q.add_argument("--name", required=True)
    q.add_argument("--timeout", type=float, default=480.0, help="最长等待秒数，默认 480")
    q.set_defaults(func=cmd_wait)

    q = sub.add_parser("move", help='落子：move --name "模型名" H8 --note "棋理"')
    q.add_argument("--name", required=True)
    q.add_argument("coord", nargs="*", help="坐标，例如 H8 或 8 8")
    q.add_argument("--note", nargs="*", help="一句话棋理，网页上会显示")
    q.set_defaults(func=cmd_move)

    q = sub.add_parser("state", help="查看当前局面")
    q.add_argument("--name")
    q.set_defaults(func=cmd_state)

    q = sub.add_parser("stats", help="查看系列赛与用时统计")
    q.set_defaults(func=cmd_stats)

    q = sub.add_parser("result", help="查看本局结果")
    q.add_argument("--name")
    q.set_defaults(func=cmd_result)

    q = sub.add_parser("resign", help="认输")
    q.add_argument("--name", required=True)
    q.set_defaults(func=cmd_resign)

    q = sub.add_parser("reset", help="重开整个系列赛（人类用）")
    q.set_defaults(func=cmd_reset)
    return p


def main(argv=None):
    p = build_parser()
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except core.GameError as e:
        return fail(e.code, e.msg)
    except KeyboardInterrupt:
        print("已中断。")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
