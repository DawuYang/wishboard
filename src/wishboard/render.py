"""契约 → Markdown 验收表。

S0 的产物除了机读的 ``contract.json``，还需要一份人能快速复核的验收表：
每条功能都落成可机检断言，四类约束一眼看全，``locked[]`` 单独列出供改版对账。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .contract import Contract, FunctionSpec

__all__ = ["render_markdown", "write_markdown"]


def _cell(value: Any) -> str:
    """Markdown 表格单元转义：竖线会破坏表格，换行压成空格。"""
    if value is None:
        return "—"
    text = str(value)
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")


def _function_row(function: FunctionSpec) -> str:
    return f"| {_cell(function.id)} | {_cell(function.desc)} | `{_cell(function.assert_)}` |"


def render_markdown(contract: Contract) -> str:
    """把需求契约渲染成中文 Markdown 验收表。"""
    mechanical = contract.mechanical
    width, height = mechanical.max_size_mm
    power = contract.power
    cost = contract.cost

    lines: list[str] = [
        f"# 需求契约：{contract.project}",
        "",
        "> 由 WishBoard S0 需求契约层生成。功能列中的断言均可被脚本判定，"
        "改版时 `locked[]` 逐项对账。",
        "",
        "## 1. 供电",
        "",
        "| 项目 | 约束 |",
        "| --- | --- |",
        f"| 输入电源 | {_cell(power.input)} |",
        f"| 板载电池 | {_cell(power.battery)} |",
        f"| 派生电源轨 | {_cell('、'.join(power.rails) if power.rails else '无')} |",
        "",
        "## 2. 功能（可机检断言）",
        "",
        "| 编号 | 功能 | 验收断言 |",
        "| --- | --- | --- |",
    ]
    lines.extend(_function_row(function) for function in contract.functions)
    lines.extend(
        [
            "",
            "## 3. 接口",
            "",
            "| 编号 | 类型 | 角色 |",
            "| --- | --- | --- |",
        ]
    )
    if contract.interfaces:
        lines.extend(
            f"| {_cell(interface.id)} | {_cell(interface.type)} | {_cell(interface.role)} |"
            for interface in contract.interfaces
        )
    else:
        lines.append("| — | 无接插件（板载供电） | — |")

    mounting = "、".join(str(item) for item in mechanical.mounting) if mechanical.mounting else "无"
    lines.extend(
        [
            "",
            "## 4. 机械",
            "",
            "| 项目 | 约束 |",
            "| --- | --- |",
            f"| 最大外形 | {_cell(f'{width}×{height}mm')} |",
            f"| 板层数 | {mechanical.layers} 层 |",
            f"| 安装孔 | {_cell(mounting)} |",
            "",
            "## 5. 成本",
            "",
            "| 项目 | 约束 |",
            "| --- | --- |",
            f"| 单板物料上限 | {cost.bom_max_cny} 元 |",
            f"| 打样数量 | {cost.qty} 片 |",
            "",
            "## 6. 锁定约束（改版必须守恒）",
            "",
        ]
    )
    if contract.locked:
        for index, item in enumerate(contract.locked, start=1):
            rendered = (
                item
                if isinstance(item, str)
                else json.dumps(item, ensure_ascii=False, sort_keys=True)
            )
            lines.append(f"{index}. `{_cell(rendered)}`")
    else:
        lines.append("（无锁定约束）")

    lines.extend(
        [
            "",
            "---",
            "",
            f"> 共 {len(contract.functions)} 条功能断言、{len(contract.interfaces)} 个接口；"
            "缺口与冲突一律显式抛出，不用默认值糊过去。",
            "",
        ]
    )
    return "\n".join(lines)


def write_markdown(path: Path | str, contract: Contract) -> Path:
    """把 Markdown 验收表写到文件（UTF-8），返回目标路径。"""
    target = Path(path)
    if target.parent != Path(""):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_markdown(contract), encoding="utf-8")
    return target
