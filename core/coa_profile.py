"""core/coa_profile.py —— 会计科目表（Chart of Accounts）profile 的加载、继承解析与校验。

为什么不能把科目表写在代码里
----------------------------
两套准则的编码体系是**结构性冲突**的，不是"多几个科目"那么简单：

    编码    企业会计准则                    小企业会计准则
    4001    实收资本（权益类，贷）          生产成本（成本类，借）
    4101    盈余公积（权益类，贷）          制造费用（成本类，借）
    5001    生产成本（成本类，借）          主营业务收入（损益类，贷）
    5301    研发支出（成本类，借）          营业外收入（损益类，贷）
    5401    工程施工（成本类，借）          主营业务成本（损益类，借）
    6602    管理费用                        不存在（小企业是 5602）

同一串数字在两套准则下**方向与性质相反**。改造前 core/coa.py 的
_CODE_MAP 硬编码企业会计准则口径，`from_code("5001")` 恒返回「生产成本」；
小企业账套传 5001（实为主营业务收入）会被认成成本——收入记成成本。
这不是"配置不够灵活"，是会算错账。

所以：科目表是**数据**，按 profile 落地；代码只负责加载、合并、校验、查询。

profile 文件契约
----------------
* 一个 JSON 一份表，放在 data/coa/<profile_id>.json；
* `extends` 指向父 profile，只写差异（行业差异用 overlay 表达，不复制整表：
  5 行业 × 2 准则 = 10 份重复表，改一处要改十处，那只是"把写死搬进了 JSON"）；
* 子表同 `code`（或同 `name`，用于无编码的 alias）的条目**按字段合并**覆盖父表，
  未写的字段继承父表——因此 overlay 可以只改一句 `detail_policy`；
* 合并顺序：根 → 叶，子覆盖父。

科目条目字段
------------
code          科目编码，可空（alias / 报表用词）。层级用点号：2221.01.01
name          **完整科目路径名**（"管理费用-办公费"）。写成叶子名也行，resolve 会按
              parent 链自动补全——手写配置难免偷懒，但要能自动纠正。
element       资产/负债/所有者权益/成本/损益
root_type     Asset/Liability/Equity/Income/Expense（对齐 ERPNext 的 root_type）
report        balance_sheet/profit_loss
direction     debit/credit  余额方向
top_level     是否一级科目
parent        父级，编码或完整名皆可
detail_policy closed=下级必须是已定义明细；open=允许自由扩展；
              缺省时按"该科目下是否已定义明细"推导（与改造前口径等价）
code_source   official=准则原文给号；convention=官方未赋号、按业界约定；alias=非独立科目
alias_of      别名指向的真实科目（编码或名）
aux           辅助核算维度要求
contra        是否备抵科目
source_label  对外说明"这条白名单凭什么在里面"，保持改造前的三种来源标注

用法
----
    from core import coa_profile
    p = coa_profile.resolve()           # 当前账套
    p = coa_profile.resolve("sme_general")
    p["by_code"]["5001"]["name"]        # → 生产成本 / 主营业务收入，取决于是哪套准则
    coa_profile.validate("sme_general") # → [{"level":"error", ...}]

本模块只读文件，不改任何数据；加载失败抛 ProfileError，由调用方决定降级策略。
"""

from __future__ import annotations

import json
import os
import re
import threading

__all__ = [
    "DEFAULT_PROFILE", "ProfileError", "coa_dir", "available", "load", "resolve",
    "validate", "current", "set_current", "render_code", "describe",
]

DEFAULT_PROFILE = "cas_general"

_ROOT_TYPES = {"Asset", "Liability", "Equity", "Income", "Expense"}
_REPORTS = {"balance_sheet", "profit_loss"}
_DIRECTIONS = {"debit", "credit"}
_ELEMENTS = {"资产", "负债", "所有者权益", "成本", "损益", "共同"}
_POLICIES = {"closed", "open"}
_CODE_RE = re.compile(r"^\d[\d.]*$")

_LOCK = threading.RLock()
_CACHE = {}      # profile_id -> {"sig": (...), "resolved": {...}}
_OVERRIDE = [None]   # 进程内指定的当前 profile（测试与多租户切换用）


class ProfileError(Exception):
    """profile 不存在 / JSON 坏 / 继承链有环。"""


# ---------------------------------------------------------------------------
# 路径与读取
# ---------------------------------------------------------------------------
def coa_dir():
    """科目表目录：VT_COA_DIR 优先，其次 config.COA_DIR，最后按项目根推导。"""
    env = os.getenv("VT_COA_DIR")
    if env:
        return env
    try:
        import config
        d = getattr(config, "COA_DIR", None)
        if d:
            return d
    except Exception:
        pass
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "data", "coa")


def _path(pid):
    if not pid or not re.match(r"^[A-Za-z0-9_\-]+$", str(pid)):
        raise ProfileError("非法的 profile_id: %r" % (pid,))
    p = os.path.join(coa_dir(), pid + ".json")
    if not os.path.exists(p):
        raise ProfileError("科目表 profile 不存在: %s" % p)
    return p


def _read(pid):
    p = _path(pid)
    try:
        with open(p, "r", encoding="utf-8") as f:
            doc = json.load(f)
    except ValueError as e:
        raise ProfileError("科目表 profile JSON 解析失败 %s: %s" % (p, e))
    except OSError as e:
        raise ProfileError("科目表 profile 读取失败 %s: %s" % (p, e))
    if not isinstance(doc, dict) or not isinstance(doc.get("accounts"), list):
        raise ProfileError("科目表 profile 结构非法（缺 accounts 数组）: %s" % p)
    return doc


def available():
    """列出当前目录下可用的 profile_id。"""
    d = coa_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return sorted(n[:-5] for n in names if n.endswith(".json"))


def load(pid):
    """读取单个 profile 的原始 JSON（未合并父表）。"""
    return _read(pid)


# ---------------------------------------------------------------------------
# 继承链与合并
# ---------------------------------------------------------------------------
def _chain(pid):
    """沿 extends 向上取链，返回 [根, ..., 叶]。有环或断链抛 ProfileError。"""
    out, seen, cur = [], set(), pid
    while cur:
        if cur in seen:
            raise ProfileError("profile 继承链有环: %s" % " -> ".join(out + [cur]))
        seen.add(cur)
        doc = _read(cur)
        out.append(doc)
        cur = doc.get("extends") or None
    out.reverse()
    return out


def _sig(pid):
    """继承链上所有文件的 (路径, mtime, size)，用于热加载判断。"""
    parts = []
    try:
        for doc in _chain(pid):
            p = _path(doc.get("profile_id") or pid)
            st = os.stat(p)
            parts.append((p, st.st_mtime, st.st_size))
    except (ProfileError, OSError):
        return None
    return tuple(parts)


def _text(x):
    return (x or "").strip()


def _entry_copy(src):
    out = {}
    for k, v in src.items():
        out[k] = list(v) if isinstance(v, list) else v
    return out


def _merge(parent, child):
    """按字段合并：child 里出现的键覆盖 parent，未出现的继承。"""
    out = _entry_copy(parent)
    for k, v in child.items():
        if v is None and k != "code":
            continue
        out[k] = list(v) if isinstance(v, list) else v
    return out


def _resolve_chain(chain):
    """把继承链合并成一份 accounts 列表，并补全完整名/父子关系。"""
    order = []            # 保持插入顺序的 key
    acc = {}              # key -> entry
    dups = []             # 同一文件内的重复（跨文件重复是合法的 overlay 覆盖）
    for doc in chain:
        pid = doc.get("profile_id")
        seen_c, seen_n = set(), set()
        for a in doc.get("accounts") or []:
            if not isinstance(a, dict):
                continue
            code = _text(a.get("code"))
            name = _text(a.get("name"))
            if code:
                if code in seen_c:
                    dups.append({"profile": pid, "kind": "code", "key": code, "name": name})
                seen_c.add(code)
            if name:
                if name in seen_n:
                    dups.append({"profile": pid, "kind": "name", "key": name, "code": code})
                seen_n.add(name)
            if not code and not name:
                continue
            key = ("c", code) if code else ("n", name)
            if key in acc:
                acc[key] = _merge(acc[key], a)
            else:
                acc[key] = _entry_copy(a)
                order.append(key)

    entries = [acc[k] for k in order]

    # 补全完整名：parent 可以是编码也可以是名，迭代到稳定。
    # 只给**叶子名**（不含 "-"）补前缀；已经写成完整路径却与父级对不上的，
    # 那是配置写错了，交给 validate 报 NAME_PATH_MISMATCH——
    # 自动"修好"会让「销售费用-办公费 挂在管理费用下」这种错配静默通过。
    for _ in range(12):
        by_code = {_text(e.get("code")): e for e in entries if _text(e.get("code"))}
        by_name = {_text(e.get("name")): e for e in entries if _text(e.get("name"))}
        changed = False
        for e in entries:
            p = _text(e.get("parent"))
            if not p:
                continue
            par = by_code.get(p) or by_name.get(p)
            if par is None:
                continue
            pn = _text(par.get("name"))
            nm = _text(e.get("name"))
            if not pn or not nm or nm == pn or nm.startswith(pn + "-") or "-" in nm:
                continue
            e["name"] = pn + "-" + nm
            changed = True
        if not changed:
            break

    # 父子关系、top_level、detail_policy 推导
    by_name = {_text(e.get("name")): e for e in entries}
    by_code = {_text(e.get("code")): e for e in entries if _text(e.get("code"))}
    children = {}
    for e in entries:
        nm = _text(e.get("name"))
        p = _text(e.get("parent"))
        par = by_code.get(p) or by_name.get(p) if p else None
        if par is None and "-" in nm:
            par = by_name.get(nm.rsplit("-", 1)[0])
        if par is not None:
            e["parent_name"] = _text(par.get("name"))
            e["parent_code"] = _text(par.get("code"))
            children.setdefault(_text(par.get("name")), []).append(nm)
        else:
            e["parent_name"] = ""
            e["parent_code"] = ""
        if "top_level" not in e:
            e["top_level"] = not e["parent_name"]

    for e in entries:
        nm = _text(e.get("name"))
        if e.get("detail_policy") not in _POLICIES:
            e["detail_policy"] = "closed" if children.get(nm) else "open"
        if not e.get("source_label"):
            e["source_label"] = _text(by_name.get(_text(e.get("alias_of")), {}).get("source_label")) \
                if isinstance(by_name.get(_text(e.get("alias_of"))), dict) else ""
        if not e.get("source_label"):
            e["source_label"] = "科目表 profile"

    meta = {}
    for doc in chain:
        for k, v in doc.items():
            if k == "accounts":
                continue
            if k == "notes":
                meta.setdefault("notes", []).extend(v or [])
            else:
                meta[k] = v
    meta["accounts"] = entries
    meta["children"] = children
    meta["by_code"] = {_text(e.get("code")): e for e in entries if _text(e.get("code"))}
    meta["by_name"] = by_name
    meta["dups"] = dups
    meta["chain"] = [d.get("profile_id") for d in chain]
    meta["profile_id"] = (chain[-1].get("profile_id") if chain else None) or DEFAULT_PROFILE
    meta.setdefault("code_style", "dotted")
    meta.setdefault("currency", "CNY")
    return meta


def resolve(pid=None):
    """解析并缓存（按文件 mtime 失效），返回合并后的账套科目表。"""
    pid = pid or current()
    with _LOCK:
        sig = _sig(pid)
        hit = _CACHE.get(pid)
        if hit is not None and sig is not None and hit["sig"] == sig:
            return hit["resolved"]
        resolved = _resolve_chain(_chain(pid))
        _CACHE[pid] = {"sig": sig, "resolved": resolved}
        return resolved


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def validate(pid=None):
    """校验一份（已合并的）科目表，返回问题列表；空列表表示通过。

    这类错误不该等到导出/入账时才发现：一个不存在的 parent 会让
    is_known 的"找最近已知父级"静默退化成"找不到父级→非法"，
    表现是"一批正常凭证被判自造科目"，而根因在配置里。
    """
    out = []

    def bad(level, code, msg):
        out.append({"level": level, "code": code, "msg": msg})

    try:
        p = resolve(pid)
    except ProfileError as e:
        return [{"level": "error", "code": "PROFILE_LOAD", "msg": str(e)}]

    # 同一文件内的重复编码/重名：_resolve_chain 已把它们合并成一条（否则 by_code
    # 会静默丢掉一张），所以这里必须从 dups 里捞回来报错。不报的后果是
    # 「配置写重了」表现成「后写的那条覆盖了先写的」，账套少一个科目而无人知道。
    for d in p.get("dups") or []:
        if d.get("kind") == "code":
            bad("error", "DUP_CODE", "编码重复：%s（%s 同文件内出现两次，后者覆盖前者）"
                % (d.get("key"), d.get("name") or d.get("profile")))
        elif d.get("kind") == "name":
            bad("error", "DUP_NAME", "科目名重复：%s（同一文件内出现两次）" % d.get("key"))

    seen_code, seen_name = {}, {}
    for e in p["accounts"]:
        code = _text(e.get("code"))
        name = _text(e.get("name"))
        if not name:
            bad("error", "EMPTY_NAME", "条目缺少 name（code=%r）" % code)
            continue
        if code:
            if not _CODE_RE.match(code):
                bad("error", "BAD_CODE", "编码格式非法（只允许数字与点）：%r" % code)
            if code in seen_code:
                bad("error", "DUP_CODE", "编码重复：%s（%s / %s）" % (code, seen_code[code], name))
            seen_code[code] = name
        if name in seen_name:
            bad("error", "DUP_NAME", "科目名重复：%s" % name)
        seen_name[name] = code

        rt = _text(e.get("root_type"))
        if rt and rt not in _ROOT_TYPES:
            bad("error", "BAD_ROOT_TYPE", "%s 的 root_type 非法：%r" % (name, rt))
        rp = _text(e.get("report"))
        if rp and rp not in _REPORTS:
            bad("error", "BAD_REPORT", "%s 的 report 非法：%r" % (name, rp))
        dr = _text(e.get("direction"))
        if dr and dr not in _DIRECTIONS:
            bad("error", "BAD_DIRECTION", "%s 的 direction 非法：%r" % (name, dr))
        el = _text(e.get("element"))
        if el and el not in _ELEMENTS:
            bad("warn", "BAD_ELEMENT", "%s 的 element 不常见：%r" % (name, el))
        pol = e.get("detail_policy")
        if pol not in _POLICIES:
            bad("error", "BAD_POLICY", "%s 的 detail_policy 非法：%r" % (name, pol))

        par = _text(e.get("parent"))
        if par:
            if par not in seen_code and par not in p["by_name"] and not p.get("by_code", {}).get(par):
                # 允许父子顺序颠倒，故只在全表里找
                if par not in {_text(x.get("code")) for x in p["accounts"]}:
                    bad("error", "ORPHAN_PARENT", "%s 的 parent 不存在：%r" % (name, par))
            else:
                pn = _text(e.get("parent_name"))
                if pn and not (name == pn or name.startswith(pn + "-")):
                    bad("error", "NAME_PATH_MISMATCH",
                        "%s 的名字与父级 %s 不构成路径（应为 %s-…）" % (name, pn, pn))

        alias = _text(e.get("alias_of"))
        if alias and alias not in seen_code and alias not in p["by_name"] \
                and alias not in {_text(x.get("code")) for x in p["accounts"]}:
            bad("error", "BAD_ALIAS", "%s 的 alias_of 指向不存在的科目：%r" % (name, alias))

    # 编码层级一致性：子编码必须以父编码开头
    for e in p["accounts"]:
        code, pc = _text(e.get("code")), _text(e.get("parent_code"))
        if code and pc and not code.startswith(pc):
            bad("warn", "CODE_NOT_NESTED", "%s 的编码 %s 不在父编码 %s 之下" % (e.get("name"), code, pc))
    return out


# ---------------------------------------------------------------------------
# 当前账套
# ---------------------------------------------------------------------------
def current():
    """当前生效的 profile_id。

    优先级：进程内覆盖（set_current）> VT_COA_PROFILE > config.COA_PROFILE > 默认。
    文件不存在时**不静默降级**——降级会让"配置没生效"看起来像"配置生效了但没变化"，
    必须由 resolve 抛错、由调用方显式决定回退到内置表。
    """
    if _OVERRIDE[0]:
        return _OVERRIDE[0]
    env = os.getenv("VT_COA_PROFILE")
    if env:
        return env
    try:
        import config
        v = getattr(config, "COA_PROFILE", None)
        if v:
            return v
    except Exception:
        pass
    return DEFAULT_PROFILE


def set_current(pid):
    """进程内切换账套（多租户/测试用）。传 None 恢复默认。"""
    if pid is not None:
        _path(pid)   # 不存在就抛，别让人以为切成功了
    _OVERRIDE[0] = pid
    return current()


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def render_code(code, style=None):
    """按 code_style 渲染科目编码，供用友/金蝶/浪潮导出使用。

    法规只规定增值税专栏的**名称**（财会[2016]22号），不规定编号，
    各家软件的编号不同：用友 22210101、金蝶 2221.01.01。
    所以导出时必须按目标软件的风格渲染，不能拿本表的点号编码直接塞过去。
    """
    if not code:
        return ""
    c = str(code).strip()
    style = style or resolve().get("code_style") or "dotted"
    parts = [x for x in c.split(".") if x]
    if style in ("flat", "ufida", "yonyou", "kingdee_flat"):
        return "".join(parts)
    if style in ("dotted", "dot", "kingdee"):
        return ".".join(parts)
    return c


def describe(pid=None):
    """一眼看清这套表是什么、有多少科目、校验过没过。"""
    try:
        p = resolve(pid)
    except ProfileError as e:
        return {"ok": False, "error": str(e)}
    issues = validate(pid)
    return {
        "ok": not [i for i in issues if i["level"] == "error"],
        "profile_id": p.get("profile_id"),
        "name": p.get("name"),
        "standard": p.get("standard"),
        "standard_name": p.get("standard_name"),
        "industry": p.get("industry"),
        "industry_name": p.get("industry_name"),
        "extends": p.get("extends"),
        "chain": p.get("chain"),
        "code_style": p.get("code_style"),
        "currency": p.get("currency"),
        "accounts": len(p["accounts"]),
        "coded_accounts": len(p["by_code"]),
        "issues": issues,
    }
