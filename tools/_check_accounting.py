"""
tools/_check_accounting.py —— 会计真实视角评测

回答的问题不是"指标好不好看"，而是：
  一张真实的票据 + 一份真实的录入，交给系统，
  会计会不会照着这个结论去入账？

评测口径（与 data/eval_accounting.json 的标注对齐）：
  1. 科目 Top1 是否等于会计金标准 expected_top1
  2. 票面与录入冲突时，是否**显式暴露**了冲突（expected_conflict）
  3. 业务内容不足时，是否判信息不足而不是瞎猜（expected_insufficient）
  4. 不该报冲突时不能误报（假冲突会淹没真冲突）

用法：
    python3 tools/_check_accounting.py
"""
import io
import json
import os
import sys


def _find_root(start):
    """项目根自动定位：脚本可能在 <项目根>/、<项目根>/tools/，
    也可能放在 <项目根> 的**同级目录**（如工作区根目录）下。
    因此既向上逐级找，也向下看一级子目录，直到找到含 core/ 与 data/ 的目录。
    """
    def _is_root(d):
        return (os.path.isdir(os.path.join(d, "core"))
                and os.path.isdir(os.path.join(d, "data")))

    start = os.path.abspath(start)
    d = start
    for _ in range(5):
        if _is_root(d):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    try:
        for name in sorted(os.listdir(start)):
            sub = os.path.join(start, name)
            if os.path.isdir(sub) and _is_root(sub):
                return sub
    except OSError:
        pass
    return start


ROOT = _find_root(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import subject_tree as st          # noqa: E402
from core import arbitration as arb         # noqa: E402

SET_PATH = os.path.join(ROOT, "data", "eval_accounting.json")

PASS = 0
FAIL = 0
FAILURES = []


def check(name, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        FAILURES.append((name, got, want))
        print("  [FAIL] %s | got=%r want=%r" % (name, got, want))


def build_case(c):
    """把评测用例还原成"真实的 OCR 抽取结果 + 凭证"。"""
    item = (c.get("ocr_item") or "").strip()
    raw = ""
    if item:
        raw = "收据 品名 %s 金额 %s 元" % (item, c.get("amount"))
    extracted = {
        "ocr_real": bool(c.get("ocr_real")),
        "overall_confidence": 0.93 if c.get("ocr_real") else 0.0,
        "reject": False,
        "raw_text": raw,
        "fields": [
            {"name": "amount", "value": c.get("amount"), "confidence": 0.92},
            {"name": "suggested_subject", "value": "未识别", "confidence": 0.1},
        ],
    }
    if item:
        extracted["fields"].append(
            {"name": "item_name", "value": item, "confidence": 0.95})
    voucher = {
        "amount": c.get("amount"),
        "subject": c.get("subject") or "",
        "scene": c.get("scene") or "expense",
        "summary": c.get("summary") or "",
        "lines": [
            {"summary": c.get("summary") or "", "debit": c.get("amount") or 0, "credit": 0},
            {"summary": "银行存款", "debit": 0, "credit": c.get("amount") or 0},
        ],
    }
    return voucher, extracted


def main():
    with io.open(SET_PATH, encoding="utf-8") as f:
        data = json.load(f)
    cases = data["cases"]

    print("=" * 74)
    print("会计真实视角评测集：%s（%d 条）" % (data["dataset"], len(cases)))
    print("=" * 74)

    print("\n1. 逐条判定")
    for c in cases:
        cid = c["id"]
        voucher, extracted = build_case(c)
        ctx = st.ctx_from_voucher(voucher, extracted, "%s.jpg" % cid)
        rec = st.recommend(ctx)
        cands = rec.get("candidates") or []
        top1 = cands[0]["subject"] if cands else ""
        conflicted = bool(rec.get("evidence_conflict"))

        print("\n--- %s ---" % cid)
        print("   标注: top1=%s 冲突=%s 信息不足=%s | %s"
              % (c.get("expected_top1") or "(应无候选)",
                 c.get("expected_conflict", False),
                 c.get("expected_insufficient", False),
                 (c.get("note") or "")[:60]))

        # 1) 业务内容不足 -> 必须判信息不足
        if c.get("expected_insufficient"):
            check("%s 信息不足时熔断" % cid, bool(rec.get("insufficient")), True)
            check("%s 信息不足时零候选" % cid, len(cands), 0)
            continue

        # 2) 科目 Top1
        check("%s 科目 Top1" % cid, top1, c.get("expected_top1"))

        # 3) 冲突必须显式暴露（真冲突不能吞掉）
        if c.get("expected_conflict"):
            check("%s 检出票面/录入冲突" % cid, conflicted, True)
            cf = rec.get("evidence_conflict") or {}
            check("%s 冲突带票面品名" % cid, bool(cf.get("ticket_item")), True)
            check("%s 冲突说明以票面为准" % cid,
                  bool((cf.get("resolution") or "").strip()), True)
            # 4) 冲突时最终判定必须转人工 —— 不能"可以入账·不需要转人工"
            final = arb.resolve([], [{"agent": "rulekeeper", "vote": "accept",
                                      "confidence": 0.9}],
                                 {"rulekeeper": 1.5},
                                 voucher={"amount": c.get("amount")},
                                 evidence_conflict=cf)
            check("%s 冲突时判定为 flag（需转人工）" % cid,
                  final.get("decision"), "flag")
            check("%s 冲突时由 P1.5 层收敛" % cid,
                  (final.get("resolved_by") or {}).get("level"), "P1.5")

        # 5) 不得误报冲突
        else:
            check("%s 不误报冲突" % cid, conflicted, False)
            final = arb.resolve([], [{"agent": "rulekeeper", "vote": "accept",
                                      "confidence": 0.9}],
                                 {"rulekeeper": 1.5},
                                 voucher={"amount": c.get("amount")})
            check("%s 无冲突时不触发 P1.5" % cid,
                  (final.get("resolved_by") or {}).get("level") != "P1.5", True)

    print("\n" + "=" * 74)
    print("2. 汇总")
    print("=" * 74)
    print("  通过 %d 项，失败 %d 项" % (PASS, FAIL))
    if FAILURES:
        print("\n  失败明细：")
        for name, got, want in FAILURES:
            print("    %s | got=%r want=%r" % (name, got, want))
        return 1
    print("  全部通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
