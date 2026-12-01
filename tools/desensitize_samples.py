# -*- coding: utf-8 -*-
"""把 43 张可配对发票全部脱敏后放进仓库，供评委一键复现。

## 为什么扩到 43 张

原来只放了 5 张样例，默认跑 `tools/real_invoice_full_truth.py` 只能算出 5 张，
对外那个 50.0% / 误放行 2.6% 复现不出来。现在把**能唯一配对的 42 张全部**放进来。

（另外 68 张要么同金额多张无法唯一对应，要么是 jpg/OFD，物理上配不上，
 这一点在 README 与文档里都写明了。）

## 脱敏原则

只保留复现所需：品名、金额、税率、日期、发票号（用于重号检测）。
隐去：购买方/销售方名称、纳税人识别号、开票人姓名、地址电话。

## 踩过的坑（照做能少改四遍）

  · apply_redactions 必须显式 text=PDF_REDACT_TEXT_REMOVE；
  · 一页只加一次 redact 标注，加多了会整页失效；
  · redact 按文本对象清，会把同一文本框的相邻行一起擦掉 —— 所以本脚本
    **只盖公司名/税号/开票人这些独立字段**，不动正文；
  · TTC 字体（msyh.ttc）不要配 fontname，否则整页字形会被破坏；
  · 每张处理完断言：税号与公司名特征已消失。

用法：python tools/desensitize_samples.py [--src <原始票据目录>]
"""
import csv
import glob
import os
import re
import sys

import pymupdf as fitz

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "ruleout_real", "tickets")
LABELS = os.path.join(ROOT, "data", "ruleout_real", "标注表-A-111张.csv")
DEFAULT_SRC = "C:/Users/k1753/Downloads/_all_tickets"

# 公司名、税号、开票人姓名
HIDE_PAT = re.compile(r"(有限公司|有限责任公司|商行|专卖店|经营部|合作社|中心$|厂$)")
TAXID = re.compile(r"^[0-9A-Z]{18}$")


def pairable(src):
    """一张发票只能归给一条标注。

    实测：89 元只有 1 张发票，却被 RO005（背心吊带）与 RO104（糯米笋尖）两条标注共享。
    不处理的话两者都会配到同一张票，等于同一张票被算两次——
    脱敏后文件名带编号、配对改成"优先按编号"，这个问题被放大成误放行 5.0%（应为 2.5%）。
    现在的规则：金额命中多条的，按标注顺序只把票给第一条，其余判为"无法唯一对应"。
    """
    """(编号, 发票路径) —— 与 real_invoice_full_truth.py 同一套配对规则。"""
    with open(LABELS, encoding="utf-8-sig") as f:
        labels = {r["编号"]: r for r in csv.DictReader(f) if r.get("编号")}
    by_amt = {}
    for p in glob.glob(os.path.join(src, "**", "*.pdf"), recursive=True):
        m = re.search(r"([\d]+(?:\.[\d]+)?)\.pdf$", os.path.basename(p))
        if m:
            by_amt.setdefault(round(float(m.group(1)), 2), []).append(p)
    out, used = [], set()
    for rid in sorted(labels):
        lab = labels[rid]
        cands = [c for c in by_amt.get(round(float(lab["金额"] or 0), 2), []) if c not in used]
        if len(cands) == 1:
            out.append((rid, cands[0]))
            used.add(cands[0])
    return out


def desensitize(src, dst):
    d = fitz.open(src)
    p = d[0]
    words = p.get_text("words")
    # 税号不能只按"18 位串"认：发票号、原始订单号也是长数字串，而发票号**必须保留**
    # （下游要用它做重号检测）。真正的税号总是紧跟在「纳税人识别号」标签后面，
    # 或在同一水平线上（标签与值分属两个文本块）。按这个位置关系判定。
    label_y = [w[3] for w in words if "纳税人识别号" in w[4] or "信用代码" in w[4]]
    hits = []
    for w in words:
        txt = w[4]
        hide = bool(HIDE_PAT.search(txt)) or "开票人" in txt
        if TAXID.match(txt):
            near = any(abs(w[3] - y) < 14 for y in label_y) or                    any(w[0] < lw[2] + 6 and abs(w[1] - lw[1]) < 6
                       for lw in words if "纳税人识别号" in lw[4] or "信用代码" in lw[4])
            if near:
                hide = True
        if hide:
            hits.append((fitz.Rect(w[:4]), txt))
    if hits:
        # 一页只加一次标注（多次会让 apply_redactions 整页失效）
        for r, _ in hits:
            p.add_redact_annot(fitz.Rect(r.x0 - 1, r.y0 - 1, r.x1 + 1, r.y1 + 1), fill=(1, 1, 1))
        p.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=0,
                           text=fitz.PDF_REDACT_TEXT_REMOVE)
        # 说明：曾尝试擦除后写回"[商户类别]"占位，想让童书判定保住线索。
        # 实测无效——童书判定依赖的是具体品类词（小彼恩/点读/绘本），
        # 写回"[母婴用品商户]"并不在设计里就能命中，等于为评测集定制规则。
        # 所以不写回，把"脱敏副本上 RO040 会漏判"如实记进文档。
    d.save(dst, garbage=4, deflate=True, clean=True)
    d.close()
    return len(hits)


def main():
    src = DEFAULT_SRC
    if "--src" in sys.argv:
        src = sys.argv[sys.argv.index("--src") + 1]
    if not os.path.isdir(src):
        raise SystemExit("找不到原始票据目录：%s（用 --src 指定）" % src)

    os.makedirs(OUT, exist_ok=True)
    pairs = pairable(src)
    print("可配对发票 %d 张，输出到 %s" % (len(pairs), os.path.relpath(OUT, ROOT)))
    bad = []
    for rid, path in pairs:
        base = re.sub(r"[^\w\-\u4e00-\u9fa5.]", "", os.path.basename(path))
        dst = os.path.join(OUT, "%s-%s" % (rid, base))
        n = desensitize(path, dst)
        # 断言：税号与公司名特征是 18 位串/含"有限公司"，脱敏后不应再出现
        t = fitz.open(dst)[0].get_text()
        leaked = []
        # 断言要精确匹配"独立成词的 18 位串"：发票号是 20 位、订单号也是 20 位，
        # 用 {18} 不加边界会把它们的前 18 位截出来，造成假残留（实测 43 张全假阳性）。
        if re.search(r"(?<![0-9A-Z])[0-9A-Z]{18}(?![0-9A-Z])", t):
            leaked.append("税号")
        if "有限公司" in t or "有限责任公司" in t:
            leaked.append("公司名")
        if leaked:
            bad.append((rid, leaked))
        print("  %-6s %-26s 覆盖 %2d 处%s" % (rid, dst.split(os.sep)[-1][:26], n,
                                            "  ⚠️ 残留 " + ",".join(leaked) if leaked else ""))
    print()
    if bad:
        raise SystemExit("有 %d 张脱敏后仍有残留：%s" % (len(bad), bad))
    print("全部 %d 张脱敏完成，无残留。" % len(pairs))


if __name__ == "__main__":
    main()
