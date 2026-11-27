"""
core/ocr.py —— Extractor 票据抽取（修复硬伤二"假自主" + 缺失的置信度管理）。
- 配置华为云 OCR 后调用**真实 OCR**：优先「增值税发票识别」，非发票/失败兜底「通用文字识别」，
  并透传每字段真实置信度；
- 真实识别结果作为抽取流水线的**首要来源**（文件上传时），调用方 provided 结构化输入仅作缺口填充/交叉校验，
  不再像旧版那样一旦有 provided 就短路绕过真实 OCR（旧版 _huawei_ocr 实为死代码）；
- 未配置时使用 heuristic 抽取，但**诚实标注 source**，并给出基于匹配强度的置信度；
- 关键能力：字段级置信度 + 整体置信度 + 低于阈值即 reject（拒识），不再"硬给答案"。
"""
import base64
import re

import config
from core import security

_AMOUNT_RE = re.compile(r"([0-9][0-9,]{2,}(?:\.[0-9]{1,2})?)")
# 「未识别」是**哨兵值**：票面压根没有这个栏目（如收款收据不印会计科目），
# 而不是"OCR 读了但读不清"。把它算进整体置信度均值会凭空拉低分数，
# 让本来识别得不错的票据被误判为低可信度。
_SENTINEL_VALUES = ("未识别", "未知", "N/A", "null", "None")


def _is_recognized(field):
    """判断一个字段是否**真正识别出了内容**（用于整体置信度聚合）。

    排除两类：
      1) 空值 / 0 —— 没读到；
      2) 哨兵值（"未识别"等）—— 票面无此栏目，不代表识别质量差。
    """
    v = field.get("value")
    if v in ("", None, 0):
        return False
    if isinstance(v, str) and v.strip() in _SENTINEL_VALUES:
        return False
    return True

_KW = {
    "办公用品": ("管理费用", 0.7), "差旅": ("管理费用-差旅费", 0.75),
    "餐饮": ("管理费用-业务招待费", 0.7), "住宿": ("管理费用-差旅费", 0.7),
    "培训": ("职工教育经费", 0.7), "会议": ("会议费", 0.7),
    "打车": ("交通费", 0.65), "快递": ("管理费用", 0.6), "采购": ("原材料", 0.7),
    "工资": ("应付职工薪酬", 0.8), "房租": ("管理费用-租赁费", 0.7),
}


class OCRClient:
    def __init__(self):
        self.configured = bool(config.HUAWEI_OCR_AK and config.HUAWEI_OCR_SK)

    def describe(self, file_b64: str, file_type: str = None, filename: str = "", provided: dict = None) -> dict:
        raw = b""
        try:
            raw = base64.b64decode(file_b64)
        except Exception:
            pass
        # 1) 安全前置：文件载荷扫描（magic vs 声明）
        fcheck = security.scan(filename or "", file_type, raw) if (filename or raw) else None

        has_file = bool(raw)
        provided = provided or {}

        # 2) 真实 OCR 作为首选：仅当已配置且有文件（文件是凭证的真实来源）
        ocr_fields, ocr_source, ocr_err, raw_text = None, None, None, ""
        if self.configured and has_file:
            try:
                ocr_fields, ocr_source, raw_text = self._huawei_ocr(file_b64, file_type)
            except Exception as e:
                # 任何真实 API 异常（如 403 服务未开通 / 网络不可达）都诚实记录，绝不伪装成功
                ocr_err = "real-ocr-error:" + str(e)[:140]

        if ocr_fields is None:
            # 真实 OCR 未配置 / 返回空 / 异常：结构化输入兜底 -> 启发式
            if provided.get("amount") or provided.get("subject"):
                ocr_fields = [
                    {"name": "amount", "value": float(provided.get("amount") or 0),
                     "confidence": 0.9, "note": "structured-input", "source": "structured-input"},
                    {"name": "suggested_subject", "value": provided.get("subject", ""),
                     "confidence": 0.9 if provided.get("subject") else 0.1,
                     "note": "structured-input", "source": "structured-input"},
                    {"name": "date", "value": provided.get("date", ""),
                     "confidence": 0.9 if provided.get("date") else 0.1,
                     "note": "structured-input", "source": "structured-input"},
                ]
                ocr_source = "structured-input"
            else:
                ocr_fields, ocr_source = self._heuristic(filename, raw)
                for f in ocr_fields:
                    f["source"] = "heuristic"
        else:
            # 真实 OCR 命中：用 provided 仅做缺口填充（OCR 读不到的字段再用人工填写值）
            ocr_fields = self._merge_provided(ocr_fields, provided)

        present = [f["confidence"] for f in ocr_fields if _is_recognized(f)]
        overall = round(sum(present) / len(present), 3) if present else 0.0
        reject = overall < config.OCR_REJECT_CONFIDENCE
        low = any(f["confidence"] < config.OCR_LOW_CONFIDENCE
                  for f in ocr_fields if _is_recognized(f))

        # ---- 大写金额 ↔ 数字金额 交叉校验 ----
        # 票面手写收据常有大写金额（小写金额 OCR 容易读错），两者不一致必须标出来。
        cross = {"checked": False, "consistent": None, "conflict": False, "message": ""}
        try:
            from core import ocrguard as _guard
            amt_field = next((f for f in ocr_fields if f.get("name") == "amount"), None)
            cross = _guard.cross_check_amount(
                (amt_field or {}).get("value"), raw_text)
        except Exception:
            cross = {"checked": False, "consistent": None, "conflict": False,
                     "message": "交叉校验不可用"}
        if cross.get("conflict"):
            # 金额不可信时，把金额字段的置信度压到极低 —— 不能让错误金额进入判定
            for f in ocr_fields:
                if f.get("name") == "amount":
                    f["confidence"] = min(float(f.get("confidence") or 0), 0.2)
                    f["note"] = (str(f.get("note") or "") +
                                 "; amount-cross-check-conflict").strip("; ")
            present = [f["confidence"] for f in ocr_fields if _is_recognized(f)]
            overall = round(sum(present) / len(present), 3) if present else 0.0

        return {
            "source": ocr_source,
            "configured": self.configured,
            "ocr_real": ocr_source in ("huawei-ocr-vat", "huawei-ocr-general"),
            "ocr_error": ocr_err,
            "fields": ocr_fields,
            "overall_confidence": overall,
            "low_confidence": low,
            "reject": reject,
            "file_check": fcheck,
            "raw_text": raw_text,
            "amount_cross_check": cross,
        }

    # --------------------------------------------------------------------------
    # 真实 OCR：增值税发票优先，通用文字兜底
    # --------------------------------------------------------------------------
    def _huawei_ocr(self, file_b64, file_type):
        """真实 OCR 调度：先试增值税发票（结构化字段最全），非发票/区域不支持/异常则
        静默退回通用文字识别；仅当通用文字识别也失败时向上抛，由调用方如实记录 ocr_error。

        返回 (fields, source, raw_text) —— raw_text 保留票面原文，供品名提取与
        大写金额交叉校验使用（丢了原文，下游就只剩场景标签）。"""
        try:
            fields, src = self._huawei_vat(file_b64)
            if fields is not None:
                return fields, src, ""
        except Exception:
            # 增值税发票接口在该区域不存在 / 非发票 / 临时异常 -> 退回通用文字，不污染 ocr_error
            pass
        return self._huawei_general(file_b64)

    def _huawei_vat(self, file_b64):
        """增值税发票识别：直接返回结构化 amount/date/seller 及字段级置信度。
        非增值税发票或识别为空时返回 (None, None)，交由通用文字识别兜底。"""
        from huaweicloudsdkcore.auth.credentials import BasicCredentials
        from huaweicloudsdkocr.v1 import (
            OcrClient, VatInvoiceRequestBody, RecognizeVatInvoiceRequest,
        )
        cred = BasicCredentials(
            config.HUAWEI_OCR_AK, config.HUAWEI_OCR_SK, config.HUAWEI_OCR_PROJECT_ID)
        endpoint = f"https://ocr.{config.HUAWEI_OCR_REGION}.myhuaweicloud.com"
        client = OcrClient.new_builder().with_credentials(cred).with_endpoint(endpoint).build()

        resp = client.recognize_vat_invoice(
            RecognizeVatInvoiceRequest(body=VatInvoiceRequestBody(image=file_b64)))
        r = resp.result
        if not r:
            return None, None

        conf = r.confidence if isinstance(r.confidence, dict) else {}
        # 金额：价税合计优先，其次金额（不含税）
        amt = self._to_float(r.total) or self._to_float(r.sum_amount)
        if amt is None:
            return None, None  # 不是增值税发票 / 未识别到金额
        date = r.issue_date or ""
        seller = r.seller_name or ""
        subj, sc = self._subject_from_text(seller)
        amount_conf = self._conf(conf, ["total", "sumAmount", "sum_amount"], 0.95)
        date_conf = self._conf(conf, ["issueDate", "issue_date", "number"], 0.95)
        seller_conf = self._conf(conf, ["sellerName", "seller_name"], 0.95)
        fields = [
            {"name": "amount", "value": amt, "confidence": amount_conf,
             "note": "huawei-vat-total", "source": "huawei-ocr"},
            {"name": "suggested_subject", "value": subj, "confidence": sc,
             "note": "huawei-vat-seller", "source": "huawei-ocr"},
            {"name": "date", "value": date, "confidence": date_conf,
             "note": "huawei-vat-issue-date", "source": "huawei-ocr"},
            {"name": "seller_name", "value": seller, "confidence": seller_conf,
             "note": "huawei-vat-seller", "source": "huawei-ocr"},
        ]
        return fields, "huawei-ocr-vat"

    def _huawei_general(self, file_b64):
        """通用文字识别：从真实识别文本中解析金额/日期/科目/销售方，
        每个字段的置信度取**命中该字段的真实文本块**的置信度（而非整图平均），更贴近实际。
        返回 (fields, source)；无文字时返回 (None, None)。"""
        from huaweicloudsdkcore.auth.credentials import BasicCredentials
        from huaweicloudsdkocr.v1 import (
            OcrClient, GeneralTextRequestBody, RecognizeGeneralTextRequest,
        )
        cred = BasicCredentials(
            config.HUAWEI_OCR_AK, config.HUAWEI_OCR_SK, config.HUAWEI_OCR_PROJECT_ID)
        endpoint = f"https://ocr.{config.HUAWEI_OCR_REGION}.myhuaweicloud.com"
        client = OcrClient.new_builder().with_credentials(cred).with_endpoint(endpoint).build()

        resp = client.recognize_general_text(
            RecognizeGeneralTextRequest(
                body=GeneralTextRequestBody(image=file_b64, detect_direction=True)))
        raw_blocks = (resp.result.words_block_list or []) if resp.result else []
        # 保留每个文本块与其真实置信度
        blocks = [(getattr(b, "words", "") or "", self._norm_conf(getattr(b, "confidence", None)))
                  for b in raw_blocks]
        blocks = [(t, c) for t, c in blocks if t.strip()]
        if not blocks:
            return None, None
        text = "\n".join(t for t, _ in blocks)
        confs = [c for _, c in blocks if c is not None]
        avg_conf = round(sum(confs) / len(confs), 3) if confs else 0.6

        # 金额：标签优先（价税合计口径），避免把日期年份误当金额
        amt, amt_note = self._extract_amount(text)
        amt_conf = self._field_conf(blocks, ("价税合计", "价税", "合计", "金额", "小写", "总额"),
                                     default=avg_conf)
        if amt:
            amt_conf = min(amt_conf, avg_conf)

        # 日期
        date, date_conf = self._extract_date(blocks, avg_conf)

        # 科目：关键词匹配 + 命中块真实置信度
        subj, sc, kw = self._subject_from_text(text, want_kw=True)
        subj_conf = self._field_conf(blocks, (kw,) if kw else tuple(_KW.keys()), default=avg_conf)
        subj_conf = round(sc * subj_conf, 3) if sc > 0.1 else 0.1

        # 销售方
        seller, seller_conf = self._extract_seller(blocks, avg_conf)

        # ---- 保留 OCR 原始文本 + 品名 + 大写金额交叉校验 ----
        # 故障链的根源：原文被丢弃 → 品名丢失 → 下游只剩"场景"标签 → 按先验乱贴科目。
        # 这里把原文与品名都保留下来，并做大写金额↔数字金额交叉校验。
        raw_text = text
        item_name = ""
        try:
            from core import ocrguard as _guard
            item_name = _guard.extract_item_name(text, blocks)
        except Exception:
            item_name = ""

        fields = [
            {"name": "amount", "value": amt,
             "confidence": (amt_conf if amt else 0.2), "note": "huawei-ocr-general-text:" + amt_note,
             "source": "huawei-ocr"},
            {"name": "suggested_subject", "value": subj, "confidence": subj_conf,
             "note": "huawei-ocr+keyword", "source": "huawei-ocr"},
            {"name": "date", "value": date,
             "confidence": (date_conf if date else 0.1), "note": "huawei-ocr-date",
             "source": "huawei-ocr"},
            {"name": "seller_name", "value": seller,
             "confidence": (seller_conf if seller else 0.1), "note": "huawei-ocr-seller",
             "source": "huawei-ocr"},
        ]
        if item_name:
            fields.append({"name": "item_name", "value": item_name,
                           "confidence": round(min(0.95, avg_conf + 0.05), 3),
                           "note": "extracted-from-raw-text", "source": "huawei-ocr"})
        return fields, "huawei-ocr-general", raw_text

    # --------------------------------------------------------------------------
    # 工具
    # --------------------------------------------------------------------------
    def _merge_provided(self, fields, provided):
        """真实 OCR 已命中：仅用 provided 填补 OCR 读不到的缺口（OCR 优先）。"""
        by = {f["name"]: f for f in fields}
        if provided.get("amount"):
            amt = float(provided["amount"] or 0)
            if not by.get("amount", {}).get("value"):
                by["amount"]["value"] = amt
                by["amount"]["note"] += "; filled-by-provided"
        if provided.get("subject") and not by.get("suggested_subject", {}).get("value"):
            by["suggested_subject"]["value"] = provided["subject"]
            by["suggested_subject"]["note"] += "; filled-by-provided"
        if provided.get("date") and not by.get("date", {}).get("value"):
            by["date"]["value"] = provided["date"]
            by["date"]["note"] += "; filled-by-provided"
        return list(by.values())

    @staticmethod
    def _to_float(v):
        if v in (None, ""):
            return None
        try:
            return float(str(v).replace(",", "").replace("¥", "").replace("￥", ""))
        except Exception:
            return None

    @staticmethod
    def _norm_conf(c):
        """华为返回 0-100 的块置信度，归一化到 0-1。"""
        if c is None:
            return None
        try:
            c = float(c)
        except Exception:
            return None
        return c / 100.0 if c > 1 else c

    @staticmethod
    def _field_conf(blocks, keys, default=0.6):
        """取**命中该字段关键词**的文本块的真实置信度（找不到则用默认值）。"""
        for t, c in blocks:
            if any(k in t for k in keys) and c is not None:
                return c
        return default

    @staticmethod
    def _strip_date_fragments(text):
        """剔除被 OCR 打散的日期碎片。

        真实故障（手写《收款收据》实测）：日期被识别成多行
        "2026" / "年" / "月" / "3.1." / "日"，
        整串日期正则匹配不到，于是 "3.1." 里的 3.1 被金额兜底逻辑当成了金额
        （正确金额是 1099）。这里按"日期标记行 + 其相邻的日期碎片行"整段剔除。

        剔除要**保守**：只有像 "3.1."（带小数点）或 "2026"（四位年份）
        这种明确的日期碎片才删，普通数字行一律保留，避免误删真实金额。
        """
        if not text:
            return ""
        lines = str(text).split("\n")
        marker = re.compile(r"^[\s年月日号]{1,3}$")
        drop = set()
        for i, ln in enumerate(lines):
            s = (ln or "").strip()
            if not s or not marker.match(s):
                continue
            drop.add(i)
            # 相邻的日期碎片行：像年份的 4 位数，或带小数点/千分位的数字串
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines):
                    t = (lines[j] or "").strip()
                    if not t:
                        continue
                    is_year = bool(re.fullmatch(r"(?:19|20)\d{2}", t))
                    has_sep = bool(re.fullmatch(r"\d[\d,]*[.．][\d]*[.]?", t))
                    if is_year or has_sep:
                        drop.add(j)
        return "\n".join(ln for i, ln in enumerate(lines) if i not in drop)

    @staticmethod
    def _extract_amount(text):
        """从真实识别文本抽取金额。

        取值优先级（按可靠性排序）：
          1) 强标签：价税合计 / 合计金额 / 小写 等；
          2) 货币符号锚点：¥/￥ + 数字 —— 收据"小写金额"栏的标准写法，最可靠；
          3) 弱标签：金额 / 合计；
          4) 兜底：先小数后整数。

        先剔除日期碎片，否则"31 日"会被读成 3.1 元（实测故障）。
        """
        cleaned = re.sub(r"\d{4}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}", " ", text or "")
        cleaned = OCRClient._strip_date_fragments(cleaned)
        for label in ("价税合计", "价税总计", "合计金额", "金额合计", "总金额",
                      "应付金额", "实付金额", "小写"):
            m = re.search(label + r"[^\d]{0,10}?(\d[\d,]*(?:\.\d{1,2})?)", cleaned)
            if m:
                v = OCRClient._to_float(m.group(1))
                if v:
                    return v, "labeled:" + label
        # 货币符号锚点：小写金额栏写成 "￥ 1099"。
        # 票面上"单价 ￥50"也可能带符号，故按上下文打分：
        # 前文是"小写/合计/价税/大写/应收/实收"加分，是"单价/数量/规格"减分；
        # 同分时取最后一次出现（小写金额栏在票面下方）。
        best_v, best_key = 0.0, (-99, -1)
        for m in re.finditer(r"[¥￥]\s*(\d[\d,]*(?:\.\d{1,2})?)", cleaned):
            v = OCRClient._to_float(m.group(1))
            if not v:
                continue
            ctx = cleaned[max(0, m.start() - 14):m.start()]
            if re.search(OCRClient._AMOUNT_EXCLUDE_CTX, ctx, re.I):
                continue        # 余额/单号类数字，即便带了货币符号也不是本票金额
            s = 0
            if re.search(r"小写|合计|价税|大写|应收|实收|总额", ctx):
                s += 2
            if re.search(r"单价|数量|规格|单位", ctx):
                s -= 2
            key = (s, m.start())
            if key > best_key:
                best_v, best_key = v, key
        if best_v:
            return best_v, "currency-symbol"
        for label in ("金额", "合计"):
            m = re.search(label + r"[^\d]{0,10}?(\d[\d,]*(?:\.\d{1,2})?)", cleaned)
            if m:
                v = OCRClient._to_float(m.group(1))
                if v:
                    return v, "labeled:" + label
        cands = OCRClient._amount_candidates(cleaned, r"\d[\d,]*\.\d{1,2}")
        if cands:
            return max(cands), "max-decimal"
        cands = OCRClient._amount_candidates(cleaned, r"\d[\d,]{2,}")
        if cands:
            return max(cands), "max-int"
        return 0.0, "not-found"

    # 「长得像金额但不是金额」的上下文关键词。
    # 真实故障（微信零钱明细实测）：票面同时有「-108.00」（转账金额与「零钱余额 1248.10」，
    # 兜底按最大小数取值 → 报销金额被读成 1248.10，而借贷平衡判据因此恒为通过
    # （借方=贷方=1248.10），错得毫无声息。同理「转账单号 1000050001…」会被 max-int 读成天文数字。
    _AMOUNT_EXCLUDE_CTX = (
        r"余额|结余|可用|剩余|额度|限价|"
        r"单号|编号|序号|订单号|流水号|票号|凭证号|账号|卡号|手机|电话|"
        r"balance|available"
    )

    @staticmethod
    def _amount_candidates(text, pat):
        """取候选金额，但剔除余额/单号/账号类数字。

        只影响**兜底路径**（无标签、无货币符号）的取值：余额与交易金额同时出现时，
        「取最大」必然选错，所以按前文 12 字符与后文 6 字符是否出现排除词来过滤。
        排除词只认紧邻上下文，避免把「备注：余额已结清」这类无关叙述算进来。
        """
        out = []
        t = text or ""
        for m in re.finditer(pat, t):
            v = OCRClient._to_float(m.group(0))
            if not v:
                continue
            if v >= 100000000:      # 上亿的数字不可能是单张凭证金额（多为单号粘连）
                continue
            before = t[max(0, m.start() - 12):m.start()]
            after = t[m.end():m.end() + 6]
            if re.search(OCRClient._AMOUNT_EXCLUDE_CTX, before, re.I) or \
                    re.search(OCRClient._AMOUNT_EXCLUDE_CTX, after, re.I):
                continue
            out.append(v)
        return out

    @staticmethod
    def _extract_date(blocks, default_conf=0.6):
        """从真实识别文本抽取日期（支持 2024-05-12 / 2024年5月12日 / 2024/05/12）。"""
        pat = re.compile(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})")
        for t, c in blocks:
            m = pat.search(t or "")
            if m:
                conf = c if c is not None else default_conf
                return m.group(0), round(conf, 3)
        joined = " ".join(t for t, _ in blocks)
        m = pat.search(joined)
        if m:
            return m.group(0), default_conf
        return "", 0.1

    @staticmethod
    def _extract_seller(blocks, default_conf=0.6):
        """抽取销售方名称（真实识别文本中的"销售方：xxx"）。"""
        pat = re.compile(r"(?:销售方|销方|开票方)\s*[：:]\s*([^\s|，,；;]{2,30})")
        for t, c in blocks:
            m = pat.search(t or "")
            if m:
                conf = c if c is not None else default_conf
                return m.group(1).strip(), round(conf, 3)
        return "", 0.1

    @staticmethod
    def _conf(conf, keys, default):
        if not isinstance(conf, dict):
            return default
        for k in keys:
            for ck in (k, k.lower(), k[0].lower() + k[1:]):
                if ck in conf and conf[ck] is not None:
                    c = conf[ck]
                    return c / 100.0 if c > 1 else c
        return default

    @staticmethod
    def _subject_from_text(text, want_kw=False):
        for kw, (acc, c) in _KW.items():
            if kw in (text or ""):
                return (acc, c, kw) if want_kw else (acc, c)
        return ("未识别", 0.1, None) if want_kw else ("未识别", 0.1)

    # --------------------------------------------------------------------------
    # 启发式兜底（无真实 OCR 时）
    # --------------------------------------------------------------------------
    def _heuristic(self, filename, raw):
        fname = (filename or "").lower()
        fields = []
        # 金额：复用真实路径的解析（先剔除日期串，避免 "2024-05-12" 的年份被当成金额）
        amt, amt_note = self._extract_amount(fname)
        fields.append({"name": "amount", "value": amt,
                       "confidence": 0.55 if amt else 0.2,
                       "note": ("from-filename-" + amt_note) if amt else "no-amount-found",
                       "source": "heuristic"})
        # 科目（关键词）
        subj, conf = ("未识别", 0.1)
        for kw, (acc, c) in _KW.items():
            if kw in fname:
                subj, conf = acc, c
                break
        fields.append({"name": "suggested_subject", "value": subj,
                       "confidence": conf, "note": "keyword-match" if conf > 0.1 else "no-keyword",
                       "source": "heuristic"})
        # 日期
        dm = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", fname)
        fields.append({"name": "date", "value": dm.group(0) if dm else "",
                       "confidence": 0.6 if dm else 0.1, "note": "regex-date",
                       "source": "heuristic"})
        return fields, "heuristic"
