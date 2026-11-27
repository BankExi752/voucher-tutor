# -*- coding: utf-8 -*-
"""把演示用的审批单据时间"重排"到最近几小时。

为什么需要这一步：审批台的时效（SLA）是按 `created_at` 实时算的。
演示单据是几天前联调时生成的，页面会显示"全部已超期"——
功能是对的，但现场看起来像系统坏了。
这个脚本不改任何业务字段，只把时间锚点平移到"刚刚提交"，
让页面同时呈现三种真实状态：还剩很久 / 快到期 / 已超期。

用法（在服务器上）：
    python3 tools/seed_demo_approvals.py
    python3 tools/seed_demo_approvals.py --dry-run
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import config  # noqa: E402

PATH = os.path.join(config.DATA_DIR, "approvals.json")

# 想让页面出现的状态分布（相对现在的分钟数）：
#   前面一批是"刚提交不久"，正常在办；
#   最后一条故意留成超期，用来演示红色超期提示（真实系统里也确实会有）。
PLAN = [5, 10, 16, 22, 28, 34, 40, 46, 52, 58, 64, 70, 76, 82, 88, 94, 110, 200]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(PATH, encoding="utf-8") as f:
        db = json.load(f)

    items = [(k, v) for k, v in db.items()
             if isinstance(v, dict) and v.get("created_at")]
    if not items:
        print("没有可重排的单据")
        return
    items.sort(key=lambda kv: kv[1]["created_at"])
    now = time.time()

    changed = 0
    for i, (k, v) in enumerate(items):
        minutes = PLAN[i] if i < len(PLAN) else PLAN[-1]
        new_created = now - minutes * 60
        delta = new_created - float(v["created_at"])
        v["created_at"] = new_created
        for h in (v.get("history") or []):
            if h.get("ts"):
                h["ts"] = float(h["ts"]) + delta
        if v.get("rectify_deadline"):
            v["rectify_deadline"] = float(v["rectify_deadline"]) + delta
        changed += 1
        print("  %-24s 提交于 %5.1f 分钟前" % (k, minutes))

    if args.dry_run:
        print("dry-run，不写盘；共 %d 单" % changed)
        return
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False)
    os.replace(tmp, PATH)
    print("已重排 %d 单的时间锚点 → %s" % (changed, PATH))


if __name__ == "__main__":
    main()
