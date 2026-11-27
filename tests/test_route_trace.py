"""锁死 core/evalreport.py::_route_of 的溯源文案口径。

背景：修复前 `real` 用 clause 字段做 startswith("R") 过滤，而 clause 是中文准则标签，
永远不匹配，导致 220/220 条溯源步骤都写「未命中业务规则」，其中 178 条实际有命中。
本测试断言四类边界，防止再次退化。
"""
import os
import sys

# 仓库根目录：优先环境变量 VT_ROOT，否则按本文件位置上溯一级（tests/ 的父目录），
# 保证同一份测试在开发机、服务器、评审机器人都能直接跑。
ROOT = os.environ.get("VT_ROOT") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from core.evalreport import _route_of  # noqa: E402

PASS = 0
FAIL = []


def check(name, cond, extra=""):
    global PASS
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL.append(name)
        print("  FAIL  %s  %s" % (name, extra))


def _rk_detail(res):
    for s in res[1]:
        if s.get("node", "").startswith("RuleKeeper"):
            return s.get("detail") or ""
    return None


def base(**kw):
    r = {"agent_views": {}, "security": {}, "rule_hits": [], "cost_log": {}}
    r.update(kw)
    return r


print("A. 有业务命中 + 提示级命中 —— 不得再说「未命中」")
res = _route_of(base(rule_hits=[
    {"rule_id": "R030", "severity": "info", "clause": "费用场景标记"},
    {"rule_id": "R046", "severity": "warn", "clause": "住宿票未提供每晚单价"},
]))
d = _rk_detail(res)
check("A1 不再显示未命中", d != "未命中业务规则", d)
check("A2 命中条数为 1（info 不计入）", d.startswith("命中 1 条"), d)
check("A3 列出 R046", "R046" in d, d)
check("A4 单列提示级", "提示级" in d and "1" in d, d)

print("B. 只有提示级命中")
res = _route_of(base(rule_hits=[
    {"rule_id": "R030", "severity": "info", "clause": "费用场景标记"},
]))
d = _rk_detail(res)
check("B1 显示仅提示级", d.startswith("仅提示级命中 1 条"), d)
check("B2 不得说未命中", "未命中业务规则" not in d, d)

print("C. 真的没命中")
res = _route_of(base(rule_hits=[]))
d = _rk_detail(res)
check("C1 显示未命中", d == "未命中业务规则", d)

print("D. 非规则来源的命中（无 R 前缀）不计入业务规则")
res = _route_of(base(rule_hits=[
    {"rule_id": "SEM-01", "severity": "warn", "clause": "语义常识"},
    {"rule_id": "MEM-02", "severity": "high", "clause": "记忆层"},
]))
d = _rk_detail(res)
check("D1 显示未命中业务规则", d == "未命中业务规则", d)

print("E. clause 缺失也不得崩、不得误判")
res = _route_of(base(rule_hits=[{"rule_id": "R001", "severity": "block"}]))
d = _rk_detail(res)
check("E1 无 clause 仍能命中", d.startswith("命中 1 条"), d)
check("E2 列出 R001", "R001" in d, d)

print("F. 安全门拦截时短路，不进规则展示")
res = _route_of(base(security={"blocked": True, "vectors": [{"type": "injection"}]},
                     rule_hits=[{"rule_id": "R030", "severity": "info"}]))
check("F1 路由为安全门直判", res[0].startswith("安全门直判"), res[0])
check("F2 无规则步骤", _rk_detail(res) is None)
check("F3 llm_calls=0", res[2] == 0)

print()
print("PASS=%d FAIL=%d" % (PASS, len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
print("ALL PASS")
