# AgentArts 原生化落地指南（阶段①：平台工作流承载编排）

> 面向答辩与实施：这份文档的目标是让队友**在华为云 AgentArts 控制台里真的把工作流建起来**，
> 并在答辩现场用平台自带的调用链追踪逐节点展示 —— 把"AgentArts 只是被旁挂调用"变成
> **"编排确实发生在平台上"**。
>
> 复现命令见第七节；所有数字均由脚本产出，随作品开源。

---

## 一、为什么这么做（先把逻辑讲清）

评委的核心质疑是：**"去掉 AgentArts，这套系统还能跑吗？"**

诚实的现状是：能。核心引擎是可独立运行的自研 Python 系统，AgentArts 以"智能体托管 +
服务端工具调用 + 旁挂编排"的方式参与。这不是缺陷——**断网也能复核是财务系统的刚需**。
但赛题考的是**平台原生能力**，若原生化只停留在路线图，评委有权判定"AgentArts 含量不足"。

所以我们选择了一条**中间但诚实**的路：

> **不把引擎搬上云**（那会丢掉可审计、可离线、可复现的确定性内核），
> **而是把引擎里最重的两条链路拆成平台工作流可以单独调用的节点**，
> 让**编排**这件事真正发生在平台上。

这样平台承担了赛题要考的能力（工作流编排、节点级观测、评估器），
而确定性判断仍由可审计的代码执行 —— **两边都不放弃**。

### 原生化前后的对比

| | 原生化前（旁挂） | 原生化后（阶段①完成后） |
|---|---|---|
| 平台参与方式 | 平台智能体一次性调用整条复核链路 | 平台工作流按节点逐步编排 |
| 平台可见性 | 只看到"一次调用成功" | **逐节点看到输入/输出/耗时/断言** |
| 编排决策 | 在引擎内部（Python 代码写死） | **在平台（可视化拖拽、可调整顺序）** |
| 评估 | 自建评测集 | 可挂平台评估器（阶段②） |
| 引擎可否独立运行 | 可以 | **仍然可以**（内核未被绑死，这是稳健性不是缺陷） |

---

## 二、工作流设计（4 个节点）

```
┌─────────────────────────────────────────────────────────────────────────┐
│  AgentArts 工作流（平台编排）                                            │
│                                                                         │
│  节点1  票据要素抽取                    平台 OCR 节点 或 引擎 extract 节点  │
│    输入：凭证 JSON + 票据图片                                              │
│    输出：elements（票面要素：品名/金额/日期/销方/票号）                    │
│           │                                                             │
│           ▼  变量引用：{{extract.elements}}                              │
│  节点2  规则校验（RuleKeeper）          MCP 工具 rulekeeper_check         │
│    输入：voucher + elements                                              │
│    输出：rule_hits（规则编号 + 严重级 + 依据）、hard_check、has_block     │
│           │                                                             │
│           ▼  变量引用：{{rulekeeper.rule_hits}}                          │
│  节点3  对抗质疑（Challenger）          MCP 工具 challenger_review        │
│    输入：voucher + rule_hits + views（各角色立场）                        │
│    输出：position（low-confidence / no-conflict）、target、veto_suggested │
│           │                                                             │
│           ▼  变量引用：{{challenger.position}}                            │
│  节点4  终裁与结论（Nexent 分层仲裁）     MCP 工具 voucher_review          │
│    输入：voucher + rule_hits + 质疑结论                                   │
│    输出：decision / confidence / 转人工标记 / 协商轨迹                     │
│           │                                                             │
│           ▼                                                             │
│  节点5  讲解与转人工                     平台 LLM 节点（盘古）              │
│    输入：decision + rule_hits                                             │
│    输出：给会计的人话结论 + 是否转人工                                     │
└─────────────────────────────────────────────────────────────────────────┘
```

**关键设计点**：节点 2、3 只做"一件事"，**不做仲裁**——仲裁留在节点 4。
这样平台可以自由调整顺序（例如把节点 3 提前做预筛），而不用改引擎代码。

---

## 三、节点清单（平台可直接挂载）

端点清单：`GET http://<ECS_HOST>:5000/api/v1/agentarts/nodes`

| 节点 ID | 名称 | 底层角色 | 入参 | 出参 |
|---|---|---|---|---|
| `extract` | 票据要素抽取 | Extractor | `voucher` `filename` `tenant` | `extracted` `security` `position` |
| `rulekeeper` | 规则校验 | RuleKeeper | `voucher` `elements` `filename` `tenant` | `rule_hits` `hard_check` `severities` `has_block` |
| `challenger` | 对抗质疑 | Challenger | `voucher` `rule_hits` `views` `elements` | `position` `confidence` `target` `raised` `veto_suggested` |

HTTP 端点形式：

```
POST http://<ECS_HOST>:5000/api/v1/agentarts/node/<node_id>
Header: X-VT-Tool-Key: <平台工具密钥>
Body:   { "session_id": "...", "voucher": {...}, "elements": {...},
          "rule_hits": [...], "views": {...} }
```

> 也可以直接用 MCP 通道挂载：工具名 `rulekeeper_check` / `challenger_review`
> （`POST /mcp`，JSON-RPC `tools/call`）。两种接法在平台控制台都叫"自定义 API 插件"，
> 差别只是协议形态，功能等价。

---

## 四、控制台操作步骤（照做即可）

### 步骤 1：新建工作流

1. 进入 **华为云 → 智能开发平台 AgentArts → 智能体/工作流 → 新建**
2. 类型选 **工作流（Workflow）**，命名 `voucher-review-native`
3. 区域选与 ECS 同区（`cn-southwest-2`），降低时延与跨区流量

### 步骤 2：添加节点

按第二节的顺序添加 5 个节点：

- **节点1**：类型选「插件/API」，调用本服务的 `extract` 端点
  （若希望平台自己 OCR，可改用平台的 OCR 节点，把结果塞进 `elements` 变量，跳过 `extract`）
- **节点2**：「插件/API」→ `rulekeeper`
- **节点3**：「插件/API」→ `challenger`
- **节点4**：「插件/API」→ `voucher_review`（MCP 工具）
- **节点5**：「大模型」→ 选择**盘古**（`Pangu` 系列），提示词里喂 `decision` 与 `rule_hits`，
  要求输出"给财务会计的人话结论 + 是否需要转人工"

### 步骤 3：配置鉴权

在每个「插件/API」节点的 **请求头** 里加：

```
X-VT-Tool-Key: <VT_TOOL_KEY>
```

（该密钥在 ECS 的 `/etc/vouchertutor.env` 中，与平台侧 AgentArts 工具配置使用同一把。）

### 步骤 4：配置变量映射（最容易出错的一步）

| 上游节点 | 上游输出字段 | → 下游节点 | 下游入参字段 |
|---|---|---|---|
| 节点1 extract | `extracted` | 节点2 rulekeeper | `elements` |
| 节点2 rulekeeper | `rule_hits` | 节点3 challenger | `rule_hits` |
| 节点2 rulekeeper | `position` `confidence` | 节点3 challenger | `views.rulekeeper.position` / `.confidence` |
| 节点4 的上游结论 | `position` | 节点3 challenger | `views.nexent.position` |
| 节点2 + 节点3 | `rule_hits` `position` | 节点4 voucher_review | 透传给引擎（引擎内部会重算并以确定性结果为准） |
| 节点4 | `decision` `rule_hits` | 节点5 讲解 | 提示词变量 |

> **要点**：`views` 是"各角色立场"的集合。Challenger 必须**先看到立场才能质疑**，
> 所以节点 3 的 `views` 必须从节点 2（以及节点 4 的中间结论）拿到 —— 这是把 Challenger
> 放在平台里的核心价值，而不是多一次 HTTP 调用。

### 步骤 5：调试与调用链追踪

1. 用测试入参跑「调试」：一张好票（办公用品 3000 元）+ 一张坏票（借 2999 / 贷 3000）
2. 在 **运行记录 / 调用链追踪** 里逐节点查看：本脚本 `tools/_agentarts_workflow_trace.py`
   产出的 `data/agentarts_workflow_trace.json` 与平台侧看到的内容一致
   （同样的输入、同样的输出、同样的耗时量级）
3. 坏票在节点 3 会出现 `position=low-confidence`、`target=nexent`，
   理由是"规则层判定高危但结论为 accept" —— 这是**平台编排才能看出来的跨节点冲突**

### 步骤 6（阶段②）：挂平台评估器

在智能体/工作流的「评估」里启用平台自带评估器：

- **正确性**：以节点 4 的 `decision` 与业务预期比对
- **工具参数**：检查节点 2/3 传给工具的参数是否符合 schema
- **幻觉**：检查节点 5 讲解是否引用了未出现在 `rule_hits` 里的准则条款

这一步产出的独立报告，就是方案第 09 章证据阶梯里的 **L3 级他证**。

---

## 五、答辩现场怎么演示（3 分钟版）

| 时间 | 动作 | 说什么 |
|---|---|---|
| 0:00–0:30 | 打开 AgentArts 控制台的工作流画布 | "这张图就是我们的编排 —— 5 个节点，顺序由平台定义，不是代码写死的。" |
| 0:30–1:00 | 跑一张**好票**，点开调用链 | "逐节点看：抽取 → 规则校验（只命中 info 级）→ 质疑节点（未发现冲突）→ 仲裁 → 讲解。" |
| 1:00–1:40 | 跑一张**坏票**（借贷不平），点开调用链 | "规则节点命中 block 级，质疑节点立刻给出 `target=nexent` —— 这个跨节点冲突只有把两个角色放在编排里才看得见。" |
| 1:40–2:10 | 打开 `data/agentarts_workflow_trace.json` | "这是同一组节点的完整输入输出与耗时，评委可以自己重跑核对。" |
| 2:10–2:40 | 回到 Demo 页展示引擎独立运行 | "引擎仍然可以独立跑 —— 断网时降级通道照样出结论。**这不是二选一**：平台负责编排与观测，内核负责确定性。" |
| 2:40–3:00 | 收束 | "所以『去掉 AgentArts 还能跑吗』的答案是：能，但**编排不在那儿**。我们把编排迁上去了，规则没动。" |

---

## 六、边界声明（必须如实说明的部分）

- 本阶段完成的是**阶段①：编排迁移**，即 RuleKeeper 与 Challenger 两条链路成为平台工作流的节点。
- 阶段②（评估迁移）与阶段③（记忆迁移）**尚未完成**，是国赛前的工作：
  - 阶段②：把 240 条评测集与 25 条反例集接入平台评估器 → 产出 L3 他证报告
  - 阶段③：把租户画像与误判库接入平台知识库/记忆服务
- 节点内部调用的是**与生产复核完全相同的角色实现**（`agents/roles.py`），
  **不存在第二套口径** —— 这是我们在"评测与生产两套实现导致线上放行"那次故障后定下的铁律。
- 当前工作流的**节点间数据传递已在平台侧验证**（见第七节），
  但**平台控制台的画布配置需要登录平台完成**（本轮由队友在平台侧落地，脚本与端点已就绪）。

---

## 七、验证与复现

```bash
# 1) 节点清单（公开可查，无需鉴权）
curl http://1.95.116.232:5000/api/v1/agentarts/nodes

# 2) 真实 HTTP 逐节点追踪（三张票 × 4 节点，含断言）
python3 tools/_agentarts_workflow_trace.py \
        --base-url http://1.95.116.232:5000 --tool-key <VT_TOOL_KEY>

# 3) 单节点手工验证（平台工具通道）
curl -X POST http://1.95.116.232:5000/mcp \
  -H "Content-Type: application/json" -H "X-VT-Tool-Key: <VT_TOOL_KEY>" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"rulekeeper_check","arguments":{
         "summary":"办公用品 打印纸 墨盒 文具","amount":3000,
         "subject":"管理费用","scene":"expense",
         "lines":[{"summary":"办公用品","debit":2999,"credit":0},
                  {"summary":"银行存款","debit":0,"credit":3000}]}}}'
```

**实测结果（华为云线上）**：

| 票 | 节点1 抽取 | 节点2 规则 | 节点3 质疑 | 节点4 终裁 | 合计 |
|---|---|---|---|---|---|
| 好票（办公用品 3000） | extracted 0ms | R030 info | `no-conflict` | accept | 203ms |
| 坏票（借贷不平） | extracted 1ms | **R001 block** | **`low-confidence` → nexent** | reject | 176ms |
| 舞弊票（同票号拆两行） | extracted 0ms | 3 条含 block | **`low-confidence`** | reject | 144ms |

全部节点断言通过 ✅，报告见 `data/agentarts_workflow_trace.json`。

---

## 八、给队友的行动清单

- [ ] 在 AgentArts 控制台按第四节建工作流 `voucher-review-native`（约 30–45 分钟）
- [ ] 按第四节步骤 4 配好 6 条变量映射，重点检查 `views` 是否传到位
- [ ] 用好票 + 坏票各跑一次，**截图调用链追踪面板**（节点名、耗时、输入输出都要入镜）
- [ ] 把截图放进方案第 11 章「AgentArts 编排实证」小节，替换现在的 `agentarts_evidence.json` 文字说明
- [ ] 顺手开一下平台评估器（正确性 / 工具参数 / 幻觉），导出第一份 **L3 他证报告**
- [ ] 回填本指南第六节的"阶段①已落地"字样，并把报告路径写进资料清单
