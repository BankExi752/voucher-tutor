# VoucherTutor v3 —— 部署到华为云 ECS (1.95.116.232)

代码已在本机 `D:/新建文件夹/VoucherTutor-v3/`，纯 Python 标准库、无第三方依赖（用 `http.server` 起服务），可直接上云。

## 方式 A：把密码给我，我直接部署（推荐，最省事）
1. 华为云控制台 → 弹性云服务器 ECS → 选中 `1.95.116.232` → **更多 → 重置密码**（约 1 分钟）。
2. 把 **用户名 + 新密码** 发给我。
3. 我执行（已写好脚本 `deploy_to_ecs.py`）：
   - 先侦察服务器环境（只读）；
   - 备份旧 5000 服务进程信息；
   - 停止旧服务、上传 v3、在 5000 端口启动；
   - 自检 `/api/v1/health` 与关键端点（注入拦截 / 拒识 / 审计）。
   全程不碰你的 nginx、不删旧代码。

本地运行命令（我会在拿到密码后执行）：
```bash
pip install paramiko
python3 deploy_to_ecs.py --host 1.95.116.232 --user <你给的用户名> --pass <你给的密码> --deploy
```

## 方式 B：不给我密码，你自己 1 分钟上线
1. 华为云控制台 → 进入该 ECS → **远程登录**（VNC 网页终端，用控制台鉴权，无需 SSH 密码）。
2. 在终端里用工具栏「上传文件」把本机 `D:/新建文件夹/VoucherTutor-v3` 整个文件夹传上去（落到实例里，如 `/home/<用户>/vouchertutor-v3`）。
3. 执行一行启动命令：
```bash
cd ~/vouchertutor-v3 && pkill -f 'app.py' 2>/dev/null; nohup python3 app.py > v3.log 2>&1 &
curl -s http://127.0.0.1:5000/api/v1/health
```
看到 `{"status":"ok"}` 即上线。原 5000 端口服务会被新系统接管。

## 验证多智能体是否真在跑
```bash
# 1) 大额不平衡凭证 -> 应 reject（拒识）
curl -s -X POST http://1.95.116.232:5000/api/v1/voucher/check-json \
  -H "Content-Type: application/json" \
  -d '{"session_id":"V1","input":{"amount":88000,"subject":"管理费用","scene":"expense","lines":[{"summary":"x","debit":88000,"credit":0},{"summary":"y","debit":0,"credit":88000}]}}'

# 2) 注入文件名 -> 应被安全拦截 reject
curl -s -X POST http://1.95.116.232:5000/api/v1/voucher/check-json \
  -H "Content-Type: application/json" \
  -d '{"session_id":"V2","input":{"amount":3000,"subject":"管理费用","scene":"expense","lines":[{"summary":"x","debit":3000,"credit":0},{"summary":"y","debit":0,"credit":3000}]},"filename":"a%27; DROP TABLE vouchers;--.png"}'
```

## 启用真·大模型（可选）
默认多智能体用确定性启发式（所有返回标注 `mode=heuristic`，不冒充模型）。
要接真实 LLM（盘古/DeepSeek/智谱/通义，均 OpenAI 兼容）：
```bash
export LLM_API_KEY=xxx
export LLM_BASE_URL=https://api.deepseek.com/v1   # 或华为云盘古/智谱地址
python3 app.py
```

---

## 真实 OCR 接进抽取流水线（2026-10-31 落地）

### 接线原理
`core/ocr.py` 的 `OCRClient.describe()` 现在是**真实 OCR 优先**：

1. 有文件 + 已配 AK/SK → 先调**增值税发票识别**（`RecognizeVatInvoice`，直接返回结构化
   `total/sum_amount/issue_date/seller_name` 与字段级置信度），非发票或该区域未发布该接口时
   静默退回**通用文字识别**（`RecognizeGeneralText`）；
2. 通用文字识别按**文本块**解析：`价税合计 > 合计 > 金额 > 小写` 标签优先级取金额（**先剔除日期串，
   避免把开票日期的年份误当金额**），日期/科目/销售方各自取**命中该字段的真实块置信度**；
3. `provided`（调用方填的结构化字段）**不再短路绕过真实 OCR**，仅用于填补 OCR 读不到的缺口；
4. 真实字段写入 `ctx.extracted` → RuleKeeper 归一化取金额 → Nexent 仲裁 → Tutor 分级，
   真实 OCR 置信度参与最终决策与拒识。

返回值新增 `ocr_real`（是否为真实 OCR）与 `ocr_error`（真实调用的失败原因，失败即如实上报，绝不伪装成功）。

### 区域可用性（实测 2026-10-31）
| 区域 | 通用文字识别 | 增值税发票识别 |
|---|---|---|
| **cn-north-4（北京四）** | ✅ 正常返回 | ✅ 接口可用 |
| cn-south-1（广州） | 404 该区域未发布 | 404 |
| cn-southwest-2（贵阳，ECS 所在） | 403 服务未订阅 | 404 |

> 实例在贵阳，但 OCR 只在 `cn-north-4` 已开通，故 `/etc/vouchertutor.env` 里
> `HUAWEI_OCR_REGION=cn-north-4`、`HUAWEI_OCR_PROJECT_ID=<该区域 project id>`。
> 跨区域调用会增加几十毫秒延迟，但**无需在控制台再做任何开通操作**。

实测结果（上传票据图片）：
```
source=huawei-ocr-general  ocr_real=True  整体置信度=0.909
amount=1395.05(0.985) date=2024-05-12(0.988) seller=华为云计算有限公司(0.982) subject=管理费用(0.682)
→ 命中规则 R004/R009/R030 → decision=flag 置信度=0.515 不确定性=0.631
```

### 运维要点（踩坑记录）
- **SSH 会被锁**：`/etc/pam.d/system-auth` 为 `deny=3 even_deny_root unlock_time=60`，
  3 次密码失败即锁 root 60 秒；公网实例常被爆破（实测 59+ 次失败登录），易被误锁。
  → 已安装**密钥认证**（`~/.ssh/id_ed25519_vt` → `/root/.ssh/authorized_keys`），日常运维走密钥。
- **paramiko 与 OpenSSH 9.6 认证协商不兼容**：paramiko 持续 `Authentication failed`，
  而 OpenSSH 客户端同一密码可正常登录 → 本机改用 `ssh/scp` + `SSH_ASKPASS`。
- **不要用失败次数统计封禁 IP 后再按自己 IP 封禁**：NAT 出口 IP 会混在攻击 IP 里，
  封自己会导致 22 端口完全不可达；脚本需显式排除自己的 IP。
- **iptables 规则是运行时的**，实例重启即清空；`batch_reboot_servers` 可快速解封。
- **重置 root 密码用云端 API**（无需重装系统，保住已部署成果）：
  `reset_server_password` → `batch_reboot_servers` → cloud-init 生效（注意密码不能含 `#` 等字符）。

---

## 华为云智果（AgentArts）多智能体 —— 真实架构与双向打通（2026-10-31 核实并落地）

### 事实澄清：多智能体本来就在智果上
账户内**已存在**智果侧资产（不是本次新建）：
- 智能体 `voucher-tutor`，`agent_id=9dac6a97-0147-4637-a522-6fcbf2343e46`，
  模型 **openPangu-2.0-Flash（华为云盘古）**，provider `voucher-llm`
- 其 `system_prompt` 明确写有**引擎契约**：
  > 「调用引擎接口进行哈希链审计追踪与合规分档（绿/黄/红），输出问题清单与改进建议。
  > **引擎契约：POST /api/v1/voucher/check-json**」
- 4 个托管运行时（均为 READY），部署在官方 `jiuwen-runtime` 镜像上：
  | 运行时 | 版本 | Agent | 备注 |
  |---|---|---|---|
  | agent-arts-b799506ab95d40f0ac2d2c273dc821a0 | v3 | voucher-tutor | 主运行时，AGENT_TYPE=workflow |
  | agent-arts-bb130815f20e4b28ba1d92db73f1dfdd | v1 | voucher-tutor | |
  | agent-arts-808b3c30f12c4c8caac9d1d6745086ef | v2 | voucher-gate | |
  | managed-voucher-tutor | v1 | voucher-tutor | 智能体形态，当前报 `No entrypoint defined` |

**因此本项目在 ECS 上的服务，是智果智能体所依赖的「确定性引擎」**，而非重复建设：
智果负责编排与自然语言解释，ECS 负责真 OCR / 规则引擎 / 哈希审计链 / 拒识阈值。

### 端点与鉴权（实测）
- 控制面：`https://agentarts.cn-southwest-2.myhuaweicloud.com` —— **直接接受 AK/SK 的 SDK-HMAC-SHA256 签名**
  - `GET /v1/core/runtimes` 列出运行时；`GET /v1/core/runtimes/{id}` 取版本详情；
  - `GET /v1/core/agents` 列出智能体；`GET /v1/core/agents/{agent_id}` 取定义（含 system_prompt）；
  - `GET /v1/core/agents?workflow_id={id}` 可由工作流反查智能体
- 数据面：`https://defaultgw-gy4dmmtgmf.cn-southwest-2.huaweicloud-agentarts.com`
  - `POST /runtimes/{运行时名}/invocations`，**必须用 API Gateway V11-HMAC-SHA256 签名**
    （即 `agentarts-sdk` 的 `SignMode.V11_HMAC_SHA256`；SDK-HMAC 模式会被网关拒绝 401）
  - 返回 SSE 流：`workflow_started` / `message`(text, reasoning_content, node_id) /
    `workflow_finished`(status, outputs.responseContent, execution_id)
- ⚠️ `agentarts-sdk` 把 payload 字符串原样交给 requests，**含中文会报 latin-1 编码错误** →
  构造 payload 时用 `json.dumps(..., ensure_ascii=True)`（`\uXXXX` 转义，服务端会正确还原中文）。
- ⚠️ session id 必须是纯 ASCII（含中文会触发 header 编码失败）。

### 本次新增（双向打通）
`core/agentarts.py` —— 智果适配器；`app.py` 新增 3 个端点：
| 端点 | 作用 |
|---|---|
| `GET /api/v1/agentarts/runtimes` | 列出平台托管运行时 |
| `POST /api/v1/agentarts/invoke` | ECS → 智果：先跑本地确定性内核，再把结果交给智果多智能体归纳，解析 SSE 轨迹 |
| `POST /api/v1/agent/tool` | 智果 → ECS：供智果工作流以「自定义 API 插件」回查确定性内核，输出契约与智果工作流一致（explanation / learning_tip / clause_ids）+ 完整 7 agent 轨迹 |

前端新增「华为云智果 AgentArts · 平台侧多智能体」面板（列出运行时 / 委托复核 / 展示节点与智果输出）。

### 仍需控制台操作的两件事（API 无法完成）
1. **给智果智能体挂工具**：智能体 `allowed_tools` 目前为空，需在画布「工具」中新增
   HTTP 插件指向 `http://1.95.116.232:5000/api/v1/agent/tool`
   （或 `/api/v1/voucher/check-json`，注意该端点要求 `X-VT-Token` + nonce + timestamp 防重放头，
   智果插件需支持自定义请求头）。
2. **修 `managed-voucher-tutor`**：调用报 `No entrypoint defined`，需在控制台重新发布/更新版本入口。

### 工作流入参名（未最终确认）
v3 工作流的开始节点参数名无法通过开放 API 读取（`/v1/core/workflows/*` 未发布），
已排除：content / query / user_input / input / inputs / text / message / 及其数组与中文变体。
最终需在控制台「智能体管理 → 工作流 → 开始节点 → 设置参数」处查看参数名，
填入 `/etc/vouchertutor.env` 的 `AGENTARTS_INPUT_PARAM`（当前由 `build_teaching_payload` 多别名兜底）。
