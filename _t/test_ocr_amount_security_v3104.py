# -*- coding: utf-8 -*-
"""v3.10.4 回归：金额抽取的「余额污染」与安全门的「扩展名误判」。

两个 bug 都由 2026-11-12 的真实凭证测评暴露：

1. 金额抽取：微信零钱明细里同时出现「-108.00（转账金额）」与「零钱余额 1248.10」，
   兜底路径按最大小数取值 → 报销金额被读成 1248.10。而借贷平衡判据因此恒为通过
   （借方=贷方=1248.10），错得无声无息。
2. 安全门：调用方按扩展名传 file_type="jpg"，magic bytes 检测得 image/jpeg，
   `declared not in detected and detected not in declared` 成立 → 判「伪装扩展名」
   → 走 P-1 安全红线 reject，且 reject_reason 显示的是无关的业务规则理由。

运行：cd /root/vtstage && python3 _t/test_ocr_amount_security_v3104.py
"""
import sys

sys.path.insert(0, ".")

from core import ocr, security

PASS = 0
FAIL = 0
DETAIL = []


def chk(name, got, want):
    global PASS, FAIL
    ok = got == want
    if ok:
        PASS += 1
    else:
        FAIL += 1
        DETAIL.append("  [FAIL] %-46s got=%r want=%r" % (name, got, want))


# ---------------- A. 金额抽取 ----------------
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200

WECHAT_TRANSFER = """11:34
KB/s
11.9
5G
76
零钱明细
转账-转给尚雅堂水超市
-108.00
当前状态
对方已收钱
转账说明
微信转账
转账时间
2026年10月28日 22:43:10
收款时间
2026年10月28日 22:43:38
支付方式
零钱
转账单号
10000500012026102805385274374
47
零钱余额
1248.10
账单服务
对订单有疑惑
定位到聊天位置
☆
申请转账电子凭证
/
查看往来转账
"""

WECHAT_REDPACKET = """微信红包
-136.00
已存入零钱
对方已收款
2026年10月16日 20:11:03
零钱余额
3430.79
"""

HANDWRITTEN = """费用报销单
日期 2026年10月15日
部门 财务部
报销项目 办公用品
摘要 油、老干妈.豆瓣
金额
25.00
合计人民币（大写）贰拾伍元整
合计
25.00
签字
"""

VAT_INVOICE = """增值税电子普通发票
货物或应税劳务名称 办公用品
单价 50.00 数量 2 金额 100.00 税率 13% 税额 13.00
价税合计（小写）￥113.00
价税合计（大写）壹佰壹拾叁元整
"""

RMB_TOTAL = """收款收据
今收到 某某公司
人民币（大写）壹仟零玖拾玖元整
￥ 1099
经手人
"""

SERIAL_ONLY = """交易成功
转账单号 202611060001234567890123
手续费 0.10
"""

chk("微信转账(余额1248.10) → 108.00", ocr.OCRClient._extract_amount(WECHAT_TRANSFER)[0], 108.00)
chk("微信转账取值来源", ocr.OCRClient._extract_amount(WECHAT_TRANSFER)[1], "max-decimal")
chk("微信红包(余额3430.79) → 136.00", ocr.OCRClient._extract_amount(WECHAT_REDPACKET)[0], 136.00)
chk("手写报销单 → 25.00（不回归）", ocr.OCRClient._extract_amount(HANDWRITTEN)[0], 25.00)
chk("增值税票 价税合计 → 113.00", ocr.OCRClient._extract_amount(VAT_INVOICE)[0], 113.00)
chk("收款收据 ￥锚点 → 1099", ocr.OCRClient._extract_amount(RMB_TOTAL)[0], 1099.0)
chk("只有单号+手续费 → 0.10", ocr.OCRClient._extract_amount(SERIAL_ONLY)[0], 0.10)

# 空文本 / 无金额
chk("空文本 → 0.0", ocr.OCRClient._extract_amount("")[0], 0.0)

# ---------------- B. 安全门文件类型归一 ----------------
for declared, want_ok in (("jpg", True), ("JPG", True), (".jpg", True),
                          ("jpeg", True), ("image/jpeg", True),
                          ("image/jpg", True), ("image/png", False),
                          ("application/pdf", False), (None, True)):
    r = security._check_file(JPEG, declared)
    tag = "%s" % ("None" if declared is None else declared)
    chk("JPEG 声明=%-14s ok" % tag, r["ok"], want_ok)

r = security._check_file(JPEG, "jpg")
chk("JPEG 声明=jpg mismatch", r["mismatch"], False)
chk("JPEG 声明=jpg 归一", r.get("declared_normalized"), "image/jpeg")
r = security._check_file(JPEG, "png")
chk("真伪装 png↔jpeg mismatch", r["mismatch"], True)
chk("真伪装 png↔jpeg blocked", r["ok"], False)

# ---------------- C. scan_voucher 自证 ----------------
s = security.scan_voucher({"summary": "办公用品", "amount": 108.0}, "a.jpg", "jpg", JPEG, "")
chk("scan 声明=jpg blocked", s["blocked"], False)
chk("scan 声明=jpg vectors 空", s["vectors"], [])

s2 = security.scan_voucher({"summary": "办公用品", "amount": 108.0}, "a.png", "png", JPEG, "")
chk("scan 真伪装 blocked", s2["blocked"], True)
chk("scan 真伪装 vectors 非空", bool(s2["vectors"]), True)
chk("scan 真伪装 severity≠safe", s2["severity"] != "safe", True)
vec_types = [v["type"] for v in s2["vectors"]]
chk("scan 真伪装 有 file-type-mismatch", "file-type-mismatch" in vec_types, True)
detail = (s2["vectors"][:1] or [{}])[0].get("detail") or ""
chk("scan 真伪装 detail 含实际类型", "image/jpeg" in detail, True)

# 文件层 findings 也要能自证（用空文件触发 ok=False）
s3 = security.scan_voucher({"summary": "x"}, "e.jpg", "jpg", b"", "")
chk("scan 空文件 blocked", s3["blocked"], True)
chk("scan 空文件 vectors 非空", bool(s3["vectors"]), True)

print("=" * 62)
print("PASS %d / %d   FAIL %d" % (PASS, PASS + FAIL, FAIL))
for d in DETAIL:
    print(d)
print("=" * 62)
sys.exit(1 if FAIL else 0)
