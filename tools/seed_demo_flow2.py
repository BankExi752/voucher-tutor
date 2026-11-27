# -*- coding: utf-8 -*-
"""第二轮演示种子：再跑 10 张多样化票据走完整生产链路，覆盖更多业务场景。

在 ECS 上以 root 运行：python3 tools/seed_demo_flow2.py
与 seed_demo_flow.py 的区别：本批显式透传 options（职级/城市/晚数/要件），
让住宿标准、招待审批、验收单、报销时限等制度规则真实判定。
幂等：session_id 固定（FLOWB*），重复执行覆盖同一会话。
"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:5000"
API_KEY = "vt_demo_key_2026"
TENANT = "tenant_demo"


def L(s, d, c):
    return {"summary": s, "debit": d, "credit": c}


CASES = [
    # (session, summary, amount, subject, scene, options, lines)
    ("FLOWB01", "差旅报销 住宿费 深圳 2晚 高管出差", 5000, "管理费用-差旅费", "travel",
     {"staff_level": "18+", "city_tier": "一线", "nights": 2, "room_rate": 2500},
     [L("住宿费 2晚", 5000, 0), L("银行付款", 0, 5000)]),
    ("FLOWB02", "业务招待费 客户宴请 6人 无审批单", 8000, "管理费用-业务招待费", "expense",
     {"attendees": 6, "approval_attached": False},
     [L("客户宴请餐费", 8000, 0), L("银行付款", 0, 8000)]),
    ("FLOWB03", "办公家具采购 5套 无验收单", 8600, "管理费用-办公费", "purchase",
     {"acceptance_attached": False},
     [L("办公家具 5套", 8600, 0), L("银行付款", 0, 8600)]),
    ("FLOWB04", "报销 差旅费（发生已45天）", 1800, "管理费用-差旅费", "travel",
     {"expense_age_days": 45},
     [L("差旅费报销", 1800, 0), L("银行付款", 0, 1800)]),
    ("FLOWB05", "会议费 场地租赁 3天 120人", 52000, "管理费用-会议费", "expense",
     {},
     [L("会议场地及设备 3天", 52000, 0), L("银行付款", 0, 52000)]),
    ("FLOWB06", "员工培训费 年度技能培训", 26000, "管理费用-职工教育经费", "expense",
     {},
     [L("培训服务费", 26000, 0), L("银行付款", 0, 26000)]),
    ("FLOWB07", "办公室房租 本月 月付", 15000, "管理费用-租赁费", "expense",
     {},
     [L("办公室租金", 15000, 0), L("银行付款", 0, 15000)]),
    ("FLOWB08", "购买笔记本电脑 5台 部门办公用", 29500, "管理费用", "expense",
     {},
     [L("笔记本电脑 5台", 29500, 0), L("银行付款", 0, 29500)]),
    ("FLOWB09", "出差报销 成都 住宿2晚 合规标准", 1400, "管理费用-差旅费", "travel",
     {"staff_level": "13-", "city_tier": "二线", "nights": 2, "room_rate": 700},
     [L("住宿费 2晚", 1400, 0), L("银行付款", 0, 1400)]),
    ("FLOWB10", "咨询服务费 项目验收", 4999, "管理费用-服务费", "expense",
     {},
     [L("咨询服务费", 4999, 0), L("银行付款", 0, 4999)]),
]

# 人工反馈：1 驳回（写回正确科目）/ 1 采纳 / 1 驳回
FEEDBACKS = [
    ("FLOWB08", "reject", "王总监", "笔记本电脑应入固定资产，不能一次性费用化", "固定资产"),
    ("FLOWB09", "accept", "张会计", "住宿标准合规，科目正确", ""),
    ("FLOWB01", "reject", "李主管", "住宿单价超一线标准，退回补说明或按标准报销", ""),
]


def req(method, path, body=None, headers=None, timeout=90):
    data = json.dumps(body or {}).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    tk = req("POST", "/api/v1/auth/token", {"api_key": API_KEY})
    token = tk.get("token") or tk.get("access_token")
    print("token ok:", bool(token))

    def hh(pfx):
        n = str(time.time_ns())
        return {"X-VT-Token": token, "X-VT-Nonce": pfx + n,
                "X-VT-Timestamp": str(int(time.time()))}

    out = []
    for sid, summary, amount, subject, scene, options, lines in CASES:
        try:
            r = req("POST", "/api/v1/voucher/check-json",
                    {"session_id": sid,
                     "input": {"summary": summary, "amount": amount,
                               "subject": subject, "scene": scene,
                               "options": options, "lines": lines},
                     "tenant_id": TENANT},
                    headers=hh("b"))
            ap = (r.get("approval") or {})
            out.append((sid, r.get("decision"),
                        len(r.get("rule_hits") or []),
                        "approval:" + str(ap.get("state") or ap.get("reason", "-"))[:28]))
        except Exception as e:
            out.append((sid, "ERR:" + str(e)[:70], 0, "-"))

    print("== 第二轮 10 张复核结果 ==")
    for row in out:
        print("  ", row)

    print("== 人工反馈 ==")
    for sid, action, reviewer, comment, correct in FEEDBACKS:
        try:
            r = req("POST", "/api/v1/feedback/add",
                    {"session_id": sid, "action": action, "reviewer": reviewer,
                     "comment": comment, "correct_subject": correct},
                    headers=hh("f"))
            print("  ", sid, action, "->", r.get("ok"),
                  "audit#" + str((r.get("audit_node") or {}).get("index")))
        except Exception as e:
            print("  ", sid, "ERR", str(e)[:80])

    print("== 终态 ==")
    for path in ["/api/v1/mistakes/stats", "/api/v1/approval/stats"]:
        try:
            d = req("GET", path)
            print("  ", path, json.dumps(d, ensure_ascii=False)[:200])
        except Exception as e:
            print("  ", path, "ERR", str(e)[:80])
    st = req("GET", "/api/v1/system/status")
    caps = st.get("capabilities") or {}
    print("   sessions:", caps.get("sessions"),
          " audit nodes:", (caps.get("audit_chain") or {}).get("nodes"))


if __name__ == "__main__":
    main()
