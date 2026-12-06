"""WishBoard S0 需求契约层：数据模型与校验。

需求契约是 S0 阶段唯一的产物，把一句话需求固化成**可机检、可对账**的结构化约束。
schema 见 ``docs/02-架构设计.md`` 第 3 节，验收口径见 ``docs/03-验收表.md`` 的
A1（四类约束齐全）、A2（缺口主动追问）、C2（冲突不静默）。

本模块只负责“定义 + 校验”，不解析自然语言（见 ``intake.py``），也不做渲染
（见 ``render.py``）。失败必须显式区分三种，**绝不能用默认值糊过去**：

- ``ContractInvalid``：结构不合法，例如 ``functions`` 为空、``assert`` 是空串、
  尺寸不是两个正数、``assert`` 只有形容词而无法机判；
- ``NeedInfo``：关键信息缺失，例如没给尺寸上限、没给成本上限。异常携带
  ``questions`` 列表，说明“缺什么”以及“为什么必须问”；
- ``ConstraintConflict``：约束自相矛盾，例如 ``bom_max_cny <= 0``、层数非法、
  尺寸上限小于器件需求。

``assert`` 是 Python 关键字，模型内部字段名为 ``assert_``，序列化时写回
``"assert"``，与架构文档的 JSON 完全一致。
"""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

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
]

#: 未指定层数时的工程缺省值。依据 README「限制」：当前聚焦 2 层板，
#: 所以这里缺省 2 层属于已声明的工程约束，而不是对用户信息的臆造。
DEFAULT_LAYERS = 2

#: 本流水线支持的板层数（嘉立创常规工艺 + 项目聚焦范围）。
SUPPORTED_LAYERS = frozenset({1, 2, 4, 6, 8})

#: 板子短边下限（mm）。Type-C 连接器本体约 8.9×7.4mm，短边太小板子一定放不下。
MIN_BOARD_SIDE_MM = 10.0

#: 板子面积下限（mm²）。555 + 充电管理 + 连接器的最小可用面积经验值。
MIN_BOARD_AREA_MM2 = 200.0

#: ``assert`` 可机判的判定口径：含阿拉伯数字，或含比较/容差符号。
_ASSERT_JUDGEABLE = re.compile(r"[0-9]|[<>≤≥=±≠]")

_TOP_KEYS = ("project", "power", "functions", "interfaces", "mechanical", "cost", "locked")
_POWER_KEYS = ("input", "battery", "rails")
_FUNC_KEYS = ("id", "desc", "assert")
_IFACE_KEYS = ("id", "type", "role")
_MECH_KEYS = ("max_size_mm", "layers", "mounting")
_COST_KEYS = ("bom_max_cny", "qty")

Number = int | float


# --------------------------------------------------------------------------- #
# 三类失败 + 追问对象
# --------------------------------------------------------------------------- #


class WishBoardError(Exception):
    """契约层错误基类。"""

    #: 附加说明（例如“模型不可用，已退回规则解析”），由上层按需填充。
    note: str = ""


class ContractInvalid(WishBoardError):
    """结构不合法：字段缺失/类型不对/断言不可机判等。"""


class ConstraintConflict(WishBoardError):
    """约束自相矛盾：成本、层数、尺寸与器件需求冲突等。"""

    def __init__(self, conflicts: str | list[str]):
        if isinstance(conflicts, str):
            conflicts = [conflicts]
        self.conflicts: list[str] = list(conflicts)
        super().__init__("；".join(self.conflicts))


class Question(str):
    """一条必须向用户追问的信息。

    本身是可直接打印的问题文本（``str`` 子类，方便拼接与断言），
    另带 ``field``（缺哪个字段）和 ``why``（为什么必须问）两个属性，
    便于程序化处理与结构化输出。
    """

    field: str
    why: str

    def __new__(cls, field: str, question: str, why: str) -> "Question":
        text = question.strip()
        if not text:
            raise ValueError("追问文本不能为空")
        instance = super().__new__(cls, text)
        instance.field = field
        instance.why = why
        return instance

    @property
    def question(self) -> str:
        """问题文本（``str(self)`` 的显式别名）。"""
        return str(self)

    def to_dict(self) -> dict[str, str]:
        return {"field": self.field, "question": str(self), "why": self.why}


class NeedInfo(WishBoardError):
    """关键信息缺失：必须追问用户，不能编造默认值。"""

    def __init__(self, questions: "Question | str | list[Question | str]"):
        if isinstance(questions, (Question, str)):
            questions = [questions]
        self.questions: list[Question | str] = list(questions)
        super().__init__("需要补充信息：" + " / ".join(str(item) for item in self.questions))


# --------------------------------------------------------------------------- #
# 数据模型（与 docs/02-架构设计.md §3 一一对应）
# --------------------------------------------------------------------------- #


@dataclass
class Power:
    """供电约束。``input`` 是输入电源，``battery`` 是板载电池，``rails`` 是派生电源轨。"""

    input: str
    battery: str | None = None
    rails: list[str] = field(default_factory=list)


@dataclass
class FunctionSpec:
    """一条可验收功能。

    ``assert_`` 在 JSON 中写作 ``"assert"``（Python 关键字不能直接作字段名），
    且必须是可机器判定的文本（含数字或比较符）。
    """

    id: str
    desc: str
    assert_: str


@dataclass
class Interface:
    """对外接口 / 接插件。"""

    id: str
    type: str
    role: str = "unspecified"


@dataclass
class Mechanical:
    """机械约束。``max_size_mm`` 为 ``[长, 宽]``，``layers`` 为板层数。"""

    max_size_mm: list[Number]
    layers: int = DEFAULT_LAYERS
    mounting: list[Any] = field(default_factory=list)


@dataclass
class Cost:
    """成本约束。``bom_max_cny`` 为单板物料上限（元），``qty`` 为打样数量。"""

    bom_max_cny: Number
    qty: int = 1


@dataclass
class Contract:
    """一句话需求的可机检契约（S0 产物）。

    构造后请调用 :meth:`validate`；从 JSON 重建请用 :meth:`from_dict` /
    :meth:`from_json`，它们会自动跑同一套校验。
    """

    project: str
    power: Power
    functions: list[FunctionSpec]
    interfaces: list[Interface]
    mechanical: Mechanical
    cost: Cost
    locked: list[Any] = field(default_factory=list)

    # ---------------------------- 序列化 ---------------------------- #

    def to_dict(self) -> dict[str, Any]:
        """转成与架构文档一致的纯 JSON 结构。"""
        return {
            "project": self.project,
            "power": {
                "input": self.power.input,
                "battery": self.power.battery,
                "rails": list(self.power.rails),
            },
            "functions": [
                {"id": item.id, "desc": item.desc, "assert": item.assert_}
                for item in self.functions
            ],
            "interfaces": [
                {"id": item.id, "type": item.type, "role": item.role}
                for item in self.interfaces
            ],
            "mechanical": {
                "max_size_mm": [
                    self.mechanical.max_size_mm[0],
                    self.mechanical.max_size_mm[1],
                ],
                "layers": self.mechanical.layers,
                "mounting": deepcopy(self.mechanical.mounting),
            },
            "cost": {
                "bom_max_cny": self.cost.bom_max_cny,
                "qty": self.cost.qty,
            },
            "locked": deepcopy(self.locked),
        }

    def to_json(self, *, indent: int = 2) -> str:
        """转成 JSON 文本（中文不转义，便于人工复核与留档）。"""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_json(cls, text: str) -> "Contract":
        """从 JSON 文本重建契约并校验。"""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ContractInvalid(f"契约 JSON 语法错误：{exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> "Contract":
        """从字典重建契约：结构校验 → 缺失追问 → 冲突检测。"""
        return cls._build(data)

    # ---------------------------- 校验 ---------------------------- #

    def validate(self) -> "Contract":
        """对已构造的契约重跑同一套校验（结构 + 冲突），通过则返回自身。"""
        Contract._build(self.to_dict(), source="契约")
        return self

    @classmethod
    def _build(cls, data: Any, *, source: str = "契约") -> "Contract":
        payload = _ensure_mapping(data, source)
        _strict_keys(payload, _TOP_KEYS, source)

        # ---- 第一层：结构硬错误（属于“契约写错了”，必须先报）----
        if "project" not in payload:
            raise ContractInvalid(f"{source} 缺少 project（项目标识）")
        project = _nonempty_str(payload["project"], "project")

        if "functions" not in payload:
            raise ContractInvalid("契约缺少 functions（至少需要一条可验收功能）")
        functions = _parse_functions(payload["functions"], "functions")

        # ---- 第二层：关键信息缺失（属于“用户还没说”，追问而不是编默认值）----
        questions: list[Question] = []
        if "power" not in payload:
            questions.append(
                Question(
                    "power",
                    "这块板子靠什么供电（电池 / USB / Type-C / 适配器）？",
                    "供电方式决定充电管理、稳压与保护电路，不能用默认值替代",
                )
            )
        if "mechanical" not in payload:
            questions.append(_size_question())
        else:
            mech_raw = _ensure_mapping(payload["mechanical"], "mechanical")
            _strict_keys(mech_raw, _MECH_KEYS, "mechanical")
            if "max_size_mm" not in mech_raw:
                questions.append(_size_question())

        if "cost" not in payload:
            questions.append(_cost_question())
        else:
            cost_raw = _ensure_mapping(payload["cost"], "cost")
            _strict_keys(cost_raw, _COST_KEYS, "cost")
            if "bom_max_cny" not in cost_raw:
                questions.append(_cost_question())
        if questions:
            raise NeedInfo(questions)

        # ---- 第三层：完整解析 + 语义冲突检测 ----
        contract = cls(
            project=project,
            power=_parse_power(payload["power"]),
            functions=functions,
            interfaces=_parse_interfaces(payload.get("interfaces", [])),
            mechanical=_parse_mechanical(payload["mechanical"]),
            cost=_parse_cost(payload["cost"]),
            locked=_parse_locked(payload.get("locked", [])),
        )
        conflicts = _detect_conflicts(contract)
        if conflicts:
            raise ConstraintConflict(conflicts)
        return contract


# --------------------------------------------------------------------------- #
# 通用校验小工具
# --------------------------------------------------------------------------- #


def _ensure_mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractInvalid(f"{where} 必须是 JSON 对象，实际是 {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise ContractInvalid(f"{where} 的字段名必须是字符串，实际是 {type(key).__name__}")
    return value


def _strict_keys(mapping: dict[str, Any], allowed: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(mapping) - set(allowed))
    if unknown:
        raise ContractInvalid(
            f"{where} 含未知字段：{', '.join(unknown)}（schema 见 docs/02-架构设计.md 第 3 节）"
        )


def _nonempty_str(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise ContractInvalid(f"{where} 必须是非空字符串，实际是 {type(value).__name__}")
    if not value.strip():
        raise ContractInvalid(f"{where} 不能为空字符串")
    return value


def _number(value: Any, where: str) -> Number:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractInvalid(f"{where} 必须是数字，实际是 {type(value).__name__}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ContractInvalid(f"{where} 必须是有限数字")
    return value


def _block_int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractInvalid(f"{where} 必须是整数，实际是 {type(value).__name__}")
    return value


def _json_copy(value: Any, where: str) -> Any:
    """按 JSON 规范复制一份值：顺序不变，tuple 归一化为 list，保证往返相等。"""
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ContractInvalid(f"{where} 必须由可 JSON 序列化的值组成：{exc}") from exc


def _check_assert(value: Any, where: str) -> str:
    text = _nonempty_str(value, where)
    if not _ASSERT_JUDGEABLE.search(text):
        raise ContractInvalid(
            f"{where} 必须可机器判定（含数字或比较符，例如 \"LED 亮度周期 2.0±0.5s\"），"
            f"纯形容词无效：{text!r}"
        )
    return text


def _size_question() -> Question:
    return Question(
        "mechanical.max_size_mm",
        "这块板子的最大外形尺寸是多少（长×宽，毫米）？",
        "尺寸上限决定布局与器件选型，编造默认值会直接导致方案不可打样（验收 A2 明确禁止）",
    )


def _cost_question() -> Question:
    return Question(
        "cost.bom_max_cny",
        "单板物料成本上限是多少（元）？",
        "成本上限决定选型范围与替代料策略，不能用默认值替代（验收 C2 要求冲突不静默）",
    )


# --------------------------------------------------------------------------- #
# 各段落校验
# --------------------------------------------------------------------------- #


def _parse_power(value: Any) -> Power:
    raw = _ensure_mapping(value, "power")
    _strict_keys(raw, _POWER_KEYS, "power")
    if "input" not in raw:
        raise ContractInvalid("power 缺少 input（供电输入），例如 \"usb-c-5v\"")
    power_input = _nonempty_str(raw["input"], "power.input")

    battery = raw.get("battery")
    if battery is not None:
        battery = _nonempty_str(battery, "power.battery")

    rails_raw = raw.get("rails", [])
    if not isinstance(rails_raw, list):
        raise ContractInvalid("power.rails 必须是字符串数组")
    rails = [_nonempty_str(item, f"power.rails[{index}]") for index, item in enumerate(rails_raw)]
    return Power(input=power_input, battery=battery, rails=rails)


def _parse_functions(value: Any, where: str) -> list[FunctionSpec]:
    if not isinstance(value, list) or not value:
        raise ContractInvalid(f"{where} 必须是非空数组（至少一条可验收功能），不允许用默认值占位")

    functions: list[FunctionSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        location = f"{where}[{index}]"
        raw = _ensure_mapping(item, location)
        _strict_keys(raw, _FUNC_KEYS, location)
        for key in _FUNC_KEYS:
            if key not in raw:
                raise ContractInvalid(f"{location} 缺少字段 {key}")
        function_id = _nonempty_str(raw["id"], f"{location}.id")
        if function_id in seen:
            raise ContractInvalid(f"{location}.id 重复：{function_id}")
        seen.add(function_id)
        desc = _nonempty_str(raw["desc"], f"{location}.desc")
        assertion = _check_assert(raw["assert"], f"{location}.assert")
        functions.append(FunctionSpec(id=function_id, desc=desc, assert_=assertion))
    return functions


def _parse_interfaces(value: Any) -> list[Interface]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ContractInvalid("interfaces 必须是数组（可以为空）")

    interfaces: list[Interface] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        location = f"interfaces[{index}]"
        raw = _ensure_mapping(item, location)
        _strict_keys(raw, _IFACE_KEYS, location)
        if "id" not in raw:
            raise ContractInvalid(f"{location} 缺少 id")
        if "type" not in raw:
            raise ContractInvalid(f"{location} 缺少 type")
        interface_id = _nonempty_str(raw["id"], f"{location}.id")
        if interface_id in seen:
            raise ContractInvalid(f"{location}.id 重复：{interface_id}")
        seen.add(interface_id)
        interface_type = _nonempty_str(raw["type"], f"{location}.type")
        role = (
            _nonempty_str(raw["role"], f"{location}.role")
            if "role" in raw
            else "unspecified"
        )
        interfaces.append(Interface(id=interface_id, type=interface_type, role=role))
    return interfaces


def _parse_mechanical(value: Any) -> Mechanical:
    raw = _ensure_mapping(value, "mechanical")
    _strict_keys(raw, _MECH_KEYS, "mechanical")
    if "max_size_mm" not in raw:
        # 正常情况下已被 NeedInfo 拦截，这里是直接调用 _parse_mechanical 时的兜底。
        raise ContractInvalid("mechanical 缺少 max_size_mm（尺寸上限必须由用户给出）")
    size = _parse_size(raw["max_size_mm"], "mechanical.max_size_mm")
    layers = _block_int(raw.get("layers", DEFAULT_LAYERS), "mechanical.layers")
    mounting = _json_copy(raw.get("mounting", []), "mechanical.mounting")
    if not isinstance(mounting, list):
        raise ContractInvalid("mechanical.mounting 必须是数组")
    return Mechanical(max_size_mm=size, layers=layers, mounting=mounting)


def _parse_size(value: Any, where: str) -> list[Number]:
    if not isinstance(value, (list, tuple)):
        raise ContractInvalid(
            f"{where} 必须是 [长, 宽] 两个正数组成的数组，实际是 {type(value).__name__}"
        )
    if len(value) != 2:
        raise ContractInvalid(f"{where} 必须正好两个正数（长、宽），实际给了 {len(value)} 个")
    size: list[Number] = []
    for index, item in enumerate(value):
        number = _number(item, f"{where}[{index}]")
        if number <= 0:
            raise ContractInvalid(f"{where}[{index}] 必须是正数，实际是 {number}")
        size.append(number)
    return size


def _parse_cost(value: Any) -> Cost:
    raw = _ensure_mapping(value, "cost")
    _strict_keys(raw, _COST_KEYS, "cost")
    if "bom_max_cny" not in raw:
        raise ContractInvalid("cost 缺少 bom_max_cny（成本上限必须由用户给出）")
    amount = _number(raw["bom_max_cny"], "cost.bom_max_cny")
    qty = _block_int(raw.get("qty", 1), "cost.qty")
    return Cost(bom_max_cny=amount, qty=qty)


def _parse_locked(value: Any) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ContractInvalid("locked 必须是数组（可以为空）")
    # 按 JSON 规范原样复制：顺序与取值不变，保证 to_dict → from_dict 往返相等。
    return _json_copy(value, "locked")


# --------------------------------------------------------------------------- #
# 约束冲突（自相矛盾）检测
# --------------------------------------------------------------------------- #


def _detect_conflicts(contract: Contract) -> list[str]:
    """返回全部冲突点；空列表表示约束自洽。"""
    conflicts: list[str] = []

    amount = contract.cost.bom_max_cny
    if amount <= 0:
        conflicts.append(
            f"cost.bom_max_cny = {amount}：单板物料成本上限必须大于 0 元，否则选型无解"
        )
    if contract.cost.qty <= 0:
        conflicts.append(f"cost.qty = {contract.cost.qty}：打样数量必须是正整数")

    layers = contract.mechanical.layers
    if layers not in SUPPORTED_LAYERS:
        supported = "、".join(str(value) for value in sorted(SUPPORTED_LAYERS))
        conflicts.append(
            f"mechanical.layers = {layers}：层数非法，本流水线只支持 {supported} 层（当前聚焦 2 层板）"
        )

    width, height = contract.mechanical.max_size_mm
    short_side = min(width, height)
    if short_side < MIN_BOARD_SIDE_MM:
        conflicts.append(
            f"尺寸上限 mechanical.max_size_mm = {width}×{height}mm：短边 {short_side}mm 小于可用下限 "
            f"{MIN_BOARD_SIDE_MM:g}mm，放不下 Type-C 等必要器件"
        )
    elif width * height < MIN_BOARD_AREA_MM2:
        conflicts.append(
            f"尺寸上限 mechanical.max_size_mm = {width}×{height}mm：面积 {width * height:g}mm² 小于布局下限 "
            f"{MIN_BOARD_AREA_MM2:g}mm²，器件需求无法满足"
        )
    return conflicts
