"""
core/ocrguard.py —— 票据识别"信息不足"熔断与交叉校验

诊断结论（真实故障链）：
    OCR 识别失败 → 品名/内容丢失 → 决策树只剩"场景"标签 →
    LLM 按"费用报销默认管理费用"的先验兜底 → 把 50% 置信度的猜测
    当成确定答案展示给会计。

本模块解决三件事：

1. **保留原文**：OCR 原始文本行 + 品名/货物名称（原来整个管线里搜不到"电子琴"三个字）
2. **交叉校验**：票面大写金额 ↔ 数字金额必须一致；不一致即标记冲突
3. **熔断判定**：识别质量不足时明确返回 insufficient=True 与缺失项清单，
   由上层**拒绝输出科目建议**（而不是给一个低置信度的猜测）

诚实口径：
  · 大写金额解析不到就返回 None（不猜）
  · 原文里找不到品名就说找不到（不编）
  · 熔断阈值走 config，可按场景调
"""
import re

# ---------------------------------------------------------------------------
# 一、中文大写金额解析（票面"壹仟零玖拾玖元整"）
# ---------------------------------------------------------------------------
_CN_NUM = {"零": 0, "〇": 0, "壹": 1, "贰": 2, "貳": 2, "叁": 3, "參": 3,
           "三": 3, "肆": 4, "四": 4, "伍": 5, "陆": 6, "陸": 6, "柒": 7,
           "捌": 8, "玖": 9,
           # 民间手写收据常用「一二三四五六七八九」这套写法
           "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
           "八": 8, "九": 9}
_CN_UNIT = {"拾": 10, "十": 10, "佰": 100, "百": 100, "仟": 1000, "千": 1000}
_CN_BIG = {"万": 10000, "萬": 10000, "亿": 100000000, "億": 100000000}

# 票面大写金额：拾/佰/仟/万/亿 + 零 + 元 + 角分
# 用「贪婪匹配 + 手工回退」而不是单一长正则：
# 长正则容易因为某个字不在字符集里就整段失配（宁可回退到短匹配，也不能漏掉大写金额）。
# 注意必须同时收录「壹贰叁肆伍陆柒捌玖」与「一二三四五六七八九」两套写法 ——
# 民间手写收据两套混用是常态。
_AMOUNT_CN_CHARS = "零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九拾十佰百仟千万萬亿億"
_AMOUNT_CN_RE = re.compile("[" + _AMOUNT_CN_CHARS + "]{1,24}元"
                           r"(?:整|正)?"
                           r"(?:([零〇壹贰貳叁參四伍陆陸柒捌玖])角)?"
                           r"(?:([零〇壹贰貳叁參四伍陆陸柒捌玖])分)?")

# 常见的大写金额标签上下文（提高提取可靠性）
_AMOUNT_CN_LABEL = ("大写", "金额大写", "大寫", "合计大写", "价税合计大写")


def _is_cn_amount_fragment(frag):
    """判断一个中文数字片段是不是金额，而不是票面栏位表头。

    真实故障（手写《收款收据》实测）：收据表格的**印刷栏位表头**里也有
    十 / 百 / 千 / 万 这类分位单位词（金额栏：百 十 万 千 百 十 元 角 分）。
    它们不是金额，却被当成了大写金额（解析成 10.00），
    于是交叉校验拿 10.00 去比对小写金额，凭空造出一场根本不存在的矛盾。

    判据：片段必须**以数字位开头**（壹贰叁肆伍陆柒捌玖 或 一二三四五六七八九）。
    真正的中文大写金额必然带数字位（如 壹仟零玖拾玖），栏位单位词不带。
    """
    s = (frag or "").strip()
    if not s:
        return False
    for ch in s:
        if ch in _CN_NUM:
            # 数字位：壹贰叁…玖 / 一二三四…九；零开头（零元）不是有效金额
            return ch != "零"
    return False


def parse_cn_amount(text):
    """从票面文本里解析中文大写金额，返回 float 或 None（解析不到就是 None，不猜）。

    实现要点：**从每个"元"字往前扫**，收集紧邻的中文数字串。
    不用长正则是因为票面 OCR 文本里常有噪声字符，长正则一断就整段失配。
    """
    if not text:
        return None
    t = str(text)
    # 优先取带"大写"标签的那一段
    scoped = ""
    for lab in _AMOUNT_CN_LABEL:
        i = t.find(lab)
        if i >= 0:
            scoped = t[i:i + 60]
            break
    best = None
    for src in ([scoped] if scoped else []) + [t]:
        # 1) 优先找带"元"的写法（最常见）
        for m in re.finditer("元", src):
            end = m.end()
            i = m.start()
            while i > 0 and src[i - 1] in _AMOUNT_CN_CHARS:
                i -= 1
            frag = src[i:end]
            if not _is_cn_amount_fragment(frag):
                continue
            tail = src[end:end + 4]
            mm = re.match(r"(?:整|正)?([零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九])角"
                          r"(?:([零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九])分)?", tail)
            if mm:
                frag += mm.group(0)
            try:
                v = _cn_to_number(frag)
            except Exception:
                v = None
            if v is not None and (best is None or v > best):
                best = v
        if best is not None:
            return best
        # 2) 退化路径：没有"元"字，但有"万/亿"（如"伍万整"）
        for m in re.finditer("[万萬亿億]", src):
            i = m.start()
            while i > 0 and src[i - 1] in _AMOUNT_CN_CHARS:
                i -= 1
            frag = src[i:m.end() + 1]
            if not _is_cn_amount_fragment(frag):
                continue
            try:
                v = _cn_to_number(frag)
            except Exception:
                v = None
            if v is not None and (best is None or v > best):
                best = v
        if best is not None:
            return best
    return None


def _cn_to_number(s):
    """中文大写金额串 -> 数字。

    节权处理（万/亿）：
      · "壹万贰仟叁佰肆拾伍" = 12345
        -> 遇"万"把本节(壹=1)整体乘万 => 10000 存入 total；
           随后的"贰仟叁佰肆拾伍"是**万以下的小节**，继续累加到 section。
      · "壹万零玖拾玖" = 10099
        -> 万位结算 10000；"零"表示小节起点为 0，不影响；
           "玖拾玖" = 99 累加到 section => 10099。
      · "伍万整" = 50000（无"元"字）
    """
    s = (s or "").strip()
    if not s:
        return None
    tail = ""          # "元"后面的角分部分
    if "元" in s:
        head, tail = s.split("元", 1)
    else:
        head = re.sub(r"整$", "", s)
        head = re.sub(r"零$", "", head)
    if not head:
        return None

    total = 0          # 已结算的大节（万/亿 级）
    section = 0        # 当前小节内累计（个/十/百/千）
    digit = None       # 待入位的数字；None = 尚未出现数字位
    for ch in head:
        if ch in _CN_NUM:
            # 数字位（含显式的"零"）。
            # 注意：显式"零"与"没有数字"必须区分开 ——
            # "壹仟零佰玖拾玖"=1099，若把"零"当成"无数字"，
            # 佰位会被补成 100 而误得 1199（真实故障）。
            digit = _CN_NUM[ch]
        elif ch in _CN_UNIT:
            # 单位位：前面没有数字位时按 1 算（"拾元"=10）；
            # 有数字位则按数字位算（显式"零"则该位为 0）。
            section += (1 if digit is None else digit) * _CN_UNIT[ch]
            digit = None
        elif ch in _CN_BIG:
            # 本节整体升节：先结算当前小节 + 待入位数字，再乘节权
            section = (section + (0 if digit is None else digit)) * _CN_BIG[ch]
            total += section
            section = 0
            digit = None
        else:
            return None
    total += section + (0 if digit is None else digit)
    # 角分
    jiao = fen = 0
    m = re.match(r"(?:整|正)?([零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九])角"
                 r"(?:([零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九])分)?", tail or "")
    if m:
        jiao = _CN_NUM.get(m.group(1), 0)
        if m.group(2):
            fen = _CN_NUM.get(m.group(2), 0)
    return round(total + jiao * 0.1 + fen * 0.01, 2)


# ---------------------------------------------------------------------------
# 二、品名 / 货物名称提取
# ---------------------------------------------------------------------------
_ITEM_LABELS = ("品名", "货物名称", "商品名称", "项目名称", "物品名称",
                "货物或应税劳务名称", "商品或服务名称")
# 收据/票据上常见的"品名行"启发式：不含金额数字的短中文行
_ITEM_STOP = {"收款收据", "收据", "证明", "人民币", "合计", "大写", "小写",
              "付款方式", "收款人", "经手人", "日期", "备注", "收款单位", "付款单位",
              # 票据抬头与栏位名 —— 它们是"标签"而不是"内容"
              "名称", "规格型号", "数量", "单价", "金额", "税率", "单位", "项目",
              "购买方", "销售方", "开票方", "购买方名称", "销售方名称",
              "统一社会信用代码", "纳税人识别号", "机器编号", "校验码", "发票号码",
              "价税合计", "价税合计（大写）", "价税合计(大写)",
              "电子发票（普通发票）", "电子发票(普通发票)",
              "增值税电子普通发票", "增值税专用发票"}
# 行首出现的这些词说明这一行不是品名（用"行首前缀"判断，避免误伤整行）
_ITEM_LINE_PREFIX_STOP = ("今收到", "兹收到", "收到", "付款方式", "收款人", "经手人",
                           "日期", "备注", "合计", "大写", "小写", "金额", "人民币",
                           "用途", "事由", "摘要",
                           # 主体信息 —— 购买方/销售方/开票方是"单位"，不是"货物"
                           "购买方", "销售方", "开票方", "收款方", "付款方",
                           "统一社会信用代码", "纳税人识别号", "机器编号",
                           "校验码", "发票号码", "开票日期", "销售方（章）",
                           "销售方(章)", "发票专用章", "价税合计")
# 单位名称后缀 —— 出现这些说明这行是"公司/单位"而不是"货物"，必须排除
_ENTITY_SUFFIX = ("有限公司", "股份公司", "有限责任公司", "合伙企业",
                  "事务所", "研究院", "事业部", "分公司", "集团",
                  "商店", "超市", "中心", "学校", "医院", "银行", "合作社")
# 数字 + 单位（"2 台"、"1 箱"）说明这行更像数量/规格而不是品名
_QTY_UNIT = ("台", "个", "件", "套", "只", "箱", "包", "支", "张", "本",
             "条", "瓶", "双", "副", "批")


def _looks_like_entity(s):
    """判断这行是不是单位名称（公司/事务所等），而不是货物名称。"""
    t = str(s or "")
    if not t:
        return False
    for suf in _ENTITY_SUFFIX:
        if suf in t:
            return True
    return False


# 表格式票据的**列头词** —— 这些行是栏位名，不是内容
_COL_HEADER = {"规格型号", "规格", "型号", "数量", "单价", "金额", "税率", "单位",
               "名称", "类别", "序号", "备注", "摘要", "项目", "合计", "小写",
               "大写", "税额", "税率", "不含税金额", "折扣额", "合计金额",
               "货物或应税劳务名称", "项目名称", "货物名称", "商品名称", "品名",
               "物品名称", "数量", "单位", "单价", "金额", "税率", "开票日期",
               "购买方", "销售方", "开票方", "价税合计", "购买方名称", "销售方名称"}


def _strip_qty_suffix(s):
    """剥掉品名尾部的数量词：'电子琴一台' -> '电子琴'。"""
    t = str(s or "").strip()
    if not t:
        return t
    t2 = re.sub(r"(?:[0-9０-９]|[一二两三四五六七八九十半]+)\s*[%s]$"
                % "".join(_QTY_UNIT), "", t)
    t2 = t2.strip(" 　,，.。;；")
    return t2 if len(t2) >= 2 else t


def _strip_leading_label(s):
    """去掉行首的栏位标签，只留内容。"""
    t = re.sub(r"^[^：:]{0,14}[：:]\s*", "", str(s or "").strip())
    return t.strip(" \u3000:：,，.。;；")


def _s_is_short_unit(t):
    """「件」「台」「盒」这类计量单位行，拼接品名时应跳过。"""
    return t in ("件", "台", "盒", "个", "套", "瓶", "包", "袋", "条", "双", "只",
                 "箱", "支", "张", "本", "kg", "KG", "g", "ml", "L")


def _is_invoice_filler(t):
    """票面上的税率值、空金额占位，拼品名时要跳过。

    「免税」「不征税」「***」「0%」「13%」这些出现在商品名后面，
    拼进去会让下游按含词判断失真，也会让摘要表看起来像有个莫名其妙的品名。
    """
    s = str(t or "").strip()
    if not s:
        return False
    if set(s) <= {"*", "＊", "-", "—", " ", "\u3000"}:
        return True
    return s in ("免税", "不征税", "免税额", "零税率", "栏") \
        or bool(re.fullmatch(r"\d{1,2}(?:\.\d+)?%", s))


def _item_from_table_body(lines, label_idx):
    """表格式票据：标签是列头，值在下面的表体行。

    从 label_idx+1 开始往下找：跳过所有列头行（规格型号/数量/单价/金额/税率…），
    取第一个"像货物名称"的行。找不到返回 ""。
    """
    # 【v3.7.6 真实发票修复】电子发票的列头不是一列，而是**连续十几行**：
    #   项目名称 / 规格型号 / 单 位 / 数 量 / 单 价 / 金 额 / 税率/征收率 / 税 额 / 合 / 计 /
    #   价税合计（大写）/（小写）/ 备 / 注 / 开票人：
    # 逐行比对 _COL_HEADER 只能挡住一部分（"单 位" 带空格、"税率/征收率" 不在表里），
    # 实测会一路滑到「税率/征收率」当成品名。改成：先跳过整段连续列头，
    # 再优先认电子发票标准的「*类别*品名」行。
    body = lines[label_idx + 1:]
    _hdr_re = re.compile(r"^(?:项目名称|规格型号|单\s*位|数\s*量|单\s*价|金\s*额|税\s*率"
                         r"|税\s*额|合\s*计|价税合计.*|（小写）|\(小写\)|备\s*注?|注"
                         r"|开票人[:：]?|税\s*率/征收率)$")

    # 1) 电子发票标准格式：*类别*品名（在整段文本里找第一条，最可靠）
    #    【v3.7.7 修复】原来只返回星号后面的品名，把**类别前缀丢了**。
    #    但税务分类才是判定依据：「*美容护肤品*奕沃好气色」里的「奕沃好气色」
    #    单看认不出是化妆品，「美容护肤品」才是。实测两张化妆品发票因此漏拦。
    #    现在返回「类别*品名」，两头都保留，下游按含词判断两类都能命中。
    for idx, ln in enumerate(body[:40]):
        s = str(ln or "").strip()
        m = re.match(r"^\*([^*\s]+)\*\s*(.+)$", s)
        if m:
            cat = m.group(1).strip()
            name = _strip_qty_suffix(m.group(2).strip())
            # 【v3.7.8】电子发票的商品行常常是「营销标题」而不是真品名：
            #   *纸制品*【散热口碑王】      ← 这是链接标题
            #   好奇小桃裤铂金装婴儿纸尿裤…  ← 这才是真品名，在相邻行
            # 只取星号行会把「婴儿纸尿裤」漏掉（实测 4 张纸尿裤全部放行）。
            # 这里把紧随其后的纯文字行一并带上，下游按含词判断，两头都能命中。
            # 注意：真实品名可能在星号行之后**隔着数量/单价几行**才出现
            # （纸尿裤82.05.pdf：第 31 行星号标题，第 39 行才是「好奇小桃裤铂金装婴儿纸尿裤」）。
            # 所以遇到数字行要跳过继续找，而不是 break。
            extra = []
            for nxt in body[idx + 1: idx + 9]:
                t2 = str(nxt or "").strip()
                if not t2 or len(t2) < 2:
                    continue
                if re.match(r"^-?[\d.,%]+$", t2) or _s_is_short_unit(t2):
                    continue
                # 【v3.8.0 图书113.pdf】税率与空金额占位不是品名。
                # 那张票票面是「*印刷品*图书 / 免税 / 套 / 113.00 / ***」，
                # 拼出来成了「印刷品*图书免税***」，把商品本身盖住了。
                if _is_invoice_filler(t2):
                    continue
                if any(k in t2 for k in ("合计", "小写", "备", "注", "开票人", "价税", "税率",
                                         "下载次数", "销售方地址", "购买方地址", "信用代码",
                                         "纳税人识别号", "发票号码", "开票日期")):
                    break
                # 与已收录内容重复（同一品名被 PDF 抽了两遍）就跳过
                if t2 in name or t2 in "".join(extra):
                    continue
                extra.append(t2)
                if len("".join(extra)) >= 30:
                    break
            tail = "".join(extra)
            return ("%s*%s%s" % (cat, name, tail))[:60]

    # 2) 退化路径：跳过连续列头后找第一个像品名的行
    for ln in body[:40]:
        s = str(ln or "").strip()
        if not s or len(s) < 2:
            continue
        _s_nospace = re.sub(r"\s+", "", s)
        if _hdr_re.match(s) or s in _COL_HEADER or s in _ITEM_STOP \
                or _s_nospace in _COL_HEADER or _s_nospace in _ITEM_STOP:
            continue
        # 【v3.7.8】购买方/销售方信息块不是品名。有的电子发票版式把列头放在最前、
        # 购买方信息紧随其后（日用杂品59.79.pdf、食品164.pdf 实测），
        # 退化路径会把「息统一社会信用代码/纳税人识别号」当成品名。
        # 单位名称不是货物
        if _looks_like_entity(s):
            continue
        # 购买方/销售方信息块、监制章、抬头，都不是品名。
        # 有的电子发票版式商品明细缺失，整张票只有这些字
        # （日用杂品59.79.pdf 抽成「国家税务总局」、食品164.pdf 抽成「息统一社会信用代码…」）。
        if any(k in s for k in ("信用代码", "纳税人识别号", "下载次数", "开票日期",
                                "发票号码", "价税合计", "机器编号", "校验码",
                                "国家税务总局", "发票监制", "监制章", "抖音,原始订单号")):
            continue
        # 金额形态（¥ / 小数金额）不是货物
        if re.search(r"[¥￥]\s*\d|[0-9]+\.\d{1,2}", s):
            continue
        # 纯数字（数量/单价列）不是货物
        if re.match(r"^[0-9.％%]+$", s):
            continue
        if not re.search(r"[一-鿿]", s):
            continue
        s2 = _strip_leading_label(s)
        if not s2 or len(s2) < 2 or s2 in _ITEM_STOP or _looks_like_entity(s2):
            continue
        return _strip_qty_suffix(s2)[:40]
    return ""


def extract_item_name(text, blocks=None):
    """提取票面品名。找不到就返回空字符串（绝不编）。

    原故障：`_ITEM_LABELS` 里含 "名称"，正则先命中 "购买方名称：某某科技有限公司"，
    于是把**公司名当成了品名**，摘要写成 "某某科技有限公司" —— 分录看着就不对。
    修法：
      1) 标签表去掉裸 "名称"（它跟 "购买方名称/销售方名称" 撞车），只保留货物类标签；
      2) 命中标签后先剥掉行首标签，再排除单位名称（有限公司/事务所…）；
      3) 整表扫描时排除单位行、纯数量行、栏位名行。
    """
    if not text:
        return ""
    t = str(text)
    # 1) 带标签的：品名：电子琴（同行）
    #    注意用 [ \t]* 而不是 \s* —— \s 含换行，"项目名称"（表头）会跨行
    #    吃到下一行"规格型号"，那是列头不是内容。
    lines = [ln.rstrip() for ln in t.split("\n")]
    for lab in _ITEM_LABELS:
        for li, ln in enumerate(lines):
            if lab not in ln:
                continue
            head, _, tail = ln.partition(lab)
            # 标签前面只允许是空白或短前缀（"一、货物名称"），不能是别的词
            if head.strip() and len(head.strip()) > 4:
                continue
            v = _strip_leading_label(tail)
            # 【v3.7.6 真实发票修复】PDF 抽出的表格列头常带空格（"单 位"/"规 格 型 号"），
            # 而 _ITEM_STOP 里是无空格形式，直接比对会漏，于是把「单 位」当成品名。
            # 实测：8 张真实电子发票全部抽错品名、全部放行（含会计判 reject 的内衣、儿童洗澡架）。
            # 比对前先去掉内部空白。
            _v_nospace = re.sub(r"\s+", "", str(v or ""))
            if v and not v.isdigit() and _v_nospace not in _ITEM_STOP \
                    and not _looks_like_entity(v):
                return _strip_qty_suffix(v)[:40]
            # 标签独占一行（表格式票据的列头）-> 往下找表体里的值
            if not v:
                got = _item_from_table_body(lines, li)
                if got:
                    return got
    # 2) 从文本块里找"像品名"的行
    #    注意：不能因为行里有数字就丢弃 —— "贝琪B353Pro专业级电子琴"带型号数字，
    #    但它恰恰是品名。判据改为：**没有金额形态的数字**（即没有 3 位以上连续数字或小数金额）。
    src = []
    if blocks:
        src = [b[0] if isinstance(b, (list, tuple)) else str(b) for b in blocks]
    else:
        src = [ln for ln in t.split("\n")]
    cands = []
    for ln in src:
        s = str(ln or "").strip()
        if not s or len(s) > 60 or len(s) < 2:
            continue
        # 整行就是票据抬头/收款信息
        if s in _ITEM_STOP:
            continue
        # 行首是"今收到/收款人/日期"这类前缀 -> 这行不是品名
        if any(s.startswith(p) for p in _ITEM_LINE_PREFIX_STOP):
            # 但"今收到 XXX"这种前缀后面跟着内容时，内容才是品名
            if not (s.startswith("今收到") or s.startswith("兹收到") or s.startswith("收到")):
                continue
        # 单位名称（公司/事务所…）不是货物
        if _looks_like_entity(s):
            continue
        # 金额形态：带 ¥ 或小数金额
        if re.search(r"[¥￥]\s*\d|[0-9]+\.\d{1,2}", s):
            continue
        # 纯大写金额行（壹仟零玖拾玖元整）
        if re.search("[零〇壹贰貳叁參三肆四伍陆陸柒捌玖一二三四五六七八九拾十佰百仟万亿億]{2,}", s) and "元" in s:
            continue
        if not re.search(r"[一-鿿]", s):      # 至少要有中文
            continue
        # 纯数量行（"2 台"、"1 件"）不是品名
        if re.match(r"^[0-9]+\s*[%s]$" % "".join(_QTY_UNIT), s):
            continue
        # 去掉"今收到/兹收到/收到"这类前缀，只留品名本身
        s2 = re.sub(r"^(今|兹)?收到[:：]?\s*", "", s)
        if not s2 or len(s2) < 2:
            s2 = s
        s2 = _strip_leading_label(s2)
        if not s2 or len(s2) < 2 or s2 in _ITEM_STOP or _looks_like_entity(s2):
            continue
        # 信息块与监制章不是品名。它们在启发式打分里「字符种类多」得分反而最高，
        # 会把真正品名挤掉（日用杂品59.79.pdf 抽成原始订单号、食品164.pdf 抽成信用代码）。
        if any(k in s2 for k in ("信用代码", "纳税人识别号", "下载次数", "开票日期",
                                 "发票号码", "价税合计", "机器编号", "校验码",
                                 "国家税务总局", "发票监制", "监制章", "原始订单号")):
            continue
        s2 = _strip_qty_suffix(s2)
        if len(s2) < 2:
            continue
        cands.append(s2.strip())
    if not cands:
        return ""
    # 取信息量最大的（字符种类多、长度适中）
    cands.sort(key=lambda s: (-len(set(s)), -len(s)))
    return cands[0][:40]


# ---------------------------------------------------------------------------
# 三、交叉校验 + 熔断判定
# ---------------------------------------------------------------------------
def cross_check_amount(ocr_amount, raw_text):
    """大写金额 ↔ 数字金额 交叉校验。

    返回 {"checked","cn_amount","ocr_amount","consistent","conflict","message"}
    """
    cn = parse_cn_amount(raw_text)
    out = {"checked": False, "cn_amount": cn, "ocr_amount": ocr_amount,
           "consistent": None, "conflict": False, "message": ""}
    if cn is None:
        out["message"] = "票面未识别到中文大写金额，未做交叉校验"
        return out
    try:
        num = float(ocr_amount or 0)
    except Exception:
        num = 0.0
    out["checked"] = True
    # 容差：分位四舍五入误差
    if abs(cn - num) <= 0.02:
        out["consistent"] = True
        out["message"] = "大写金额 %s 与数字金额 %.2f 一致" % (_fmt_cn(cn), num)
    else:
        out["consistent"] = False
        out["conflict"] = True
        out["message"] = ("大写金额 %s 与数字金额 %.2f 不一致，识别可能有误，"
                          "请人工核对票面" % (_fmt_cn(cn), num))
    return out


def _fmt_cn(v):
    try:
        return "%.2f" % float(v)
    except Exception:
        return str(v)


def _has_any_summary(voucher):
    """凭证级摘要或分录级摘要任一存在即算有业务描述。

    与 core/rules.py::_has_summary 同口径：手工录入时事由常写在分录摘要里，
    顶层 summary 为空不代表没有业务内容。
    """
    v = voucher or {}
    if str(v.get("summary") or "").strip():
        return True
    for l in v.get("lines") or []:
        if isinstance(l, dict) and str(l.get("summary") or "").strip():
            return True
    return False


def judge_insufficiency(ocr_result, voucher=None, item_name=""):
    """判定"识别信息是否足够支撑科目判断"。

    返回 {"insufficient", "reasons", "missing", "can_suggest_subject"}
    """
    reasons = []
    missing = []
    ocr_result = ocr_result or {}
    overall = float(ocr_result.get("overall_confidence") or 0)
    fields = ocr_result.get("fields") or []
    voucher = voucher or {}

    # 1) 整体可信度过低
    if ocr_result.get("ocr_real") and overall < 0.6:
        reasons.append("票据识别整体可信度 %.2f 偏低（低于 0.60）" % overall)

    # 2) 金额字段缺失或可信度极低
    amt_field = next((f for f in fields if f.get("name") == "amount"), None)
    if not amt_field or not amt_field.get("value"):
        missing.append("金额")
        reasons.append("未识别到金额")
    elif float(amt_field.get("confidence") or 0) < 0.45:
        reasons.append("金额识别可信度仅 %.2f" % float(amt_field.get("confidence") or 0))

    # 3) 关键内容（品名/摘要）为空 —— 这是科目判断的根本依据
    # 口径与 core/rules.py::_has_summary 一致：**凭证级摘要或分录级摘要**任一存在即可。
    # 真实故障：手工录入的凭证常只在 lines[].summary 写了事由、顶层 summary 为空，
    # 旧实现只看顶层 summary，把这类凭证误判为"无品名无摘要"→ 熔断 →
    # 明明写着"出差报销 往返机票 高铁 住宿费"却给不出任何科目建议。
    if not _has_any_summary(voucher) and not item_name:
        missing.append("品名/摘要")
        reasons.append("票据上未识别到品名或摘要，无法判断业务内容")

    # 4) 大写金额与数字金额冲突
    cc = ocr_result.get("amount_cross_check") or {}
    if cc.get("conflict"):
        reasons.append(cc.get("message") or "金额大写与小写不一致")

    # 5) OCR 整体被拒识
    if ocr_result.get("reject"):
        reasons.append("票据识别已被拒识（可信度低于拒识阈值）")

    insufficient = bool(reasons)
    return {
        "insufficient": insufficient,
        "reasons": reasons,
        "missing": missing,
        "can_suggest_subject": not insufficient,
        "guidance": ("票据识别信息不足，已暂停给出科目建议。请手工补充摘要/品名后重新复核，"
                     "或人工确认这笔业务的会计科目。" if insufficient else ""),
    }


def collect_raw_text(ocr_result):
    """从 OCR 结果里取回原始文本（如果有保留）。"""
    return (ocr_result or {}).get("raw_text") or ""


# ---------------------------------------------------------------------------
# 四、按识别结果生成记账分录
# ---------------------------------------------------------------------------
def build_lines_from_ocr(ocr_result, voucher=None, subject=""):
    """用识别结果生成记账分录。

    为什么必须有这一步（原故障）：
    上传票据时前端传的是 `lines: []`、`amount: 0`，于是
      · 借贷平衡校验对空分录求和恒为 0 → 规则形同虚设；
      · 限额类规则（住宿超标/招待人均/审批权限）全部按 0 元判定 → 全部漏过；
      · 明明 OCR 已经读出金额 1099，却用 0 去判。

    生成口径（**以票面为准**）：
      借方：业务摘要（品名/销方+业务类型），金额 = 识别金额
      贷方：银行存款，金额 = 同一笔金额
    两行金额相等 → 借贷必然平衡，这是一笔费用报销的标准记账形态。

    返回 {"lines": [...], "amount": float, "source": "ocr|provided|none",
          "summary": str, "subject": str, "note": str}
    """
    voucher = voucher or {}
    fields = (ocr_result or {}).get("fields") or []
    amt_field = next((f for f in fields if f.get("name") == "amount"), None)
    item_field = next((f for f in fields if f.get("name") == "item_name"), None)
    seller_field = next((f for f in fields if f.get("name") == "seller_name"), None)

    ocr_amt = 0.0
    try:
        ocr_amt = float((amt_field or {}).get("value") or 0)
    except Exception:
        ocr_amt = 0.0
    provided_amt = 0.0
    try:
        provided_amt = float(voucher.get("amount") or 0)
    except Exception:
        provided_amt = 0.0

    # 票面金额优先；票面没读到金额才用人工填的
    amount = ocr_amt if ocr_amt > 0 else provided_amt
    source = "ocr" if ocr_amt > 0 else ("provided" if provided_amt > 0 else "none")

    # 摘要：品名 > 销方 > 人工填的摘要
    item = str((item_field or {}).get("value") or "").strip()
    seller = str((seller_field or {}).get("value") or "").strip()
    _user_summary = str(voucher.get("summary") or "").strip()
    summary = _user_summary
    # 摘要来源标记：区分"人工填写"与"系统从票面回填"。
    # 这个标记很关键 —— 下游 subject_tree 判定摘要来源、检测票面与录入冲突
    # 都依赖它。若把票面回填的摘要误标成"人工填写"，冲突检测就会拿
    # 票面品名去跟票面品名比，永远检不出真实的录入冲突。
    summary_source = "user" if _user_summary else "none"
    if not summary:
        # 这里**不能**再兜底成"票据报销"之类的占位文字 ——
        # 占位摘要会被下游 subject_tree 当成"用户填写的业务描述"，
        # 使要素抽取凭空多出一个场景标签，进而在"其实没写摘要"的凭证上
        # 输出看起来合理的科目建议（正是诊断报告要杜绝的"按场景默认贴标签"）。
        # 没有真实描述就留空，让下游如实判为"信息不足"。
        summary = item or (("购买%s" % seller) if seller else "")
        if summary:
            summary_source = "item" if item else "ocr_raw"

    note = ""
    if ocr_amt > 0 and provided_amt > 0 and abs(ocr_amt - provided_amt) > 0.01:
        note = ("票面识别金额 %s 与您填写的金额 %s 不一致，分录已按**票面金额**生成，"
                "请人工核对后确认" % (_fmt_cn(ocr_amt), _fmt_cn(provided_amt)))

    if amount <= 0:
        return {"lines": [], "amount": 0.0, "source": "none", "summary": summary,
                "summary_source": summary_source,
                "subject": subject or "", "note": "未能从票据读出金额，未生成分录",
                "conflict": False, "provided_amount": provided_amt,
                "ocr_amount": ocr_amt}

    # 科目：借方先写"待定"（由 orchestrator 用科目推荐回填），
    # 贷方固定"银行存款"（票据支付/报销的标准对方科目）。
    debit_subject = subject or "待定"
    lines = [
        {"summary": summary, "debit": amount, "credit": 0,
         "subject": debit_subject},
        {"summary": "银行存款", "debit": 0, "credit": amount,
         "subject": "银行存款"},
    ]
    return {
        "lines": lines,
        "amount": amount,
        "source": source,
        "summary": summary,
        "summary_source": summary_source,
        "subject": subject or "",
        "subject_source": "user" if subject else "recommended",
        "note": note,
        "conflict": bool(note),
        "provided_amount": provided_amt,
        "ocr_amount": ocr_amt,
    }
