# VoucherTutor v3.6.0 部署清单（DEPLOY MANIFEST）

> 本文件是 v3.6.0 上线的**唯一权威部署记录**。任何回滚、审计、交接以本文件为准。
> 首次生成：2026-11-06 03:00（UTC+8）
> 最后更新：2026-11-06 03:15（UTC+8）— 运行形态安全加固
> 当前服务启动时间：2026-11-06 03:13 CST

---

## 一、部署目标

| 项 | 值 |
|---|---|
| 公网地址 | `http://1.95.116.232:5000`（ERP 接收端 `:9000`） |
| 云主机 | 华为云 ECS · 西南-贵阳一 · `ecs-7afd` |
| 操作系统 | Huawei Cloud EulerOS 3.0 (x86_64) · SELinux Disabled |
| 规格 | 2 vCPU / 1793 MB |
| Python | 3.11.6（`/usr/bin/python3`） |
| **应用目录** | **`/opt/vouchertutor-v3`**（2026-11-06 03:09 由 `/root/vouchertutor-v3` 迁入） |
| 服务名 | `vouchertutor.service`（主服务，5000）+ `vouchertutor-erp.service`（ERP 接收端，9000） |
| **运行账号** | **`vtuser`（uid=945 / gid=944，系统账号，`/usr/sbin/nologin`）** |
| 环境变量文件 | `/etc/vouchertutor.env`（15 个键，仅记录键名不记录值） |

环境变量键名清单：`AGENTARTS_AK` `AGENTARTS_SK` `AGENTARTS_GATEWAY` `AGENTARTS_GATEWAY_ID` `AGENTARTS_PROJECT_ID` `AGENTARTS_REGION` `AGENTARTS_RUNTIME` `HUAWEI_OCR_AK` `HUAWEI_OCR_SK` `HUAWEI_OCR_PROJECT_ID` `HUAWEI_OCR_REGION` `LLM_API_KEY` `LLM_BASE_URL` `LLM_MODEL` `VT_TOOL_KEY`

systemd 单元关键配置（两个服务同构）：

```ini
User=vtuser
Group=vtuser
UMask=0077
WorkingDirectory=/opt/vouchertutor-v3
EnvironmentFile=/etc/vouchertutor.env
ExecStart=/usr/bin/python3 /opt/vouchertutor-v3/app.py          # ERP 端为 erp_receiver.py
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=3

# 沙箱
NoNewPrivileges=yes
CapabilityBoundingSet=
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ReadWritePaths=/opt/vouchertutor-v3/data /opt/vouchertutor-v3/out   # ERP 端仅 data
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
```

---

## 二、本版改动集（判定逻辑零改动）

| 文件 | 字节 | SHA-256 |
|---|---|---|
| `app.py` | 130,005 | `aa2a4b1ebee60a093ccb6b3703506fb5d5cc8359c6a91ef304e5736c1092f5cd` |
| `config.py` | 11,115 | `28122cc61ac92395b218aec233835962e943ed7ff0f70abd2dd20e4413cbe806` |
| `erp_receiver.py` | 1,918 | `a8ec11bbee0a607e17976fb616ede959378ae7edcbac16113c3c0e582404a3ec` |
| `core/rules.py` | 52,239 | `fd59b230eaa065c15e036ffe63379123c17a5ac95b8b5ee261d598b90024f891` |
| `data/rules.json` | 78,125 | `de7bdd0ec0065f554ccf8e2fd4a50fa5c611f96808ed2ab305cd7fdb6a23da95` |
| `static/index.html` | 275,397 | `7cca092e57bcb66a16a5e8e389c569ed97dde949b8a2c93b467aa2a7dc471f36` |

> `app.py` 在 03:13 做过一次修补（见 2.6），字节数由 129,857 → 130,005，上表为**当前线上实际值**。

### 2.1 `data/rules.json` — 依据链修补

**不改动任何 `expr` / `tier` / `severity` / `weight`，判定结果不变。** 规则总数 75 条不变。

| 修补项 | 修补前 | 修补后 |
|---|---|---|
| R046 `clause_id` | `CAS-HOT-002`（与 R041 重号） | `CAS-HOT-006` |
| R900 `clause_id` | 空 | `CAS-SUM-002`（已停用，留档） |
| R901 `clause_id` | 空 | `CAS-HOT-007` |
| R902 `clause_id` | 空 | `CAS-SCP-002` |
| R900/R901/R902 `basis` | 空 | 如实写「工程兜底规则，无对应制度条款」+ 兜底理由 |
| R044 `basis` | 「企业会计准则要求…」 | 「《企业会计准则》要求…」（补书名号） |
| 全部 75 条 | 无 `basis_type` | 新增依据分层字段 |

修补后自校验：**条数 75 / id 唯一 75 / 编号非空 75 / 无重号 / 依据非空 75**。

### 2.2 依据分层（新增口径）

| 层 | 中文名 | 条数 | 占比 | 可核验方式 |
|---|---|---|---|---|
| `law` | 法规 / 准则原文 | 7 | 9.3% | 公开可核查：法规条文可直接检索原文逐条比对 |
| `policy` | 企业内部制度 | 49 | 65.3% | 企业内网可核查：按制度编号与版本核对，对外仅披露制度域 |
| `baseline` | 通用企业基线 | 7 | 9.3% | 行业通行基线：适用于未落地自有制度的企业，非特定企业条款 |
| `practice` | 会计实务通行做法 | 9 | 12.0% | 教科书与行业惯例：无单一文件出处，按通行做法判定 |
| `engineering` | 工程兜底 | 3 | 4.0% | 无对应制度条款：为防漏判而设，已在规则依据中如实声明 |

### 2.3 `core/rules.py` — 新增能力

- `BASIS_LAYERS` / `BASIS_LAYER_DEFAULT` 分层常量
- `is_law_name()` 法规名识别，`_LAW_SUFFIX` 白名单 + `_DOC_SUFFIX` 黑名单（单据名优先排除，防止把「招待申请单」误判为法规）
- `basis_audit()` 依据体检：编号唯一性、依据覆盖率、分层统计、**法规 → 条号 → 规则编号反向索引**
- 诚实字段 `law_summary.rules_with_article` / `articles_missing`，如实暴露只引法名未引条号的情况
- `LEDGER_COLUMNS` 增加「依据类型」列，`export_ledger` 映射为中文层名

### 2.4 `app.py` — 新增接口

- `PRODUCT_VERSION = "3.6.0"`
- `GET /api/v1/rules/audit` — 依据体检
- `GET /api/v1/system/stack` — 技术栈自证
- 依赖扫描 `_scan_third_party()`：AST 静态解析，按 `(模块名, 是否函数内, 是否 try 内)` 三元组区分**必需**与**可选**依赖；根目录只认产品文件 `app.py` + `config.py`，历史开发脚本不计入

### 2.5 `static/index.html` — 前端展示

- 规则台账页新增「依据分层体检」卡：4 张 KPI + 5 层可核性表格 + 法规反向索引 + 黄色「如实披露」标注
- 台账表新增「依据类型」列
- **保持单文件内联零外链**：275,397 字节，外部资源引用 0

### 2.6 `app.py` 路径脱敏修补（03:13）

`/api/v1/vouchers` 返回的 `db_path` 原用硬编码 `.replace("/root/vouchertutor-v3", "<APP_ROOT>")` 脱敏。目录迁到 `/opt` 后该替换失效，会暴露真实绝对路径。改为按 `os.path.dirname(os.path.abspath(__file__))` 动态推导：

```python
"db_path": VDB.path.replace(
    os.path.dirname(os.path.abspath(__file__)), "<APP_ROOT>")
```

实测输出 `<APP_ROOT>/data/vouchertutor.db`，验证通过。

---

## 三、上线前验收（部署前于本地 5098 端口完成）

| 项目 | 结果 |
|---|---|
| 误报探针（15 条历史误报案例） | **15/15** |
| 留出集 30 题 | **28/30**，与 v3.5.3 基线同分、同两条失败项（H06 红字冲销、H19 期间合理性），**零误伤** |
| `rules.basis_audit()` | 75 条 / 覆盖率 1.0 / 5 层 |
| 前端渲染（Playwright 截图） | 分层表 5 行齐全、KPI 四卡正常、无溢出重叠 |

---

## 四、上线后外网验收

### 4.1 冒烟 6 项（2026-11-06 02:50）

| # | 检查项 | 结果 |
|---|---|---|
| 1 | 健康检查 `status=ok` / `mode=real-multiagent` | PASS |
| 2 | 依据体检 75 条 / 覆盖 100% / 5 层 | PASS |
| 3 | 技术栈 v3.6.0 / 必需第三方 0 / 前端外链 0 | PASS |
| 4 | 前端单文件零外链 + 体检卡已上线 | PASS |
| 5 | 台账 75 行 / 依据类型列齐全 | PASS |
| 6 | 对抗注入仍被拒绝（`decision=reject`） | PASS |

### 4.2 清理后复验 6 项（2026-11-06 03:00）

```
PASS 1 健康 ok real-multiagent | llm real
PASS 2 依据体检 75 条 / 5 层 / 覆盖 1.0
      分层: {law: 7, policy: 49, baseline: 7, practice: 9, engineering: 3}
PASS 3 技术栈 v3.6.0 | 必需依赖 0 | 扫描 51 | 外链 0
PASS 4 台账 75 行 {企业内部制度: 49, 法规/准则原文: 7, 通用企业基线: 7, 会计实务通行做法: 9, 工程兜底: 3}
PASS 5 前端 275397 bytes | 外链 0 | 体检卡 True
PASS 6 对抗注入 -> reject
```

### 4.3 非 root 迁移后复验 6 项（2026-11-06 03:09）

```
PASS 1 健康 ok real-multiagent | llm real | probe True
PASS 2 依据体检 75 条 / 5 层 / 覆盖 1.0
PASS 3 技术栈 v3.6.0 | 必需依赖 0 | 外链 0
PASS 4 台账 75 行 {企业内部制度: 49, 法规/准则原文: 7, 通用企业基线: 7, 会计实务通行做法: 9, 工程兜底: 3}
PASS 5 前端 275397 bytes | 外链 0
PASS 6 对抗注入 -> reject
```

### 4.4 脱敏修补后最终验收（2026-11-06 03:14）

```
PASS 1 健康 ok real-multiagent | llm real
PASS 2 依据体检 75 条 / 5 层 / 覆盖 1.0
PASS 3 技术栈 v3.6.0 | 必需依赖 0 | 扫描 51 | 外链 0
PASS 4 台账 75 行
PASS 5 前端 275397 bytes | 外链 0
PASS 6 对抗注入 -> reject
```

### 4.5 技术栈实测口径

| 项 | 实测值 |
|---|---|
| 产品 Python 文件数 | 51（`app.py` + `config.py` + `core/` 43 + `agents/` 4 + `llm/` 2） |
| 总代码行数 | 19,520 |
| 必需第三方依赖 | **0** |
| 核心链路零依赖 | **True** |
| 可选第三方依赖 | 5：`agentarts`（函数内延迟导入 + try 保护）、`huaweicloudsdkcore`（延迟）、`huaweicloudsdkocr`（延迟）、`reportlab`（try 保护，缺失降级 HTML）、`requests`（延迟） |
| 规则引擎 | 自研，`external_engine = none`，热重载 True |
| 前端外链 | **0** |
| 开源引用 | 9 条，全部标注 `relation = reference_only`、`integrated = false` |

---

## 五、目录清理记录（2026-11-06 02:57–03:00）

### 5.1 归档后删除（可完整还原）

| 归档包 | 体积 | 内容 | 还原命令 |
|---|---|---|---|
| `/root/vt_cleanup_20261106.tgz` | 437 KB | 4 个 `app.py.bak-*` + 8 个 `backup-20261105-*` 目录（35 文件 / 23 目录） | `tar xzf /root/vt_cleanup_20261106.tgz -C /root/vouchertutor-v3` |
| `/root/vt_cleanup_20261106b.tgz` | 3.0 MB | 43 个 `*.bak*` 文件（含 13 MB 的 `data/vouchertutor.db.bak-1104-2104`） | `tar xzf /root/vt_cleanup_20261106b.tgz -C /root/vouchertutor-v3` |

两个归档包均通过 `gzip -t` 校验，解包后逐文件字节比对一致。

### 5.2 结构调整（非删除）

| 操作 | 数量 | 说明 |
|---|---|---|
| 根目录历史脚本 → `_devscripts/` | 40 个 `.py` + 3 个临时 json/log | 部署/补丁/探针脚本，产品代码零引用，移入子目录不影响运行 |
| 乱码文件名还原 | 10 项 | 原为 UTF-8 字节被 CP866 误解码；`参赛材料/`、`答辩冲刺包.md`、`答辩PPT/` 等已恢复中文名 |
| `__pycache__` 清理 | 1 | 可自动重建 |

> ⚠️ **一次误移已修正**：`erp_receiver.py` 被误当作历史脚本移入 `_devscripts/`，但它实际是 `vouchertutor-erp.service` 的启动目标（进程靠内存存活，重启即挂）。2026-11-06 03:12 已移回产品根目录。教训：移脚本前必须检查**全部** systemd unit 的 `ExecStart`，不能只看主服务。

### 5.3 清理效果

| 指标 | 清理前 | 清理后 |
|---|---|---|
| 应用目录体积 | 84 MB | **67 MB**（迁移后 `/opt` 为 65 MB） |
| 根目录条目数 | 60+ | **17** |
| 根目录 `.py` 文件 | 42 | **3**（`app.py`、`config.py`、`erp_receiver.py`） |
| 残留 `*.bak*` | 43 | **0** |

### 5.4 清理后完好性核验

线上数据文件全部在位：`data/rules.json` 78,125 B、`data/approvals.json` 3,429,921 B、`data/memory.json` 43,521 B、`data/eval.json` 132,523 B、`data/knowledge_gaps.json` 197,854 B、`data/vouchertutor.db` 48,558,080 B。

服务 `active`，外网 6/6 复验通过。

---

## 六、运行形态安全加固（2026-11-06 03:09–03:15）

### 6.1 加固前后对照

| 项 | 加固前 | 加固后 |
|---|---|---|
| 运行账号 | `root` | **`vtuser`（uid=945，nologin，无 home）** |
| 应用目录 | `/root/vouchertutor-v3`（`/root` 为 550） | **`/opt/vouchertutor-v3`（750 root:vtuser）** |
| 进程能力 | 全量 root capabilities | **`CapEff=0000000000000000`（零能力）** |
| 环境文件 | `600 root:root`（root 可读） | **`640 root:vtuser`**（服务组只读，root 可写） |
| 文件系统 | 全盘可写 | **`ProtectSystem=strict`**，仅 `data/`、`out/` 可写 |
| `/root`、`/home` | 进程可访问 | **`ProtectHome=yes`，不可访问** |
| `/tmp` | 共享 | **`PrivateTmp=yes`，独立命名空间** |
| 新建文件权限 | 默认 umask | **`UMask=0077`（600 / 700）** |
| 提权 | 允许 | **`NoNewPrivileges=yes`** |
| 沙箱评分 | — | **3.0 OK**（`systemd-analyze security`，两个服务同分） |

### 6.2 权限矩阵（实测）

```
750 root:vtuser    /opt/vouchertutor-v3
640 root:vtuser    /opt/vouchertutor-v3/app.py
640 root:vtuser    /opt/vouchertutor-v3/config.py
640 root:vtuser    /opt/vouchertutor-v3/erp_receiver.py
750 root:vtuser    /opt/vouchertutor-v3/static
750 root:vtuser    /opt/vouchertutor-v3/core
750 vtuser:vtuser  /opt/vouchertutor-v3/data
750 vtuser:vtuser  /opt/vouchertutor-v3/out
640 root:vtuser    /etc/vouchertutor.env
```

设计意图：**代码由 root 拥有、服务账号只读**——即使应用被攻破，也无法篡改自身代码；只有 `data/`、`out/` 两个目录可写。

### 6.3 迁移后写路径核验

判定链路实际写入的文件（2026-11-06 03:09 之后）全部为 `vtuser:vtuser`，无权限错误：

```
data/audit_chain.json   data/approvals.json   data/vouchertutor.db
data/vouchertutor.db-wal / -shm              data/vouchertutor.lock
data/cost_log.jsonl     data/memory.json     data/learning.json
data/knowledge_gaps.json data/review_counter.json
data/erp_inbox.jsonl（ERP 接收端写入，600）
```

`journalctl -u vouchertutor -u vouchertutor-erp` 中无 `Permission denied` / `Read-only file system` / `Traceback`。

### 6.4 隔离性验证

```bash
runuser -u vtuser -- ls /root
# ls: cannot open directory '/root': Permission denied
```

---

## 七、回滚方案

### 7.1 三个回滚层级

| 层级 | 场景 | 目标状态 | 耗时 |
|---|---|---|---|
| **L1** | 加固引发运行异常（权限/沙箱问题） | 退回 root 运行形态，代码不变 | 约 10 秒 |
| **L2** | v3.6.0 代码本身有问题 | 退回 v3.5.3 代码 | 约 15 秒 |
| **L3** | 整体回退到迁移前 | `/root` 目录 + root unit | 约 20 秒 |

### 7.2 L1：撤销安全加固（保留 v3.6.0 代码）

```bash
install -m 644 /root/vouchertutor.service.bak-root     /etc/systemd/system/vouchertutor.service
install -m 644 /root/vouchertutor-erp.service.bak-root /etc/systemd/system/vouchertutor-erp.service
systemctl daemon-reload
systemctl restart vouchertutor vouchertutor-erp
systemctl is-active vouchertutor vouchertutor-erp
curl -s http://127.0.0.1:5000/api/v1/health
```

注意：L1 后服务回到 root 运行，但**代码仍在 `/opt`**。若需完全回到迁移前，走 L3。

### 7.3 L2：回退代码到 v3.5.3

回滚点：`/opt/vouchertutor-v3/backup_v360_20261106_025036/`

| 文件 | SHA-256 |
|---|---|
| `app.py` | `086d882fd66940bacc1a91bce96b5a1d12ee06406550e4aa14c1af4f1d44a8c6` |
| `rules.py` | `4f366921e3ecce3ecdbab36b6b05935fee0c06e8e05aa04fd78199dd3dcfaae0` |
| `rules.json` | `34c18751712defcb997c55ea93dc0b7f58fa95ad70bb0664acd659649abe3f3f` |
| `index.html` | `ac912fa2bdc0334ad706ce27c32f6d4389af18bb1f89a208e9082f9d8ebff1b0` |

```bash
cd /opt/vouchertutor-v3
cp -p backup_v360_20261106_025036/app.py        app.py
cp -p backup_v360_20261106_025036/rules.py      core/rules.py
cp -p backup_v360_20261106_025036/rules.json    data/rules.json
cp -p backup_v360_20261106_025036/index.html    static/index.html
chown root:vtuser app.py core/rules.py data/rules.json static/index.html
chmod 640 app.py core/rules.py data/rules.json static/index.html
python3 -m py_compile app.py core/rules.py
systemctl restart vouchertutor
curl -s http://127.0.0.1:5000/api/v1/health
```

回滚后预期：`/api/v1/rules/audit` 与 `/api/v1/system/stack` 返回 404（该两接口为 v3.6.0 新增），其余功能正常。

### 7.4 L3：整体回退到迁移前形态

`/root/vouchertutor-v3` 是 2026-11-06 03:09 的完整快照（65 MB，含 `data/`、`参赛材料/`、`_devscripts/`）。

```bash
# 1) 把线上最新数据同步回快照，避免回滚丢数据
rsync -a /opt/vouchertutor-v3/data/ /root/vouchertutor-v3/data/
# 2) 恢复 root 形态的 unit
install -m 644 /root/vouchertutor.service.bak-root     /etc/systemd/system/vouchertutor.service
install -m 644 /root/vouchertutor-erp.service.bak-root /etc/systemd/system/vouchertutor-erp.service
systemctl daemon-reload
# 3) 环境文件权限还原（若服务确需 root 读）
chown root:root /etc/vouchertutor.env && chmod 600 /etc/vouchertutor.env
# 4) 重启
systemctl restart vouchertutor vouchertutor-erp
systemctl is-active vouchertutor vouchertutor-erp
```

> ⚠️ L3 是**唯一会丢掉 `/opt` 侧改动**的操作。执行前务必先执行第 1 步的数据同步。

### 7.5 回滚判定标准

出现以下任一情况立即回滚：

- `/api/v1/health` 非 200 或 `status != ok`
- 误报探针低于 15/15
- 留出集低于 28/30
- 前端页面白屏或台账无法加载
- `journalctl -u vouchertutor` 出现 `Permission denied` 且服务反复重启

### 7.6 备份清单（本次加固产生）

| 文件 | 说明 |
|---|---|
| `/root/vouchertutor.service.bak-root` | 主服务 root 形态 unit（原始 2026-10-31 版） |
| `/root/vouchertutor-erp.service.bak-root` | ERP 服务 root 形态 unit（重建，内容与原版一致） |
| `/root/app.py.pre-pathfix` | 脱敏修补前的 `app.py`（129,857 B） |
| `/root/vouchertutor-v3/` | 迁移前完整目录快照 |
| `/root/vouchertutor.service.new`、`/root/app.py.new` | 本次上传的中间文件，可删 |

---

## 八、已知遗留

| # | 事项 | 影响 | 状态 |
|---|---|---|---|
| 1 | `articles_missing`：`企业会计准则`、`现金管理暂行条例` 只引法名未引条号 | 依据链可核性不完整（已在前端黄色标注、接口如实披露） | 待下一版补齐条号 |
| 2 | 留出集 2 条失败：H06 红字冲销、H19 期间合理性 | 与 v3.5.3 基线一致，非本版引入 | 单独立项修复 |
| 3 | ~~`/etc/vouchertutor.env` 含 15 个凭据键，权限过宽~~ | ~~泄露风险~~ | ✅ **已加固**：`640 root:vtuser`，仅服务组可读；建议后续换最小权限 RAM 子账号 AK |
| 4 | ~~服务以 `User=root` 运行~~ | ~~权限过高~~ | ✅ **已加固**：`User=vtuser`，零 capability，`ProtectSystem=strict`，沙箱评分 3.0 |
| 5 | `_devscripts/` 保留 43 个历史脚本 | 仅占空间，不参与运行 | 确认无回溯需求后可整体删除 |
| 6 | `vtuser` 无 home 目录，`ProtectHome=yes` | 若后续功能需写 `~`，会失败 | 保持现状即可；如需写入须显式加 `ReadWritePaths` |
| 7 | 部署流程已变更：**线上目录为 `/opt/vouchertutor-v3`**，`/root/vouchertutor-v3` 仅为回滚快照 | 若沿用旧流程改 `/root` 下文件，**线上不生效** | 后续部署一律以 `/opt` 为准 |
| 8 | `vouchertutor-erp.service` 的 `ExecStart` 曾指向被移走的脚本 | 已在 03:12 修复并恢复文件 | 移脚本前须检查全部 unit 的 `ExecStart` |

---

## 九、变更来源

本版「对照 → 优化 → 部署」闭环的输入为上一轮核验的《权威开源素材清单》（31 个仓库，29 个通过）。对照结论：

- **可落地**：依据链分层、技术栈自证接口、前端依据展示——均已实现并上线。
- **仅作选型对照**：所有开源 UI 库 / 规则引擎 / OCR 框架。原因是本项目前端为**单文件零外链**、规则引擎为**自研无外部引擎**，因此 9 条开源引用全部标注 `relation = reference_only`、`integrated = false`，**不声称采用或集成**。
- **不可引用**：GitHub 上不存在中国票据 / 凭证方向的权威组织仓库，法规口径只能引原文；`invoice2data/invoice2data` 已 404；`kiegroup/drools` 仅为 fork，应指向 `apache/incubator-kie`。
