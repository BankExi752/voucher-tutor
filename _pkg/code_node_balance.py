def main(args: dict) -> dict:
    """借贷平衡校验（R001，block 级）—— 在 AgentArts 代码节点内执行。

    与 core/rules.py 的 R001 / is_balanced 同一口径：
    金额各自四舍五入到「分」后必须严格相等，**不用容差**——
    容差会让"差一分钱"落进区间被误判为平衡，这是财务上不能接受的。
    """
    v = args.get("voucher") or {}
    if isinstance(v, str):
        import json
        try:
            v = json.loads(v)
        except Exception:
            v = {}

    lines = v.get("lines") or []
    debit = 0.0
    credit = 0.0
    for ln in lines:
        try:
            debit += float(ln.get("debit") or 0)
            credit += float(ln.get("credit") or 0)
        except Exception:
            continue

    try:
        balanced = round(debit, 2) == round(credit, 2)
    except Exception:
        balanced = False

    diff = round(debit - credit, 2)
    hit = not balanced
    return {
        "balanced": balanced,
        "debit": round(debit, 2),
        "credit": round(credit, 2),
        "diff": diff,
        "rule_id": "R001",
        "severity": "block",
        "hit": hit,
        "verdict": "reject" if hit else "pass",
        "message": "借贷不平：借方 %.2f / 贷方 %.2f，差额 %.2f" % (debit, credit, diff) if hit else "借贷平衡",
    }
