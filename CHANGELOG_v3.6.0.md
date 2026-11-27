# VoucherTutor v3.6.0 — 依据链可核验版

发布日期：2026-11-06 02:59（UTC+8）
部署地址：http://1.95.116.232:5000（华为云 ECS · 西南-贵阳一）
服务状态：systemd `vouchertutor` active，`/api/v1/health` 200
部署清单：`release/DEPLOY_MANIFEST.md`

## 本版主题

把「凭什么这么判」从口头表述变成**可查询、可核验、可自证**的系统能力。
判定逻辑零改动（`expr`/`tier`/`severity`/`weight` 一字未动），回归同分。

## 本版改动清单

| # | 层次 | 改动 | 验证结果 |
|---|---|---|---|
| 1 | 数据 `data/rules.json` | 修 R046 `clause_id` 重号（`CAS-HOT-002` → `CAS-HOT-006`）；补 R900/R901/R902 空编号；补 3 条空依据并如实声明「工程兜底」；R044 补书名号；75 条全部新增 `basis_type` | 条数 75 / id 唯一 75 / 编号非空 75 / 无重号 / 依据非空 75 |
| 2 | 引擎 `core/rules.py` | 新增 `BASIS_LAYERS` 五层分层、`is_law_name()` 法规名识别（白名单 + 单据名黑名单）、`basis_audit()` 依据体检、`law_summary` 诚实字段；台账增加「依据类型」列 | 分层 law 7 / policy 49 / baseline 7 / practice 9 / engineering 3；覆盖率 1.0 |
| 3 | 接口 `app.py` | 新增 `GET /api/v1/rules/audit`、`GET /api/v1/system/stack`；`_scan_third_party()` 用 AST 区分必需 / 可选依赖 | 必需第三方 0、核心链路零依赖 True、前端外链 0、9 条开源引用全部 `integrated=false` |
| 4 | 前端 `static/index.html` | 台账页新增「依据分层体检」卡（4 KPI + 5 层可核性表 + 法规反向索引 + 黄色如实披露）；台账表加「依据类型」列 | 单文件零外链 275,397 B，Playwright 截图验收无错乱 |

## 依据分层口径

| 层 | 中文名 | 条数 | 占比 |
|---|---|---|---|
| `law` | 法规 / 准则原文 | 7 | 9.3% |
| `policy` | 企业内部制度 | 49 | 65.3% |
| `baseline` | 通用企业基线 | 7 | 9.3% |
| `practice` | 会计实务通行做法 | 9 | 12.0% |
| `engineering` | 工程兜底 | 3 | 4.0% |

## 回归指标

- 误报探针：**15/15**
- 留出集 30 题：**28/30**（与 v3.5.3 基线同分、同两条失败项 H06 红字冲销 / H19 期间合理性，零误伤）
- 上线冒烟 6 项：**6/6**
- 清理后外网复验 6 项：**6/6**

## 目录治理

- 归档后删除 43 个 `*.bak*` + 8 个历史 `backup-*` 目录 + 4 个 `app.py.bak-*`（两个归档包可完整还原）
- 40 个历史脚本移入 `_devscripts/`，根目录只剩 `app.py` + `config.py`
- 10 个 CP866 乱码文件名还原为中文（`参赛材料/`、`答辩冲刺包.md`、`答辩PPT/` 等）
- 应用目录 84 MB → **67 MB**，根目录条目 60+ → **17**

---

# 运行形态安全加固（v3.6.0 补丁 P1）

判定逻辑零改动，本次只改「服务怎么跑、文件谁能读」，业务行为与上表回归指标完全一致。

## 改动 1：服务脱离 root 运行

| 项 | 加固前 | 加固后 |
|---|---|---|
| 运行账号 | `User=root`（uid=0） | `User=vtuser`（uid=945 / gid=944，`nologin`、无 home） |
| 部署目录 | `/root/vouchertutor-v3`（父目录 550，非 root 不可进入） | `/opt/vouchertutor-v3` |
| 有效能力集 | 全量 | `CapabilityBoundingSet=` 清空，实测 `CapEff=0000000000000000` |
| 文件系统 | 可写全盘 | `ProtectSystem=strict` + `ProtectHome=yes`，仅 `ReadWritePaths=/opt/vouchertutor-v3/data /opt/vouchertutor-v3/out` 可写 |
| 新建文件掩码 | 默认 0022（组/其他可读） | `UMask=0077`（实测新建文件 600） |
| 其他 | — | `NoNewPrivileges=yes`、`PrivateTmp=yes`、`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`、`SystemCallArchitectures=native` |

两个 unit（`vouchertutor.service` 5000、`vouchertutor-erp.service` 9000）同构加固，unit 文件已留档 `release/v3.6.0/*.service`。

`systemd-analyze security` 评分：加固后 **3.0 OK**（原为 `UMask=0027` 扣分项，改 `0077` 后消除）。

## 改动 2：权限分层

| 路径 | 属主 | 权限 | 说明 |
|---|---|---|---|
| `/opt/vouchertutor-v3/*.py`、`core/`、`static/`、`data/rules.json` | `root:vtuser` | 640 / 750 | 服务只读，自身无法改写代码 |
| `/opt/vouchertutor-v3/data/`（含 db） | `vtuser:vtuser` | 750 / 600 | 运行期唯一可写区 |
| `/opt/vouchertutor-v3/out/` | `vtuser:vtuser` | 750 | 导出产物目录 |
| `/etc/vouchertutor.env` | `root:vtuser` | 640 | 15 个凭据键，服务组只读，其他用户不可读 |

## 改动 3：两处缺陷修正

1. **`erp_receiver.py` 被误移（高危）**：上一轮目录治理把根目录脚本移入 `_devscripts/` 时，误将 `erp_receiver.py` 当作历史脚本移走，而它正是 `vouchertutor-erp.service` 的 `ExecStart` 目标——进程靠内存存活，一旦重启即无法拉起。已移回 `/opt/vouchertutor-v3/erp_receiver.py`，并同步恢复回滚快照中的副本。**教训已写入部署清单：移动任何脚本前必须检查全部 systemd unit 的 `ExecStart`。**
2. **路径脱敏硬编码失效**：`/api/v1/vouchers` 返回的 `db_path` 原为 `.replace("/root/vouchertutor-v3", "<APP_ROOT>")`，目录迁移到 `/opt` 后替换失效，会外泄绝对路径。已改为 `os.path.dirname(os.path.abspath(__file__))` 动态推导，实测输出 `<APP_ROOT>/data/vouchertutor.db`。

## 验收

| 项 | 结果 |
|---|---|
| 影子启动（`runuser -u vtuser`，PORT=5099，不影响线上） | health ok / 75 条规则 / 首页 275,397 B / LLM real |
| 进程实际身份 | `Uid=945`、`Gid=944`、`CapEff=0` |
| 写路径核验 | db / 日志 / out 全部由 `vtuser` 写入，无一条 `Permission denied` |
| 隔离性 | `runuser -u vtuser -- ls /root` → `Permission denied` |
| 外网复验 6 项 | **6/6**（迁移后一次、脱敏修补后一次，均全过） |

## 回滚

三级方案（L1 单服务回退 / L2 恢复 root 形态 unit / L3 整体回退到 `/root/vouchertutor-v3` 快照）及 7 项备份清单见 `release/DEPLOY_MANIFEST.md` 第七章。回滚备份包括 `/root/vouchertutor.service.bak-root`、`/root/vouchertutor-erp.service.bak-root`、`/root/app.py.pre-pathfix`、`/root/vouchertutor-v3/`（65 MB 完整快照）。

---

## 已知未修（下一版）

> **追溯标注（2026-11-06 11:55）**：以下三条已在 **v3.7.0** 全部处理，详见
> `release/v3.7.0/CHANGELOG.md`。原文保留作为 v3.6.0 当时的状态记录，不再是当前待办。

- `articles_missing`：`企业会计准则`、`现金管理暂行条例` 只引法名未引条号，需补齐具体条号。 → **v3.7.0 已补齐**（另纠正 R005 / R049 两处引用错误，`articles_missing` 实测为空）。
- 留出集 H06 红字冲销、H19 期间合理性两条失败项，需单独立项。 → **v3.7.0 已修复**（R005 严重度、未来日期阈值），留出集 30/30，但该集自本版起已烧穿，见 `EVALSET_ERRATA.md`。
- `/etc/vouchertutor.env` 仍是 15 个凭据键共用一份文件，建议后续按最小权限原则拆分 AK（如 OBS 只给指定 bucket 的读写、LLM 只给单模型调用），并用 systemd `LoadCredential=` 替代 `EnvironmentFile=`。 → **v3.7.0 已完成 `LoadCredential=` 改造**、消除第二份重复 `.env`、文件收紧到 `600 root:root`；仅「最小权限拆分 AK」因需华为云 IAM 控制台操作而保留。
