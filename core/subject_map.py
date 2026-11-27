"""科目父子映射表 —— 约束"父级科目"的表达方式与排序位置。

为什么需要这张表（实测驱动的设计约束）：
A/B 实测（`tools/_llm_subject_ab.py --probe`，8 条规则盲区探针）发现，通用大模型
在本科目体系上**倾向返回父级科目**（如「管理费用」），把决策树给出的叶子科目
（如「管理费用-咨询费」）覆盖掉，Top-1 命中率从 5/8 掉到 2/8。

第一版处理是"直接把父级候选丢弃"，实测下来有两个副作用：
  1. **信息丢失** —— 模型认为它属于"管理费用"这一层级，这个判断本身是有价值的，
     直接丢掉等于把模型的语义贡献一起扔了；
  2. 页面看不到"为什么模型给的不是这个科目"，会计无法据此复核。

本模块把处理方式细化为一张**显式映射表**：
  - 父级科目**允许进入次选位**（不丢弃），但：
    · 置信度按 `PARENT_PENALTY` 打折（信息量更少，理应排在更后）；
    · 强制不占据 Top-1（决策树主位，实测更精确）；
    · 附带 notes，明确写出"父级科目，需细化到：xxx / yyy"，
      并把对应的叶子科目一并列出，会计一眼能看出该怎么改。
  - 顶层科目（无下级）不受此约束。

这张表同时是**可交付的可见资产**：方案与答辩材料里可以直接展示，
说明"我们知道父子关系是什么，并据此约束了模型的话语权"，而不是一句口号。
"""

from __future__ import annotations

__all__ = ["PARENT_MAP", "TOP_LEVEL", "PARENT_PENALTY", "parent_of",
           "children_of", "is_parent_of", "level_of", "describe", "map_rows"]


# 父级科目 → 其下可入账的叶子科目（显式维护，便于答辩展示与后续扩充）
PARENT_MAP = {
    "管理费用": [
        "管理费用-业务招待费", "管理费用-办公费", "管理费用-咨询费",
        "管理费用-培训费", "管理费用-差旅费", "管理费用-租赁费",
        "管理费用-职工福利费",
    ],
    "销售费用": [
        "销售费用-差旅费",
    ],
    "应付职工薪酬": [
        "应付职工薪酬-工资",
    ],
}

# 父级候选的置信度折扣：父级信息量更少，理应排在更后
PARENT_PENALTY = 0.6


def _rev():
    rev = {}
    for p, kids in PARENT_MAP.items():
        for k in kids:
            rev[k] = p
    return rev


_REVERSE = _rev()


def TOP_LEVEL():
    """返回顶层科目集合（本身就是父级的那些）。"""
    return set(PARENT_MAP.keys())


def parent_of(subject):
    """返回科目的父级；若不是任何科目的下级则返回 None。"""
    s = (subject or "").strip()
    return _REVERSE.get(s)


def children_of(parent):
    """返回父级科目下的叶子科目列表（父级不存在时返回空列表）。"""
    return list(PARENT_MAP.get((parent or "").strip(), []))


def is_parent_of(parent, child):
    """parent 是否为 child 的父级。"""
    return (child or "").strip() in PARENT_MAP.get((parent or "").strip(), [])


def level_of(subject):
    """返回科目的层级：'leaf'（叶子）/ 'parent'（父级）/ 'standalone'（独立科目）。"""
    s = (subject or "").strip()
    if not s:
        return "standalone"
    if s in PARENT_MAP:
        return "parent"
    if s in _REVERSE:
        return "leaf"
    return "standalone"


def describe(subject):
    """给父级候选生成一句人类可读的说明（写进候选的 notes，前端可见）。"""
    s = (subject or "").strip()
    kids = children_of(s)
    if not kids:
        return ""
    return "父级科目（信息量较少），需细化到：%s" % "、".join(kids)


def map_rows():
    """导出映射表行，供文档与页面展示。"""
    rows = []
    for p in sorted(PARENT_MAP):
        for k in PARENT_MAP[p]:
            rows.append({"parent": p, "child": k})
    return rows
