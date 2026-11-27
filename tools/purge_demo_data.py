# -*- coding: utf-8 -*-
"""tools/purge_demo_data.py —— 清除演示/测试数据，并把真实录入的记录灌进数据库。

为什么要做：
    线上跑的实例里，审计链/审批单/错例库/记忆/学习权重里混着大量
    种子脚本（FLOW*/FLOWATK*）与我调试接口产生的（MCP_*/B_*/OCR_*/CJ_*/UP_*/T_*）
    演示数据。会计看到"我录入的单子"里混着一堆不是自己录的，会当成真数据。

判定规则（唯一标准，不靠猜）：
    真实录入 = session_id 形如 U_<13 位时间戳>
      —— 网页端「开始复核 / 上传并复核」就是用 "U_" + Date.now() 生成的，
         用户手工录的必然是这个形状。
    其余一律视为演示或测试数据。

同时做两件事：
    1) 清洗：把 approvals / audit_chain / mistakes / memory / learning /
       rule_hits 里的演示数据清掉，真实录入的部分保留；
       审计链删除后**重链**（重算 prev 与 hash），保证哈希链依然可验证。
    2) 迁移：把保留下来的真实录入回填进 SQLite 的 vouchers 表，
       这样即使原来的内存会话早已随重启丢失，摘要/金额/结论也还在。

用法（在项目根目录执行）：
    systemctl stop vouchertutor
    python3 tools/purge_demo_data.py --dry-run     # 先看要删什么
    python3 tools/purge_demo_data.py --apply
    systemctl start vouchertutor
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402

REAL_SID = re.compile(r"^U_\d{10,}$")

DATA = config.DATA_DIR


def is_real(sid):
    return bool(REAL_SID.match(str(sid or "")))


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def backup():
    ts = time.strftime("%Y%m%d_%H%M%S")
    dst = os.path.join(DATA, "purge_backup_" + ts)
    os.makedirs(dst, exist_ok=True)
    for name in ("approvals.json", "audit_chain.json", "mistakes.json", "memory.json",
                 "learning.json", "rule_hits.json", "feedback.json"):
        p = os.path.join(DATA, name)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(dst, name))
    print("[备份] %s" % dst)
    return dst


def purge_approvals(dry):
    p = os.path.join(DATA, "approvals.json")
    d = load(p, {})
    if not isinstance(d, dict):
        return 0, 0
    keep = {k: v for k, v in d.items() if is_real(v.get("session_id") or k)}
    gone = len(d) - len(keep)
    if not dry and gone:
        save(p, keep)
    return gone, len(keep)


def purge_audit_chain(dry):
    """删除演示节点后重链，保证 prev/hash 依然自洽可验证。"""
    p = os.path.join(DATA, "audit_chain.json")
    chain = load(p, [])
    if not isinstance(chain, list):
        return 0, 0
    keep = [n for n in chain if is_real((n.get("entry") or {}).get("session_id"))]
    gone = len(chain) - len(keep)
    if dry or not gone:
        return gone, len(keep)
    # 重链：复用引擎自己的哈希算法，保证与运行时追加的节点口径一致
    from core import audit as auditmod
    ac = auditmod.AuditChain()
    ac.chain = keep
    for i, rec in enumerate(ac.chain):
        prev = ac.chain[i - 1]["hash"] if i > 0 else "GENESIS"
        rec["prev"] = prev
        rec["index"] = i
        rec["hash"] = ac._hash(rec)
        rec["tsa"] = ac._local_tsa(rec["hash"])
    save(p, ac.chain)
    return gone, len(keep)


def purge_mistakes(dry):
    p = os.path.join(DATA, "mistakes.json")
    d = load(p, {})
    cases = (d.get("cases") or []) if isinstance(d, dict) else []
    keep = [c for c in cases if is_real(c.get("session_id"))]
    gone = len(cases) - len(keep)
    if not dry and gone:
        d["cases"] = keep
        save(p, d)
    return gone, len(keep)


def purge_memory(dry):
    """长期画像是从复核里学出来的，演示数据学到的画像没有意义，整体清空后
    由真实录入重新积累。"""
    p = os.path.join(DATA, "memory.json")
    d = load(p, {})
    if not isinstance(d, dict):
        return 0
    tenants = d.get("tenants") or {}
    gone = len(tenants)
    if not dry and gone:
        d["tenants"] = {}
        d["updated_ts"] = time.time()
        save(p, d)
    return gone


def purge_learning(dry):
    """纠正记录按 session 过滤；权重与草案是演示数据学出来的，清零；
    knowledge_gaps 是准则库的真实缺口信号，保留。"""
    p = os.path.join(DATA, "learning.json")
    d = load(p, {})
    if not isinstance(d, dict):
        return 0, 0
    cor = d.get("corrections") or []
    keep = [c for c in cor if is_real(c.get("session"))]
    gone = len(cor) - len(keep)
    if not dry:
        d["corrections"] = keep
        d["rule_weights"] = {}
        d["drafts"] = []
        save(p, d)
    return gone, len(keep)


def purge_rule_hits(dry):
    """规则命中台账计数（含演示票的命中），清零后由真实复核重新累计。"""
    p = os.path.join(DATA, "rule_hits.json")
    d = load(p, {})
    if not isinstance(d, dict):
        return 0
    rules = d.get("rules") or {}
    gone = sum(int(v.get("hits") or 0) for v in rules.values() if isinstance(v, dict))
    if not dry:
        save(p, {"since": time.time(), "total_hits": 0, "rules": {}, "updated_at": time.time()})
    return gone


def migrate_to_db(dry):
    """把保留下来的真实录入回填进 SQLite 的 vouchers 表。"""
    if dry:
        # 预览模式不碰数据库
        appr = load(os.path.join(DATA, "approvals.json"), {})
        chain = load(os.path.join(DATA, "audit_chain.json"), [])
        n = sum(1 for k, it in (appr.items() if isinstance(appr, dict) else [])
                if is_real(it.get("session_id") or k))
        have = set()
        m = 0
        for node in (chain if isinstance(chain, list) else []):
            sid = (node.get("entry") or {}).get("session_id")
            if is_real(sid) and sid not in have:
                have.add(sid)
                m += 1
        return n, m
    from core import store as voucherstore
    vdb = voucherstore.get_store()
    # 1) 先清掉库里非真实的行
    vdb.purge_not_real()
    # 2) 从审批单回填（审批单里有摘要/金额/科目/结论/问题，最完整）
    appr = load(os.path.join(DATA, "approvals.json"), {})
    n = 0
    if isinstance(appr, dict):
        for k, it in appr.items():
            sid = it.get("session_id") or k
            if not is_real(sid):
                continue
            created = it.get("created_at") or 0
            try:
                created = float(created)
            except Exception:
                created = 0
            fake_result = {
                "session_id": sid, "tenant": it.get("tenant") or "",
                "created_at": created,
                "decision": it.get("verdict") or "",
                "confidence": 0, "uncertainty": 0,
                "reject_reason": "",
                "rule_hits": [{"msg": m} if isinstance(m, str) else m
                              for m in (it.get("issues") or [])],
                # suggestions 本身就是候选科目字典列表，直接用，不要再套一层
                "subject_recommendation": {"candidates": [
                    c for c in (it.get("suggestions") or []) if isinstance(c, dict)]},
                "migrated_from": "approvals.json",
            }
            if not dry:
                vdb.save(sid, fake_result,
                         {"amount": it.get("amount") or 0, "summary": it.get("summary") or "",
                          "subject": it.get("subject") or "", "scene": it.get("scene") or "",
                          "tenant": it.get("tenant") or ""},
                         source="migrated", state=it.get("state") or "")
            n += 1
    # 3) 审计链里真实但审批单没有的（被安全门拦截的票不进审批流），补一条最小记录
    chain = load(os.path.join(DATA, "audit_chain.json"), [])
    m = 0
    if isinstance(chain, list):
        have = {r["session_id"] for r in vdb.list(limit=1000)} if not dry else set()
        for node in chain:
            sid = (node.get("entry") or {}).get("session_id")
            if not is_real(sid) or sid in have:
                continue
            e = node.get("entry") or {}
            fake_result = {"session_id": sid, "created_at": node.get("ts") or 0,
                           "decision": e.get("decision") or "",
                           "confidence": e.get("confidence") or 0, "uncertainty": 0,
                           "rule_hits": [], "subject_recommendation": {"candidates": []},
                           "migrated_from": "audit_chain.json"}
            if not dry:
                vdb.save(sid, fake_result, {"amount": 0, "summary": "", "subject": "",
                                            "scene": "", "tenant": ""}, source="migrated")
            m += 1
    return n, m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只预览）")
    ap.add_argument("--dry-run", action="store_true", help="只预览，不落盘（默认行为）")
    ap.add_argument("--no-migrate", action="store_true", help="只清洗，不回填数据库")
    args = ap.parse_args()
    dry = not args.apply
    print("=" * 66)
    print("演示数据清洗%s" % ("（预览，不落盘）" if dry else "（执行）"))
    print("真实录入判定：session_id 形如 U_<13位时间戳>")
    print("=" * 66)
    if not dry:
        backup()
    steps = [
        ("审批单 approvals.json", purge_approvals),
        ("审计链 audit_chain.json", purge_audit_chain),
        ("错例库 mistakes.json", purge_mistakes),
        ("长期画像 memory.json", purge_memory),
        ("学习记录 learning.json", purge_learning),
        ("规则命中台账 rule_hits.json", purge_rule_hits),
    ]
    for name, fn in steps:
        try:
            r = fn(dry)
            print("  %-28s %s" % (name, r))
        except Exception as e:
            print("  %-28s 失败：%s" % (name, str(e)[:100]))
    if not args.no_migrate:
        try:
            n, m = migrate_to_db(dry)
            print("  %-28s 回填 %d 条（审批单）+ %d 条（审计链）" % ("数据库 vouchers 回填", n, m))
        except Exception as e:
            print("  %-28s 失败：%s" % ("数据库回填", str(e)[:140]))
    print("=" * 66)
    if dry:
        print("这是预览。确认无误后加 --apply 执行（执行前会自动备份）。")
    else:
        print("完成。请 systemctl restart vouchertutor 让服务重新加载数据。")


if __name__ == "__main__":
    main()
