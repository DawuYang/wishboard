"""许愿板 WishBoard —— 许愿式端到端硬件开发 Agent。

本包当前实现 **S0 需求契约层**：把一句话硬件需求固化成可机检、可对账的契约。

用法::

    from wishboard import parse, render_markdown

    contract = parse("锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 15 元内")
    print(contract.to_json())
    print(render_markdown(contract))

命令行::

    python -m wishboard contract "<一句话需求>"
    python -m wishboard contract --file req.txt --json out.json
    python -m wishboard render "<一句话需求>"
"""

from __future__ import annotations

from .contract import (
    DEFAULT_LAYERS,
    MIN_BOARD_AREA_MM2,
    MIN_BOARD_SIDE_MM,
    SUPPORTED_LAYERS,
    ConstraintConflict,
    Contract,
    ContractInvalid,
    Cost,
    FunctionSpec,
    Interface,
    Mechanical,
    NeedInfo,
    Power,
    Question,
    WishBoardError,
)
from .intake import parse
from .render import render_markdown, write_markdown

__version__ = "0.1.0"

__all__ = [
    "Contract",
    "Power",
    "FunctionSpec",
    "Interface",
    "Mechanical",
    "Cost",
    "WishBoardError",
    "ContractInvalid",
    "NeedInfo",
    "ConstraintConflict",
    "Question",
    "DEFAULT_LAYERS",
    "SUPPORTED_LAYERS",
    "MIN_BOARD_SIDE_MM",
    "MIN_BOARD_AREA_MM2",
    "parse",
    "render_markdown",
    "write_markdown",
    "__version__",
]
