"""R051 大额凭证摘要粗粒度 —— 单元测试（v3.7.2-fix4）。

背景：L2 歧义层 16 条漏放（gold=flag 判 accept）的共性是
「金额 >5000 且借方摘要 <=5 字」。R051 用 warn 级确定性规则覆盖该形态。
与 R048 的边界：R048 判语义空泛（不限金额，v3.7.2 已删长度判据）；
R051 是「大额 × 粗摘要」组合判据，金额线与 R002（5000）对齐。
"""
import json
import os
import sys

# v3.7.3：原硬编码部署路径 /opt/vouchertutor-v3，仓库副本上一律 FileNotFoundError。
# 改为相对本文件定位仓库根，本机与服务器均可直接运行。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.exists(os.path.join(ROOT, "data", "rules.json")):
    ROOT = "/opt/vouchertutor-v3"
sys.path.insert(0, ROOT)
os.environ.setdefault("VT_REF_DATE", "2024-12-31")
os.chdir(ROOT)

from core.rules import build_ctx, RuleEngine, CTX_DERIVED, CTX_DEFAULTS  # noqa: E402

PASS = 0
FAIL = []

def check(name, cond):
    global PASS
    if cond:
        PASS += 1
    else:
        FAIL.append(name)

def large_sparse(voucher):
    return build_ctx(voucher)["large_sparse_summary"]

def v(amount, *sums_debit, credit_line=None):
    lines = [{"summary": s, "debit": amount, "credit": 0} for s in sums_debit]
    if credit_line:
        lines.append(credit_line)
    return {"amount": amount, "scene": "expense", "lines": lines}

# --- A. 特征计算 ---
check("A1 大额粗摘要命中(E02形态)", large_sparse(v(8000, "办公用品",
      credit_line={"summary": "银行存款", "debit": 0, "credit": 8000})) is True)
check("A2 5000 边界不命中(E11保护)", large_sparse(v(5000, "用品")) is False)
check("A3 5001 命中", large_sparse(v(5001, "用品")) is True)
check("A4 细摘要不命中", large_sparse(v(8000, "采购A4纸供行政部日常办公")) is False)
check("A5 小额粗摘要不命中(R048边界保留)", large_sparse(v(300, "用品")) is False)
check("A6 只看借方行(E75形态)", large_sparse(v(88000, "社保代扣",
      credit_line={"summary": "应付职工薪酬", "debit": 0, "credit": 88000})) is True)
check("A7 借方空摘要命中", large_sparse(v(6000, "")) is True)
check("A8 借方摘要6字不命中", large_sparse(v(15000, "原材料采购款")) is False)
check("A8b 借方摘要5字命中(E67形态)", large_sparse(v(15000, "原材料采购")) is True)
check("A9 借方摘要5字命中(E82形态)", large_sparse(v(18000, "供应商货款")) is True)
check("A10 无lines不命中", large_sparse({"amount": 8000}) is False)
check("A11 amount为0不命中", large_sparse({"amount": 0, "lines": [
      {"summary": "用品", "debit": 0, "credit": 0}]}) is False)
check("A12 多借方行都粗粒度命中(E60形态)", large_sparse(
      {"amount": 46000, "scene": "expense", "lines": [
          {"summary": "设备租赁", "debit": 40000, "credit": 0},
          {"summary": "安装调试", "debit": 6000, "credit": 0},
          {"summary": "银行存款", "debit": 0, "credit": 46000}]}) is True)
check("A13 多借方行一细不命中", large_sparse(
      {"amount": 46000, "scene": "expense", "lines": [
          {"summary": "设备租赁", "debit": 40000, "credit": 0},
          {"summary": "安装调试含运输与保险", "debit": 6000, "credit": 0}]}) is False)

# --- B. 特征注册 ---
check("B1 CTX_DEFAULTS 声明", "large_sparse_summary" in CTX_DEFAULTS)
check("B2 CTX_DERIVED 注册", "large_sparse_summary" in CTX_DERIVED)

# --- C. 引擎命中 ---
eng = RuleEngine()
hits = eng.evaluate(build_ctx(v(8000, "办公用品")))
c_hits = [(h["rule_id"], h["severity"]) for h in hits]
check("C1 R051 以 warn 命中", ("R051", "warn") in c_hits)
r051 = next((h for h in hits if h["rule_id"] == "R051"), None)
check("C2 命中带依据字段", bool(r051 and r051.get("basis")))
check("C3 命中带整改建议", bool(r051 and r051.get("fix_hint")))

hits_none = eng.evaluate(build_ctx(v(5000, "用品")))
check("C4 边界下不命中 R051", not any(h["rule_id"] == "R051" for h in hits_none))

rules = json.load(open("data/rules.json", encoding="utf-8"))
rl = rules if isinstance(rules, list) else rules.get("rules", [])
rj = next((r for r in rl if r.get("id") == "R051"), None)
check("C5 rules.json 声明存在", rj is not None)
check("C6 expr 与特征同名", bool(rj and rj["expr"] == "large_sparse_summary"))
check("C7 tier=L2 / trigger_group=summary", bool(rj and rj["tier"] == "L2"
      and rj["trigger_group"] == "summary"))

# --- D. fix3 语义 P1 不回归 ---
check("D1 SEM 前缀判据仍在源码", "SEM-" in open("core/arbitration.py", encoding="utf-8").read())

# --- E. 端到端形态 ---
# 漏放形态代表题（金额>5000 + 借方粗摘要）全部命中
for amt, sm in [(8000, "办公用品"), (6000, "耗材"), (15000, "物料"),
                (30000, "会议"), (6800, "快递费"), (99000, "设备采购")]:
    check(f"E1 {sm}{amt} 命中", large_sparse(v(amt, sm)) is True)

print(f"PASS {PASS} / FAIL {len(FAIL)}")
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
