"""
VoucherTutor v3 — 配置中心
所有可调参数集中于此。敏感凭证通过环境变量注入（不落盘到代码）。
LLM / OCR 默认走 OpenAI 兼容协议，华为云盘古、DeepSeek、智谱、通义均兼容。
"""
import os


def _load_dotenv(path=None):
    """免依赖读取项目根目录 .env，把 OCR/LLM/平台 等敏感凭证从环境变量注入。
    - 文件不存在/无读取权限时静默跳过（不影响默认降级行为）；
    - 仅当该键尚未在进程中设置时才写入，**运行环境变量优先于 .env**，便于容器/启动脚本覆盖。
    """
    p = path or (os.path.dirname(os.path.abspath(__file__)) + "/.env")
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except (FileNotFoundError, PermissionError, OSError):
        pass


def _load_systemd_credentials():
    """读取 systemd LoadCredential= 提供的服务私有凭据。

    凭证源文件 /etc/vouchertutor.env 为 600 root:root，服务账号 vtuser 在磁盘上
    读不到它；systemd 把它复制进仅本服务可见的 tmpfs（$CREDENTIALS_DIRECTORY），
    再由这里解析注入进程。这样即使应用被攻破，攻击者也无法直接 cat /etc 下的
    明文凭据文件。

    - 无 CREDENTIALS_DIRECTORY（本地开发 / 非 systemd 启动）时静默跳过；
    - 同时兼容「单个 env 文件」与「一键一文件」两种 LoadCredential 布局；
    - 已存在的环境变量优先，便于本地覆盖与容器化部署。
    """
    d = os.environ.get("CREDENTIALS_DIRECTORY")
    if not d or not os.path.isdir(d):
        return
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return
    # 整份 env 文件：vouchertutor.env（KEY=VALUE 行）
    for name in names:
        if not name.endswith(".env"):
            continue
        try:
            with open(os.path.join(d, name), "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k and k not in os.environ:
                        os.environ[k] = v
        except (OSError, UnicodeDecodeError):
            pass
    # 一键一文件：文件名即键名，内容即值
    for name in names:
        if name.endswith(".env") or name.startswith("."):
            continue
        if name not in os.environ:
            try:
                with open(os.path.join(d, name), "r", encoding="utf-8") as f:
                    os.environ[name] = f.read().strip()
            except (OSError, UnicodeDecodeError):
                pass


_load_systemd_credentials()
_load_dotenv()

# ---------------------------------------------------------------------------
# LLM（多智能体"智能"来源）。设置 LLM_API_KEY 后，系统即切换为"真多智能体"模式。
# 未设置时降级为 clearly-labeled 的 heuristic 推理器（架构仍是真多智能体，
# 只是单 agent 内部推理用确定性启发式）。
# ---------------------------------------------------------------------------
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-chat")
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.2"))
LLM_TIMEOUT = int(os.getenv("LLM_TIMEOUT", "25"))

# ---------------------------------------------------------------------------
# OCR（华为云 OCR）。设置 AK/SK 后 Extractor 调用真实 OCR；否则用 heuristic 抽取。
# ---------------------------------------------------------------------------
HUAWEI_OCR_AK = os.getenv("HUAWEI_OCR_AK", "")
HUAWEI_OCR_SK = os.getenv("HUAWEI_OCR_SK", "")
HUAWEI_OCR_REGION = os.getenv("HUAWEI_OCR_REGION", "cn-north-4")
HUAWEI_OCR_PROJECT_ID = os.getenv("HUAWEI_OCR_PROJECT_ID", "")

# ---------------------------------------------------------------------------
# 华为云智果（AgentArts）托管运行时 —— 多智能体的平台侧宿主。
# 控制面: https://agentarts.{region}.myhuaweicloud.com  (AK/SK 签名直接可用)
# 数据面: https://{网关}.{region}.huaweicloud-agentarts.com/runtimes/{运行时}/invocations
#         (需 API Gateway V11-HMAC-SHA256 签名，即 agentarts-sdk 的 SignMode.V11_HMAC_SHA256)
# ---------------------------------------------------------------------------
AGENTARTS_REGION = os.getenv("AGENTARTS_REGION", "cn-southwest-2")
# 智果 MCP 网关（网关侧已注册本引擎的 voucher-engine target）
AGENTARTS_GATEWAY_ID = os.getenv("AGENTARTS_GATEWAY_ID", "")
AGENTARTS_GATEWAY = os.getenv(
    "AGENTARTS_GATEWAY",
    "https://defaultgw-gy4dmmtgmf.cn-southwest-2.huaweicloud-agentarts.com")
AGENTARTS_RUNTIME = os.getenv("AGENTARTS_RUNTIME",
                               "agent-arts-b799506ab95d40f0ac2d2c273dc821a0")
AGENTARTS_AK = os.getenv("AGENTARTS_AK", "")
AGENTARTS_SK = os.getenv("AGENTARTS_SK", "")
AGENTARTS_PROJECT_ID = os.getenv("AGENTARTS_PROJECT_ID", "")
# 智果工作流「开始节点」的入参变量名（控制台画布上可见）。
# 留空时由 core/agentarts.py 用多别名兜底尝试；填入后按此名精确投递。
AGENTARTS_INPUT_PARAM = os.getenv("AGENTARTS_INPUT_PARAM", "")

# ---------------------------------------------------------------------------
# 安全 / 拒识 / 仲裁阈值
# ---------------------------------------------------------------------------
# 任意输入注入扫描：归一化后命中任一向量即拦截
SECURITY_BLOCK_SEVERITY = "high"          # high 直接拒，medium 标记
REJECT_CONFIDENCE_THRESHOLD = 0.50        # Nexent/Tutor 综合置信度低于此值 -> 拒识转人工
OCR_LOW_CONFIDENCE = 0.60                 # 单字段 OCR 置信度低于此值 -> 低置信标记
OCR_REJECT_CONFIDENCE = 0.40             # 整体 OCR 置信度低于此值 -> 拒识

# ---------------------------------------------------------------------------
# 代价敏感分级（替代拍脑袋阈值）
# 财务场景中"漏放行"（该拒的没拒）的代价远高于"误拒"（该过的没过），
# 因此默认 C_FP > C_FN；C_CALL 是单次 LLM 调用的相对成本。
# ---------------------------------------------------------------------------
COST_FALSE_NEGATIVE = float(os.getenv("VT_COST_FN", "10.0"))   # 漏放行代价（放错一张票）
COST_FALSE_REJECT = float(os.getenv("VT_COST_FR", "2.5"))     # 误拒代价（多转一次人工：约 2.5 分钟人工复核）
COST_LLM_CALL = float(os.getenv("VT_COST_CALL", "0.35"))      # 单次 LLM 调用成本
COST_DECISION_MARGIN = float(os.getenv("VT_COST_MARGIN", "0.05"))  # 期望代价不确定带（窄带，避免退化为"总是升级"）
# 代价标定说明：C_FN 与 C_FR 的相对比例不是拍脑袋，而是由业务损失结构决定——
# 财务场景里"该拒的没拒"（漏放行）会造成实际损失与合规风险，"该过的没过"（误拒）
# 只增加人工成本。因此 C_FN > C_FR 是默认；但两者比值过大（如 10:1）会使
# 期望代价永远倾向升级 LLM，分类器退化为"总是升级"。因此引入
# ESCALATION_CAP：单次判定升级 LLM 的概率上限，超出则强制走确定性通道，
# 保证成本可控（这与"覆盖率低就升级"的硬阈值不同：它是期望代价的约束项）。
COST_ESCALATION_CAP = float(os.getenv("VT_COST_CAP", "0.35"))  # 漏放行概率上限

# ---------------------------------------------------------------------------
# 多智能体协商参数
# ---------------------------------------------------------------------------
MAX_DELIB_ROUNDS = 3                      # 最大协商轮次，避免死循环
CHALLENGE_QUORUM = 0.34                   # 超过该比例 agent 质疑 -> 进入复议
CONSENSUS_THRESHOLD = 0.60                # 投票共识阈值
AGENT_WEIGHTS = {                         # 各 agent 在最终仲裁中的权重（可学习）
    "gatekeeper": 1.0,
    "extractor": 1.2,
    "rulekeeper": 1.5,
    "nexent": 2.0,
    "tutor": 1.3,
    "auditor": 1.0,
    "challenger": 0.8,
}

# ---------------------------------------------------------------------------
# 并发 / 容灾
# ---------------------------------------------------------------------------
WORKER_POOL = int(os.getenv("WORKER_POOL", "8"))
PER_TENANT_RPM = int(os.getenv("PER_TENANT_RPM", "60"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "30"))
MAX_UPLOAD_BYTES = 20 * 1024 * 1024

# ---------------------------------------------------------------------------
# 审计 / TSA
# ---------------------------------------------------------------------------
TSA_ENABLED = os.getenv("TSA_ENABLED", "local")   # "local" 自签时间戳 | "rfc3161" 外部权威
TSA_URL = os.getenv("TSA_URL", "")
TSA_CERT = os.getenv("TSA_CERT", "")

# ---------------------------------------------------------------------------
# 鉴权网关
# ---------------------------------------------------------------------------
API_KEYS = {os.getenv("VT_API_KEY", "vt_demo_key_2026"): "tenant_demo"}
TOKEN_TTL = 3600

# 工具调用密钥：供华为云智果 AgentArts 的 HTTP 插件等"服务端到服务端"调用方使用。
# 通过请求头 X-VT-Tool-Key 传入；命中后可跳过 api_key→token 与 nonce 防重放流程。
# 与面向终端用户的 API Key 分开管理，便于单独轮换而不影响前端。
TOOL_KEY = os.getenv("VT_TOOL_KEY", "")
TOOL_PATHS = ("/api/v1/agent/tool", "/api/v1/agent/step", "/mcp")

# ---------------------------------------------------------------------------
# 三维记忆（core/memory.py）：长期画像 / 短期会话 / 群体学习
# ---------------------------------------------------------------------------
MEMORY_SHORT_TERM_N = int(os.getenv("MEMORY_SHORT_TERM_N", "20"))   # 每租户短期记忆条数
MEMORY_MIN_EVIDENCE = int(os.getenv("MEMORY_MIN_EVIDENCE", "3"))    # 出画像建议所需最小证据量
MEMORY_LAPLACE_ALPHA = float(os.getenv("MEMORY_LAPLACE_ALPHA", "1.0"))  # 拉普拉斯平滑系数
MEMORY_REPEAT_THRESHOLD = int(os.getenv("MEMORY_REPEAT_THRESHOLD", "3"))  # 近期反复出错阈值
MEMORY_GROUP_MIN_SUPPORT = int(os.getenv("MEMORY_GROUP_MIN_SUPPORT", "3"))  # 群体模式最小支持度
MEMORY_GROUP_MIN_TENANTS = int(os.getenv("MEMORY_GROUP_MIN_TENANTS", "2"))  # k-匿名：至少涉及租户数
MEMORY_GROUP_BOOST_MAX = float(os.getenv("MEMORY_GROUP_BOOST_MAX", "1.35"))  # 权重提升上限
MEMORY_GROUP_BOOST_MIN_CONF = float(os.getenv("MEMORY_GROUP_BOOST_MIN_CONF", "0.60"))
MEMORY_GROUP_BOOST_SUPPORT_REF = float(os.getenv("MEMORY_GROUP_BOOST_SUPPORT_REF", "20.0"))
MEMORY_DERIVE_MIN_CONF = float(os.getenv("MEMORY_DERIVE_MIN_CONF", "0.60"))  # 画像反推规则命中的置信门槛
MEMORY_RETENTION_DAYS = int(os.getenv("MEMORY_RETENTION_DAYS", "180"))  # 记忆保留期（天）

DATA_DIR = os.path.dirname(os.path.abspath(__file__)) + "/data"

# ---------------------------------------------------------------------------
# 科目表账套（core/coa_profile.py）：决定"这张凭证的科目在这家企业成不成立"
# ---------------------------------------------------------------------------
# 为什么必须可配置：企业会计准则与小企业会计准则的编码体系是结构性冲突的，
# 4001 在企业准则下是实收资本（权益/贷），在小企业准则下是生产成本（成本/借）；
# 5001 在企业准则下是生产成本，在小企业准则下是主营业务收入。同一串数字
# 方向与性质相反，按编码硬猜必然把收入记成成本。
# 切换账套：VT_COA_PROFILE=sme_general（或 cas_manufacturing 等，见 data/coa/）。
COA_DIR = os.getenv("VT_COA_DIR", DATA_DIR + "/coa")
COA_PROFILE = os.getenv("VT_COA_PROFILE", "cas_general")

# ---------------------------------------------------------------------------
# 成本账本（core/cost.py）：回答"这次判断花了多少钱、调了几次大模型、用的哪个模型"
# ---------------------------------------------------------------------------
# 单价单位：元 / 百万 token。默认值按 DeepSeek 公开价目的量级设定，
# 实际结算请用环境变量覆盖为自家账单价目（换模型时无需改代码）。
LLM_PRICE_IN = float(os.getenv("VT_LLM_PRICE_IN", "2.0"))     # 输入 token / 百万
LLM_PRICE_OUT = float(os.getenv("VT_LLM_PRICE_OUT", "8.0"))   # 输出 token / 百万
COST_LOG_PATH = os.getenv("VT_COST_LOG_PATH", DATA_DIR + "/cost_log.jsonl")
COST_LOG_MAX_LINES = int(os.getenv("VT_COST_LOG_MAX_LINES", "20000"))  # 读账本时的最大行数
# token 估算口径（拿不到真实 usage 时的兜底，仅用于成本量级参考，不是结算依据）：
#   中文约 1 字 ≈ 0.7 token；中英混排整体约 1.6 字符 / token。
COST_TOKEN_CHARS_PER_TOKEN = 1.6
COST_TOKEN_CJK_PER_CHAR = 0.7

# 解释生成的成本档位（v3.10.2，短板 3）：
#   full = 生成完整解释/深度复核（贵的那条路，单票可能高于纯大模型单次估算）
#   lean = 仍调模型，但把输出封顶（解释类 purpose 的 max_tokens 压到 120~320）
#   off  = 不生成解释、不做深度复核，判定退回确定性规则（模型调用 0 次、成本 0）
# 这是**产品取舍**，不做文案粉饰：贵就让它可关、可测，关掉后成本与能力一起降。
EXPLAIN_DEPTH = os.getenv("VT_EXPLAIN_DEPTH", "full")

# ---------------------------------------------------------------------------
# 科目推荐决策树（core/subject_tree.py）
# ---------------------------------------------------------------------------
SUBJECT_TOP_N = int(os.getenv("VT_SUBJECT_TOP_N", "3"))          # 输出 Top-N 科目
SUBJECT_LLM_MODE = os.getenv("VT_SUBJECT_LLM_MODE", "auto")      # auto | always | off
SUBJECT_LLM_CONF_THRESHOLD = float(os.getenv("VT_SUBJECT_LLM_CONF_THRESHOLD", "0.62"))

# ---- VT_SEC_V371: v3.7.1 安全参数（可由凭据文件覆盖）----
DEMO_TOKEN_TTL = int(os.getenv("VT_DEMO_TOKEN_TTL", "3600"))
# 【v3.11.10 工程化】demo 令牌持久化路径：重启后自动复用未过期令牌，避免轮换
DEMO_TOKEN_STATE_PATH = os.path.join(DATA_DIR, "demo_token_state.json")
TS_WINDOW_SEC = int(os.getenv("VT_TS_WINDOW_SEC", "300"))
RATE_LIMIT_PER_MIN = int(os.getenv("VT_RATE_PER_MIN", "180"))
RATE_AUTH_PER_MIN = int(os.getenv("VT_RATE_AUTH_PER_MIN", "12"))
RATE_EVAL_PER_MIN = int(os.getenv("VT_RATE_EVAL_PER_MIN", "5"))
ERP_WEBHOOK_SECRET = os.getenv("VT_ERP_WEBHOOK_SECRET", "")

# 【v3.11.6】产品版本号单一来源（判据 D：同一数字不许有两种含义）。
# 此前三处各说各话：PRODUCT_VERSION="3.7.2"（太旧）、
# /api/v1/system/status 里硬编码 "3.0.0"、MCP serverInfo "3.0.0"。
# 对外可见的版本只能有一个来源，否则"看到 3.0.0、报的是 3.11.x"永远对不上。
PRODUCT_VERSION = "3.11.8"

# ---------------------------------------------------------------------------
# 【v3.11.7】思考模式关闭（成本与延迟双降，质量经 40 题 A/B 实测不变）。
# 实测现场数字（2026-11-16，MaaS deepseek-v4.1-flash，40 题触发 LLM 的 22 题）：
#   baseline        平均输出 885 tok、耗时 5141ms、单次 ≈0.007518 元
#   thinking=false  平均输出  32 tok、耗时  837ms、单次 ≈0.000694 元（-90.8%）
#   质量三项指标完全一致：JSON 可解析率 100%、白名单内 62%、Top-1 与决策树一致 100%。
# 原因：subject_guess 是"分类 + 短 JSON"，不需要推理链；reasoning token 是纯成本。
# 名单制（默认只关 subject_guess / health_probe）：教学解释（tutor_deep_review）
# 是能力型调用，保持思考模式不动 —— 省钱不省能力，也不偷偷省。
# 兼容性兜底：上游不认 chat_template_kwargs 字段时自动去掉参数重试一次（见 llm/client.py），
# 正常路径零额外成本。
# ---------------------------------------------------------------------------
LLM_NO_THINK = os.getenv("VT_LLM_NO_THINK", "1") in ("1", "true", "yes", "on")
LLM_NO_THINK_PURPOSES = tuple(
    p.strip() for p in os.getenv(
        "VT_LLM_NO_THINK_PURPOSES", "subject_guess,health_probe").split(",")
    if p.strip())
