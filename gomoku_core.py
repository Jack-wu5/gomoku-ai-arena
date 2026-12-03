"""gomoku_live v2 核心：系列赛状态、文件锁、落子、胜负判定与用时统计。

与 v1 的区别：
  · 一场「系列赛」（best-of-3）里包含多局，每局交换黑白；
  · 选手用 key（p1/p2）标识，颜色由「局数」推导，选手自己不用记颜色；
  · 每手记录思考用时，每局结束时一并归档，可统计「思考 / 等待」时间。

server.py（给浏览器看）和 agent_cli.py（给 AI 棋手用）共用本模块，
所以状态文件的每一次修改都在同一把文件锁里完成，两个进程不会互相覆盖。
"""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import time
import unicodedata
from pathlib import Path

ROOT = Path(os.environ.get("GOMOKU_DIR") or Path(__file__).resolve().parent)
STATE_PATH = ROOT / "state.json"
LOCK_PATH = ROOT / ".lock"
RECORDS_DIR = ROOT / "records"   # 系列赛打完后的存档目录，不影响下次启动是否全新

SCHEMA = 2
N = 15                 # 棋盘路数
BEST_OF = 3            # 三局两胜
COUNTDOWN_MS = 3000    # 双方就绪后的 3-2-1 倒计时
NOTE_LIMIT = 500       # 单条备注的上限（超过会截断，并在记录里标记 noteClip）
BLACK, WHITE = "black", "white"
EMPTY, BLACK_V, WHITE_V = 0, 1, 2
COLS = "ABCDEFGHIJKLMNO"
DIRS = ((1, 0), (0, 1), (1, 1), (1, -1))

STATUS_CN = {"idle": "等待准备", "countdown": "倒计时", "playing": "对局中", "finished": "本局结束"}
SIDE_CN = {BLACK: "黑棋", WHITE: "白棋"}
KEYS = ("p1", "p2")


class GameError(Exception):
    """可以回给调用方看的业务错误。"""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code
        self.msg = msg


def now_ms() -> int:
    return int(time.time() * 1000)


def other(side: str) -> str:
    return WHITE if side == BLACK else BLACK


def coord_text(x: int, y: int) -> str:
    return f"{COLS[x - 1]}{y}"


def sec_text(ms) -> str:
    ms = max(0, int(ms or 0))
    if ms < 60000:
        return f"{ms / 1000:.1f}s"
    return f"{ms // 60000}m{int(ms % 60000 / 1000):02d}s"


# ---------------------------------------------------------------- 文件锁


class FileLock:
    """用「原子创建目录」实现跨进程互斥；长时间残留的锁会被判为陈旧并清理。"""

    def __init__(self, timeout: float = 20.0, stale: float = 45.0):
        self.path = LOCK_PATH
        self.timeout = timeout
        self.stale = stale

    def __enter__(self):
        # 对局目录可能还不存在（首次运行 / 用 GOMOKU_DIR 指到新目录）：
        # 不先建出来，下面的 os.mkdir(.lock) 会一直失败并空转。
        try:
            ROOT.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise GameError("lock_error", f"无法创建对局目录 {ROOT}：{e}")
        start = time.time()
        while True:
            try:
                os.mkdir(self.path)
                try:
                    (self.path / "owner").write_text(
                        f"{os.getpid()} {time.time():.3f}", encoding="utf-8"
                    )
                except OSError:
                    pass
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        shutil.rmtree(self.path, ignore_errors=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() - start > self.timeout:
                    raise GameError("lock_timeout", "写锁等待超时，请稍后重试")
                time.sleep(0.02 + random.random() * 0.04)
            except OSError as e:
                if time.time() - start > self.timeout:
                    raise GameError("lock_error", f"创建写锁失败：{e}")
                time.sleep(0.05)

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)
        return False


# ---------------------------------------------------------------- 状态骨架


def blank_board():
    return [[EMPTY] * N for _ in range(N)]


def blank_match(best_of: int = BEST_OF) -> dict:
    return {
        "bestOf": best_of,
        "game": 1,
        "players": {},      # key -> {"name", "side0", "joinedAt"}
        "wins": {},         # key -> 局数
        "history": [],
        "over": False,
        "winner": None,     # key 或 "draw"
        "createdAt": now_ms(),
    }


def new_state() -> dict:
    ts = now_ms()
    return {
        "schema": SCHEMA,
        "n": N,
        "match": blank_match(),
        "status": "idle",
        "ready": {BLACK: False, WHITE: False},
        "turn": None,
        "board": blank_board(),
        "moves": [],
        "countdownUntil": None,
        "turnStartedAt": None,
        "gameStartedAt": None,
        "result": None,
        "seq": 0,
        "stats": {},
        "notes": [],
        "createdAt": ts,
        "updatedAt": ts,
    }


def load() -> dict:
    if not STATE_PATH.exists():
        return new_state()
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return new_state()
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return new_state()

    base = new_state()
    for k, v in base.items():
        raw.setdefault(k, v)
    board = raw.get("board")
    ok = (
        isinstance(board, list)
        and len(board) == N
        and all(isinstance(r, list) and len(r) == N for r in board)
    )
    if not ok:
        raw["board"] = blank_board()
        raw["moves"] = []
    if not isinstance(raw.get("match"), dict):
        raw["match"] = blank_match()
    m = raw["match"]
    for k, v in blank_match().items():
        m.setdefault(k, v)
    if not isinstance(m.get("players"), dict):
        m["players"] = {}
    if not isinstance(m.get("wins"), dict):
        m["wins"] = {}
    for k in m["players"]:
        m["wins"].setdefault(k, 0)
    if not isinstance(m.get("history"), list):
        m["history"] = []
    if not isinstance(raw.get("ready"), dict):
        raw["ready"] = {BLACK: False, WHITE: False}
    for k in (BLACK, WHITE):
        raw["ready"].setdefault(k, False)
    if not isinstance(raw.get("stats"), dict):
        raw["stats"] = {}
    if not isinstance(raw.get("notes"), list):
        raw["notes"] = []
    return raw


def save(s: dict) -> dict:
    s["updatedAt"] = now_ms()
    s["seq"] = int(s.get("seq") or 0) + 1
    ROOT.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_name(f"state.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_PATH)
    return s


def ensure() -> dict:
    """确保 state.json 存在且是最新结构（服务启动、CLI 首次调用时用）。"""
    if STATE_PATH.exists():
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("schema") == SCHEMA:
                return raw
        except (OSError, ValueError):
            pass
    with FileLock():
        s = load()
        save(s)
    return s


def tick() -> dict:
    """把到点的倒计时推进成「对局中」。任何一次请求都可以顺手调用。"""
    s = load()
    if s["status"] == "countdown" and now_ms() >= int(s.get("countdownUntil") or 0):
        with FileLock():
            s = load()
            if s["status"] == "countdown" and now_ms() >= int(s.get("countdownUntil") or 0):
                _begin_play(s)
                save(s)
    return s


def begin_write() -> dict:
    """在锁内取最新状态，并把到点的倒计时顺手推进成「对局中」。

    必须在 FileLock 内调用：否则倒计时刚结束那一瞬间提交的落子会被误判成未开局。
    """
    s = load()
    if s["status"] == "countdown" and now_ms() >= int(s.get("countdownUntil") or 0):
        _begin_play(s)
    return s


def _begin_play(s: dict):
    s["status"] = "playing"
    s["turn"] = BLACK
    s["turnStartedAt"] = now_ms()
    s["gameStartedAt"] = s["turnStartedAt"]
    s["countdownUntil"] = None


# ---------------------------------------------------------------- 选手与颜色


def players(s: dict) -> dict:
    return s["match"]["players"]


def side_of(s: dict, key: str) -> str:
    """选手在本局的颜色：第一局按报名时的 side0，之后每局互换。"""
    p = players(s).get(key)
    if not p:
        raise GameError("no_player", f"没有这位选手：{key}（先执行 join）")
    return p["side0"] if int(s["match"]["game"]) % 2 == 1 else other(p["side0"])


def key_of_side(s: dict, side: str):
    for k in players(s):
        if side_of(s, k) == side:
            return k
    return None


def key_of_name(s: dict, name: str):
    name = (name or "").strip()
    for k, p in players(s).items():
        if p.get("name") == name:
            return k
    return None


def player_label(s: dict, key: str) -> str:
    p = players(s).get(key) or {}
    name = p.get("name") or key
    try:
        return f"{name}（{SIDE_CN[side_of(s, key)]}）"
    except GameError:
        return name


SHORT_LIMIT = 14       # 界面显示用的简称上限（字符数）


def make_short(name: str, limit: int = SHORT_LIMIT) -> str:
    """把过长的模型名压成一个适合在界面上显示的简称。

    规则：不超过 limit 就原样返回；否则取「首段-关键词」，
    关键词优先取最后一个非纯数字的片段——版本名的尾巴常常是日期或构建号，
    那一截信息量最低，正好可以丢掉。
    """
    n = (name or "").strip()
    if len(n) <= limit:
        return n
    words = [w for w in re.split(r"[-_\s./]+", n) if w]
    if len(words) >= 2:
        tail = next((w for w in reversed(words[1:]) if not w.isdigit()), "")
        if tail:
            cand = words[0] + "-" + tail
            if len(cand) <= limit:
                return cand
        if len(words[0]) <= limit:
            return words[0]
    return n[: max(1, limit - 1)] + "…"


def add_player(s: dict, name: str, side0: str = BLACK, short: str = "") -> str:
    """报名：同名的再报一次返回原来的 key；名额满了直接报错。"""
    name = (name or "").strip()[:40]
    short = (short or "").strip()[:20]
    if not name:
        raise GameError("bad_name", "选手名不能为空")
    if side0 not in (BLACK, WHITE):
        raise GameError("bad_side", f"颜色只能是 black 或 white，收到 {side0!r}")
    m = s["match"]
    exist = key_of_name(s, name)
    if exist:
        # 同名但想坐另一边的席位：说明是「两个同名选手」，不能当成重连
        if m["players"][exist].get("side0") != side0:
            raise GameError(
                "name_taken",
                f"选手名「{name}」已经在{SIDE_CN[m['players'][exist]['side0']]}方了；"
                f"如果你们是同一个模型，请在名字后面加后缀区分（例如 {name}-A）",
            )
        # 重复报名时允许补上/修改简称，不另开一局
        if short:
            m["players"][exist]["short"] = short
        elif not m["players"][exist].get("short"):
            m["players"][exist]["short"] = make_short(name)
        return exist
    if len(m["players"]) >= 2:
        raise GameError("match_full", "这一场已经有两名选手了（重开系列赛才能换人）")
    for p in m["players"].values():
        if p.get("side0") == side0:
            raise GameError("seat_taken", f"{SIDE_CN[side0]}位已被 {p['name']} 占了")
    key = "p1" if side0 == BLACK else "p2"
    if key in m["players"]:
        raise GameError("seat_taken", f"{SIDE_CN[side0]}位已被占用")
    m["players"][key] = {
        "name": name,
        "short": short or make_short(name),
        "side0": side0,
        "joinedAt": now_ms(),
    }
    m["wins"][key] = int(m["wins"].get(key) or 0)
    s["stats"][key] = {"moves": 0, "thinkMs": 0, "maxThinkMs": 0}
    return key


# ---------------------------------------------------------------- 局间推进


def _reset_game_fields(s: dict):
    s["status"] = "idle"
    s["ready"] = {BLACK: False, WHITE: False}
    s["turn"] = None
    s["board"] = blank_board()
    s["moves"] = []
    s["countdownUntil"] = None
    s["turnStartedAt"] = None
    s["gameStartedAt"] = None
    s["result"] = None
    s["notes"] = []
    s["stats"] = {k: {"moves": 0, "thinkMs": 0, "maxThinkMs": 0} for k in players(s)}


def advance_game(s: dict):
    """本局结束后进入下一局：局数 +1（颜色随之互换），棋盘与就绪状态清空。"""
    s["match"]["game"] = int(s["match"]["game"]) + 1
    _reset_game_fields(s)


def reset_match(s: dict, keep_players: bool = True):
    """重开整个系列赛（默认保留选手，颜色从第一局重新开始）。"""
    old = players(s)
    fresh = new_state()
    s.clear()
    s.update(fresh)
    if keep_players:
        s["match"]["players"] = old
        s["match"]["wins"] = {k: 0 for k in old}
        s["stats"] = {k: {"moves": 0, "thinkMs": 0, "maxThinkMs": 0} for k in old}
    return s


# ---------------------------------------------------------------- 对局动作


def set_ready(s: dict, key: str) -> bool:
    """把某位选手置为就绪，返回状态是否有变化（无变化时调用方不必写盘）。

    · 上一局刚结束时，会先把这一局推进成下一局（颜色随之互换）再就绪；
    · 已进入倒计时 / 对局中则幂等返回 False。
    """
    if key not in players(s):
        raise GameError("no_player", "还没有报名，先执行 join")
    if s["match"]["over"]:
        raise GameError("match_over", "系列赛已经结束，先重开系列赛")
    if s["status"] == "finished":
        advance_game(s)
        changed = True
    else:
        changed = False
    if s["status"] in ("countdown", "playing"):
        return changed
    side = side_of(s, key)
    if s["ready"].get(side):
        return changed
    s["ready"][side] = True
    changed = True
    if s["ready"][BLACK] and s["ready"][WHITE]:
        s["status"] = "countdown"
        s["countdownUntil"] = now_ms() + COUNTDOWN_MS
    return changed


def apply_move(s: dict, key: str, x: int, y: int, note: str = "") -> dict:
    if key not in players(s):
        raise GameError("no_player", "还没有报名，先执行 join")
    side = side_of(s, key)
    if s["status"] != "playing":
        raise GameError("not_playing", f"当前不是对局中（{STATUS_CN.get(s['status'], s['status'])}）")
    if s["turn"] != side:
        raise GameError("not_your_turn", f"现在轮到 {SIDE_CN.get(s['turn'], '?')}，还没到你")
    if not (1 <= x <= N and 1 <= y <= N):
        raise GameError("bad_coord", f"坐标超出棋盘：({x},{y})，范围是 1..{N}")
    if s["board"][y - 1][x - 1] != EMPTY:
        raise GameError("occupied", f"({coord_text(x, y)}) 已经有棋子了")

    ts = now_ms()
    think = max(0, ts - int(s["turnStartedAt"] or ts))
    s["board"][y - 1][x - 1] = BLACK_V if side == BLACK else WHITE_V
    text = (note or "").strip()
    mv = {
        "i": len(s["moves"]) + 1,
        "side": side,
        "key": key,
        "x": x,
        "y": y,
        "ts": ts,
        "ms": think,
        "note": text[:NOTE_LIMIT],
        "noteClip": len(text) > NOTE_LIMIT,
    }
    s["moves"].append(mv)
    st = s["stats"].setdefault(key, {"moves": 0, "thinkMs": 0, "maxThinkMs": 0})
    st["moves"] = int(st.get("moves") or 0) + 1
    st["thinkMs"] = int(st.get("thinkMs") or 0) + think
    st["maxThinkMs"] = max(int(st.get("maxThinkMs") or 0), think)

    line = winning_line(s["board"], x - 1, y - 1, side)
    if line:
        finish(s, side, "five", line)
    elif len(s["moves"]) >= N * N:
        finish(s, "draw", "full", None)
    else:
        s["turn"] = other(side)
        s["turnStartedAt"] = now_ms()
    return mv


def winning_line(board, x: int, y: int, side: str):
    """x、y 是 0 基下标；返回构成五连的 0 基坐标列表，没有则 None。"""
    v = BLACK_V if side == BLACK else WHITE_V
    for dx, dy in DIRS:
        cells = [(x, y)]
        for sgn in (1, -1):
            cx, cy = x + dx * sgn, y + dy * sgn
            while 0 <= cx < N and 0 <= cy < N and board[cy][cx] == v:
                cells.append((cx, cy))
                cx += dx * sgn
                cy += dy * sgn
        if len(cells) >= 5:
            return sorted(cells)
    return None


def finish(s: dict, winner: str, reason: str, line=None):
    ts = now_ms()
    s["status"] = "finished"
    s["turn"] = None
    s["countdownUntil"] = None
    s["result"] = {
        "winner": winner,
        "reason": reason,
        "line": [[x + 1, y + 1] for x, y in (line or [])],
        "at": ts,
    }
    m = s["match"]
    if winner != "draw":
        key = key_of_side(s, winner)
        if key:
            m["wins"][key] = int(m["wins"].get(key) or 0) + 1

    # 系列赛只在「有人拿到赛点」或「局数打满」时才结束。
    # 单局和棋（棋盘下满）不再直接把整场判和：先继续下一局，打满后按胜场比较。
    need = int(m["bestOf"]) // 2 + 1
    leaders = [k for k, v in m["wins"].items() if int(v or 0) >= need]
    if leaders:
        m["over"] = True
        m["winner"] = leaders[0]
    elif int(m["game"]) >= int(m["bestOf"]):
        m["over"] = True
        top = max([int(v or 0) for v in m["wins"].values()] or [0])
        top_keys = [k for k, v in m["wins"].items() if int(v or 0) == top]
        m["winner"] = top_keys[0] if (top > 0 and len(top_keys) == 1) else "draw"
    else:
        m["winner"] = None
    m["history"].append(_archive_game(s, winner, reason, line, ts))
    if m["over"]:
        save_series_record(s)


def _archive_game(s: dict, winner: str, reason: str, line, ts: int) -> dict:
    m = s["match"]
    start = int(s.get("gameStartedAt") or ts)
    dur = max(0, ts - start)
    seats = {}
    for k in players(s):
        st = s["stats"].get(k) or {}
        think = int(st.get("thinkMs") or 0)
        seats[k] = {
            "name": (players(s).get(k) or {}).get("name") or k,
            "short": (players(s).get(k) or {}).get("short")
            or make_short((players(s).get(k) or {}).get("name") or k),
            "side": (players(s).get(k) or {}).get("side0") if int(m["game"]) % 2 == 1
            else other((players(s).get(k) or {}).get("side0")),
            "moves": int(st.get("moves") or 0),
            "thinkMs": think,
            "maxThinkMs": int(st.get("maxThinkMs") or 0),
            "waitMs": max(0, dur - think),
        }
    return {
        "game": int(m["game"]),
        "winner": winner,
        "winnerKey": None if winner == "draw" else key_of_side(s, winner),
        "reason": reason,
        "moves": len(s["moves"]),
        "line": [[x + 1, y + 1] for x, y in (line or [])],
        "record": [dict(mv) for mv in s["moves"]],
        "startedAt": start,
        "endedAt": ts,
        "durationMs": dur,
        "seats": seats,
    }


def has_progress(s: dict) -> bool:
    """这份 state 里有没有留下过对局痕迹（启动时是否要重置的判断依据）。"""
    m = s.get("match") or {}
    return bool(m.get("players") or m.get("history") or s.get("moves") or s.get("notes"))


def has_play(s: dict) -> bool:
    """有没有真正下过棋：只报名、没落子的场次不值得存档。"""
    return bool(s.get("moves") or ((s.get("match") or {}).get("history")))


def series_anchor_ms(s: dict) -> int:
    """存档时间戳：优先第 1 局真正开局的时间，其次当前局，最后建场时间。"""
    hist = (s.get("match") or {}).get("history") or []
    if hist and hist[0].get("startedAt"):
        return int(hist[0]["startedAt"])
    for v in (s.get("gameStartedAt"), (s.get("match") or {}).get("createdAt")):
        if v:
            return int(v)
    return now_ms()


def _record_identity(p: Path):
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return int(raw.get("seriesStartedAt") or 0)
    except (OSError, ValueError, TypeError):
        return None


def find_series_record(s: dict):
    """同一场系列赛已经存过档就沿用那份文件，避免升级后重复建档。"""
    ident = int((s.get("match") or {}).get("createdAt") or 0)
    if not ident or not RECORDS_DIR.exists():
        return None
    for p in sorted(RECORDS_DIR.glob("*.json")):
        if _record_identity(p) == ident:
            return p
    return None


def record_base(s: dict) -> str:
    """存档文件的主名：按第 1 局开局时间；未打完的场次加 -未完成 后缀。"""
    m = s.get("match") or {}
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(series_anchor_ms(s) / 1000))
    if not m.get("over"):
        stamp += "-未完成"
    ident = int(m.get("createdAt") or 0)
    i = 1
    while i < 100:
        base = stamp if i == 1 else f"{stamp}-{i}"
        p = RECORDS_DIR / f"{base}.json"
        if not p.exists() or _record_identity(p) == ident:
            return base
        i += 1
    return f"{stamp}-{now_ms()}"


REASON_CN = {"five": "五连", "full": "棋盘已满", "resign": "对手认输", "unfinished": "未下完"}


def _ts_text(ms) -> str:
    if not ms:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ms) / 1000))


def _seat(g: dict, side: str) -> dict:
    for v in (g.get("seats") or {}).values():
        if v.get("side") == side:
            return v
    return {}


def _pad(text, width: int) -> str:
    """按终端显示宽度补空格（中文按 2 列算），让日志里的棋谱列对齐。"""
    text = str(text)
    w = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    return text + " " * max(0, width - w)


def _board_text(moves) -> str:
    grid = [["·"] * N for _ in range(N)]
    for mv in moves:
        x, y = int(mv["x"]), int(mv["y"])
        if 1 <= x <= N and 1 <= y <= N:
            grid[y - 1][x - 1] = "●" if mv.get("side") == BLACK else "○"
    lines = ["     " + " ".join(COLS)]
    for y in range(N):
        lines.append(f"{y + 1:>3}  " + " ".join(grid[y]))
    return "\n".join(lines)


def _log_game(out: list, g: dict):
    out.append("")
    out.append(f"第 {g.get('game')} 局")
    started, ended = int(g.get("startedAt") or 0), int(g.get("endedAt") or 0)
    dur = int(g.get("durationMs") or 0)
    if ended:
        clock = time.strftime("%H:%M:%S", time.localtime(ended / 1000))
        out.append(f"  时间：{_ts_text(started)} → {clock}（{sec_text(dur)}）")
    else:
        out.append(f"  时间：{_ts_text(started)} → 未结束（已进行 {sec_text(dur)}）")
    b, w = _seat(g, BLACK), _seat(g, WHITE)
    out.append(f"  黑棋：{b.get('name') or '—'}　白棋：{w.get('name') or '—'}")
    reason = REASON_CN.get(g.get("reason"), g.get("reason") or "")
    if g.get("winner") == "draw":
        out.append(f"  结果：和棋（{reason}）" if reason else "  结果：和棋")
    elif g.get("winner") in (BLACK, WHITE):
        win_name = _seat(g, g["winner"]).get("name") or g["winner"]
        out.append(
            f"  结果：{SIDE_CN.get(g['winner'], g['winner'])}获胜（{reason}）　胜者：{win_name}"
        )
    else:
        out.append("  结果：未分胜负（本局未下完）")
    line = g.get("line") or []
    if line:
        out.append("  五连：" + " ".join(coord_text(x, y) for x, y in line))
    parts = []
    for v in (b, w):
        if not v:
            continue
        n = int(v.get("moves") or 0)
        th = int(v.get("thinkMs") or 0)
        avg = th // n if n else 0
        parts.append(
            f"{v.get('name') or '—'} {sec_text(th)} / {n} 手"
            f"（均 {sec_text(avg)}，最长 {sec_text(v.get('maxThinkMs'))}）"
        )
    if parts:
        out.append("  用时：" + " ／ ".join(parts))
    record = g.get("record") or []
    if record:
        out.append("  棋谱：")
        for mv in record:
            side = mv.get("side")
            seat = b if side == BLACK else w
            name = (seat.get("short") or seat.get("name") or "—") if seat else "—"
            mark = "●" if side == BLACK else "○"
            note = (mv.get("note") or "").strip()
            if mv.get("noteClip"):
                note += "（备注已截断）"
            out.append(
                f"    {int(mv.get('i') or 0):>3}. {mark} {_pad(name, 14)} "
                f"{_pad(coord_text(int(mv['x']), int(mv['y'])), 3)} {sec_text(mv.get('ms')):>7}  {note}"
            )
    label = "终局盘面" if ended else "当前盘面"
    out.append(f"  {label}（● 黑 / ○ 白 / · 空）：")
    for ln in _board_text(record).splitlines():
        out.append("  " + ln)


def series_log_text(s: dict) -> str:
    """人类可读的过程日志（与 .json 同名，内容包含逐手棋谱、用时与备注）。"""
    m = s["match"]
    out = ["五子棋 AI 系列赛 · 过程日志", "=" * 60]
    need = int(m.get("bestOf") or 3) // 2 + 1
    if int(m.get("bestOf") or 3) == 3:
        out.append("赛制：三局两胜")
    else:
        out.append(f"赛制：{m.get('bestOf')} 局 {need} 胜制")
    out.append(f"系列赛建场：{_ts_text(m.get('createdAt'))}")
    hist0 = m.get("history") or []
    if hist0 and hist0[0].get("startedAt"):
        out.append(f"首局开局：{_ts_text(hist0[0].get('startedAt'))}")
    elif s.get("gameStartedAt"):
        out.append(f"首局开局：{_ts_text(s.get('gameStartedAt'))}")
    out.append(f"最后存档：{_ts_text(now_ms())}")
    out.append("状态：系列赛已结束" if m.get("over") else "状态：系列赛未打完（本份为中途存档）")
    names = {k: (p.get("name") or k) for k, p in (m.get("players") or {}).items()}
    pairs = [
        f"{names[k]} {int((m.get('wins') or {}).get(k) or 0)}"
        for k in ("p1", "p2")
        if k in names
    ]
    if pairs:
        out.append("比分：" + " : ".join(pairs))
    if m.get("over"):
        if m.get("winner") == "draw":
            out.append("结果：系列赛和棋")
        else:
            out.append(f"冠军：{names.get(m.get('winner')) or m.get('winner') or '—'}")
    hist = m.get("history") or []
    if hist:
        total_moves = sum(int(h.get("moves") or 0) for h in hist)
        first = int(hist[0].get("startedAt") or 0)
        last = int(hist[-1].get("endedAt") or 0)
        out.append(f"已完成：{len(hist)} 局 / {total_moves} 手")
        if first and last:
            clock = time.strftime("%H:%M:%S", time.localtime(last / 1000))
            out.append(f"对弈跨度：{_ts_text(first)} → {clock}（{sec_text(last - first)}）")
        for k in ("p1", "p2"):
            if k not in names:
                continue
            th = sum(int(((h.get("seats") or {}).get(k) or {}).get("thinkMs") or 0) for h in hist)
            mv = sum(int(((h.get("seats") or {}).get(k) or {}).get("moves") or 0) for h in hist)
            avg = th // mv if mv else 0
            out.append(
                f"用时（含工具往返）：{names[k]} {sec_text(th)} / {mv} 手（均 {sec_text(avg)}）"
            )
    for h in hist:
        _log_game(out, h)
    if s.get("status") == "playing" and s.get("moves"):
        d = derived(s)
        _log_game(
            out,
            {
                "game": int(m.get("game") or 0),
                "winner": None,
                "reason": "unfinished",
                "moves": len(s["moves"]),
                "line": [],
                "record": s["moves"],
                "startedAt": s.get("gameStartedAt"),
                "endedAt": None,
                "durationMs": elapsed_ms(s),
                "seats": d.get("players") or {},
            },
        )
    out.append("")
    out.append("-" * 60)
    out.append("由 gomoku_live 自动生成；同名 .json 是含全部结构化字段的机器存档。")
    return "\n".join(out) + "\n"


def save_series_record(s: dict, force: bool = True):
    """把整场系列赛写成 records/<时间>.json 和同名 .log。

    force=False 时只补缺：已经存过档的场次原样保留，绝不覆盖 records 里的文件。
    只写文件、不碰 state.json，失败也不连累对局本身。
    """
    try:
        m = s["match"]
        RECORDS_DIR.mkdir(parents=True, exist_ok=True)
        existing = find_series_record(s)
        if existing is not None and not force:
            return {"json": existing, "log": None, "wrote": [], "skipped": True}
        base = existing.stem if existing is not None else record_base(s)
        json_path = RECORDS_DIR / f"{base}.json"
        log_path = RECORDS_DIR / f"{base}.log"
        wrote = []
        if force or not json_path.exists():
            hist = m.get("history") or []
            data = {
                "savedAt": now_ms(),
                "savedAtText": time.strftime("%Y-%m-%d %H:%M:%S"),
                "bestOf": m.get("bestOf"),
                "complete": bool(m.get("over")),
                "winner": m.get("winner"),
                "wins": m.get("wins"),
                "players": m.get("players"),
                "seriesStartedAt": m.get("createdAt"),
                "seriesStartedText": _ts_text(m.get("createdAt")),
                "gamesPlayed": len(hist),
                "totalMoves": sum(int(h.get("moves") or 0) for h in hist),
                "games": hist,
            }
            json_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            wrote.append(json_path)
        if force or not log_path.exists():
            log_path.write_text(series_log_text(s), encoding="utf-8")
            wrote.append(log_path)
        for p in wrote:
            print(f"[记录] 已存档 → {p}")
        return {"json": json_path, "log": log_path, "wrote": wrote, "skipped": False}
    except Exception as e:  # noqa: BLE001
        print(f"[记录] 存档失败：{e}")
        return None


def resign(s: dict, key: str):
    if key not in players(s):
        raise GameError("no_player", "还没有报名，先执行 join")
    if s["status"] != "playing":
        raise GameError("not_playing", "当前没有进行中的对局")
    finish(s, other(side_of(s, key)), "resign")


def add_note(s: dict, key: str, text: str):
    s["notes"].append({"key": key, "text": (text or "").strip()[:NOTE_LIMIT], "ts": now_ms()})
    del s["notes"][:-200]


# ---------------------------------------------------------------- 统计视图


def elapsed_ms(s: dict) -> int:
    start = s.get("gameStartedAt")
    if not start:
        return 0
    if s["status"] == "finished" and s.get("result"):
        end = int(s["result"].get("at") or now_ms())
    else:
        end = now_ms()
    return max(0, end - int(start))


def derived(s: dict) -> dict:
    """给页面用的派生数据：每位选手的颜色、思考时长、等待时长。

    轮到谁，谁那一段「已进行时间」就直接算作他的思考时间，
    否则正在长考的一方会被显示成在「等待」。
    """
    dur = elapsed_ms(s)
    inflight_key, inflight = None, 0
    if s["status"] == "playing" and s.get("turn"):
        inflight_key = key_of_side(s, s["turn"])
        inflight = max(0, now_ms() - int(s.get("turnStartedAt") or now_ms()))
    out = {"elapsedMs": dur, "players": {}, "turnKey": inflight_key}
    for k in players(s):
        p = players(s)[k]
        st = s["stats"].get(k) or {}
        think = int(st.get("thinkMs") or 0)
        if k == inflight_key:
            think += inflight
        try:
            side = side_of(s, k)
        except GameError:
            side = p.get("side0")
        out["players"][k] = {
            "name": p.get("name") or k,
            "short": p.get("short") or make_short(p.get("name") or k),
            "side": side,
            "moves": int(st.get("moves") or 0),
            "thinkMs": think,
            "maxThinkMs": max(int(st.get("maxThinkMs") or 0), inflight if k == inflight_key else 0),
            "waitMs": max(0, dur - think),
        }
    return out


def series_text(s: dict) -> str:
    m = s["match"]
    parts = []
    for k in ("p1", "p2"):
        p = m["players"].get(k)
        if not p:
            continue
        parts.append(f"{p['name']} {int(m['wins'].get(k) or 0)}")
    return " · ".join(parts) if parts else "尚未报名"


# ---------------------------------------------------------------- 文字渲染


def render_board(s: dict) -> str:
    b = s["board"]
    last = (s["moves"][-1]["x"], s["moves"][-1]["y"]) if s["moves"] else None
    out = ["      " + "".join(f"{x:>2}" for x in range(1, N + 1))]
    for y in range(1, N + 1):
        cells = []
        for x in range(1, N + 1):
            v = b[y - 1][x - 1]
            if v == EMPTY:
                ch = "."
            elif v == BLACK_V:
                ch = "x" if last == (x, y) else "X"
            else:
                ch = "o" if last == (x, y) else "O"
            cells.append(f"{ch:>2}")
        out.append(f"{y:>4}  " + "".join(cells))
    out.append("      " + "".join(f"{x:>2}" for x in range(1, N + 1)))
    out.append("符号：X 黑 / O 白 / 小写 x、o 是最新一手")
    return "\n".join(out)


def result_text(s: dict, key=None) -> str:
    r = s.get("result") or {}
    w = r.get("winner")
    reason_cn = {"five": "五连", "full": "棋盘已满", "resign": "对手认输"}.get(
        r.get("reason"), r.get("reason") or ""
    )
    win_name = ""
    if w not in ("draw", None):
        k = key_of_side(s, w)
        win_name = (players(s).get(k) or {}).get("name") or ""
    who = "和棋" if w == "draw" else f"{SIDE_CN.get(w, w)}获胜"
    if win_name:
        who += f"（{win_name}）"
    tail = f"（{reason_cn}）" if reason_cn else ""
    tag = ""
    if w == "draw":
        tag = "RESULT DRAW"
    elif key and w in (BLACK, WHITE):
        tag = "RESULT WIN" if key_of_side(s, w) == key else "RESULT LOSE"
    return f"{who}{tail}" + (f" → {tag}" if tag else "")


def match_text(s: dict) -> str:
    m = s["match"]
    need = m["bestOf"] // 2 + 1
    head = f"系列赛 第 {m['game']}/{m['bestOf']} 局（{need} 胜制）"
    tail = series_text(s)
    if m["over"]:
        if m["winner"] == "draw":
            return f"{head} | {tail} | 系列赛和棋"
        nm = (m["players"].get(m["winner"]) or {}).get("name") or m["winner"]
        return f"{head} | {tail} | 系列赛结束：{nm} 获胜"
    return f"{head} | {tail}"


def describe(s: dict, key=None) -> str:
    parts = [
        f"状态 {STATUS_CN.get(s['status'], s['status'])}",
        f"本局第 {len(s['moves'])} 手",
    ]
    if s["status"] == "idle":
        parts.append(f"就绪 黑{'√' if s['ready'][BLACK] else '×'} 白{'√' if s['ready'][WHITE] else '×'}")
    if s["status"] == "playing":
        parts.append(f"轮到 {SIDE_CN.get(s['turn'], '?')}")
    if s["status"] == "finished" and s.get("result"):
        parts.append(result_text(s, key).split(" → ")[0])
    head = " | ".join(parts)
    if key:
        try:
            head = f"你 = {player_label(s, key)} | " + head
        except GameError:
            pass
    return head + "\n" + match_text(s)
