# 诊断/测评会话登记（非真实业务数据）

生成时间: 2026-11-12 20:14:45

以下 session_id 前缀为测评/排障探针会话，不计入业务统计：

- EVAL_   评测上传
- EV2_    评测上传 v2
- PROBE_ / PROBE-  探针
- diag_   连通性诊断
- curl_probe / probe_  体积与契约探针

## 已清理
- data/mistakes.json：删除本轮测试用例 19 条（400 -> 381）。
- data/rule_hits.json：按规则精确回退（total_hits 2993 -> 2974），
  回退明细 R030 -7、R004 -4、MEM-REPEAT -3、R017 -2、R044 -2、SEM-PARTIAL -1。

## 有意保留（不删的理由）
- data/audit_chain.json：哈希链结构，删中间条目会断链（prev/hash 校验失败）。
- data/cost_log.jsonl：真实发生的 API 计费，删掉等于少记实际支出。
- data/review_counter.json：单调计数器，回退会与审计链条目序号矛盾。

上述文件中的这些前缀会话，应视为诊断旁路记录，不计入业务指标。

## v3.10.4 诊断会话登记（2026-11-12）

本轮为验证 v3.10.4 三个缺陷的修复，用 `VERIFY_` 前缀做了受控真实上传
（客户票据图片 → 线上 `/api/v1/voucher/upload`）。这些会话不是真实业务，
登记在此以便日后审计时识别，**不要**当成生产样本统计。

已清理部分：
- `data/mistakes.json`：`VERIFY_` 用例已删除（382 → 381）
- `data/rule_hits.json`：以 20:14 备份为基底重施 19 条 EVAL 扣减（3009 → 2974）

有意不删、并说明理由：
- `data/audit_chain.json`：哈希链。删中间条目会让后续条目的 `prev`/`hash` 校验断裂，
  等于把审计链弄坏，比留几条诊断记录更糟。
- `data/cost_log.jsonl`：真实发生的计费流水。删了等于少记钱，成本口径就不可复算。
- `data/review_counter.json`：单调递增计数器。回退会与审计链里的序号矛盾。

结论：诊断痕迹分为「可安全删除的业务统计」与「不可删除的审计/计费事实」两类，
前者清、后者留，留的必须写明为什么留。

## v3.10.6/v3.10.7 诊断会话登记（2026-11-12 夜）

本轮验证"程序票不计结论"与"未知立场按弃权"两项改动，用直调
`MultiAgentEngine().deliberate()` 的方式跑合成票据，**未经 HTTP 上传**，
因此不写 `data/mistakes.json` / `data/knowledge_gaps.json`（已实测确认无污染）。

前缀登记：
- `C1_` ~ `C6_`   置信度 A/B 复测（ab_conf_v3106.py）
- `D1_` ~ `D3_`   否决矩阵第一版（已改名为 VETO_，历史记录留在 cost_log）
- `VETO_`         否决矩阵正式前缀（veto_matrix_v3106.py）

成本影响：这些会话真实调用了 LLM，`cost_log.jsonl` 里有记录（C2_/C3_/D2_/D3_ 各 3 条）。
**不删**——那是真实发生的计费，删了成本就不可复算。统计单票成本时应按前缀排除。

## v3.10.8 诊断会话登记（2026-11-13 凌晨）

本轮验证「分录人工可改 + 改后重算」，**全程走 HTTP**（`/api/v1/voucher/check-json`
与新增的 `/api/v1/voucher/recheck`），因此会话会真实穿过
`_run_and_store` → 错例库 / 审批库 / 审计链 / 成本流水。

前缀登记：
- `EDIT_`         主测试会话（改摘要 / 改科目 / 改金额致不平 / 改平 / 双方向 / 全 0 / 凭证金额）
- `EDIT_PROBE_`   结构探针（确认 `posting_lines.lines` 真实形状，不猜键名）
- `EDIT_BASIS_`   判定基准 diff 探针（验证"顺手改金额"能进变更清单）
- `EDIT_CLIENT_`  会话丢失 + `original_lines` 回传兜底

已清理（可安全删除的业务统计）：
- `data/mistakes.json`：删 7 条 EDIT_ 错例（388 → 381）。错例库会喂给
  `MEM-REPEAT` / `MEM-SPLIT` 等记忆规则，测试数据留在里面等于让系统学假错例。
- `data/approvals.json`：删 6 张 EDIT_ 审批单（922 → 916）。留着会让使用者
  去审一张根本不存在的票。
- 备份：`mistakes.json.bak.v3108`、`approvals.json.bak.v3108`。

清理后复跑 240 题回归，仍 240/240，说明清的是测试痕迹、没动到判定基线。

未删（按铁律）：
- `data/audit_chain.json`：EDIT_ 有 6 条，哈希链，删了会断链。
- `data/cost_log.jsonl`：EDIT_ 有 6 条真实计费流水，删了成本不可复算。

已知历史遗留、本轮不动：`mistakes.json` 里仍有 1 条 `PROBE_` 条目（上一轮之前的），
属于既有基线的一部分，动它会改变既有判定结果，故只记录不清理。

## v3.10.8 补充登记（2026-11-13 01:0x，事故后来的第二轮）

上一轮登记后发生了两次数据事故，两次都已修复，留档如下——**不留档的坑一定会再踩**。

### 二次踩坑：以 root 跑评测脚本，把 data/ 属主改成 root

`_t/regress.py`、`veto_matrix.py`、`ab_conf.py` 内部都会实例化 `MemoryStore` 并落盘。
以 root 运行时，`data/memory.json` 属主变成 `root:root 0600`，服务账号 `vtuser`
读不到 → `_load()` 进只读保护 → 之后每次 `save()` 都被拒绝（日志有
`[memory] 只读保护生效：拒绝用内存数据覆盖磁盘文件`）。

**只读保护在这里救了一次真实数据**：没有它，服务会拿内存里的空表覆盖 28KB 真实记忆，
就是 00:39 那次清空的翻版。

修复两阶段（顺序不能反）：
1. `systemctl stop` → **root 只 `chown vtuser:vtuser`**（不动内容，md5 前后一致可证）
2. 再 `sudo -u vtuser python3 <清理脚本>` —— 属主不是 vtuser 时，vtuser 连读都读不了，
   这个阶段会直接 `PermissionError`

### 新增运维铁律

1. **任何会写 `data/` 的脚本（含回归、评测、A/B）必须以 `vtuser` 身份执行**：
   `sudo -u vtuser env HOME=/tmp python3 <script>`
2. 数据目录的属主不是 `vtuser:vtuser` 时，先 root 修属主，再以 vtuser 操作，**不可颠倒**。
3. 起服前先扫一遍：`find data/ out/ -user root` 应为 0 条。

### 本轮会话前缀与清理对账

| 前缀 | 来源 | mistakes | approvals | 处理 |
|---|---|---|---|---|
| `EDIT_` | 两次 e2e（27 项断言 × 2） | +7 | +4 | 已删，回到 381 / 916 |
| `VETO_` | 否决矩阵（直接调引擎，不走审批） | 0 | 0 | 无数据产生 |
| `PROBE_CONF_` | A/B 六例（直接调引擎） | 0 | 0 | 无数据产生 |

`memory.json` 侧：e2e 两次各建 1 个测试租户（`t_70fb38b937f4ca45` 00:49:15、
`t_e3bcdd5dfbbdd463` 00:50:50），已删，回到 4 个基线租户（11-10 ×3、11-12 ×1）。

### 判定基线未动

清理后复跑：回归 240/240、否决矩阵 15/15、A/B 六例 decision 全一致。
`audit_chain.json` 与 `cost_log.jsonl` 仍按铁律不删。

### 遗留待观测（不粉饰）

`rule_hits.json` 的 `hits` 计数被本轮评测抬高了几次（量级 464 → 466 这类）。
它参与"群体共性模式提权"，理论上会让提权更容易触发。差值极小，本轮不动，
但记在这里：**评测跑得越多，台账越偏，判定越容易偏向提权**。
