# -*- coding: utf-8 -*-
"""userstore —— 登录系统与个人学习档案（v3.8.0）

设计要点：
- 独立 SQLite（data/users.db），不碰生产复核库 vouchertutor.db
- PBKDF2-HMAC-SHA256(120_000) 存口令，绝不明文
- token 仍由 app.py 的 TOKENS 内存表统一鉴权（tenant=u_<用户名>，scope=user），
  这样 _tenant() 自动生效：登录后该用户所有复核记录天然按租户隔离落库
- practice 表记录「先自判 → 系统判定 → 是否一致」，用于能力画像（基础/进阶）
- 所有接口 fail-open 不抛异常：用户体系故障不能影响复核主链路
"""
import os
import re
import sqlite3
import time
import hashlib
import secrets
import threading

import config

DB_PATH = os.path.join(config.DATA_DIR, "users.db")
_LOCK = threading.Lock()

PBKDF2_ITERS = 120_000
TOKEN_TTL = 7 * 24 * 3600  # 用户令牌 7 天

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    pw_hash  TEXT NOT NULL,
    salt     TEXT NOT NULL,
    display_name TEXT DEFAULT '',
    role     TEXT DEFAULT 'learner',
    created_at REAL
);
CREATE TABLE IF NOT EXISTS practice (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    ts REAL,
    session_id TEXT DEFAULT '',
    guess  TEXT DEFAULT '',
    decision TEXT DEFAULT '',
    agree  INTEGER DEFAULT 0,
    scene  TEXT DEFAULT '',
    amount REAL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS idx_practice_user ON practice(user_id, ts);
"""


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _init():
    with _LOCK:
        conn = _connect()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()


_init()

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5]{2,24}$")


def _hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac(
        "sha256", pw.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERS
    ).hex()


def register(username, password, display_name=""):
    """注册；返回 {'ok':bool, 'error'?:str, 'user'?:row-dict}"""
    username = str(username or "").strip()
    password = str(password or "")
    if not _USERNAME_RE.match(username):
        return {"ok": False,
                "error": "用户名需 2-24 位，仅限中英文、数字、下划线"}
    if len(password) < 6:
        return {"ok": False, "error": "密码至少 6 位"}
    with _LOCK:
        conn = _connect()
        try:
            if conn.execute("SELECT 1 FROM users WHERE username=?",
                            (username,)).fetchone():
                return {"ok": False, "error": "用户名已被注册"}
            salt = secrets.token_hex(16)
            cur = conn.execute(
                "INSERT INTO users(username,pw_hash,salt,display_name,role,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (username, _hash_pw(password, salt), salt,
                 display_name or username, "learner", time.time()))
            conn.commit()
            uid = cur.lastrowid
        finally:
            conn.close()
    return {"ok": True, "user": by_id(uid)}


def verify(username, password):
    """登录校验；成功返回 user 行 dict，失败返回 None"""
    username = str(username or "").strip()
    password = str(password or "")
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT * FROM users WHERE username=?", (username,)).fetchone()
        finally:
            conn.close()
    if not row:
        return None
    try:
        if secrets.compare_digest(_hash_pw(password, row["salt"]),
                                  row["pw_hash"]):
            return dict(row)
    except Exception:
        return None
    return None


def by_id(uid):
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE id=?",
                               (uid,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def by_username(username):
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM users WHERE username=?",
                               (username,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 练习记录（先自判 → 系统判定 → 一致性）
# ---------------------------------------------------------------------------

def record_practice(user_id, session_id, guess, decision, scene="", amount=0.0):
    guess = str(guess or "").lower()
    decision = str(decision or "").lower()
    if guess not in ("accept", "flag", "reject"):
        return {"ok": False, "error": "invalid guess"}
    if decision not in ("accept", "flag", "reject"):
        return {"ok": False, "error": "system decision unavailable"}
    agree = 1 if guess == decision else 0
    with _LOCK:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO practice(user_id,ts,session_id,guess,decision,"
                "agree,scene,amount) VALUES(?,?,?,?,?,?,?,?)",
                (user_id, time.time(), str(session_id or ""), guess, decision,
                 agree, str(scene or ""), float(amount or 0.0)))
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "agree": bool(agree), "correct": decision}


def _level_of(n, rate, hi_n):
    """能力分级 v3.8.2（R2 精细化）：n=练习数，rate=整体一致率，hi_n=高难票（reject/大额）参与数。
    两级六档：基础（样本不足/需巩固/进步中）→ 进阶（成长中/熟练/能手）。"""
    if n < 5:
        return {"level": "基础", "stage": "样本不足",
                "detail": "已完成 %d 次，再做 %d 次即可生成可靠画像" % (n, 5 - n)}
    if rate >= 0.90 and hi_n >= 5:
        return {"level": "进阶", "stage": "能手",
                "detail": "一致率 %.0f%%，且在高难度场景（拒识/大额）有充足实战" % (rate * 100)}
    if rate >= 0.85 and hi_n >= 3:
        return {"level": "进阶", "stage": "熟练",
                "detail": "一致率 %.0f%%，且在高难度场景（拒识/大额）有实战" % (rate * 100)}
    if rate >= 0.75:
        return {"level": "进阶", "stage": "成长中",
                "detail": "一致率 %.0f%%，再练几道高难票即可到熟练档" % (rate * 100)}
    if rate >= 0.55:
        return {"level": "基础", "stage": "进步中",
                "detail": "一致率 %.0f%%，方向对了，继续用错题本消化薄弱类目" % (rate * 100)}
    return {"level": "基础", "stage": "需巩固",
            "detail": "一致率 %.0f%%，建议先从合规样例和预警样例练起" % (rate * 100)}


# 分级提分规则：系统判 reject（拒识）最难，flag（预警）次之，accept 相对容易
_HARD_DECISIONS = ("reject",)


def ability(user_id):
    """能力画像：整体一致率、按判定类目的分布、最近趋势、分级与建议"""
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM practice WHERE user_id=? ORDER BY ts",
                (user_id,)).fetchall()
        finally:
            conn.close()
    rows = [dict(r) for r in rows]
    n = len(rows)
    if not n:
        return {"n": 0, "level": _level_of(0, 0, 0), "by_decision": {},
                "trend": None, "advice": ["先去复核台做一次「先自判」练习"]}
    agree = sum(r["agree"] for r in rows)
    rate = agree / n
    by_dec = {}
    for r in rows:
        d = by_dec.setdefault(r["decision"], {"n": 0, "agree": 0})
        d["n"] += 1
        d["agree"] += r["agree"]
    for d in by_dec.values():
        d["rate"] = round(d["agree"] / d["n"], 3) if d["n"] else 0.0
    hi_n = sum(v["n"] for k, v in by_dec.items() if k in _HARD_DECISIONS)
    # 趋势：最近 10 次 vs 之前 10 次
    trend = None
    if n >= 8:
        recent = rows[-10:]
        prev = rows[-20:-10]
        r_rate = (sum(x["agree"] for x in recent) / len(recent)) if recent else 0
        p_rate = (sum(x["agree"] for x in prev) / len(prev)) if prev else None
        trend = {"recent_rate": round(r_rate, 3),
                 "prev_rate": (round(p_rate, 3) if p_rate is not None else None)}
    # 最弱类目建议
    advice = []
    weak = sorted((kv for kv in by_dec.items() if kv[1]["n"] >= 2),
                  key=lambda kv: kv[1]["rate"])
    if weak and weak[0][1]["rate"] < 0.6:
        w = weak[0][0]
        tips = {
            "reject": "拒识类（违规票）判断偏弱：重点看「硬性规则命中」与「大额无审批」案例",
            "flag": "预警类判断偏弱：注意金额超标、摘要过粗、审批单缺失这些 warn 规则",
            "accept": "合规票误判偏多：别过度紧张，先核对借贷平衡与抬头信息",
        }
        advice.append(tips.get(w, "在「%s」类上多练" % w))
    if hi_n < 3:
        advice.append("还没练过足够的拒识/大额场景，建议点「招待费样例」类难票")
    if not advice:
        advice.append("各场景较均衡，可挑战更多真实票据")
    return {"n": n, "agree_rate": round(rate, 3),
            "level": _level_of(n, rate, hi_n),
            "by_decision": by_dec, "trend": trend, "advice": advice}


def history(user_id, limit=50):
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM practice WHERE user_id=? ORDER BY ts DESC LIMIT ?",
                (user_id, int(limit))).fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def wrongbook(user_id, limit=30):
    """错题本（v3.8.1）：自判与系统判定不一致的练习，按判定类目聚合。

    返回 {'total': 错题总数, 'by_decision': {dec: {'wrong': n}}, 'items': [最近错题]}
    类目错误率由前端用 ability().by_decision 的一致率取补计算，此处只聚合错题本身。
    """
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM practice WHERE user_id=? AND agree=0 "
                "ORDER BY ts DESC LIMIT ?",
                (user_id, int(limit))).fetchall()
            total = conn.execute(
                "SELECT COUNT(*) AS c FROM practice WHERE user_id=? AND agree=0",
                (user_id,)).fetchone()["c"]
        finally:
            conn.close()
    rows = [dict(r) for r in rows]
    by_dec = {}
    for r in rows:
        d = by_dec.setdefault(r["decision"], {"wrong": 0})
        d["wrong"] += 1
    return {"total": total, "by_decision": by_dec, "items": rows}


def report(user_id):
    """学习报告（v3.8.2 R2）：能力画像 + 练习跨度 + 场景分布，供前端导出打印。"""
    ab = ability(user_id)
    wb = wrongbook(user_id, 10)
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM practice WHERE user_id=? ORDER BY ts",
                (user_id,)).fetchall()
        finally:
            conn.close()
    rows = [dict(r) for r in rows]
    by_scene = {}
    for r in rows:
        sc = r.get("scene") or "未标注"
        d = by_scene.setdefault(sc, {"n": 0, "agree": 0})
        d["n"] += 1
        d["agree"] += r["agree"]
    for d in by_scene.values():
        d["rate"] = round(d["agree"] / d["n"], 3) if d["n"] else 0.0
    span = None
    if rows:
        first, last = rows[0]["ts"], rows[-1]["ts"]
        span = {"first": first, "last": last,
                "days": int((last - first) // 86400) + 1}
    return {"ability": ab, "wrongbook": {"total": wb["total"],
                                         "by_decision": wb["by_decision"]},
            "by_scene": by_scene, "span": span,
            "recent": [dict(r, ts=r["ts"]) for r in rows[-10:]]}


def list_users():
    """全部用户名单（R4 mentor 团队视角数据源），不含口令字段。"""
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id,username,display_name,role,created_at FROM users "
                "ORDER BY created_at").fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]
