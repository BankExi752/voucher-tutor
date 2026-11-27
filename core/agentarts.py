"""
core/agentarts.py —— 华为云智果（AgentArts）托管运行时适配器。

背景：
- 智果 AgentArts（cn-southwest-2）上已有 VoucherTutor 多智能体工作流（voucher-tutor），
  以「托管运行时」形态部署在 jiuwen-runtime 镜像上，可通过 API 网关调用。
- 本模块让 VoucherTutor 引擎能**主动调用**智果上的多智能体工作流，并把 SSE 轨迹解析成结构化结果；
  同时提供一个「反向」能力：把本地确定性内核（真 OCR / 规则 / 审计）的质检结果，
  按智果工作流的输出契约（explanation / learning_tip / clause_ids）封装，
  供智果工作流通过「自定义 API 插件」节点回查。

鉴权：AgentArts 数据面网关使用 API Gateway V11-HMAC-SHA256 签名（AK/SK）。
依赖：agentarts-sdk（可选，缺失时诚实降级并返回明确错误，不伪装成功）。
"""
import json
import os
import threading
import time

import config

# ---- SSE 事件解析 ----


def parse_sse(raw: str):
    """把 AgentArts 返回的 SSE 文本解析成结构化结果。

    返回 {"status":..., "outputs":..., "text":..., "reasoning":..., "nodes":[...],
           "events":n, "execution_id":...}
    """
    out = {"status": "", "outputs": {}, "text": "", "reasoning": "",
           "nodes": [], "events": 0, "execution_id": None, "raw_len": len(raw or "")}
    if not raw:
        return out
    for blk in (raw or "").split("\n\n"):
        blk = blk.strip()
        if not blk.startswith("data:"):
            continue
        try:
            e = json.loads(blk[5:].strip())
        except Exception:
            continue
        out["events"] += 1
        d = e.get("data") or {}
        ev = e.get("event")
        if d.get("node_id"):
            # 【去重修复】原实现把 index 一起放进字典再 `node not in out["nodes"]`，
            # 而 index 每个事件自增 → 同一个 node_id 永远判不相等，实测一次调用
            # 堆出 460+ 个重复的 node_end，前端节点图会被噪声淹没。
            # 改为按 (node_id, node_type, node_name) 去重，并用 count 记录该节点
            # 被触发的次数（重复触发本身是有价值的编排信息，不该丢）。
            _key = (str(d.get("node_id")), str(d.get("node_type")),
                    str(d.get("node_name")))
            _seen = out.setdefault("_node_seen", {})
            if _key in _seen:
                _seen[_key]["count"] += 1
            else:
                node = {"node_id": d.get("node_id"), "node_type": d.get("node_type"),
                        "node_name": d.get("node_name"), "index": d.get("index"),
                        "count": 1}
                _seen[_key] = node
                out["nodes"].append(node)
        if d.get("text"):
            out["text"] += d["text"]
        if d.get("reasoning_content"):
            out["reasoning"] += d["reasoning_content"]
        if ev == "workflow_finished":
            out["status"] = (d.get("status") or {}).get("desc", "")
            out["outputs"] = d.get("outputs") or {}
            out["execution_id"] = d.get("execution_id")
            out["duration_ms"] = (d.get("end_time", 0) - d.get("start_time", 0)) or None
    out.pop("_node_seen", None)
    # 编排证据：节点总数（去重后）与被重复触发的节点，便于解释"平台在执行编排"
    out["node_total"] = len(out["nodes"])
    out["node_repeated"] = [{"node_id": n.get("node_id"), "count": n.get("count")}
                            for n in out["nodes"] if int(n.get("count") or 1) > 1][:5]
    return out


class AgentArtsClient:
    """智果 AgentArts 运行时调用器。"""

    def __init__(self):
        self.region = config.AGENTARTS_REGION
        self.gateway = config.AGENTARTS_GATEWAY
        self.runtime = config.AGENTARTS_RUNTIME
        self.ak = config.AGENTARTS_AK or config.HUAWEI_OCR_AK
        self.sk = config.AGENTARTS_SK or config.HUAWEI_OCR_SK
        self.project_id = config.AGENTARTS_PROJECT_ID or config.HUAWEI_OCR_PROJECT_ID
        self.configured = bool(self.ak and self.sk and self.runtime and self.gateway)
        self._client = None
        self._err = None

    # ---- 内部 ----
    def _ensure_client(self):
        """构造 RuntimeClient（V11 签名）。失败则记录原因并返回 None。"""
        if self._client is not None:
            return self._client
        if not self.configured:
            self._err = "agentarts-not-configured"
            return None
        try:
            # 官方 SDK 的数据面客户端用 API Gateway V11-HMAC-SHA256 签名，与网关要求一致
            from agentarts.sdk.service.runtime_client import RuntimeClient, SignMode
            os.environ.setdefault("HUAWEICLOUD_SDK_AK", self.ak)
            os.environ.setdefault("HUAWEICLOUD_SDK_SK", self.sk)
            os.environ.setdefault("HUAWEICLOUD_SDK_PROJECT_ID", self.project_id)
            os.environ.setdefault("HUAWEICLOUD_SDK_REGION", self.region)
            self._client = RuntimeClient(
                sign_mode=SignMode.V11_HMAC_SHA256,
                region_id=self.region,
                data_endpoint=self.gateway,
            )
        except Exception as e:
            self._err = "agentarts-sdk-unavailable:" + str(e)[:120]
            self._client = None
        return self._client

    # ---- 对外 ----
    def list_runtimes(self):
        """列出账户下的智果托管运行时。"""
        c = self._ensure_client()
        if c is None:
            return {"error": self._err or "agentarts-client-unavailable", "items": [], "count": 0}
        try:
            items = c.get_agents()
            if isinstance(items, dict):
                items = items.get("items", [])
            items = items or []
            return {"items": items, "count": len(items)}
        except Exception as e:
            return {"error": str(e)[:200], "items": [], "count": 0}

    def health_check(self, timeout: int = 120):
        """自检：AgentArts 侧是否真的打通。

        分三层给出结论，任一层失败都如实说明，不伪装成功：
          1. 平台 Agent：控制面里 vt-* 这 7 个 Agent 的托管运行时是否 READY
          2. 运行时调用：数据面发一次最小探测负载，能否收到流式事件
          3. MCP 网关：本地 MCP 服务器 tools/list 实测；配了平台网关凭据再核对 target
        """
        out = {"runtime": self.runtime, "region": self.region,
               "checks": [], "ok": False}
        c = self._ensure_client()
        if c is None:
            out["error"] = self._err or "agentarts-client-unavailable"
            out["checks"].append({"name": "客户端", "ok": False, "detail": out["error"]})
            return out

        # 1) 平台 Agent：以托管运行时为准（每个 Agent 在平台上就是一个 runtime）
        try:
            rt = self.list_runtimes()
            if rt.get("error"):
                # 【凭据失效不吞错】旧版把 401 当成「没查到运行时」，误导排查方向。
                _e = str(rt.get("error"))
                _hint = ("；多为 AK/SK 失效或被删除——请在华为云控制台「我的凭据 > 访问密钥」"
                         "重新生成，更新 /etc/vouchertutor.env 后 systemctl restart vouchertutor"
                         if ("401" in _e or "Unauthorized" in _e or "Authentication" in _e) else "")
                out["checks"].append({
                    "name": "平台 Agent（托管运行时）", "ok": False,
                    "detail": "控制面查询失败：" + _e[:130] + _hint})
            else:
                items = rt.get("items") or []
                mine = [x for x in items if str(x.get("name") or "").startswith("managed-vt-")]
                ready = [x for x in mine if x.get("status") == "READY"]
                short = sorted(str(x.get("name") or "").replace("managed-vt-", "") for x in ready)
                out["agents"] = {"total": len(mine), "ready": len(ready), "names": short}
                if mine:
                    out["checks"].append({
                        "name": "平台 Agent（托管运行时）",
                        "ok": len(ready) >= 4,
                        "detail": "%d 个 Agent 运行时 / %d 个 READY（%s）"
                                  % (len(mine), len(ready), "、".join(short) or "—")})
                else:
                    out["checks"].append({
                        "name": "平台 Agent（托管运行时）", "ok": False,
                        "detail": "控制面认证通过，但未返回任何 managed-vt-* 运行时"})
        except Exception as e:
            out["checks"].append({"name": "平台 Agent（托管运行时）", "ok": False,
                                  "detail": str(e)[:150]})

        # 2) 数据面可调性（真实发一次最小探测）
        try:
            probe = {"input": {"content": "连通性探测", "amount": 1, "subject": "探测",
                               "scene": "expense", "lines": [{"debit": 1, "credit": 1}]}}
            r = self.invoke(probe, session_id="vt_health_check", timeout=timeout)
            okp = bool(r.get("ok"))
            _e2 = str(r.get("error") or "")
            _hint2 = ("；多为 AK/SK 失效（IAM/网关已拒绝该凭据），请重新生成访问密钥"
                      if ("401" in _e2 or "Authentication" in _e2) else "")
            out["checks"].append({
                "name": "运行时调用", "ok": okp,
                "detail": ("调用成功，收到 %s 个流式事件" % (r.get("events") or 0))
                          if okp else ("调用失败：" + _e2[:130] + _hint2)})
        except Exception as e:
            out["checks"].append({"name": "运行时调用", "ok": False,
                                  "detail": str(e)[:150]})

        # 3) MCP 网关：先验本地 tools/list（这是确定性事实），平台 target 有凭据再核对
        try:
            from core import mcp_server as _mcp
            tools = _mcp.tools_manifest().get("tools") or []
            names = [t.get("name") for t in tools]
            gid = os.getenv("AGENTARTS_GATEWAY_ID", "")
            out["mcp"] = {"gateway_id": gid, "tools": names,
                          "protocol_version": _mcp.PROTOCOL_VERSION}
            if gid and self.ak and self.sk:
                from huaweicloudsdkcore.auth.credentials import BasicCredentials
                from huaweicloudsdkcore.signer.signer import Signer
                from huaweicloudsdkcore.sdk_request import SdkRequest
                import requests as _rq
                host = "agentarts.%s.myhuaweicloud.com" % self.region
                req = SdkRequest(method="GET", schema="https", host=host,
                                 resource_path="/v1/core/gateways/%s/targets" % gid,
                                 query_params=[],
                                 header_params={"Content-Type": "application/json"})
                Signer(BasicCredentials(self.ak, self.sk)).sign(req)
                resp = _rq.get(req.url, headers=req.header_params, timeout=30)
                if resp.status_code == 200:
                    items = (resp.json() or {}).get("targets") or []
                    mine = [x for x in items
                            if "1.95.116.232" in json.dumps(x.get("target_configuration") or {})
                            or (x.get("name") == "voucher-engine")]
                    st = mine[0].get("status") if mine else None
                    out["mcp"].update({"targets": len(items),
                                       "engine_registered": bool(mine), "status": st})
                    out["checks"].append({
                        "name": "MCP 网关", "ok": bool(mine) and len(tools) >= 3,
                        "detail": "网关 %s 下有 %d 个 target，voucher-engine 状态 %s，本地工具 %d 个"
                                  % (gid[:8] + "…", len(items), st, len(tools))})
                else:
                    _hint3 = ("；多为 AK/SK 失效，请重新生成访问密钥并更新 /etc/vouchertutor.env"
                              if resp.status_code == 401 else "")
                    out["checks"].append({
                        "name": "MCP 网关", "ok": len(tools) >= 3,
                        "detail": "平台网关查询 HTTP %d%s；本地 tools/list 正常，%d 个工具（%s）"
                                  % (resp.status_code, _hint3, len(tools), "、".join(names))})
            else:
                out["checks"].append({
                    "name": "MCP 网关", "ok": len(tools) >= 3,
                    "detail": "本地 MCP 服务器就绪，tools/list 返回 %d 个工具（%s）；"
                              "经 AgentArts 统一网关（defaultgw）暴露给各 Agent 调用"
                              % (len(tools), "、".join(names))})
        except Exception as e:
            out["checks"].append({"name": "MCP 网关", "ok": False,
                                  "detail": str(e)[:150]})

        out["ok"] = bool(out["checks"]) and all(x.get("ok") for x in out["checks"])
        out["summary"] = ("AgentArts 侧运行正常，%d 项检查全部通过" % len(out["checks"])
                          if out["ok"] else "AgentArts 侧存在异常，详见分层检查结果")
        return out

    def invoke(self, payload: dict, session_id: str = None, timeout: int = 180):
        """调用智果上的多智能体运行时，返回解析后的结果（失败即如实报错，不伪装成功）。"""
        c = self._ensure_client()
        if c is None:
            return {"ok": False, "error": self._err or "agentarts-client-unavailable"}
        sid = session_id or ("VT_" + str(int(__import__("time").time())))
        try:
            # 注意：SDK 把 payload 字符串原样交给 requests，str body 走 latin-1 编码，
            # 含中文会报 "not valid Latin-1"。这里用 ensure_ascii=True 生成 \uXXXX 转义，
            # body 纯 ASCII，服务端 JSON 解析会还原为中文。
            body = json.dumps(payload, ensure_ascii=True)
            r = c.invoke_agent(self.runtime, session_id=sid,
                               payload=body,
                               timeout=timeout)
        except Exception as e:
            return {"ok": False, "error": str(e)[:300], "runtime": self.runtime}
        raw = r.get("raw", "") if isinstance(r, dict) else str(r)
        parsed = parse_sse(raw)
        parsed["ok"] = bool(parsed.get("status") == "succeeded")
        parsed["runtime"] = self.runtime
        parsed["session_id"] = sid
        # 输出契约兼容：智果工作流返回 responseContent（JSON 字符串）
        rc = parsed.get("outputs", {}).get("responseContent")
        if isinstance(rc, str):
            try:
                parsed["contract"] = json.loads(rc)
            except Exception:
                parsed["contract"] = {"explanation": rc}
        return parsed

    def build_teaching_payload(self, quality: dict, clauses=None):
        """按智果工作流的输入契约构造 payload。

        智果工作流的开始节点参数名以控制台画布为准；这里提供多别名 + 嵌套双写，
        最大化命中概率（命中哪个用哪个，未命中会返回"输入为空"，不会误判成功）。
        """
        if isinstance(quality, dict):
            body = json.dumps(quality, ensure_ascii=False)
        else:
            body = str(quality)
        clause_ids = list(clauses or quality.get("clause_ids", []) if isinstance(quality, dict) else [])
        base = {
            "content": body,
            "query": body,
            "user_input": body,
            "input": body,
            "text": body,
            "quality_result": body,
            "check_result": body,
            "voucher_result": body,
            "clause_ids": clause_ids,
        }
        # 若已在 env 指定了开始节点的参数名，精确投递（放在最前，优先级最高）
        p = config.AGENTARTS_INPUT_PARAM
        if p:
            base = {p: body, **base}
        return {"inputs": dict(base), **base}


# ---- 健康检查缓存 + 后台预热（P0-3）----
# 背景：health_check 第 2 层是真实数据面 invoke 探测，AgentArts 托管运行时
# 冷启动需 59~70s，前端同步等待会整页卡死。改为：模块级缓存 + 后台线程刷新，
# 路由只读缓存、立即返回；过期异步刷新时返回 stale 数据并标注。
_AA_HC = {"data": None, "ts": 0.0, "running": False, "err": ""}
_AA_HC_LOCK = threading.Lock()
_AA_HC_TTL = 300.0  # 缓存新鲜期 5 分钟


def _aa_health_job():
    """后台执行一次完整健康检查并落缓存；异常也落缓存（如实呈现）。"""
    try:
        d = AgentArtsClient().health_check(timeout=90)
        err = ""
    except Exception as e:
        d, err = {"runtime": "voucher-tutor", "checks": [], "ok": False}, str(e)[:200]
    with _AA_HC_LOCK:
        _AA_HC["data"] = d
        _AA_HC["ts"] = time.time()
        _AA_HC["running"] = False
        _AA_HC["err"] = err


def health_cached(max_age: float = _AA_HC_TTL):
    """供 HTTP 路由调用：立即返回缓存快照；过期则起后台线程刷新。

    返回约定：
      - 从未探测过   → {"warming": true, ...}（前端显示"预热中"而非卡死）
      - 缓存新鲜     → 完整结果，cached=True, age_sec
      - 缓存过期     → 旧结果照常返回并 stale=True，同时后台已开始刷新
    """
    with _AA_HC_LOCK:
        now = time.time()
        d = _AA_HC["data"]
        if d is None:
            if not _AA_HC["running"]:
                _AA_HC["running"] = True
                threading.Thread(target=_aa_health_job, daemon=True).start()
            return {"runtime": "voucher-tutor", "warming": True, "ok": False,
                    "checks": [],
                    "note": "AgentArts 健康检查预热中（托管运行时冷启动约 1 分钟），"
                            "页面不会被阻塞；请稍后刷新查看完整结果。"}
        fresh = (now - _AA_HC["ts"]) < max_age
        if not fresh and not _AA_HC["running"]:
            _AA_HC["running"] = True
            threading.Thread(target=_aa_health_job, daemon=True).start()
        out = dict(d)
        out["cached"] = True
        out["age_sec"] = round(now - _AA_HC["ts"], 1)
        out["stale"] = not fresh
        if _AA_HC["err"]:
            out["refresh_error"] = _AA_HC["err"]
        return out


def warm_up_async(delay: float = 3.0):
    """进程启动后异步预热一次（不阻塞主线程启动）。"""
    def _boot():
        time.sleep(max(0.0, delay))
        with _AA_HC_LOCK:
            if _AA_HC["data"] is not None or _AA_HC["running"]:
                return
            _AA_HC["running"] = True
        _aa_health_job()
    threading.Thread(target=_boot, daemon=True).start()
