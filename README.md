# VoucherTutor v3 · 财务凭证多智能体智能复核系统

> ## ⚠️ 版本口径说明（2026-12-02｜v3.8.0）
>
> **对外口径以参赛材料《对外数字口径表-唯一权威.md》为准**：规则 **82 条**（启用 80 + 停用 2）/ 准则 **85 条** / 语义常识 **27 条** / 评测集 **240 主集 + 260 抗回归**，权威口径 **acc 0.992（238/240）/ macro-F1 0.992 / FPR 0.017 / FNR 0.000**，四基线 **macro-F1 0.783 / 0.725 / 0.903 / 0.992 ｜ accuracy 0.738 / 0.633 / 0.908 / 0.992**。标注：**60 条分层子集完成双人工独立盲标**（人工 A × 人工 D，Cohen's Kappa = 0.6020，一致 44/60）；其余 180 条由 AI 辅助标注 + 队员侯静雯人工审阅覆盖（240 条全量，Kappa 0.6291）。
>
> 本 README 中 **§5「20 条标注集 / 0.859 / 0.85」为 v3 早期小样本历史数据**，**§3 中「21 条可进化规则」为早期规则库数量**，**§7 中「accuracy 100% / F1 1.000」为规则内回归集口径（仅证无回归，非泛化指标）**——以上均为开发期历史记录，**不得作为对外指标引用**。
>
> 复现与核验请以 `data/eval_report.json`、`data/kappa_ai_pair.json` 与《参赛材料汇编》第七章为准。



> 第十一届华为 ICT 大赛创新赛 · 赛题二（基于华为云 AgentArts 智能体开发平台的 Agent 设计和应用）
> 全队躺赢预备队 · 西南财经大学天府学院
> 线上常驻：https://1.95.116.232/ （一键演示：/demo/） ｜ 开发历程见 [docs/开发时间线.md](docs/开发时间线.md)
>
> **访问提示（自签证书）**：Demo 用自签证书，浏览器首次打开会提示"您的连接不是私密连接"，
> 点 **高级 → 继续前往 1.95.116.232（不安全）** 即可。证书选项已评估过：本机只有公网 IP，
> Let's Encrypt 不为纯 IP 签发证书，签发需要独立域名，故暂未替换；此为已知限制，非安全隐患隐瞒。

## 0. 项目是什么，解决谁的问题

中小企业与高校财务场景中，凭证复核长期依赖人工：规则多而散、新人易错、录入摘要与票面「两张皮」、审计留痕困难；而「整票交给大模型」又面临幻觉、不可审计、单张成本高三重落地障碍。

VoucherTutor 把一张凭证的复核拆成七角色协作：

```
Gatekeeper 安全门 → Extractor 要素抽取 → RuleKeeper 规则校验 → Tutor 科目讲解
        → Challenger 对抗质疑 / Auditor 一致性审计 → Nexent 加权仲裁
```

- **规则算底线**：常见票由确定性规则 0 token 判定，成本 ¥0、结论可审计；
- **模型讲人话**：规则覆盖不到的边界票才升级真实大模型（华为云 ModelArts MaaS）；
- **人工终负责**：票面与录入冲突（P1.5 层）强制转人工，系统不静默采信、不越权入账。

7 个智能体均已在华为云 AgentArts（智果）平台注册并可核验（Agent ID 见《证据链文档》），
编排走平台工作流；本仓库为引擎侧实现与评测工具链。

**关于模型通道（透明声明）**：每个智能体在配置 `LLM_API_KEY` 时调用真实大模型
（OpenAI 兼容协议，华为云盘古 / DeepSeek 等均可）；未配置时回退确定性启发式，
所有返回均标注 `mode=real / heuristic`，不冒充模型。

```bash
# 启用真·LLM 多智能体（三选一即可，需 OpenAI 兼容端点）
export LLM_API_KEY=sk-xxxx
export LLM_BASE_URL=https://api.modelarts-maas.com/openai/v1   # 华为云 MaaS
export LLM_MODEL=deepseek-v4.1-flash-1017
python3 app.py
```

## 1. 真多智能体架构（修复「串行流水线不是多智能体」）

```
Gatekeeper → Extractor → RuleKeeper → Nexent → Tutor → Auditor   (不是单向管道)
     ↑___________ 质疑 / 询问(反馈回路) / 反驳 / 投票 ___________↓

协商协议：PROPOSE → CHALLENGE / QUERY(回写上下文) → REBUTTAL → VOTE → 共识 or 拒识
```

- **7 个角色 Agent**：安全门禁、票据抽取、规则引擎、决策仲裁(Nexent)、教练(Tutor)、审计、质疑者(Challenger)
- **反馈回路（评委原话的示例）**：RuleKeeper 命中「借贷不平」→ 可 `QUERY` Extractor 重查 OCR →  
  Extractor 回写上下文置信度 → 重新协商（不是做完丢给下一环）
- **加权投票 + 共识阈值**：`config.AGENT_WEIGHTS` 可调，多智能体共同担责
- **拒识（「我不知道」）**：共识置信度 < `REJECT_CONFIDENCE_THRESHOLD` / 审计不一致 / 安全拦截 → 明确 `decision=reject` 转人工

## 2. 九大硬伤 → 闭环对照

| # | 硬伤             | v3 做法                                                                                                                               | 状态                             |
| - | -------------- | ----------------------------------------------------------------------------------------------------------------------------------- | ------------------------------ |
| 一 | Gatekeeper 伪安全 | `core/security.py`：Unicode NFKC + HTML实体 + **递归 Base64/URL 解码** + 注释剥离，再扫 SQLi/CMDi/XSS/路径遍历/polyglot；**任意输入**真拦截（实测注入文件名 → reject） | ✅                              |
| 二 | Extractor 假自主  | `core/ocr.py`：**真实华为云 OCR 优先**（增值税发票识别 → 通用文字识别兜底），识别结果直接作为抽取流水线输入源驱动多智能体协商；**逐字段真实置信度**（取命中该字段的文本块置信度）+ 整体置信度 + 阈值管理 + 拒识          | ✅(已接通 `cn-north-4`，实测真实识别驱动决策) |
| 三 | RuleKeeper 硬编码 | `core/rules.py`：JSON 规则、**热加载/版本(生效时间范围)/冲突检测**、受限 AST 安全求值；已含 21 条可进化规则                                                            | ✅                              |
| 四 | Nexent 加权投票    | `core/nexent.py`：候选分布**熵→不确定性量化**；block 级规则强制拒识；输出每候选置信度                                                                            | ✅                              |
| 五 | Tutor 拍脑袋阈值    | 分级调用 + **代价敏感阈值** + 拒识出口；覆盖率<阈值升级 LLM                                                                                               | ✅                              |
| 六 | Auditor 哈希链不够  | `core/audit.py`：SHA256 链式(前指针) + **TSA 时间戳(可配 RFC3161 外部权威)** + 导出审计包(JSON+签名)                                                      | ✅(local 自签可验证)                 |
| 七 | 无容灾/并发         | `core/queue.py`：线程池 + 每租户滑动窗口限流 + 单请求超时 + 降级兜底                                                                                      | ✅                              |
| 八 | 评测只为证明便宜       | `core/eval.py`：**规则-only / LLM-only / 混合 三策略对比** + macro-P/R/F1、误报率、漏报率（实测见 §3）                                                     | ✅                              |
| 九 | 记忆是 CRUD       | `core/learning.py`：纠错→**权重衰减 + 候选规则草案**真闭环；记忆驱动后续判断                                                                                 | ✅                              |

## 3. 六大深层问题 → 闭环对照

| 层面 | 问题        | v3 状态                                                                  |
| -- | --------- | ---------------------------------------------------------------------- |
| 架构 | 流水线不是多智能体 | ✅ 见 §1（真协商 + 反馈回路 + 拒识）                                                |
| 数据 | 无持续学习     | ✅ `learning.correct` → 错误率随纠错下降（实测 0.60→0.48）+ 规则草案                    |
| 边界 | 不知自己不知    | ✅ 三层拒识：OCR 低置信 / Nexent 低置信 / 审计不一致 均转人工                               |
| 生态 | 孤岛系统      | ✅ `webhooks.py`：Webhook **推送**(非仅拉取) + 金蝶/ SAP 适配器 + 审批链(会计→主管→总监)事件回调 |
| 信任 | 仅结果可解释    | ✅ `provenance/explain` 输出仲裁公式与用户历史加权；讨论轨迹全程留痕                          |
| 壁垒 | 易复制       | ⚠️ 持续学习数据 + 评测集 + 真多智能体协商是主要护城河；成本优势已让位于质量优势                           |

## 4. 运行

```bash
cd VoucherTutor-v3
python3 app.py            # 默认 0.0.0.0:5000，stdlib 无第三方依赖
# 浏览器打开 http://<host>:5000  → 前端 SPA
```

API（均带鉴权网关：POST 需 `X-VT-Token` + `X-VT-Nonce` + `X-VT-Timestamp`，防重放）：  
`auth/token`、`voucher/check-json`、`voucher/upload`、`security/risk`、`agents/debate`、  
`agents/roles`、`rules/add`、`learning/{correct,effect,warnings}`、`erp/export`、  
`approval/{list,advance}`、`provenance/explain`、`audit/{trail,verify}`、`eval/run`、`ocr/describe`、  
`webhook/{register,dispatch}`、`cost/summary`、`charts`、`health`。

## 5. 评测实测（20 条标注集，三策略对比）

> ⚠️ **本节是 v3 早期 20 条小样本的历史记录，不得作为对外指标引用。**
> 当前口径见文件顶部版本说明与《对外数字口径表-唯一权威.md》。


| 策略           | macro-F1  | 准确率      | 误报率   | 漏报率   |
| ------------ | --------- | -------- | ----- | ----- |
| 规则-only      | 0.859     | 0.85     | 0.167 | 0.077 |
| **LLM-only** | **0.731** | **0.70** | 0.167 | 0.182 |
| 混合(本系统)      | 0.859     | 0.85     | 0.167 | 0.077 |

结论：纯 LLM 因漏掉硬性 block 规则而明显更差；规则核心 + 多智能体仲裁最强。  
（配真实 LLM 后，LLM agent 在边缘 case 提供补充 reasoning，混合策略可进一步拉开差距。）

## 6. 已知边界（不隐瞒）

- OCR 真实准确率数字需接华为云 OCR 后补真实标注测试；当前 heuristic 抽取仅用于链路演示。
- TSA 默认 local 自签（可验证不可伪造），法律级证据请配置 `TSA_URL`(RFC3161)。
- 多智能体「智能」在 heuristic 模式下为确定性推理；**真 LLM 多智能体需提供 `LLM_API_KEY`**。

---

## 🏆 第十一届华为 ICT 大赛 · 创新赛 · 赛题二（基于华为云 AgentArts 智能体开发平台）

- **评委向 Demo 页**：`http://1.95.116.232/demo`（一键演示 / 真 OCR 面板 / 7 角色协商时间线 /  
  注入拦截 / 拒识 / 审计链 / 三策略评测 / 智果联通 / 架构图）
- **研发控制台**：`http://1.95.116.232/`
- **备用入口（绕过证书提示）**：先用浏览器访问 `https://1.95.116.232/app`，Basic Auth 账号 `judge` / 密码见提交包说明；若浏览器拦住证书页，可用 `curl -k` 直连接口验证，例如 `curl -k https://1.95.116.232/api/v1/health`
- **参赛材料包**：`参赛材料/`（本仓库内）  
  （`设计方案.pdf` **27 页 A4** —— 场景/架构/编排/知识库/协作/评估/设计修正/反例与留出集/幻觉口径/  
  证据等级/真实业务验证/技术纵深与压测/部署/商业化/风险/**评委问答速查**/**数字口径对照与现场预案**/团队 + 附录复现命令；  
  `资料清单与提交指引.md` —— 赛题逐条自检、提交清单、五幕视频分镜、评委问答速查、倒计时）
- **平台归属**：智能体 `voucher-tutor`（盘古 openPangu-2.0-Flash）构建与托管运行时部署在  
  **华为云智果 AgentArts（cn-southwest-2）**；本服务是智果智能体 `system_prompt` 中声明的  
  「引擎契约 `POST /api/v1/voucher/check-json`」的确定性实现。
- **大模型通道可切换（双口径，2026-11-28 线上实证）**：AgentArts 侧仲裁智能体配置 **openPangu-2.0-Flash**；引擎侧边界票 LLM 通道实测 **deepseek-v4.1-flash-1017**（华为云 ModelArts MaaS，OpenAI 兼容协议，`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 可插拔切换）。判定内核 0 token、模型仅做讲解/候选，切换供应商判定不变（240 题评测模型净判定贡献 −3）。真实通道与降级通道在页面上分别标注，不会把模拟说成真实调用。

> **模型名注意**：MaaS 的模型 ID 带日期后缀（如 `deepseek-v4.1-flash-1017`）。若健康检查报 `ModelArts.81009` 或 `llm_probe` 404，多半是该 ID 已下线——用 `curl $LLM_BASE_URL/models -H "Authorization: Bearer $LLM_API_KEY"` 查当前可用的版本号，改 `LLM_MODEL` 后重启即可。
- **双向打通**：`/api/v1/agentarts/invoke`（ECS → 智果，实测 270+ SSE 事件）、  
  `/api/v1/agent/step` + `/api/v1/agent/tool`（智果 → ECS，服务端工具密钥通道 `X-VT-Tool-Key`）
- **赛程**：报名截止 2026-11-30 → 初赛 2026-12 → 中国总决赛 2027-03 → 全球总决赛 2027-05

---

## 7. 验证与复现工具（赛题"可复现"要求的落点）

所有关键数字都由脚本产出，随作品开源，评委 clone 后几分钟可重跑：

| 命令                                                                                       | 作用                                             | 产出                                               |
| ---------------------------------------------------------------------------------------- | ---------------------------------------------- | ------------------------------------------------ |
| `python3 -c "from core import evalreport; print(evalreport.run(force=True)['overall'])"` | 主评测集 240 条全量                                   | `data/eval_report.json`                          |
| `python3 tools/_llm_ab_eval.py`                                                          | **LLM 通道 A/B**（确定性 vs 真实 DeepSeek，逐条对照 + 幻觉统计） | `data/llm_ab_report.json`                        |
| `python3 tools/_llm_subject_ab.py`                                                       | 科目建议 A/B（金标准 36 条）                             | `data/llm_subject_ab_report.json`                |
| `python3 tools/_llm_subject_ab.py --probe`                                               | 规则盲区探针（8 条）—— 发现并修复大模型退化                       | `data/llm_probe_report.json`                     |
| `python3 tools/expand_eval.py --target 260`                                              | 评测集扩容 240 → 500（双通道校验变体）                       | `data/eval_expanded.json`                        |
| `python3 tools/annotation_kappa.py template` / `kappa --a ... --b ...`                   | 双人标注表生成 / Cohen's Kappa 与分歧清单                  | `data/annotation_*.csv`、`data/kappa_report.json` |
| `python3 tools/annotation_kappa.py kappa --a data/annotation_A.csv --b data/annotation_C_ai_independent.csv` | **AI 辅助标注者 C 的一致性**（240 条，「AI 辅助 + 人工审阅」口径）        | `data/annotation_C_ai_independent.csv`（Kappa 0.6291）        |
| `python3 tools/_kappa_demo_llm.py`                                                       | 机器第二标注实测（工程审计记录，大模型扮演独立第二标注者）         | `data/kappa_report_llm.json`（Kappa 0.343，非人工他证）        |
| `python3 tools/_holdout_eval.py`                                                         | 留出集 100 条 + 极限形态反例集 25 条                       | `data/holdout_report.json`                       |
| `python3 tools/_llm_hallucination.py`                                                    | 幻觉四分类（H1–H4）+ 置信度校准                            | `data/llm_hallucination_report.json`             |
| `python3 tools/_stress_test.py`                                                          | 并发压测（1/5/10/20/40）                             | `data/stress_report.json`                        |
| `python3 tools/_check_consistency.py`                                                    | **口径一致性自检**：方案引用的每个数字与报告数据逐项比对                 | 控制台报告                                            |
| `python3 tools/_agentarts_workflow_trace.py --base-url <URL> --tool-key <KEY>` | **平台工作流四节点逐节点追踪**（原生化阶段①证据）            | `data/agentarts_workflow_trace.json`             |
| `python3 tools/_h4_audit.py --n 20`                                | **H4 表述幻觉抽检**（机器初检 + 生成 2 人判定表）                | `data/h4_audit_report.json`、`h4_audit_table.csv`|
| `python3 tools/_multi_model_ab.py --models deepseek,doubao,pangu_maas` | **多模型同口径 A/B**（各通道独立子进程隔离配置）              | `data/multi_model_ab_report.json`                |
| `python3 tools/_check_accounting.py`                                                     | 会计视角专项（科目/分录口径）                                | 控制台                                              |
| `python3 tools/demo_showcase.py`                                                         | 五幕演示（好票/坏票/舞弊票/冲突票/攻击票）                        | `data/demo_run_record.json`                      |

### 当前实测结论（2026-11，口径对齐《材料汇编》第七章 / `data/eval_report.json`）

| 指标                   | 结果                                                                                    |
| -------------------- | ------------------------------------------------------------------------------------- |
| 主评测集（240 条，**权威口径**＝生产链路 `_prod_hybrid` + P3 兜底） | accuracy **0.992（238/240）** / macro-F1 **0.992** / FPR **0.017** / FNR **0.000**；失配 2 条（E42 兜底主动改 flag、E153 标注口径分歧）。判定内核 0 token 是确定性函数，`tools/recompute_report_with_fallback.py` 可原样复算 |
| 四基线消融（同一评测集；macro-F1 ｜ accuracy，2026-12-02 重跑） | 纯规则 rule_only **0.783 ｜ 0.738**；纯大模型 llm_only **0.725 ｜ 0.633**；简单混合 hybrid **0.903 ｜ 0.908**；本方案 prod_hybrid **0.992 ｜ 0.992** |
| 真实模型净判定贡献（如实披露） | 240 题逐条比对：一致 237、模型**修正 0 条**、**净改错 3 条**（E125/E153/E154）。模型带来的是成本与语义覆盖，**不是准确率提升**。**补充（`tools/annotation_kappa.py tri`）**：这 3 条落在 60 条三方重叠子集内，其中 E153/E154 的表态是 A 单方严于人工独立标注 D 与 AI 辅助标注 C（二者均判 accept）—— 所以更准确的说法是「模型沿用了 A 的严口径，3 条里 2 条属口径差异、1 条（E125）确为误判」，不是「模型改错了 3 条」 |
| 扩展评测集                | 500 条（240 主集 + 260 条机器变体，变体不计入对外指标）                                           |
| LLM 通道 A/B（240 条）    | 真实调用 168 次 / 56 张票；单张 ¥0.000561；均 591ms / 峰 3337ms                       |
| **幻觉（LLM 引入的新错误）**   | **0 条**（决策翻转 0 条）                                                                     |
| 科目建议                 | 金标准 36 条双通道均 36/36；盲区探针修正后 5/8（不劣于决策树）                                                |
| 安全                   | 注入 20/20 拦截；拦截后 **0 次模型调用**（短路生效）                                                     |
| 覆盖矩阵                 | 20 科目入矩阵，15 个有专属规则，其余由通用规则 + **27** 条语义常识兜底 |
| 留出集（未调参，不同扰动族，2026-12-02 重跑） | 准确率 **95.0%（95/100）**，5 条失败全部为"更保守"方向（accept→flag），**误放行 0 条** |
| 极限形态反例集（2026-12-02 重跑） | 25 条畸形票，80% 被转人工或拒识；**误放行 4 条**（X06、X13 为真漏检；X02、X18 依赖凭证要件/核算维度，主集同样缺）。旧稿写「2 条」，是数字过期，已在权威表标注 |
| 幻觉四分类                | H1 判定幻觉 0/240、H2 科目幻觉 3/44、**H3 自信幻觉 0/19**；校准差全负 → 模型偏保守                             |
| 标注一致性（四套，身份如实）        | **人工 A × 人工 D：Kappa 0.6020**（60 条分层子集双人工独立盲标，一致 44/60）——**唯一可作为人工一致性的证据**；A × AI 辅助第二标注者 C：0.6291（240 条，「AI 辅助 + 人工审阅」口径，非人工一致性）；A × 机器 B：0.4988 / 0.3431，仅工程审计 |
| 三方一致性（分歧归因，`data/kappa_triple_report.json`） | 60 条重叠子集上：A×D 0.6020 / A×C 0.6479 / **D×C 0.7465**（两个独立来源彼此更接近）；三方完全一致 42/60、至少两方一致 56/60。分歧归因：**A 单方异议 12 条，全部比另两方更严**（9 条 reject、3 条 flag，另两方一致更宽），三方全不同仅 4 条 —— 说明分歧是「A 取严口径」而非随机噪声。**C 是 AI，此表只做归因，不当人工一致性** |
| 准则引用逐字校验（`core/citation_gate.py`） | 召回的每条准则必须用**自身原文**逐字核验通过才会进入讲解：编号必须真实存在于知识库、正文必须能在 `content` 里逐字找到、任一不过整句删除而不是保留模糊表述。85 条知识全部自校验通过；**本轮同时修掉一处真实缺陷**——`CAS-GEN-001` 被「费用场景标记」与「职工餐费标准」两条共用，按编号直连会引用错内容，已为后者分配 `CAS-GEN-002` |
| 真实票据盲测（2026-11-28 起，共 171 张） | 第 1 批 60 笔：0 崩溃 / 0 超时。**第 2 批 111 张双人盲标**：会计 A×B Kappa 0.2420（轻微一致），56 条分歧交第三方定标，A×C 0.9702 / B×C −0.4653。**真值完整**（55 张 A/B 一致取 A + 56 张取 C），能配对发票 PDF 的 **42 张**：准确率 **47.6%–50.0%**（完整票面 / 脱敏样例），**误放行 2.6%–5.1%**——21 条失配里 19 条是 reject→flag，方向全对。仅看 13 张 A/B 分歧票是 21.4%→61.5%–69.2%。数字由 `tools/gen_real_invoice_facts.py` 生成，不手抄 |
| 真实 OCR 闭环            | 电子琴发票 1099：识别全字段 → 因未填科目判 flag → 建议固定资产 0.465 → 分录借 1099/贷 1099                       |
| 智果编排实证               | `/api/v1/agentarts/invoke` 3 次 succeeded，4 节点 / 7 事件 / 可溯 execution_id                |
| 平台工作流节点          | 4 节点（extract / rulekeeper / challenger / final）**线上真实 HTTP 追踪断言全过**；跨节点冲突可见；平台画布共 8 节点（开始 → HTTP请求 → HTTP请求_1 → 代码_1 → HTTP请求_2 → 大模型 → 代码 → 结束） |
| H4 表述幻觉            | 抽检协议已执行：机器初检 **4/20 → 修复后 0/20**；讲解引用改为「命中优先」                  |
| 极小金额              | 三档阈值豁免：X01（0.01 元）由 flag 改为 accept，误放行与留出集准确率均未变                |
| 通道自检              | health 做**真实探测**（非"有没有 Key"）：`core/llm_health.py`，页面显示实测延迟或原因         |
| 线上                   | 华为云 ECS systemd 常驻、NRestarts=0、`/api/v1/health` = real-multiagent / llm=real          |



> **诚实声明（标注身份）**：主评测集 240 条的基准标签由**人工 A** 标注。第二标注的覆盖情况分两层，如实说明：
> ① **60 条分层子集做了双人工独立盲标**——人工 A × **人工 D**（团队成员，在不知道 A 结论、不查看系统判定的前提下逐条判断），Cohen's Kappa = **0.6020**（一致 44/60，分歧 16 条；分层 L1 12/12、L5 11/12，分歧集中在 L3/L4 的「转人工 vs 拒识」阈值）。这是**人工一致性证据**。数据 `data/annotation_D_independent.csv`，报告 `data/kappa_manual_pair.json`。
> ② **其余 180 条**由 **AI 辅助标注者 C** 覆盖，属「AI 辅助 + 人工审阅确认」口径，Kappa 0.6291 —— **C 是 AI，不是人类**，不构成人工一致性证明，仅作单人标注风险量化的工程参考。历史机器标注者 B 的 0.4988 / 0.3431 同样保留为审计记录。
> 纯大模型基线在未配置密钥时按确定性降级口径计算并以 `degraded=true` 留痕。
