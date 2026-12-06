---
name: schematic-zone-beautify
description: 把嘉立创EDA专业版（EasyEDA Pro）原理图整理成「按功能分区 + 虚线框 + 中文标题」的版式：先用虚拟组建模功能模块，再跑确定性分区规划与重排（带断言与回滚），最后用官方 API 画分区框和标题。当用户要求原理图分区/加框/加标题/美化布局，或说“像示例那样框起来”时使用。
---

# 原理图分区美化

把一页散排的原理图，整理成**功能分区 + 虚线框 + 中文标题**的版式（对应官方示例里
「5V转3.3V电源降压去耦」「复位电路」那种画法）。

## 何时用

- 用户要求"原理图要分区""加框框起来""加标题""美化布局"
- 一页上器件已放好、也连通了，但排布是落块/自动布线留下的散排
- 要为交付文档、演示视频准备能看清结构的原理图

## 核心事实（先读，避免走错路）

| 事实 | 含义 |
| --- | --- |
| **分区归属的单一事实源是「虚拟组」** | `sch group create` 建的组。`sch zones set` 的认领**只**给 `autolayout --engine template` 用，不驱动画框 |
| **画框/标题只经官方 API** | `sch zone-draw`（读活体组反推框）或 `sch frame apply`（自备 JSON）。不手搓 GUI |
| **规划是确定性的** | 同一输入同一输出；`zone-plan` / `zone-arrange` 默认 dry-run，先看 `verdict` |
| **A4 域固定** | margin 28 / gutter 12 / title band 30。装不下的出路是**区内收敛或拆页**，不建议换纸 |
| **坐标 y-UP raw** | 单位 0.01 inch；`frame` JSON 的 `titleX/titleY` 是文字**左上角**锚点 |

## 前置条件（缺一不可）

```powershell
# 1) 窗口必须连上 daemon
easyeda health     # 必须看到 windows 非空；windows:[] = 环境未就绪
```

**2) 状态目录必须可写。** daemon 默认往 `~/.easyeda-agent/{workflow,checkpoints,audit}` 写；
若被沙箱或 ACL 拦住（报 `mkdir ... Access is denied` 或 `open ...json.tmp: Access is denied`），
把状态目录重定向到可写位置，**并且 daemon 与每一次 CLI 调用都要带同一组环境变量**：

```powershell
$ws = "<可写目录>\.easyeda-state"
$env:EASYEDA_WORKFLOW_DIR    = "$ws\workflow"
$env:EASYEDA_CHECKPOINT_DIR  = "$ws\checkpoints"
$env:EASYEDA_AUDIT_DIR       = "$ws\audit"
```

> 为什么强调"每次都要带"：每个新 shell 都是新进程，只给 daemon 设过、后续 CLI 调用没设，
> 会继续写默认路径并再次失败。每次 pwsh 调用都是独立的。

没有 checkpoint 就意味着**没有回滚**，美化属于批量改动，不要在没有 checkpoint 的情况下动手。

## 流程（六步）

### 第 1 步：建模功能分区

按功能把器件分组，一组建一个虚拟组。组名用英文短名，成员用位号：

```powershell
easyeda sch group create --project <工程> --members U1,R4,R6,R7,C3 --name CHG
easyeda sch group create --project <工程> --members U2,U3,C2     --name PWR_PATH
```

一个位号在一页里只能属于一个组。**组一旦建立，就是画框的依据**。

### 第 2 步：先看布局现状

```powershell
easyeda sch clusters --project <工程>
```

重点看两列：**「体积」vs「本体」**。实测中一个本体 21×9 的电容，体积能到 125×22——
被自己的 marker/桩线撑大好几倍。这是后面装不下的主因。

### 第 3 步：分区规划（只算不动）

```powershell
easyeda sch zone-plan --project <工程>
```

看这一行的六项，**必须全 0**：

```
validation: sheetOverflow=0 partitionOverlap=0 titleBlockHits=0
            moduleOutsideZone=0 labelCollisions=0
```

`partitionOverlap` 不为 0 通常说明各组成员在版面上互相交错——不是框画得不好，
是件本身交叠，必须重排（第 4 步）。

### 第 4 步：确定性重排（默认 dry-run）

```powershell
easyeda sch zone-arrange --project <工程>          # 先看 verdict
easyeda sch zone-arrange --project <工程> --apply  # 通过后落地
```

看两件事：phase A 的收敛后框尺寸（如 `653×568 → 333×393`）、phase B 的分区落位与
`verdict: pass`。

`--apply` 的执行序自带保护：**断言①（删除集=重建集）→ 页级净化 → 逐件落位重连 →
断言②（曾连接 pin 仍连接）→ layout-lint + bridge-check → save**，任一红逐步回滚。

### 第 5 步：画框 + 标题

```powershell
easyeda sch zone-draw --project <工程>            # 读活体组反推框并画虚线框 + 标签
easyeda sch frame check --project <工程>          # 只读复核框几何
```

需要自定义框（指定 id/标题/颜色/线型）时用 `sch frame apply --from frames.json`：

```json
{"schemaVersion":1,"documentId":"<页面uuid>","frames":[
  {"id":"CHG","title":"锂电池充电管理","rect":{"minX":30,"minY":402,"maxX":363,"maxY":795},
   "titleX":34,"titleY":790,"fontSize":20,"color":"#AA00AA","lineType":1}]}
```

`lineType:1` = 虚线；`fontSize:20` = 0.2 inch 标题；工程色惯例 `#AA00AA`。
`rect` 自动兜住成员时优先用 `zone-draw`，手写 `rect` 仅用于需要精确对位/对外交付图。

### 第 6 步：验收

```powershell
easyeda sch layout-lint --project <工程>
easyeda sch check      --project <工程>
easyeda sch bridge-check --project <工程>
easyeda sch save       --project <工程>     # 必须 saved:true
easyeda sch read       --project <工程>     # 回读：器件数/网络数/悬空引脚/check
```

判据：悬空引脚 0、`check passed:true`、`saved:true`、分区框六项 validation 全 0。
截图或 SVG 只能作展示，不替代这些回读证据。

## 已知坑（实测，按出现频率）

1. **`zone-arrange --apply` 在断言①红掉**：
   `U1 pin2 经普通导线直连(树上无标记)—— 重建指令盖不住它,拒绝`。
   原因：该 pin 是**普通导线直连**，不是「桩线 + 标记」结构，重建无法复现。
   修法：把直连改成带标记的桩线——
   `sch disconnect --pin U1:2` 然后 `sch connect --pin U1:2 --kind net_label --net <原网络> --direction left|right`，
   再重跑。方向必须用 `sch connect` 指定；`autoconnect` 自己打分选方向，不接受 `--direction`。
2. **组被 marker 撑得过大**：本体 21 高的电容组高 134。先 `sch destagger`（批量消 marker 重叠）
   或改标签方向，再跑规划；否则 A4 装不下。
3. **分区重叠不是画框问题**：`partitionOverlap>0` 说明成员体积本身交错，只能挪件。
4. **`sch zones set` 不驱动画框**：别把它当成"分区定义"来理解，它只是 autolayout 的落位提示。
5. **坐标是 y-UP**：写 `frame` JSON 时 `minY` 小的是**视觉下方**，标题锚点取框的左上角
   （即 `minX` 稍大、`maxY` 稍小）。
6. **一次只动一页**：跨页组是配置错误，工具会直接拒绝。

## 反模式

- 用 GUI 手动拖框：不可复现、无法进版本库、下次改版全丢
- 在没 checkpoint 的会话里跑 `--apply`：批量改动失败后无路可退
- 为了让 validation 变绿而缩小 box 或放宽 margin：等于把判据改废
- 把 `partitionOverlap` 报错当成"再调调框位置"：那是件交叠，必须重排

## 自动化入口

`scripts/beautify.py` 把上面六步串成一条命令，适合重复执行或在 CI/自动轮次里跑：

```bash
python skills/schematic-zone-beautify/scripts/beautify.py \
  --project wishboard-case1-555 \
  --spec cases/case1-555-breathing/zones.json \
  --apply
```

`zones.json` 形如：

```json
{"modules":[
  {"name":"CHG","zone":"left-top","members":["U1","R4","R6","R7","C3"],"title":"锂电池充电管理"},
  {"name":"PWR_PATH","zone":"right-top","members":["U2","U3","C2"],"title":"电源路径切换"}
]}
```

脚本按「建组 → 认领 → zone-plan 校验 → zone-arrange → zone-draw → 回读验收」顺序执行，
**任何一步判据不达标就停下并打印原始输出**，不会把失败包装成成功。
