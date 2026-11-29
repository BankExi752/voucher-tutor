def main(args: dict) -> dict:
    """R001 借贷平衡校验（block 级）—— 在 AgentArts 代码节点内执行。

    与 core/rules.py 的 is_balanced 同一口径：金额各自四舍五入到「分」后必须严格相等，
    不使用容差（容差会让"差一分钱"落进区间被误判为平衡）。

    上线形态：voucher-review-native 工作流中新增的「代码」节点，
    入口参数名 amount（实际承载工作流输入 JSON），输出 hit / diff。
    """
    import json

    v = args.get("amount") or {}
    if isinstance(v, str):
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

    balanced = round(debit, 2) == round(credit, 2)
    diff = round(debit - credit, 2)
    return {"hit": not balanced, "diff": diff}
