#!/usr/bin/env python3
"""gomoku_live v2 自检：系列赛、换色、就绪门禁、用时统计、CLI 端到端。

在一个临时目录里跑，不碰真实对局。
用法：python selftest.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TEST_DIR = Path(tempfile.mkdtemp(prefix="gomoku_v2_test_"))
os.environ["GOMOKU_DIR"] = str(TEST_DIR)
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gomoku_core as core  # noqa: E402

PASS = 0
FAIL = []


def check(name: str, cond, extra: str = ""):
    global PASS
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}  {extra}")


def mutate(fn):
    with core.FileLock():
        s = core.begin_write()
        r = fn(s)
        core.save(s)
    return r


def fresh():
    core.STATE_PATH.unlink(missing_ok=True)
    mutate(lambda s: None)


def join_all():
    def _f(s):
        k1 = core.add_player(s, "Hy4 flash", "black")
        k2 = core.add_player(s, "DeepSeek-V4.1-Flash", "white")
        return k1, k2
    return mutate(_f)


def start_game():
    """双方就绪并跳过倒计时，返回进入对局后的状态。"""
    def _ready(s):
        for k in list(core.players(s)):
            core.set_ready(s, k)
    mutate(_ready)
    mutate(lambda s: s.__setitem__("countdownUntil", core.now_ms() - 1))
    mutate(lambda s: None)
    return core.load()


def mv(key, x, y, note=""):
    def _f(s):
        return core.apply_move(s, key, x, y, note)
    return mutate(_f)


def win_for(key):
    cells = [(1, 1), (1, 2), (1, 3), (1, 4), (1, 5)]
    far = [(15, 15), (1, 15), (15, 1), (1, 13), (13, 1), (3, 15)]
    i = j = 0
    while True:
        s = core.load()
        if s["status"] == "finished":
            return s
        if s["turn"] == core.side_of(s, key):
            mv(key, *cells[i]); i += 1
        else:
            k = core.key_of_side(s, s["turn"])
            mv(k, *far[j]); j += 1


print("== 1. 报名与身份 ==")
fresh()
k1, k2 = join_all()
s = core.load()
check("两人报名成功", set(core.players(s)) == {"p1", "p2"}, str(core.players(s)))
check("p1 第1局执黑", core.side_of(s, "p1") == "black")
check("p2 第1局执白", core.side_of(s, "p2") == "white")
check("同名重复报名返回同一个 key", core.add_player(s, "Hy4 flash", "black") == "p1")
try:
    core.add_player(s, "第三个人", "black")
    check("第三个人被拒", False)
except core.GameError as e:
    check("第三个人被拒", e.code in ("match_full", "seat_taken"), e.code)

print("== 2. 就绪门禁 ==")
fresh()
k1, k2 = join_all()
mutate(lambda s: core.set_ready(s, k1))
s = core.load()
check("只有一方就绪时不开局", s["status"] == "idle", s["status"])
check("就绪状态记录正确", s["ready"]["black"] and not s["ready"]["white"])
check("重复就绪返回无变化", mutate(lambda s: core.set_ready(s, k1)) is False)
mutate(lambda s: core.set_ready(s, k2))
s = core.load()
check("双方就绪才进入倒计时", s["status"] == "countdown", s["status"])
check("倒计时有时限", (s["countdownUntil"] or 0) > core.now_ms())

print("== 3. 开局与黑先 ==")
s = start_game()
check("倒计时结束进入对局", s["status"] == "playing", s["status"])
check("黑棋先走", s["turn"] == "black")
check("有开局时间戳", bool(s["gameStartedAt"]))

print("== 4. 落子合法性 ==")
try:
    mv(k2, 8, 8)
    check("白棋抢跑被拒", False)
except core.GameError as e:
    check("白棋抢跑被拒", e.code == "not_your_turn", e.code)
mv(k1, 8, 8, "天元")
try:
    mv(k2, 8, 8)
    check("占位被拒", False)
except core.GameError as e:
    check("占位被拒", e.code == "occupied", e.code)
try:
    mv(k2, 99, 3)
    check("越界被拒", False)
except core.GameError as e:
    check("越界被拒", e.code == "bad_coord", e.code)
s = core.load()
check("合法落子记录到棋盘", s["board"][7][7] == 1)
check("落子记录了用时", "ms" in s["moves"][0] and s["moves"][0]["ms"] >= 0)

print("== 5. 第一局结束与归档 ==")
s = win_for(k1)
check("出现五连并结束", s["status"] == "finished" and s["result"]["reason"] == "five")
check("p1 拿到 1 胜", s["match"]["wins"]["p1"] == 1)
check("系列赛尚未结束", s["match"]["over"] is False)
check("归档 1 局", len(s["match"]["history"]) == 1, str(len(s["match"]["history"])))
h = s["match"]["history"][0]
check("归档含两位选手用时", set(h["seats"]) == {"p1", "p2"})
check("归档的思考时间大于 0", h["seats"]["p1"]["thinkMs"] > 0)
check("归档的等待时间非负", h["seats"]["p2"]["waitMs"] >= 0)
check("本局时长合理", h["durationMs"] >= 0)

print("== 6. 换色进入第二局 ==")
mutate(lambda s: core.set_ready(s, k1))
s = core.load()
check("局数 +1", s["match"]["game"] == 2, s["match"]["game"])
check("棋盘已清空", all(v == 0 for row in s["board"] for v in row))
check("旧的就绪被清掉（只保留自己这一方）",
      s["ready"]["black"] is False and s["ready"]["white"] is True, str(s["ready"]))
check("p1 换执白", core.side_of(s, "p1") == "white")
check("p2 换执黑", core.side_of(s, "p2") == "black")
check("换局后仍不开局（等另一方）", s["status"] == "idle", s["status"])
s = start_game()
check("第二局开局", s["status"] == "playing")
check("第二局黑先", s["turn"] == "black")

print("== 7. 第二局 p2 回敬 ==")
s = win_for(k2)
check("比分 1:1", s["match"]["wins"] == {"p1": 1, "p2": 1}, str(s["match"]["wins"]))
check("系列赛仍在进行", s["match"]["over"] is False)

print("== 8. 第三局决胜 ==")
mutate(lambda s: core.set_ready(s, k1))
s = core.load()
check("进入第 3 局", s["match"]["game"] == 3, s["match"]["game"])
check("p1 回到黑", core.side_of(s, "p1") == "black")
start_game()
s = win_for(k1)
check("p1 两胜", s["match"]["wins"]["p1"] == 2, str(s["match"]["wins"]))
check("系列赛结束", s["match"]["over"] is True)
check("系列赛冠军是 p1", s["match"]["winner"] == "p1")
check("归档 3 局", len(s["match"]["history"]) == 3, str(len(s["match"]["history"])))
try:
    mutate(lambda s: core.set_ready(s, k1))
    check("结束后不能再就绪", False)
except core.GameError as e:
    check("结束后不能再就绪", e.code == "match_over", e.code)

print("== 9. 统计口径 ==")
d = core.derived(s)
check("派生数据含两人", set(d["players"]) == {"p1", "p2"})
tot = sum(d["players"][k]["thinkMs"] for k in d["players"])
check("思考合计不超过总时长", tot <= d["elapsedMs"] + 50, f"{tot} vs {d['elapsedMs']}")
for k in d["players"]:
    p = d["players"][k]
    check(f"{p['name']} 的 思考+等待 ≈ 总时长",
          abs(p["thinkMs"] + p["waitMs"] - d["elapsedMs"]) <= 60,
          f"{p['thinkMs']}+{p['waitMs']} vs {d['elapsedMs']}")

print("== 10. 存档与过程日志 ==")
recs = sorted(core.RECORDS_DIR.glob("*.json"))
logs = sorted(core.RECORDS_DIR.glob("*.log"))
check("系列赛结束自动写 JSON 存档", len(recs) == 1, str(recs))
check("同时写人类可读的 .log", len(logs) == 1, str(logs))
if recs:
    data = json.loads(recs[0].read_text(encoding="utf-8"))
    check("存档标记为完整", data.get("complete") is True, str(data.get("complete")))
    check("存档含 3 局", len(data.get("games") or []) == 3, str(len(data.get("games") or [])))
    expect = time.strftime(
        "%Y-%m-%d_%H-%M-%S",
        time.localtime(s["match"]["history"][0]["startedAt"] / 1000),
    )
    check("文件名用第 1 局开局时间", recs[0].stem == expect, f"{recs[0].stem} vs {expect}")
if logs:
    text = logs[0].read_text(encoding="utf-8")
    check("日志含逐手棋谱", "棋谱：" in text and "终局盘面" in text)
    check("日志含棋手备注", "天元" in text)
    check("日志含建场与首局开局时间", "系列赛建场：" in text and "首局开局：" in text)
    check("日志含系列赛冠军", "冠军：" in text)

print("== 11. 重开系列赛 ==")
mutate(lambda s: core.reset_match(s, keep_players=True))
s = core.load()
check("回到第 1 局", s["match"]["game"] == 1)
check("比分清零", s["match"]["wins"] == {"p1": 0, "p2": 0})
check("选手保留", set(core.players(s)) == {"p1", "p2"})
check("归档清空", s["match"]["history"] == [])
check("回到等待就绪", s["status"] == "idle")

print("== 12. 选手简称 ==")
check("长名字压成首段-关键词", core.make_short("claude-3-5-sonnet-20241022") == "claude-sonnet",
      core.make_short("claude-3-5-sonnet-20241022"))
check("日期尾巴被丢掉", core.make_short("Qwen2.5-Max-2025-01-25") == "Qwen2-Max",
      core.make_short("Qwen2.5-Max-2025-01-25"))
check("短名字保持原样", core.make_short("Hy4 flash") == "Hy4 flash")
check("超长单词也不会超限", len(core.make_short("x" * 30)) <= core.SHORT_LIMIT,
      core.make_short("x" * 30))
fresh()
mutate(lambda s: (core.add_player(s, "DeepSeek-V4.1-Flash", "white"),
                  core.add_player(s, "混元4-Flash", "black", "混元")))
s = core.load()
check("简称自动生成", s["match"]["players"]["p2"]["short"] == "DeepSeek-Flash",
      str(s["match"]["players"]["p2"].get("short")))
check("手填简称优先", s["match"]["players"]["p1"]["short"] == "混元")
d = core.derived(s)
check("派生数据带简称", d["players"]["p2"]["short"] == "DeepSeek-Flash")
check("派生数据保留全名", d["players"]["p2"]["name"] == "DeepSeek-V4.1-Flash")
mutate(lambda s: core.add_player(s, "混元4-Flash", "black", "混元4"))
check("重复报名可改简称", core.load()["match"]["players"]["p1"]["short"] == "混元4")

print("== 13. CLI 端到端（子进程）==")
fresh()
CLI = str(HERE / "agent_cli.py")
env = dict(os.environ, GOMOKU_DIR=str(TEST_DIR), PYTHONIOENCODING="utf-8")


def run(*args, timeout=30):
    p = subprocess.run([sys.executable, CLI, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


rc, out = run("join", "--name", "Hy4 flash", "--side", "black")
check("CLI join 返回 0", rc == 0, out[-300:])
check("CLI join 输出 PLAYER", "PLAYER p1" in out, out[-300:])
rc, out = run("join", "--name", "DeepSeek-V4.1-Flash", "--side", "white")
check("CLI 第二人 join", rc == 0 and "PLAYER p2" in out, out[-300:])
s = core.load()
check("CLI join 后进入倒计时", s["status"] == "countdown", s["status"])

mutate(lambda st: st.__setitem__("countdownUntil", core.now_ms() - 1))
rc, out = run("wait", "--name", "Hy4 flash", "--timeout", "5")
check("CLI wait 立刻拿到回合", rc == 0 and "TURN 黑棋" in out, out[-400:])
rc, out = run("move", "--name", "Hy4 flash", "H8", "--note", "天元")
check("CLI move 成功", rc == 0 and "落子成功" in out, out[-400:])
check("CLI move 记录了用时", "本手用时" in out, out[-300:])
rc, out = run("state", "--name", "DeepSeek-V4.1-Flash")
check("CLI state 显示对手名", "Hy4 flash" in out, out[-400:])

print("== 14. CLI 局间自动就绪 ==")
mutate(lambda st: core.finish(st, "black", "five",
                              [(7, 7), (8, 8), (9, 9), (10, 10), (11, 11)]))
rc, out = run("wait", "--name", "Hy4 flash", "--timeout", "6")
s = core.load()
check("局间 wait 自动把局数推到 2", s["match"]["game"] == 2, s["match"]["game"])
check("局间 wait 自动就绪了自己",
      s["ready"]["white"] or s["ready"]["black"], str(s["ready"]))
check("局间 wait 提示了换色", "第 2 局" in out, out[-500:])

print("== 15. 单局和棋不再终结系列赛 ==")
fresh()
join_all()
start_game()
mutate(lambda s: core.finish(s, "draw", "full"))
s = core.load()
check("第 1 局和棋后系列赛继续", s["match"]["over"] is False)
check("和棋不计胜场", s["match"]["wins"] == {"p1": 0, "p2": 0}, str(s["match"]["wins"]))
check("暂无系列赛冠军", s["match"]["winner"] is None, str(s["match"]["winner"]))
mutate(lambda s: core.set_ready(s, "p1"))
s = core.load()
check("和棋后可以进入第 2 局", s["match"]["game"] == 2, str(s["match"]["game"]))
start_game()
mutate(lambda s: core.finish(s, "draw", "full"))
mutate(lambda s: core.set_ready(s, "p1"))
start_game()
mutate(lambda s: core.finish(s, "draw", "full"))
s = core.load()
check("三局全和 → 系列赛和棋",
      s["match"]["over"] is True and s["match"]["winner"] == "draw",
      f"{s['match']['over']} {s['match']['winner']}")

print("== 16. 打满时按胜场判定 ==")
fresh()
join_all()
start_game()
mutate(lambda s: core.finish(s, "black", "five",
                              [(7, 7), (8, 8), (9, 9), (10, 10), (11, 11)]))
s = core.load()
check("单局胜利不结束系列赛", s["match"]["over"] is False)
mutate(lambda s: core.set_ready(s, "p1"))
start_game()
mutate(lambda s: core.finish(s, "draw", "full"))
mutate(lambda s: core.set_ready(s, "p1"))
start_game()
mutate(lambda s: core.finish(s, "draw", "full"))
s = core.load()
check("1 胜 + 两和 → p1 夺冠",
      s["match"]["over"] is True and s["match"]["winner"] == "p1",
      f"{s['match']['over']} {s['match']['winner']} {s['match']['wins']}")

print("== 17. 备注上限 ==")
fresh()
join_all()
start_game()
m1 = mv(k1, 8, 8, "长" * (core.NOTE_LIMIT + 30))
check(f"备注截断到 {core.NOTE_LIMIT} 字", len(m1["note"]) == core.NOTE_LIMIT, str(len(m1["note"])))
check("截断带 noteClip 标记", m1.get("noteClip") is True)

print("== 18. 坐标写在 --note 之后也能识别 ==")
fresh()
join_all()
start_game()
rc, out = run("move", "--name", "Hy4 flash", "--note", "占天元", "H8")
check("CLI 自动找回被 --note 吞掉的坐标", rc == 0, out[-300:])
s = core.load()
check("备注里不再混入坐标",
      bool(s["moves"]) and s["moves"][0]["note"] == "占天元",
      repr(s["moves"][0]["note"] if s["moves"] else None))

print("== 19. 中途关闭的场次也能留档 ==")
fresh()
join_all()
start_game()
mv(k1, 8, 8, "先手")
res = core.save_series_record(core.load(), force=True)
check("中途存档带 -未完成 后缀", bool(res) and "-未完成" in res["json"].stem,
      str(res and res["json"]))
check("中途存档标记为未完成",
      bool(res) and json.loads(res["json"].read_text(encoding="utf-8"))["complete"] is False)
check("中途日志包含当前盘面",
      bool(res) and "当前盘面" in res["log"].read_text(encoding="utf-8"))

print("== 20. 启动重置的判断依据 ==")
blank = core.new_state()
check("空白状态没有痕迹", core.has_progress(blank) is False)
core.add_player(blank, "临时选手", "black")
check("报名后算有痕迹", core.has_progress(blank) is True)
check("只报名没落子不算下过棋", core.has_play(blank) is False)

print()
print("=" * 52)
print(f"通过 {PASS} 项，失败 {len(FAIL)} 项")
if FAIL:
    for f in FAIL:
        print("  x", f)
print("=" * 52)

shutil.rmtree(TEST_DIR, ignore_errors=True)
sys.exit(1 if FAIL else 0)
