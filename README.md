<div align="center">

# 许愿板 WishBoard

**许愿式端到端硬件开发 Agent**

一句话构想 → 需求契约 → 选型 BOM → 可编辑原理图 → PCB → 制造文件 → 增量改版 → 闭环复验

参赛话题：**#嘉立创EDA AI生态热身赛**

</div>

---

## 这是什么

WishBoard 把“给我做一块 XX 板子”这种一句话需求，变成**能打样的真实工程**：直接写进嘉立创EDA专业版
的 `.eprj3` 工程，产出可继续手改的原理图、PCB、BOM 和全套制造文件；需求变了，就在原工程上
精准改版，不推倒重来。

典型的输入长这样：

> 做一个锂电池供电、Type-C 充电的 555 呼吸灯板，尺寸不超过 40×30mm，物料成本 15 元内。

## 为什么不是“又一个 AI 画板子”

| 常见做法 | WishBoard |
| --- | --- |
| 生成一张图 / 一段网表，不可编辑 | 直接写进 `.eprj3`，产物在 EDA 里可继续编辑 |
| 没有验收标准 | **需求契约**：每个功能落成可机检的断言 |
| 命令说成功就算成功 | **证据化执行**：must `saved:true` + 重载回读对账 |
| 改需求就重画 | **增量改版**：影响面分析 + 锁定约束守恒 |
| 器件靠模型幻觉 | **真实库身份**：`libraryUuid`+`uuid` / LCSC 编号 |

四个核心机制详见 [架构设计](docs/02-架构设计.md)。

## 仓库结构

```
├── README.md                 # 本文件
├── docs/
│   ├── 00-参赛信息.md         # 赛事要求、提交清单、合规红线
│   ├── 01-立项方案.md         # 目标用户、痛点、目标与非目标、风险
│   ├── 02-架构设计.md         # 分层、流水线、契约、证据链、改版引擎
│   ├── 03-验收表.md           # 目标验收表 + 核验模板
│   ├── 04-里程碑与开发记录.md   # 周计划 + 真实开发记录
│   └── 05-多模型兼容性.md      # 厂商矩阵与核验口径
├── src/wishboard/            # Agent 实现（开发中）
├── cases/                    # 可运行测试案例
└── tests/                    # 自动化测试
```

## 环境要求

| 依赖 | 版本 | 说明 |
| --- | --- | --- |
| 嘉立创EDA专业版 | ≥ 4.1.70 | CLI 内置于客户端；**浏览器版不支持** |
| easyeda CLI + daemon | v1.23.0+ | 官方 Agent 工具链，负责读写 `.eprj3` |
| EDA Agent Connector | 与 CLI 同版本 | `.eext` 扩展，导入 EDA 并开启「允许外部交互」 |
| Python | 3.11+ | 运行 Agent 本体 |
| 大模型 API | 任一 OpenAI 兼容厂商 | 见 [多模型兼容性](docs/05-多模型兼容性.md) |

## 安装

```bash
# 1) 装官方 EDA 工具链（CLI + daemon）
#    Windows: 下载 easyeda_windows_amd64.exe 放到 PATH 目录
#    macOS/Linux: 解压 easyeda_<os>_<arch> 放到 /usr/local/bin/easyeda

# 2) 在嘉立创EDA专业版导入 Connector
#    下载 easyeda-agent-connector.eext → 扩展 → 导入 → 开启「设置 → 允许外部交互」

# 3) 健康检查（应看到 daemon ok 且至少一个窗口连上）
easyeda health

# 4) 装 WishBoard
git clone <this-repo> && cd wishboard
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env      # 填 WISHBOARD_BASE_URL / WISHBOARD_MODEL / WISHBOARD_API_KEY
```

## 运行

```bash
# 一次性跑完整流水线
wishboard build "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 15 元内"

# 复跑某个案例（比赛核验用）
wishboard case run case1-555-breathing

# 增量改版
wishboard revise case1-555-breathing "追加按键调光，尺寸收紧到 35×25mm"
```

## 测试案例

| 案例 | 输入 | 预期结果 | 状态 |
| --- | --- | --- | --- |
| `case1-555-breathing` | 锂电池 + Type-C 充电 555 呼吸灯板 | 契约 4 类约束齐全；BOM 全部真实库身份；原理图过 ERC；PCB `drc passed:true`；Gerber/BOM/坐标/STEP 非空 | ⏳ |
| `case2-sensor-board` | I²C 传感器采集板 | 同上；且缺货时给替代料 | ⏳ |
| `case3-revision` | case1 追加按键调光 + 收紧尺寸 | 锁定约束 100% 守恒；未受影响器件 UUID 不变；回归断言通过 | ⏳ |

> 每个案例目录内含：需求原文、`contract.json`、运行命令、预期结果、`runs/` 证据留档。
> 状态说明：`✅ 已实现` / `🚧 开发中` / `⏳ 规划中`，本项目不虚标完成度。

## 目标验收表（摘要）

| 编号 | 验收项 | 状态 |
| --- | --- | --- |
| A1–A7 | 一句话 → 契约 → 选型 → 原理图 → PCB(DRC) → 制造文件 → 保存证据 | ⏳ |
| B1–B5 | 改版定位 / 最小重算 / **锁定约束守恒** / 回归 / 不推倒重来 | ⏳ |
| C1–C4 | 缺货降级 / 冲突不静默 / 失败可复现 / 假通过识别 | ⏳ |
| D1–D3 | 多厂商模型同样例实测 | ⏳ |
| E1–E5 | README / 案例 / 视频 / 话题 / 连续记录 | 🚧 |

完整表格与核验模板见 [目标验收表](docs/03-验收表.md)。

## 开发记录

从立项第一天起按功能点小步提交，历史见 Commit 记录，关键节点见
[里程碑与开发记录](docs/04-里程碑与开发记录.md)。

## 限制

- 当前聚焦 2 层板、中小规模电路；4 层板与高速信号未验证。
- 复杂板布线仍以人机协同为主，不做“任意复杂度全自动”。
- 工程必须由用户在 EDA 中打开（daemon 需有窗口连上），不支持纯无头运行。
- 提交前本 README 的状态标记会同步更新为真实完成度。

## 许可

本项目代码以 MIT 许可开源。依赖的 `easyeda` CLI / Connector 遵循其自身许可证
（Apache-2.0）。参赛作品知识产权归创作者所有。
