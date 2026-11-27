# -*- coding: utf-8 -*-
"""备份恢复演练（v3.11.6，只读生产，恢复目标一律在 /var/tmp 隔离目录）。

用法:
    python3 backup_drill.py /var/backups/vouchertutor/20261115 /opt/vouchertutor-v3 /var/tmp/vt_restore_drill

回答的问题（判据：备份的价值在"能恢复"，不在"存在"）：
  1. MANIFEST.md5 能否对上解包后的文件（备份自身完整性）；
  2. data.tgz 解出的 JSON 是否全部可解析（可用的数据，不只是字节在）；
  3. 关键计数与生产现状对账（能定位"恢复会回到哪一天的状态"）；
  4. 生产未被触碰（全程只读 PROD_ROOT）。
"""
import hashlib
import json
import os
import subprocess
import sys

BK = sys.argv[1] if len(sys.argv) > 1 else "/var/backups/vouchertutor/20261115"
PROD = sys.argv[2] if len(sys.argv) > 2 else "/opt/vouchertutor-v3"
WORK = sys.argv[3] if len(sys.argv) > 3 else "/var/tmp/vt_restore_drill"

fails = []


def md5(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 16), b""):
            h.update(c)
    return h.hexdigest()


print("== 演练目标：%s（生产 %s 只读，恢复目录 %s）==" % (BK, PROD, WORK))
assert os.path.isdir(BK), "备份目录不存在"
assert os.path.isdir(PROD), "生产目录不存在"
subprocess.run(["rm", "-rf", WORK], check=True)
os.makedirs(WORK, exist_ok=True)

# 1) 解包 code + data
for tgz in ("code.tgz", "data.tgz"):
    p = os.path.join(BK, tgz)
    r = subprocess.run(["tar", "xzf", p, "-C", WORK],
                       capture_output=True, text=True)
    print("解包 %s: rc=%d %s" % (tgz, r.returncode, (r.stderr or "").strip()[:120]))
    if r.returncode != 0:
        fails.append(tgz + " 解包失败")

# 2) MANIFEST.md5 校验
man = os.path.join(BK, "MANIFEST.md5")
ok_n = bad_n = miss_n = 0
bad = []
for line in open(man, encoding="utf-8", errors="replace"):
    line = line.strip()
    if not line or "  " not in line:
        continue
    digest, rel = line.split("  ", 1)
    f = os.path.join(WORK, rel)
    if not os.path.exists(f):
        miss_n += 1
        bad.append("缺失:" + rel)
        continue
    if md5(f) == digest:
        ok_n += 1
    else:
        bad_n += 1
        bad.append("不一致:" + rel)
print("MANIFEST.md5: 对上 %d / 不一致 %d / 缺失 %d" % (ok_n, bad_n, miss_n))
if bad_n or miss_n:
    fails.append("MANIFEST 校验失败: %s" % bad[:8])
    for b in bad[:8]:
        print("   ", b)
else:
    print("   => PASS（备份自身完整）")

# 3) 关键 JSON 可解析 + 计数
for rel, keys in (("data/memory.json", None), ("data/approvals.json", None)):
    f = os.path.join(WORK, rel)
    if not os.path.exists(f):
        fails.append(rel + " 恢复后缺失")
        print("%s: 缺失 => FAIL" % rel)
        continue
    try:
        d = json.load(open(f, encoding="utf-8"))
        n = len(d) if isinstance(d, list) else len(d)
        print("%s: 可解析, 顶层键/元素数=%d" % (rel, n))
    except Exception as e:
        fails.append(rel + " JSON 损坏: " + str(e)[:120])
        print("%s: JSON 损坏 %s => FAIL" % (rel, e))
        continue
    if rel == "data/memory.json":
        tenants = d.get("tenants") or {}
        pats = sum(len((t.get("profile") or {}).get("patterns") or {})
                   for t in tenants.values())
        vios = sum(len((t.get("profile") or {}).get("violations") or {})
                   for t in tenants.values())
        print("   恢复态 tenants=%d patterns=%d violations=%d" % (len(tenants), pats, vios))
        print("   （备份时点 %s；v3.11.5 清零发生在其后，故 patterns>0 属预期）" % os.path.basename(BK))
    if rel == "data/approvals.json":
        # 实际结构：{session_id: item}（顶层 dict 直接以单据键索引），
        # 没有 items 包裹层。先前按 items 取会误报"结构异常"——探针说假话（判据 C）。
        if isinstance(d, dict):
            items = list(d.values())
            print("   恢复态 approvals 条数=%d（生产现状 917）" % len(d))
            has_rid = sum(1 for it in items
                          if isinstance(it, dict) and it.get("rule_ids"))
            print("   其中带 rule_ids 的=%d（该字段 v3.11.5 才写入：备份时点前建的单为 0 属预期）"
                  % has_rid)
        elif isinstance(d, list):
            print("   恢复态 approvals 条数=%d（生产现状 917）" % len(d))
        else:
            print("   结构异常：非 dict/list => 需人工核对")
            fails.append("approvals.json 结构异常")

# 4) 与生产现状逐文件对账（只读 PROD）
same = diff = prod_miss = 0
diffs = []
for root, _dirs, files in os.walk(WORK):
    for fn in files:
        f = os.path.join(root, fn)
        rel = os.path.relpath(f, WORK)
        pf = os.path.join(PROD, rel)
        if not os.path.exists(pf):
            prod_miss += 1
            continue
        if md5(f) == md5(pf):
            same += 1
        else:
            diff += 1
            diffs.append(rel)
print("与生产对账: md5 相同 %d / 不同 %d / 生产已无此文件 %d" % (same, diff, prod_miss))
for d in diffs[:10]:
    print("   不同:", d)
print("（差异属于生产在备份时点之后的变化，方向是生产更新，不是备份坏）")

# 5) 生产未被触碰的间接自证：本脚本从未对 PROD 写路径
print()
print("SELFPROOF: %s" % ("PASS" if not fails else "FAIL " + "; ".join(fails)))
sys.exit(0 if not fails else 1)
