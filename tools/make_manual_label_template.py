# -*- coding: utf-8 -*-
"""生成「人工独立标注表」空白模板（60 条分层抽样）。

设计原则（为什么这样写）：
  1. 只给标注者看**凭证内容本身**（摘要/金额/科目/分录），不给系统判定、不给金标准。
  2. 按难度分层抽样（L1–L5 各 12 条），保证覆盖不同歧义程度。
  3. 输出两列空白：结论 + 理由。填完用 tools/annotation_kappa.py 算 A×D Kappa。
  4. 文件里不含任何已有标签，可从程序层面证明"标注者没见过答案"。

用法：
    python tools/make_manual_label_template.py [输出目录]
"""
import csv
import json
import os
import random
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVAL = os.path.join(ROOT, "data", "eval.json")
OUT_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs")

PER_TIER = 12          # 每层 12 条 × 5 层 = 60
SEED = 20261130        # 固定种子，保证可复现


def main():
    cases = json.load(open(EVAL, encoding="utf-8"))
    by_tier = defaultdict(list)
    for c in cases:
        by_tier[c.get("tier") or "?"].append(c)

    rng = random.Random(SEED)
    picked = []
    for tier in sorted(by_tier):
        pool = sorted(by_tier[tier], key=lambda c: c["id"])
        rng.shuffle(pool)
        picked.extend(pool[:PER_TIER])

    picked.sort(key=lambda c: (c.get("tier", ""), c["id"]))

    os.makedirs(OUT_DIR, exist_ok=True)
    csv_path = os.path.join(OUT_DIR, "人工独立标注表-60条.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["编号", "难度层", "凭证摘要", "金额", "录入科目", "业务场景",
                    "借贷分录", "你的结论", "你的理由（一句话）"])
        for c in picked:
            inp = c.get("input") or {}
            lines = inp.get("lines") or []
            line_txt = " ; ".join(
                "%s 借%s 贷%s" % (l.get("summary", ""),
                                  l.get("debit", 0) or 0,
                                  l.get("credit", 0) or 0) for l in lines)
            w.writerow([
                c["id"], c.get("tier", ""),
                inp.get("summary", "") or "（无摘要）",
                inp.get("amount", ""),
                inp.get("subject", ""),
                inp.get("scene", ""),
                line_txt,
                "", "",
            ])

    md_path = os.path.join(OUT_DIR, "人工独立标注指引.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("""# 人工独立标注指引（60 条分层抽样）

## 这是一个什么任务

对 VoucherTutor 的 60 条凭证样例做**独立判断**：这张凭证应当「可入账 / 需复核 / 不予通过」。
你的判断将用于计算与第一标注者（人工 A）的一致性，证明标注质量。

## 三条铁律

1. **不要看系统判定**：不要打开演示站去比对系统结论，也不要看 `data/eval.json`、
   `annotation_*.csv`、任何含 `expected` 的文件。看了就不叫"独立"。
2. **不要问别人**：这是独立标注，讨论会污染结果。
3. **拿不准就选 flag**：「需复核」是财务上的合理答案，不要为了"显得确定"硬选 accept/reject。

## 三种结论怎么选

| 结论 | 含义 | 典型情形 |
|---|---|---|
| `accept` | 合规，可入账 | 借贷平衡、科目与业务相符、摘要写清了买什么/给谁用、金额未超限、有审批 |
| `flag` | 存疑，必须转人工 | 要素不全、摘要空泛、金额接近或超限额、科目可能错配、票面与录入不一致、拿不准 |
| `reject` | 不予通过 | 借贷不平衡、金额明显错误、注入/恶意内容、确定性硬性违规 |

## 填写方式

打开 `人工独立标注表-60条.csv`（用 Excel 或 WPS），只填最后两列：

- **你的结论**：填 `accept` / `flag` / `reject`（小写英文，不要填中文）
- **你的理由**：一句话，说明你为什么这么判（例：「摘要只写办公用品，看不出买什么」「借贷差额 100 元」）

其余列（编号、难度层、凭证摘要、金额、录入科目、业务场景、借贷分录）是凭证内容，不要改。

## 时间预估

一条约 1–2 分钟，60 条约 **1.5–2 小时**。可以分几次做，做完一起交。

## 做完之后

把 CSV 交给团队，运行：

```bash
python tools/annotation_kappa.py kappa --a data/annotation_A.csv --b 人工独立标注表-60条.csv
```

会输出 A×D 的 Cohen's Kappa、分歧清单与方向分析。
结果无论高低都**如实写进材料**——一致性低说明任务有真实主观空间，这本身是可披露的发现。

## 关于文件本身

本表由 `tools/make_manual_label_template.py` 生成，脚本只读了凭证内容字段
（summary / amount / subject / scene / lines / tier），**未读取任何标签字段**，
因此可以证明模板不含答案。
""")

    print("已生成：")
    print("  " + csv_path)
    print("  " + md_path)
    print("\n抽样分布：")
    for tier in sorted(by_tier):
        print(f"  {tier}: 从 {len(by_tier[tier])} 条中抽 {min(PER_TIER, len(by_tier[tier]))} 条")
    print(f"  合计 {len(picked)} 条")


if __name__ == "__main__":
    main()
