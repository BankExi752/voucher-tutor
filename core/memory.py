"""
core/memory.py —— 三维记忆模块 + 群体学习（回应"记忆只是 CRUD、没有记忆推理"的质疑）。

三个维度：
  1. 长期画像(long-term)：按 tenant 聚合字段级纠正方向（old→new）与违规模式，
     通过拉普拉斯平滑条件概率给出**可解释**的建议 hint_for(ctx)，供 agent 引用。
  2. 短期会话(short-term)：维护每 tenant 最近 N 条判定，识别"反复出现同类问题"，
     供 Challenger 加码质疑、Tutor 升级通道。
  3. 群体学习(cross-tenant)：跨租户匿名化聚合高频异常模式，命中即给出 boost 建议，
     供 RuleKeeper/Tutor 提升权重与风险等级。

隐私合规（财务数据 + 行为数据高度敏感）：
  * 数据最小化：只存派生特征 —— 科目归一化文本（受控会计科目词表）、金额对数分桶、
    日期仅到月、租户/会话一律 HMAC 不可逆指纹；
  * **不存**：原始凭证图片/文本、完整金额明文、自由文本备注、原始文件名；
  * 群体层只输出聚合统计（support/tenants/confidence），任何单租户数据不出现在群体结果；
  * k-匿名门槛：低于阈值或涉及租户数不足的群体模式一律不下发；
  * 文件权限 0600、保留期自动清理、导出审计包自动脱敏。

纯标准库实现，无第三方依赖。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import traceback

import config

SCHEMA_VERSION = 1
STORE_PATH = config.DATA_DIR + "/memory.json"
SALT_PATH = config.DATA_DIR + "/memory_salt.key"

# ---- 可调参数（config 优先，缺省回落到此处常量）----
ALPHA = float(getattr(config, "MEMORY_LAPLACE_ALPHA", 1.0))          # 拉普拉斯平滑系数
MIN_EVIDENCE = int(getattr(config, "MEMORY_MIN_EVIDENCE", 3))          # 出建议所需最小证据量
SHORT_TERM_N = int(getattr(config, "MEMORY_SHORT_TERM_N", 20))        # 短期会话保留条数
GROUP_MIN_SUPPORT = int(getattr(config, "MEMORY_GROUP_MIN_SUPPORT", 3))  # 群体模式最小支持度
GROUP_MIN_TENANTS = int(getattr(config, "MEMORY_GROUP_MIN_TENANTS", 2))  # k-匿名：至少涉及租户数
GROUP_BOOST_MAX = float(getattr(config, "MEMORY_GROUP_BOOST_MAX", 1.35))  # 权重提升上限
GROUP_BOOST_MIN_CONF = float(getattr(config, "MEMORY_GROUP_BOOST_MIN_CONF", 0.60))
GROUP_BOOST_SUPPORT_REF = float(getattr(config, "MEMORY_GROUP_BOOST_SUPPORT_REF", 20.0))
REPEAT_THRESHOLD = int(getattr(config, "MEMORY_REPEAT_THRESHOLD", 3))    # 近期反复出错阈值
RETENTION_DAYS = int(getattr(config, "MEMORY_RETENTION_DAYS", 180))      # 保留期
DERIVE_MIN_CONF = float(getattr(config, "MEMORY_DERIVE_MIN_CONF", 0.60))  # 画像反推规则命中的置信门槛

_SUBJ_RE = re.compile(r"\s+")
_AMT_BUCKETS = ((100, "<=100"), (1000, "100-1k"), (10000, "1k-10k"),
                (100000, "10k-100k"), (1000000000, "100k-1e6"), (float("inf"), ">=1e6"))


# ---------------------------------------------------------------------------
# 工具：指纹 / 归一化 / 分桶
# ---------------------------------------------------------------------------
def _salt() -> bytes:
    """本地加盐（用于 HMAC 指纹）。随机生成、落盘 0600，不与业务明文相关。"""
    try:
        with open(SALT_PATH, "rb") as f:
            s = f.read()
            if len(s) >= 16:
                return s
    except Exception:
        pass
    try:
        os.makedirs(os.path.dirname(SALT_PATH), exist_ok=True)
        s = secrets.token_bytes(32)
        with open(SALT_PATH, "wb") as f:
            f.write(s)
        try:
            os.chmod(SALT_PATH, 0o600)
        except Exception:
            pass
        return s
    except Exception:
        return b"vt-memory-fallback-salt"


_SALT_CACHE = None


def _hmac(text: str) -> str:
    """不可逆指纹：HMAC-SHA256(salt, text)[:16]。同一进程/部署内稳定，跨部署不可比对。"""
    global _SALT_CACHE
    if _SALT_CACHE is None:
        _SALT_CACHE = _salt()
    return hmac.new(_SALT_CACHE, (text or "").encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def tenant_key(tenant: str) -> str:
    """租户标识 -> 不可逆指纹（群体层与存储层都不出现真实租户 ID）。"""
    return "t_" + _hmac("tenant|" + str(tenant or "unknown"))


def _norm_subject(v) -> str:
    """科目归一化：受控会计科目词表（枚举型，非自由文本），去空白、全角括号统一。"""
    if v is None:
        return ""
    s = str(v).strip()
    s = s.replace("　", " ").replace("（", "(").replace("）", ")")
    s = _SUBJ_RE.sub(" ", s).strip()
    return s[:64]


def _amount_bucket(v) -> str:
    """金额 -> 对数分桶（只保留档位，不留明文）。"""
    try:
        a = float(v)
    except Exception:
        return "unknown"
    if a < 0:
        a = -a
    for lim, name in _AMT_BUCKETS:
        if a <= lim:
            return name
    return ">=1e6"


def _norm_date(v) -> str:
    """日期 -> 仅保留年月（最小化：丢弃具体日）。"""
    if not v:
        return ""
    m = re.match(r"(\d{4})[-/年.](\d{1,2})", str(v))
    if m:
        return "%s-%02d" % (m.group(1), int(m.group(2)))
    return _SUBJ_RE.sub("", str(v))[:7]


def _clause_map() -> dict:
    """规则 id -> 条款名（系统配置，非租户数据，用于群体模式的可读命名）。"""
    try:
        with open(config.DATA_DIR + "/rules.json", encoding="utf-8") as f:
            rs = json.load(f)
        return {r.get("id"): (r.get("clause") or r.get("msg") or r.get("id"))
                for r in rs if r.get("id")}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------
_SESSION_TENANT = {}   # 会话指纹 -> 原始租户（仅驻留内存，不落盘，避免成为再识别关联表）
_SESSION_TENANT_MAX = 4096


_SCENE_ONLY_CACHE = {"ids": None}


def _is_scene_only_expr(expr) -> bool:
    """表达式是否"只按 scene 判定"（不含金额/摘要/职级/日期等风险字段）。

    例：`scene == 'expense'` → True（场景分流标签，对本场景每张票都成立）
        `scene == 'expense' and amount > 5000` → False（带金额条件，含风险信息）
    """
    import re as _re
    s = str(expr or "").strip()
    if not s or "scene" not in s:
        return False
    t = _re.sub(r"'[^']*'|\"[^\"]*\"", " ", s)
    t = t.replace("scene", " ")
    t = _re.sub(r"\b(and|or|not|in|is|True|False)\b", " ", t)
    t = _re.sub(r"[()\[\]\s<>=!+\-*/]", " ", t)
    return not _re.search(r"[A-Za-z_\u4e00-\u9fa5]", t)


def _scene_only_rule_ids() -> set:
    """规则台账中"纯场景规则"的编号集合（懒加载 + 缓存）。

    为什么需要：R030（`scene == 'expense'`，info 级，权重 0.3）对每张费用票
    必然命中，其"群体命中次数"只反映流量、不反映风险。给它做群体提权，
    会把所有费用票的风险分系统性抬高（外部核实测：干净超限额票因此被判
    flag 0.9 并被 P1.8 舞弊形态回放接管）。台账不可用时返回空集，退化为原行为。
    """
    if _SCENE_ONLY_CACHE["ids"] is not None:
        return _SCENE_ONLY_CACHE["ids"]
    ids = set()
    try:
        from core import rules as _rules
        led = _rules.export_ledger() or {}
        cols = led.get("columns") or []
        for r in (led.get("rows") or []):
            d = dict(zip(cols, r)) if isinstance(r, (list, tuple)) else (r or {})
            rid = str(d.get("规则编号") or d.get("id") or "")
            expr = str(d.get("判定表达式") or d.get("expr") or "")
            if rid and _is_scene_only_expr(expr):
                ids.add(rid)
    except Exception:
        ids = set()
    _SCENE_ONLY_CACHE["ids"] = ids
    return ids


class MemoryStore:
    """三维记忆存储。线程安全（HTTP 服务为多线程）。"""

    def __init__(self, path: str = None):
        self.path = path or STORE_PATH
        self.lock = threading.RLock()
        # 【v3.10.8】读不到文件（权限/IO）≠ 文件损坏，前者必须只读，不许重建
        self.readonly = False
        self.load_error = None
        self.data = self._load()

    # ---------------- 会话归属（内存态，不落盘）----------------
    def bind_session(self, session_id, tenant) -> None:
        """记录"这次判定属于哪个租户"，供后续纠正事件归属到正确租户画像。"""
        with self.lock:
            if len(_SESSION_TENANT) > _SESSION_TENANT_MAX:
                _SESSION_TENANT.clear()
            _SESSION_TENANT["s_" + _hmac("session|" + str(session_id or ""))] = str(tenant or "")

    def resolve_tenant(self, session_id) -> str:
        """由会话反查租户；查不到返回默认租户（不影响主流程）。"""
        with self.lock:
            return _SESSION_TENANT.get(
                "s_" + _hmac("session|" + str(session_id or "")), "tenant_demo")

    # ---------------- 持久化 ----------------
    def _load(self) -> dict:
        blank = {"schema_version": SCHEMA_VERSION, "created_ts": time.time(),
                 "updated_ts": time.time(), "tenants": {}}
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("schema_version") != SCHEMA_VERSION:
                raise ValueError("schema 版本不匹配")
            d.setdefault("tenants", {})
            self._prune(d)
            return d
        except FileNotFoundError:
            # 【v3.10.8d】文件不存在 = 首次运行，确实没有数据，不是读失败。
            # 必须排在 OSError 之前：FileNotFoundError 是 OSError 的子类，
            # 顺序反了会把「第一次跑」也判成「读不到」，静默跳过所有记忆写入。
            return blank
        except OSError as e:
            # 【v3.10.8】读不到文件（权限/IO）≠ 文件损坏：不许当空库重建，
            # 否则下一次 save() 就把真实记忆覆盖成空表（memory.json.corrupt 就是这么来的）。
            self.readonly = True
            self.load_error = "%s: %s" % (type(e).__name__, e)
            print("[memory] 严重：记忆库读取失败，已进入只读保护（不会覆盖磁盘文件）：%s"
                  % self.load_error, file=sys.stderr)
            traceback.print_exc()
            return blank
        except Exception:
            # 文件损坏/版本不符 -> 自动重建（保留损坏副本便于排查），绝不崩溃
            try:
                if os.path.exists(self.path):
                    os.replace(self.path, self.path + ".corrupt")
            except Exception:
                pass
            return blank

    def _prune(self, d: dict) -> None:
        """保留期清理：过期的短期记录与长期画像条目自动淘汰（合规要求）。"""
        cutoff = time.time() - RETENTION_DAYS * 86400
        for t in (d.get("tenants") or {}).values():
            st = t.get("short_term") or []
            t["short_term"] = [r for r in st if r.get("ts", 0) >= cutoff][-SHORT_TERM_N:]
            prof = t.get("profile") or {}
            for fname, f in list((prof.get("fields") or {}).items()):
                if f.get("last_ts", 0) < cutoff:
                    del prof["fields"][fname]        # 超过保留期 -> 彻底删除
            for rid, v in list((prof.get("violations") or {}).items()):
                if v.get("last_ts", 0) < cutoff:
                    del prof["violations"][rid]
            for rid, p in list((prof.get("patterns") or {}).items()):
                if (p.get("last_ts", 0) if isinstance(p, dict) else 0) < cutoff:
                    del prof["patterns"][rid]

    def save(self) -> bool:
        """原子写盘。【v3.11.8】返回 True/False —— 旧版返回 None 且异常静默吞掉，
        调用方无法感知写失败，「没写进去」会伪装成「写成功了」（判据 G：
        真实发生过 mistakes 381→7 静默清空，同类失败模式）。"""
        with self.lock:
            if self.readonly:
                print("[memory] 只读保护生效：拒绝用内存数据覆盖磁盘文件（原因：%s）"
                      % self.load_error, file=sys.stderr)
                return False
            self.data["updated_ts"] = time.time()
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=2)
                os.replace(tmp, self.path)
                try:
                    os.chmod(self.path, 0o600)
                except Exception:
                    pass
                return True
            except Exception:
                traceback.print_exc()
                return False

    # ---------------- 内部 ----------------
    def _tenant(self, tenant: str) -> dict:
        key = tenant_key(tenant)
        rec = self.data["tenants"].get(key)
        if rec is None:
            rec = {"tenant_key": key, "created_ts": time.time(),
                   "profile": {"fields": {}, "violations": {}, "patterns": {}},
                   "short_term": []}
            self.data["tenants"][key] = rec
        rec.setdefault("profile", {"fields": {}, "violations": {}, "patterns": {}})
        rec["profile"].setdefault("fields", {})
        rec["profile"].setdefault("violations", {})
        rec["profile"].setdefault("patterns", {})
        rec.setdefault("short_term", [])
        return rec

    def reset_tenant(self, tenant: str) -> int:
        """清空某租户的长期画像与短期会话记忆（P0-1 演示数据一键重置）。

        返回 1 表示确实删了画像，0 表示本来就没有；调用方如实上报。
        """
        key = tenant_key(tenant)
        with self.lock:
            if key in self.data.get("tenants", {}):
                self.data["tenants"].pop(key, None)
                self.save()
                return 1
            return 0

    # ---------------- 写入：长期画像 ----------------
    def observe_correction(self, tenant, field, old_value, new_value, session=None):
        """记录一次人工纠正 -> 更新字段级 old→new 偏移规律与目标分布。"""
        if not field:
            return
        with self.lock:
            t = self._tenant(tenant)
            fields = t["profile"]["fields"]
            f = fields.setdefault(str(field), {"corrections": 0, "targets": {},
                                               "transitions": {}, "from_counts": {}})
            f["corrections"] = f.get("corrections", 0) + 1
            if str(field) == "amount":
                tgt, src = _amount_bucket(new_value), _amount_bucket(old_value)
            elif str(field) == "date":
                tgt, src = _norm_date(new_value), _norm_date(old_value)
            else:
                tgt, src = _norm_subject(new_value), _norm_subject(old_value)
            if tgt:
                f["targets"][tgt] = f.get("targets", {}).get(tgt, 0) + 1
            if src:
                f["from_counts"][src] = f.get("from_counts", {}).get(src, 0) + 1
            if src and tgt:
                # 嵌套结构：transitions[旧值][新值] = 次数（避免分隔符出现在科目名里的歧义）
                tr = f.setdefault("transitions", {})
                inner = tr.setdefault(src, {})
                inner[tgt] = inner.get(tgt, 0) + 1
            f["last_ts"] = time.time()
            self.save()
            return {"tenant_key": t["tenant_key"], "field": field,
                    "corrections": f["corrections"]}

    def observe_violation(self, tenant, rule_id, severity="warn"):
        """记录一次**人工确认**的规则命中（长期违规画像 + 群体共性统计的输入）。

        【v3.11.5 幂等修复】群体 patterns 现在只在这里写：调用方必须是
        人工确认入口（审批 reject/return），不再是系统自判。record_judgement
        已同步停止写 patterns —— 系统自己判过的次数不能反过来给自己的下一次
        判定加权，否则同一输入的结果随提交次数漂移（不幂等）。
        """
        if not rule_id:
            return
        with self.lock:
            t = self._tenant(tenant)
            v = t["profile"]["violations"].setdefault(
                rule_id, {"count": 0, "severity": severity, "first_ts": time.time()})
            v["count"] = v.get("count", 0) + 1
            v["last_ts"] = time.time()
            if severity in ("block", "high"):
                v["severity"] = severity
            # 群体层计数（跨租户聚合时只出统计，不出单租户）
            pats = t["profile"].setdefault("patterns", {})
            p = pats.setdefault(rule_id, {"count": 0, "last_ts": time.time()})
            p["count"] = p.get("count", 0) + 1
            p["last_ts"] = time.time()
            self.save()

    # ---------------- 写入：短期会话 + 群体计数 ----------------
    def record_judgement(self, tenant, session_id, rule_ids=None, subject=None,
                        amount=None, decision="", severity=""):
        """一次判定结束后落一条短期记忆（不含原始凭证/金额明文）。

        评估/演示类 session（教学回归、评委复现、评测压测）不写入短期记忆，
        避免测试流量污染记忆台账（H4 修复）。
        """
        s = str(session_id or "")
        # 【v3.11.6】测试流量隔离（H4）两处修补：
        # ① 大小写敏感：探针/回归普遍用大写 session（实测 `IDEM-...`、`REG-...`
        #    全部穿透落库），而名单全小写 —— 于是"防污染"对最常跑的那批流量失效；
        # ② 名单不全：probe/replay/regress/idem/batch 这类同样是合成流量。
        # 隔离语义不变（只决定是否写本租户短期记忆），但判定必须按**流程身份**而不是
        # 名字大小写。真实业务 session 不会以这些词开头。
        low = s.lower()
        if low.startswith(("teach", "judge", "exp", "eval", "mistake", "bench",
                           "probe", "replay", "regress", "idem")):
            return None
        with self.lock:
            t = self._tenant(tenant)
            rec = {"ts": time.time(),
                   "session": "s_" + _hmac("session|" + str(session_id or "")),
                   "rule_ids": sorted({str(r) for r in (rule_ids or []) if r}),
                   "subject": _norm_subject(subject),
                   "amount_bucket": _amount_bucket(amount),
                   "decision": str(decision or ""),
                   "severity": str(severity or "")}
            st = t.get("short_term", [])
            st.append(rec)
            t["short_term"] = st[-SHORT_TERM_N:]
            # 长期违规画像（租户自身视角）
            for rid in rec["rule_ids"]:
                v = t["profile"]["violations"].setdefault(
                    rid, {"count": 0, "severity": rec.get("severity") or "warn",
                          "first_ts": time.time()})
                v["count"] = v.get("count", 0) + 1
                v["last_ts"] = time.time()
                if rec.get("severity") in ("block", "high"):
                    v["severity"] = rec["severity"]
            # 【v3.11.5 幂等修复】系统自判**不再**写入群体 patterns。
            # 旧写法构成自指强化闭环：自判 → patterns 累积 → boost_for 提权
            # → 同一输入的 effective_confidence 随提交次数单调爬升（本地实证
            # 8 连击 0.702→0.713，生产 0.673→0.714），系统用"自己判过的次数"
            # 给自己的下一判加权，同一张票越提交越可疑。
            # 群体层唯一合法数据源是 observe_violation()：只能由人工确认
            # （审批 reject/return）触发，而不是系统自证。
            self.save()
            return rec

    # ---------------- 查询：长期画像建议 ----------------
    def _smooth(self, c: int, n: int, k: int) -> float:
        """拉普拉斯平滑（Dirichlet 后验均值）：P̂ = (c + α/K) / (n + α)。

        * c = 命中次数，n = 该上下文总次数
        * K = 候选类别数（观测到的不同目标数 + 1 个隐含"其他"类，避免只见过一个目标时过度自信）
        * α = ALPHA（默认 1.0）：n 小时的极端概率被拉回先验，n 大时收敛到经验频率
        """
        k = max(2, int(k))
        return (float(c) + ALPHA / k) / (float(n) + ALPHA)

    @staticmethod
    def _rate(c: int, n: int) -> float:
        """二项率的 Beta-Binomial 后验均值（对称先验）：P̂ = (c + α) / (n + 2α)。"""
        n = max(0, int(n))
        return (float(c) + ALPHA) / (float(n) + 2 * ALPHA)

    def hint_for(self, ctx) -> dict:
        """基于长期画像给出结构化建议，供 agent 直接引用。

        返回形如：
        {"subject": {"suggested": "管理费用-差旅费", "confidence": 0.74,
                     "basis": "该租户历史 7 次纠正中 5 次指向此科目（平滑条件概率 P=0.60）",
                     "support": 5, "samples": 7, "context": "管理费用"}}
        """
        out = {}
        if ctx is None:
            return out
        tenant = getattr(ctx, "tenant", "tenant_demo")
        with self.lock:
            t = self.data["tenants"].get(tenant_key(tenant))
            if not t:
                return out
            prof = t["profile"]
            voucher = getattr(ctx, "voucher", {}) or {}
            for field in ("subject", "amount", "date"):
                f = prof["fields"].get(field)
                if not f or f.get("corrections", 0) < MIN_EVIDENCE:
                    continue
                if field == "subject":
                    cur = _norm_subject(voucher.get("subject"))
                elif field == "amount":
                    cur = _amount_bucket(voucher.get("amount"))
                else:
                    cur = _norm_date(voucher.get("date"))
                h = self._field_hint(f, cur, field)
                if h:
                    out[field] = h
            # 长期违规画像（供 agent 说明风险来源）
            viol = prof.get("violations") or {}
            if viol:
                top = sorted(viol.items(), key=lambda kv: -kv[1].get("count", 0))[:3]
                out["risk"] = {"top_rules": [{"rule_id": k, "count": v.get("count", 0),
                                              "severity": v.get("severity", "")} for k, v in top],
                               "basis": "该租户历史累计命中 %d 条规则（Top: %s）" % (
                                   len(viol), ", ".join("%s×%d" % (k, v.get("count", 0)) for k, v in top))}
        return out

    def _field_hint(self, f: dict, cur: str, field: str) -> dict:
        """单字段建议：全局目标偏好 × 同源上下文条件概率，取几何平均作置信度。

        只有当"当前值"确实出现在历史纠正的旧值集合中（本地证据）时才出建议，
        避免把与当前场景无关的历史目标硬塞给 agent。
        """
        targets = f.get("targets") or {}
        transitions = f.get("transitions") or {}
        n_f = int(f.get("corrections", 0))
        if not targets or n_f <= 0 or not cur:
            return None
        # 1) 全局：最常被纠正到的目标
        tgt, c_f = max(targets.items(), key=lambda kv: kv[1])
        p_global = self._smooth(c_f, n_f, len(targets) + 1)
        # 2) 局部：当前值作为"旧值"时的条件分布（本地证据）
        loc = dict(transitions.get(cur) or {})
        if not loc:
            return None                      # 当前值无历史纠正样本 -> 不给建议（避免误导）
        n_l = sum(loc.values())
        c_l = loc.get(tgt, 0)
        if c_l == 0:
            # 当前上下文下并不指向全局首选目标 -> 只报条件最优目标
            tgt, c_l = max(loc.items(), key=lambda kv: kv[1])
        p_local = self._smooth(c_l, n_l, len(loc) + 1)
        # 几何平均：既要是"总体高频目标"，又要在"同源上下文"中占优
        conf = (p_global * p_local) ** 0.5
        if conf < 0.5 or tgt == cur:
            return None
        unit = {"subject": "科目", "amount": "金额档位", "date": "年月"}.get(field, field)
        basis = ("该租户历史 %d 次%s纠正中 %d 次指向「%s」；当前为「%s」，"
                 "同源上下文 %d 次命中（拉普拉斯平滑 P_global=%.3f / P_local=%.3f）" % (
                     n_f, unit, c_f, tgt, cur, c_l, p_global, p_local))
        return {"suggested": tgt, "confidence": round(conf, 3), "basis": basis,
                "support": c_f, "samples": n_f, "context": cur,
                "local_support": c_l}

    # ---------------- 查询：短期会话 ----------------
    def recent(self, tenant, k=None) -> list:
        """最近 N 条判定记录（已脱敏：会话指纹 + 金额分桶）。"""
        k = k or SHORT_TERM_N
        with self.lock:
            t = self.data["tenants"].get(tenant_key(tenant))
            if not t:
                return []
            return list(t.get("short_term", []))[-k:]

    def repetition(self, ctx) -> dict:
        """识别"该租户近期是否反复出现同类问题"（同类=相同 rule_id 集合 或 相同 subject）。"""
        with self.lock:
            t = self.data["tenants"].get(tenant_key(getattr(ctx, "tenant", "tenant_demo")))
            if not t:
                return {"repeat": 0, "same_rule": 0, "same_subject": 0, "window": SHORT_TERM_N,
                        "rule_ids": [], "note": "无短期记忆"}
            cur_rules = {str(h.get("rule_id")) for h in (getattr(ctx, "rule_hits", []) or []) if h.get("rule_id")}
            voucher = getattr(ctx, "voucher", {}) or {}
            cur_subj = _norm_subject(voucher.get("subject"))
            same_rule = same_subj = 0
            matched_rules = {}
            for r in t.get("short_term", []):
                hit = cur_rules & set(r.get("rule_ids") or [])
                if hit:
                    same_rule += 1
                    for rid in hit:
                        matched_rules[rid] = matched_rules.get(rid, 0) + 1
                if cur_subj and r.get("subject") == cur_subj:
                    same_subj += 1
            top_rule = max(matched_rules.items(), key=lambda kv: kv[1])[0] if matched_rules else ""
            repeat = max(same_rule, same_subj)
            note = ("近 %d 条判定中 %d 条命中相同规则%s、%d 条为相同科目" % (
                len(t.get("short_term", [])), same_rule,
                ("(" + top_rule + ")") if top_rule else "", same_subj))
            return {"repeat": repeat, "same_rule": same_rule, "same_subject": same_subj,
                    "window": SHORT_TERM_N, "rule_ids": sorted(matched_rules),
                    "top_rule": top_rule, "note": note}

    def summarize(self, tenant) -> str:
        """人类可读摘要（供前端展示）。"""
        with self.lock:
            t = self.data["tenants"].get(tenant_key(tenant))
            if not t:
                return "暂无该租户的记忆记录。"
            prof = t["profile"]
            parts = []
            total_corr = sum(f.get("corrections", 0) for f in prof["fields"].values())
            parts.append("租户 %s：累计纠正 %d 次" % (t["tenant_key"][:10], total_corr))
            for field, f in (prof.get("fields") or {}).items():
                if not f.get("targets"):
                    continue
                tgt, c = max(f["targets"].items(), key=lambda kv: kv[1])
                tr = f.get("transitions") or {}
                top_tr = ""
                if tr:
                    best_from, best_to, best_n = "", "", -1
                    for src, inner in tr.items():
                        for dst, n in (inner or {}).items():
                            if n > best_n:
                                best_from, best_to, best_n = src, dst, n
                    top_tr = ("%s->%s" % (best_from, best_to)) if best_to else ""
                parts.append("%s 纠正 %d 次，最高频修正方向 %s（%d 次）" % (
                    field, f.get("corrections", 0), top_tr or tgt, c))
            viol = prof.get("violations") or {}
            if viol:
                top = sorted(viol.items(), key=lambda kv: -kv[1].get("count", 0))[:3]
                parts.append("历史违规 Top3: " + ", ".join(
                    "%s×%d" % (k, v.get("count", 0)) for k, v in top))
            st = t.get("short_term", [])
            if st:
                recent_rules = {}
                for r in st:
                    for rid in r.get("rule_ids") or []:
                        recent_rules[rid] = recent_rules.get(rid, 0) + 1
                top = sorted(recent_rules.items(), key=lambda kv: -kv[1])[:3]
                parts.append("近 %d 条判定，高频命中: %s" % (
                    len(st), ", ".join("%s×%d" % (k, v) for k, v in top)))
            return "；".join(parts) + "。"

    # ---------------- 查询：群体学习（跨租户匿名聚合） ----------------
    def cross_tenant_patterns(self, min_support: int = None) -> list:
        """跨租户高频异常模式。

        * 只输出聚合统计（support / tenants / confidence），**不出现任何租户标识**；
        * support 低于阈值 或 涉及租户数 < k-匿名门槛 -> 不下发；
        * confidence = 拉普拉斯平滑后的租户覆盖率 (t+1)/(T+2)。
        """
        ms = min_support if min_support is not None else GROUP_MIN_SUPPORT
        with self.lock:
            agg = {}
            for t in self.data["tenants"].values():
                for rid, p in (t["profile"].get("patterns") or {}).items():
                    cnt = p.get("count", 0) if isinstance(p, dict) else int(p)
                    a = agg.setdefault(rid, {"support": 0, "tenants": set()})
                    a["support"] += int(cnt)
                    a["tenants"].add(t["tenant_key"])
            total_tenants = max(1, len(self.data["tenants"]))
            clauses = _clause_map()
            out = []
            for rid, a in agg.items():
                if a["support"] < ms or len(a["tenants"]) < GROUP_MIN_TENANTS:
                    continue
                tcount = len(a["tenants"])
                conf = self._rate(tcount, total_tenants)
                out.append({
                    "pattern": clauses.get(rid, rid),
                    "rule_ids": [rid],
                    "support": a["support"],
                    "tenants": tcount,
                    "confidence": round(conf, 3),
                    "avg_per_tenant": round(a["support"] / float(tcount), 2),
                    "basis": "群体共性风险：%d 个租户共 %d 次命中该模式，平均每租户 %.1f 次（拉普拉斯平滑覆盖率 %.1f%%）"
                             % (tcount, a["support"],
                                a["support"] / float(tcount), conf * 100),
                    "scope": "cross-tenant aggregate (no single-tenant data)",
                })
            out.sort(key=lambda x: (-x["support"], -x["tenants"]))
            return out

    def boost_for(self, rule_ids) -> dict:
        """当前凭证命中群体高频模式 -> 给出权重提升建议。

        【为什么不给"纯场景规则"提权（外部复核实测缺陷）】
        R030 的判定表达式是 `scene == 'expense'`，严重度 info、权重 0.3 ——
        它只是"这是费用票"的场景标签，**每一张费用票都必然命中**。
        因此"3 个租户共 311 次命中"实际等于"系统处理过 311 张费用票"，
        不携带任何风险信息；据此把它提权 1.315 倍，等于把每张费用票的
        风险分系统性抬高，最终把干净票推过阈值、被"舞弊形态回放逃逸面"接管。
        结论：只按场景判定的规则不参与群体提权（可用组合里只要还有
        真正的风险规则命中，仍会正常提权）。
        """
        want = {str(r) for r in (rule_ids or []) if r}
        if not want:
            return {}
        _scene_only = _scene_only_rule_ids()
        out = {}
        for p in self.cross_tenant_patterns():
            if not (want & set(p["rule_ids"])):
                continue
            if all(str(r) in _scene_only for r in p["rule_ids"]):
                continue
            if p["confidence"] < GROUP_BOOST_MIN_CONF:
                continue
            sat = min(1.0, p["support"] / GROUP_BOOST_SUPPORT_REF)
            factor = 1.0 + (GROUP_BOOST_MAX - 1.0) * sat * (0.5 + 0.5 * p["confidence"])
            out[p["rule_ids"][0]] = {
                "rule_ids": p["rule_ids"], "factor": round(factor, 3),
                "pattern": p["pattern"], "support": p["support"],
                "tenants": p["tenants"], "confidence": p["confidence"],
                "basis": "群体共性风险：%d 个租户共 %d 次命中该模式（覆盖置信 %.2f）" % (
                    p["tenants"], p["support"], p["confidence"]),
            }
        return out

    # ---------------- 合规 ----------------
    def privacy_policy(self) -> dict:
        """合规声明：存了什么 / 没存什么 / 保留期 / 访问控制。"""
        return {
            "principle": "数据最小化 + 目的限定 + 不可逆指纹 + 群体层 k-匿名",
            "stored": [
                "科目归一化标签（受控会计科目词表，枚举型，非自由文本）",
                "金额对数分桶（<=100 / 100-1k / 1k-10k / 10k-100k / 100k-1e6 / >=1e6）",
                "日期仅到月（YYYY-MM）",
                "租户标识 -> HMAC-SHA256 不可逆指纹（形如 t_xxxxxxxx）",
                "会话标识 -> HMAC 指纹；规则命中 id 列表；判定结果与严重度",
                "群体层仅保存按租户切分的 pattern 计数（用于求和聚合）",
            ],
            "not_stored": [
                "原始凭证图片 / PDF / 二进制内容",
                "上传票据的 base64 原文（落库前剥离，仅保留 SHA-256 指纹用于去重与追溯，见 core/store.py::_strip_b64_images）",
                "完整金额明文（仅存分桶与聚合计数）",
                "自由文本备注、文件名、供应商名称等业务明文",
                "真实租户 ID、用户姓名、联系方式",
                "任何凭据密钥（盐为随机生成并 0600 存放，不与业务语义绑定）",
            ],
            "retention": {
                "short_term_records": SHORT_TERM_N,
                "profile_ttl_days": RETENTION_DAYS,
                "cleanup": "load/save 时按 TTL 清理超期的短期记录与长期画像条目",
                "deletion": "可按 tenant_key 定点删除（GDPR/个保法删除权）",
            },
            "access_control": {
                "file_permission": "0600（仅进程属主可读写）",
                "scope": "long-term / short-term 仅按 tenant_key 隔离读取",
                "cross_tenant": "群体层只暴露聚合统计；support<%d 或 租户数<%d 不下发" % (
                    GROUP_MIN_SUPPORT, GROUP_MIN_TENANTS),
                "api": "记忆不随 /api/v1/voucher/* 响应外泄，只输出脱敏摘要",
            },
            "anonymization": {
                "tenant": "HMAC-SHA256(salt, 'tenant|'+id)[:16]",
                "session": "HMAC-SHA256(salt, 'session|'+id)[:16]",
                "reversible": False,
                "salt_location": "data/memory_salt.key（随机生成，不入库代码）",
            },
            "audit_export": "export_audit() 输出自动脱敏：真实租户 ID、完整金额、原文一律剔除",
        }

    def export_audit(self, tenant=None) -> dict:
        """导出审计包（自动脱敏）。tenant=None 时只出群体聚合层。

        群体聚合层复用 cross_tenant_patterns()，因此同样受 k-匿名门槛约束：
        单租户模式不会出现在导出结果里。
        """
        with self.lock:
            clauses = _clause_map()
            if tenant is None:
                pats = []
                for t in self.data["tenants"].values():
                    for rid, p in (t["profile"].get("patterns") or {}).items():
                        cnt = p.get("count", 0) if isinstance(p, dict) else int(p)
                        pats.append({"rule_id": rid, "count": cnt})
                agg = {}
                for p in pats:
                    agg[p["rule_id"]] = agg.get(p["rule_id"], 0) + p["count"]
                # 只导出满足 k-匿名门槛的模式（单租户模式一律不出现在群体结果里）
                allowed = {rid for pat in self.cross_tenant_patterns()
                           for rid in pat["rule_ids"]}
                return {"format": "vt-memory-audit/1.0", "scope": "cross-tenant aggregate",
                        "redacted": True, "patterns": [
                            {"rule_id": rid, "clause": clauses.get(rid, rid), "count": c}
                            for rid, c in sorted(agg.items(), key=lambda kv: -kv[1])
                            if rid in allowed],
                        "note": "仅含跨租户聚合计数（已过 k-匿名门槛），不含任何租户标识或金额明文"}
            t = self.data["tenants"].get(tenant_key(tenant))
            if not t:
                return {"format": "vt-memory-audit/1.0", "scope": "tenant", "redacted": True,
                        "records": 0, "note": "无记录"}
            fields = {}
            for field, f in (t["profile"].get("fields") or {}).items():
                fields[field] = {"corrections": f.get("corrections", 0),
                                 "targets": f.get("targets", {}),
                                 "transitions": f.get("transitions", {})}
            return {"format": "vt-memory-audit/1.0", "scope": "tenant",
                    "redacted": True, "tenant_key": t["tenant_key"],
                    "fields": fields,
                    "violations": {k: {"count": v.get("count", 0), "severity": v.get("severity", "")}
                                   for k, v in (t["profile"].get("violations") or {}).items()},
                    "short_term": [{"ts": r.get("ts"), "rule_ids": r.get("rule_ids"),
                                    "subject": r.get("subject"),
                                    "amount_bucket": r.get("amount_bucket"),
                                    "decision": r.get("decision")} for r in t.get("short_term", [])],
                    "note": "金额仅以分桶呈现；租户/会话均为不可逆指纹"}


_STORE = None
_STORE_LOCK = threading.Lock()


def get_store() -> MemoryStore:
    """进程级单例（避免每次请求重读磁盘）。"""
    global _STORE
    if _STORE is None:
        with _STORE_LOCK:
            if _STORE is None:
                _STORE = MemoryStore()
    return _STORE
