"""自然语言 → 需求契约（S0 intake）。

解析策略分三条路径，边界固定：

1. **规则路径（默认、离线、确定性）**：用正则抽取尺寸、成本、电压与功能关键词，
   拼出契约草稿后走 :mod:`wishboard.contract` 的同一个校验器。规则能解出完整且
   校验通过的契约时直接返回——这条路径**不读模型配置、不联网**，
   case1 的 555 需求走的就是它。
2. **LLM 路径（仅在规则解不全或校验失败时）**：读 ``WISHBOARD_BASE_URL`` /
   ``WISHBOARD_MODEL`` / ``WISHBOARD_API_KEY``，调用 OpenAI 兼容的
   ``POST {base}/chat/completions`` 要求严格 JSON 输出，再交给同一个校验器；
   校验失败带错误重试最多 2 次（``WISHBOARD_MAX_RETRIES`` 可调）。
3. **无 key 兜底**：绝不抛异常崩溃。规则解不全时抛 :class:`NeedInfo`，
   让用户补齐尺寸/成本等关键信息。

测试只覆盖规则路径与校验路径，永远不发网络请求。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

from .contract import (
    DEFAULT_LAYERS,
    Contract,
    ConstraintConflict,
    ContractInvalid,
    NeedInfo,
    Question,
    WishBoardError,
)

__all__ = ["parse"]

# --------------------------------------------------------------------------- #
# 规则路径：正则与关键词表
# --------------------------------------------------------------------------- #

#: 尺寸：``40×30mm`` / ``40 x 30 mm`` / ``40*30`` 均可识别。
_SIZE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:mm|毫米)?\s*[×xX*✕]\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?"
)

#: 成本：数字后跟“元/块钱”。“-”允许出现在前面，好让 0 或负数走到冲突检测。
_COST_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:元|块钱)")

#: 电压：``3.7V`` / ``5 V`` / ``12伏``。
_VOLT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:V|v|伏)")

_BATTERY_KEYWORDS = ("锂电", "锂离子", "聚合物", "18650", "li-ion", "liion", "lipo", "li-po")

_TYPE_C_RE = re.compile(r"type[\s-]?c|usb[\s-]?c")

_LAYER_RULES: tuple[tuple[str, int], ...] = (
    (r"单层|单面|单面板|1\s*层", 1),
    (r"双层|两层|双面|双面板|2\s*层", 2),
    (r"四层|4\s*层", 4),
    (r"六层|6\s*层", 6),
    (r"八层|8\s*层", 8),
)

#: 功能关键词表：命中即生成一条带可机检断言的功能。
#: 顺序即契约里 F1、F2… 的编号顺序，保证规则路径完全确定。
_FUNCTION_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("呼吸灯", "呼吸"), "呼吸灯效", "LED 亮度以 2.0±0.5s 为周期往复变化"),
    (("555",), "555 振荡电路", "555 输出振荡频率 0.5~2.0Hz"),
    (("充电",), "锂电充电管理", "充电电流 0.3~1.0A，满电截止电压 4.2±0.05V"),
    (("按键", "按钮", "轻触"), "按键调光", "按键每按下一次，亮度档位 +1，共 ≥3 档可循环"),
    (("传感器", "传感"), "传感器采集", "采样率 ≥1Hz，数据可被主控读取"),
    (("i2c", "i²c"), "I2C 通信", "I2C 时钟 100~400kHz，地址可读回"),
    (("蜂鸣", "喇叭", "声音"), "声音提示", "蜂鸣器声压 ≥70dB@10cm"),
    (("温度", "测温"), "温度采集", "温度测量误差 ≤±1℃"),
    (("电机", "马达"), "电机驱动", "电机转速 0~100% 可调，堵转保护动作"),
    (("继电器",), "继电器控制", "继电器吸合电压 ≤3.3V，触点容量 ≥1A"),
    (("显示屏", "oled", "屏幕"), "显示", "显示屏刷新率 ≥1Hz，字符无花屏"),
    (("wifi", "wi-fi", "蓝牙", "ble"), "无线通信", "无线链路丢包率 ≤1%@10m"),
    (("定时", "计时"), "定时", "定时误差 ≤±1s/24h"),
)


# --------------------------------------------------------------------------- #
# 对外入口
# --------------------------------------------------------------------------- #


def parse(text: str, *, allow_llm: bool = True) -> Contract:
    """把一句话需求解析成通过校验的需求契约。

    :param text: 用户需求原文。
    :param allow_llm: 是否允许在规则解不全时调用模型；测试可关掉以保证零网络。
    :raises NeedInfo: 关键信息缺失，异常里带追问清单。
    :raises ConstraintConflict: 约束自相矛盾。
    :raises ContractInvalid: 结构不合法（规则路径下极少出现，LLM 输出不合规时可能）。
    """
    if not isinstance(text, str):
        raise ContractInvalid("需求原文必须是字符串")
    requirement = text.strip()
    if not requirement:
        raise NeedInfo(
            [
                Question(
                    "text",
                    "请描述这块板子要做什么（供电、功能、尺寸、成本）？",
                    "空需求没有任何可校验的约束",
                )
            ]
        )

    # ---- 第一步：离线规则解析 ----
    draft = _rule_parse(requirement)
    rule_error: WishBoardError
    try:
        return Contract.from_dict(draft)
    except (ContractInvalid, NeedInfo, ConstraintConflict) as exc:
        rule_error = exc

    # ---- 第二步：规则解不全时才调用 LLM ----
    fallback_note = ""
    if allow_llm:
        config = _llm_config()
        if config is None:
            fallback_note = (
                "未配置 WISHBOARD_BASE_URL / WISHBOARD_MODEL / WISHBOARD_API_KEY，"
                "当前结论仅来自离线规则解析。"
            )
        else:
            try:
                return _llm_parse(requirement, draft, rule_error, config)
            except _LLMUnavailable as exc:
                # 网络/响应异常：退回规则结论，不把工具故障当作用户错误。
                fallback_note = f"模型调用失败（{exc}），已退回离线规则解析。"
            except (ContractInvalid, ConstraintConflict):
                # 模型重试后仍不合规：以确定性规则结论为准。
                fallback_note = "模型重试后输出仍不合规，已退回离线规则解析。"
            except NeedInfo:
                raise  # 模型确认缺信息：正常追问用户

    # ---- 第三步：规则兜底（按 docs/02-架构设计.md §6 标注兜底原因）----
    return _raise_rule_fallback(draft, rule_error, fallback_note)


# --------------------------------------------------------------------------- #
# 规则解析
# --------------------------------------------------------------------------- #


def _rule_parse(text: str) -> dict[str, Any]:
    """用确定性规则把需求原文拆成契约草稿（缺的段落不写，交给校验器追问）。"""
    lowered = text.lower()
    functions = _rule_functions(text, lowered)
    interfaces = _rule_interfaces(text, lowered)
    power = _rule_power(text, lowered)
    mechanical = _rule_mechanical(text)

    draft: dict[str, Any] = {
        "project": _project_slug(text, power, functions),
        "functions": functions,
        "interfaces": interfaces,
        "mechanical": mechanical,
        "locked": [],
    }
    if power is not None:
        draft["power"] = power
    cost = _rule_cost(text)
    if cost is not None:
        draft["cost"] = cost
    return draft


def _rule_functions(text: str, lowered: str) -> list[dict[str, str]]:
    """按关键词表抽取功能；每条都带含数字/比较符的可机检断言。"""
    specs: list[dict[str, str]] = []

    def add(desc: str, assertion: str) -> None:
        if any(item["desc"] == desc for item in specs):
            return
        specs.append({"id": f"F{len(specs) + 1}", "desc": desc, "assert": assertion})

    for keywords, desc, assertion in _FUNCTION_RULES:
        # lowered 只折叠英文字母，中文不变，所以一个 haystack 覆盖两类关键词。
        if any(keyword in lowered for keyword in keywords):
            add(desc, assertion)

    # 泛化调光：已有“按键调光”时不再重复；否则单独补一条。
    if any(keyword in lowered for keyword in ("调光", "亮度调节")) and not any(
        "按键" in item["desc"] for item in specs
    ):
        add("调光", "亮度至少 3 档可调，相邻档位亮度差 ≥20%")

    # 泛化灯效：只在没有更具体灯效功能时补一条。
    if not any("灯" in item["desc"] for item in specs) and ("led" in lowered or "灯" in text):
        add("灯效", "LED 通电点亮，正向电流 5~20mA")
    return specs


def _rule_interfaces(text: str, lowered: str) -> list[dict[str, str]]:
    """抽取接插件：Type-C、电源开关、电池座。"""
    interfaces: list[dict[str, str]] = []

    def add(interface_type: str, role: str) -> None:
        interfaces.append(
            {"id": f"J{len(interfaces) + 1}", "type": interface_type, "role": role}
        )

    if _TYPE_C_RE.search(lowered):
        role = "charge+power" if "充电" in text else "power"
        add("usb-c", role)
    if "开关" in text:
        add("switch", "power")
    if any(keyword in text for keyword in ("电池座", "电池接口", "btb")):
        add("battery-connector", "power")
    return interfaces


def _rule_power(text: str, lowered: str) -> dict[str, Any] | None:
    """抽取供电：输入电源、板载电池、派生电源轨。抽不到返回 None（触发追问）。"""
    voltages: list[int | float] = [_to_number(match.group(1)) for match in _VOLT_RE.finditer(text)]

    battery: str | None = None
    battery_volt: int | float | None = None
    has_battery_keyword = any(keyword in lowered for keyword in _BATTERY_KEYWORDS)
    if has_battery_keyword:
        battery_volt = 3.7
        if 3.7 in voltages:
            battery_volt = 3.7
        else:
            others = [value for value in voltages if value != 5]
            if others:
                battery_volt = others[0]
        battery = f"li-ion-{_fmt(battery_volt)}v"

    if _TYPE_C_RE.search(lowered):
        power_input = "usb-c-5v"
    elif "usb" in lowered:
        power_input = "usb-5v"
    elif battery is not None:
        power_input = battery
    elif voltages:
        power_input = f"dc-{_fmt(voltages[0])}v"
    else:
        return None

    used: set[int | float] = set()
    if power_input.startswith("usb-c") or power_input.startswith("usb-"):
        used.add(5)
    elif power_input.startswith("dc-") and power_input.endswith("v"):
        used.add(_to_number(power_input[3:-1]))
    if battery_volt is not None:
        used.add(battery_volt)
    rails: list[str] = []
    for voltage in voltages:
        if voltage in used:
            continue
        tag = f"{_fmt(voltage)}v"
        if tag not in rails:
            rails.append(tag)

    return {"input": power_input, "battery": battery, "rails": rails}


def _rule_mechanical(text: str) -> dict[str, Any]:
    """抽取机械约束。

    尺寸必须由用户给出（缺失时校验器抛 ``NeedInfo``，不填默认值）；
    层数未提及时按 :data:`wishboard.contract.DEFAULT_LAYERS` 取工程缺省 2 层。
    """
    mechanical: dict[str, Any] = {"layers": _rule_layers(text), "mounting": []}
    match = _SIZE_RE.search(text)
    if match:
        mechanical["max_size_mm"] = [
            _to_number(match.group(1)),
            _to_number(match.group(2)),
        ]
    return mechanical


def _rule_layers(text: str) -> int:
    for pattern, layers in _LAYER_RULES:
        if re.search(pattern, text):
            return layers
    return DEFAULT_LAYERS


def _rule_cost(text: str) -> dict[str, Any] | None:
    """抽取成本上限；抽不到返回 None（触发追问）。"""
    matches = list(_COST_RE.finditer(text))
    if not matches:
        return None
    context_keywords = ("成本", "物料", "bom", "预算", "费用", "价格", "控制在", "不超过")
    chosen = matches[0]
    for match in matches:
        context = text[max(0, match.start() - 12) : match.start()].lower()
        if any(keyword in context for keyword in context_keywords):
            chosen = match
            break
    return {"bom_max_cny": _to_number(chosen.group(1)), "qty": 1}


def _project_slug(
    text: str,
    power: dict[str, Any] | None,
    functions: list[dict[str, str]],
) -> str:
    """生成 ASCII 小写短横线工程名（遵循“工程名一律 ASCII”的仓库约定）。"""
    tags: list[str] = []
    if power is not None and power.get("battery"):
        tags.append("li-ion")
    if any("555" in item["desc"] for item in functions):
        tags.append("555")
    if any("呼吸" in item["desc"] for item in functions):
        tags.append("breathing")
    elif any("按键" in item["desc"] for item in functions):
        tags.append("button")
    if power is not None and str(power.get("input", "")).startswith("usb-c") and not power.get(
        "battery"
    ):
        tags.insert(0, "usb-c")
    if not tags:
        digest = hashlib.md5(text.encode("utf-8")).hexdigest()[:8]
        return f"wishboard-{digest}"
    return "-".join(tags)


def _raise_rule_fallback(
    draft: dict[str, Any], error: WishBoardError, note: str = ""
) -> Contract:
    """规则兜底：功能都没解析出来时先追问“要做什么”，其余按规则结论抛出。"""
    if not draft.get("functions"):
        questions: list[Question | str] = [
            Question(
                "functions",
                "这块板子要实现哪些功能（例如呼吸灯、按键调光、传感器采集）？",
                "功能是验收断言的来源，契约不能为空",
            )
        ]
        if isinstance(error, NeedInfo):
            questions.extend(error.questions)
        need_info = NeedInfo(questions)
        need_info.note = note
        raise need_info
    error.note = note
    raise error


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def _to_number(text: str) -> int | float:
    """整数保持 int，带小数点才转 float（保证 JSON 往返类型不变）。"""
    return float(text) if "." in text else int(text)


def _fmt(value: int | float) -> str:
    return f"{value:g}"


# --------------------------------------------------------------------------- #
# LLM 路径（仅在规则解不全时使用；测试不覆盖、不联网）
# --------------------------------------------------------------------------- #

_SYSTEM_PROMPT = """你是 WishBoard 的“需求契约”解析器，把用户的一句话硬件需求转成严格 JSON。

只输出一个 JSON 对象：不要 Markdown 代码围栏，不要解释，不要注释。
JSON 结构（与 docs/02-架构设计.md 第 3 节一致）：
{
  "project": "li-ion-555-breathing",
  "power": {"input": "usb-c-5v", "battery": "li-ion-3.7v 或 null", "rails": ["3.3v"]},
  "functions": [{"id": "F1", "desc": "呼吸灯", "assert": "LED 亮度周期 2.0±0.5s"}],
  "interfaces": [{"id": "J1", "type": "usb-c", "role": "charge+power"}],
  "mechanical": {"max_size_mm": [40, 30], "layers": 2, "mounting": []},
  "cost": {"bom_max_cny": 15.0, "qty": 1},
  "locked": []
}

硬规则：
1. functions 至少一条；assert 必须含阿拉伯数字或比较符（如 2.0±0.5s、≥3 档、
   100~400kHz），禁止“效果好”“亮度柔和”这类纯形容词。
2. 用户没给的尺寸上限和成本上限**绝不编造**：原文没有就省略 mechanical.max_size_mm
   或 cost.bom_max_cny 字段（不要传 null），由上层向用户追问。
3. 可推断的常识：锂电池标称 3.7V；Type-C 默认 5V 输入；未指定层数用 2。
4. 只允许上面出现过的字段，不要新增字段；数值不要带单位字符串。
5. 工程名 project 用小写英文与短横线。
"""


class _LLMUnavailable(Exception):
    """模型不可用（网络/响应格式/配置问题）：上层退回规则结论，不当用户错误。"""


def _llm_config() -> dict[str, Any] | None:
    """读取模型配置；三个关键环境变量缺任一即视为“没有可用模型”。"""
    base_url = os.environ.get("WISHBOARD_BASE_URL", "").strip()
    model = os.environ.get("WISHBOARD_MODEL", "").strip()
    api_key = os.environ.get("WISHBOARD_API_KEY", "").strip()
    if not (base_url and model and api_key):
        return None
    return {
        "chat_url": _chat_url(base_url),
        "model": model,
        "api_key": api_key,
        "temperature": _env_float("WISHBOARD_TEMPERATURE", 0.2),
        "max_retries": max(0, min(5, _env_int("WISHBOARD_MAX_RETRIES", 2))),
        "timeout": max(5.0, _env_float("WISHBOARD_TIMEOUT", 120.0)),
    }


def _chat_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _llm_parse(
    requirement: str,
    draft: dict[str, Any],
    rule_error: WishBoardError,
    config: dict[str, Any],
) -> Contract:
    """调用模型解析；输出必须通过同一个契约校验器，失败带错误重试。"""
    attempts = 1 + int(config["max_retries"])
    feedback = _describe_error(rule_error)
    last_error: WishBoardError = rule_error

    for attempt in range(attempts):
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {
                "role": "user",
                "content": _user_prompt(requirement, draft, feedback, attempt),
            },
        ]
        content = _chat_completion(config, messages)
        try:
            return Contract.from_dict(_extract_json(content))
        except (ContractInvalid, NeedInfo, ConstraintConflict) as exc:
            last_error = exc
            feedback = _describe_error(exc)

    raise last_error


def _user_prompt(
    requirement: str,
    draft: dict[str, Any],
    feedback: str,
    attempt: int,
) -> str:
    parts = [
        "需求原文：",
        requirement,
        "",
        "规则解析草稿（可能缺关键字段，仅供参考，可修正）：",
        json.dumps(draft, ensure_ascii=False),
    ]
    if feedback:
        parts.extend(
            [
                "",
                f"上一轮（第 {attempt} 次尝试之前）未通过契约校验的原因，请修正；"
                "若原文确实没有该信息，保持缺失、不要编造：",
                feedback,
            ]
        )
    parts.extend(["", "请只输出一个严格 JSON 对象。"])
    return "\n".join(parts)


def _describe_error(error: WishBoardError) -> str:
    if isinstance(error, NeedInfo):
        details: list[str] = []
        for item in error.questions:
            if isinstance(item, Question):
                details.append(f"{item}（原因：{item.why}）")
            else:
                details.append(str(item))
        return "；".join(details)
    return str(error)


def _extract_json(content: str) -> Any:
    """从模型回复里取 JSON：容忍 ```json 围栏与前后多余文字。"""
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                raise ContractInvalid(f"模型输出不是合法 JSON：{exc}") from exc
        raise ContractInvalid(f"模型输出不是合法 JSON：{text[:120]!r}")


def _chat_completion(config: dict[str, Any], messages: list[dict[str, str]]) -> str:
    """OpenAI 兼容的最小客户端：只用标准库 ``urllib``，不引入第三方依赖。"""
    import urllib.request

    payload = {
        "model": config["model"],
        "messages": messages,
        "temperature": config["temperature"],
        "stream": False,
    }
    request = urllib.request.Request(
        config["chat_url"],
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config['api_key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=config["timeout"]) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except (OSError, ValueError) as exc:
        raise _LLMUnavailable(f"请求模型失败：{exc}") from exc

    try:
        data = json.loads(raw)
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise _LLMUnavailable(f"模型响应不是 OpenAI 兼容格式：{exc}") from exc

    if isinstance(content, list):  # 部分厂商把 content 拆成分段数组
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise _LLMUnavailable("模型返回空内容")
    return content
