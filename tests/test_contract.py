"""WishBoard S0 需求契约层单元测试（unittest，纯标准库，绝不联网）。

运行（仓库根目录）::

    python -m unittest discover -s tests -v

覆盖：
- docs/02-架构设计.md §3 的 schema 示例可直接通过校验；
- 555 那句话能被规则解析出供电/功能/机械/成本四类约束；
- 缺尺寸/缺成本 → ``NeedInfo``（带追问与原因）；
- 成本为 0 或负数、层数非法、尺寸过小 → ``ConstraintConflict``；
- 纯形容词断言、空断言、错误尺寸 → ``ContractInvalid``；
- ``locked`` 原样保留并参与相等比较；
- ``to_dict`` → ``from_dict`` / JSON 往返后相等；
- CLI 退出码与输出（0 / 1 / 2）。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:  # 不依赖 pip install -e . 也能直接跑测试
    sys.path.insert(0, str(SRC_DIR))

from wishboard import Contract, parse, render_markdown  # noqa: E402
from wishboard.__main__ import main  # noqa: E402
from wishboard.contract import (  # noqa: E402
    ConstraintConflict,
    ContractInvalid,
    NeedInfo,
)

#: 架构文档 §3 的契约示例，原样照抄（字段名、取值都不改）。
DOC_EXAMPLE: dict = {
    "project": "li-ion-555-breathing",
    "power": {"input": "usb-c-5v", "battery": "li-ion-3.7v", "rails": ["3.3v"]},
    "functions": [{"id": "F1", "desc": "呼吸灯", "assert": "LED 亮度周期 2.0±0.5s"}],
    "interfaces": [{"id": "J1", "type": "usb-c", "role": "charge+power"}],
    "mechanical": {"max_size_mm": [40, 30], "layers": 2, "mounting": []},
    "cost": {"bom_max_cny": 15.0, "qty": 1},
    "locked": [],
}

REQ_555 = "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 15 元内"
REQ_NO_SIZE = "锂电池供电、Type-C 充电的 555 呼吸灯板，物料 15 元内"
REQ_NO_COST = "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内"

_ENV_KEYS = ("WISHBOARD_BASE_URL", "WISHBOARD_MODEL", "WISHBOARD_API_KEY")


@contextlib.contextmanager
def offline_env():
    """清空模型配置并把 urlopen 换成必然失败的桩：测试里任何网络访问都会失败。"""
    with mock.patch.dict(os.environ, {}, clear=False):
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=AssertionError("单元测试禁止网络请求"),
        ):
            yield


def doc_dict() -> dict:
    return deepcopy(DOC_EXAMPLE)


def run_cli(*argv: str) -> tuple[int, str, str]:
    """在进程内跑 CLI，返回 (退出码, stdout, stderr)。"""
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = main(list(argv))
    return code, stdout.getvalue(), stderr.getvalue()


# --------------------------------------------------------------------------- #
# 1. 数据模型与校验
# --------------------------------------------------------------------------- #


class TestContractSchema(unittest.TestCase):
    """契约结构校验：ContractInvalid 的边界。"""

    def test_docs_schema_example_is_valid(self) -> None:
        """架构文档 §3 的示例必须原样通过校验（文档与代码不脱节）。"""
        contract = Contract.from_dict(doc_dict())
        self.assertEqual(contract.project, "li-ion-555-breathing")
        self.assertEqual(contract.to_dict(), DOC_EXAMPLE)
        self.assertIs(contract.validate(), contract)

    def test_empty_functions_invalid(self) -> None:
        data = doc_dict()
        data["functions"] = []
        with self.assertRaises(ContractInvalid) as ctx:
            Contract.from_dict(data)
        self.assertIn("functions", str(ctx.exception))

    def test_empty_assert_invalid(self) -> None:
        data = doc_dict()
        data["functions"][0]["assert"] = "   "
        with self.assertRaises(ContractInvalid) as ctx:
            Contract.from_dict(data)
        self.assertIn("assert", str(ctx.exception))

    def test_adjective_assert_invalid(self) -> None:
        """纯形容词无法机判 → ContractInvalid。"""
        for bad in ("效果很好", "亮度柔和", "呼吸自然"):
            with self.subTest(assert_=bad):
                data = doc_dict()
                data["functions"][0]["assert"] = bad
                with self.assertRaises(ContractInvalid) as ctx:
                    Contract.from_dict(data)
                self.assertIn("可机器判定", str(ctx.exception))

    def test_assert_with_number_or_comparator_valid(self) -> None:
        for good in ("LED 亮度周期 2.0±0.5s", "电压 ≥3.3V", "档位 <= 3"):
            with self.subTest(assert_=good):
                data = doc_dict()
                data["functions"][0]["assert"] = good
                Contract.from_dict(data)

    def test_max_size_must_be_two_positive_numbers(self) -> None:
        bad_sizes = ([40], [40, 30, 20], ["40", 30], [0, 30], [-1, 30], "40×30", None)
        for bad in bad_sizes:
            with self.subTest(size=bad):
                data = doc_dict()
                data["mechanical"]["max_size_mm"] = bad
                with self.assertRaises(ContractInvalid):
                    Contract.from_dict(data)

    def test_layers_type_invalid(self) -> None:
        for bad in ("double", 2.5, True):
            with self.subTest(layers=bad):
                data = doc_dict()
                data["mechanical"]["layers"] = bad
                with self.assertRaises(ContractInvalid):
                    Contract.from_dict(data)

    def test_unknown_field_invalid(self) -> None:
        data = doc_dict()
        data["notes"] = "schema 里没有这个字段"
        with self.assertRaises(ContractInvalid) as ctx:
            Contract.from_dict(data)
        self.assertIn("未知字段", str(ctx.exception))

    def test_validate_catches_mutated_contract(self) -> None:
        contract = Contract.from_dict(doc_dict())
        contract.functions[0].assert_ = "效果好"
        with self.assertRaises(ContractInvalid):
            contract.validate()

    def test_from_json_bad_syntax_invalid(self) -> None:
        with self.assertRaises(ContractInvalid):
            Contract.from_json("{not json}")


class TestNeedInfo(unittest.TestCase):
    """关键信息缺失 → NeedInfo，不许编默认值。"""

    def test_missing_mechanical_raises_needinfo_about_size(self) -> None:
        data = doc_dict()
        del data["mechanical"]
        with self.assertRaises(NeedInfo) as ctx:
            Contract.from_dict(data)
        questions = list(ctx.exception.questions)
        self.assertTrue(any("尺寸" in str(item) for item in questions))
        self.assertTrue(any(getattr(item, "field", "") == "mechanical.max_size_mm" for item in questions))
        self.assertTrue(
            any(getattr(item, "why", "") for item in questions),
            "每个追问都必须说明为什么必须问",
        )

    def test_missing_max_size_raises_needinfo_about_size(self) -> None:
        data = doc_dict()
        del data["mechanical"]["max_size_mm"]
        with self.assertRaises(NeedInfo) as ctx:
            Contract.from_dict(data)
        self.assertTrue(any("尺寸" in str(item) for item in ctx.exception.questions))

    def test_missing_cost_raises_needinfo_about_cost(self) -> None:
        data = doc_dict()
        del data["cost"]
        with self.assertRaises(NeedInfo) as ctx:
            Contract.from_dict(data)
        questions = list(ctx.exception.questions)
        self.assertTrue(any("成本" in str(item) for item in questions))
        self.assertTrue(any(getattr(item, "field", "") == "cost.bom_max_cny" for item in questions))

    def test_missing_power_raises_needinfo_about_power(self) -> None:
        data = doc_dict()
        del data["power"]
        with self.assertRaises(NeedInfo) as ctx:
            Contract.from_dict(data)
        self.assertTrue(any("供电" in str(item) for item in ctx.exception.questions))

    def test_question_carries_field_and_why(self) -> None:
        data = doc_dict()
        del data["cost"]
        with self.assertRaises(NeedInfo) as ctx:
            Contract.from_dict(data)
        question = next(item for item in ctx.exception.questions if getattr(item, "field", ""))
        payload = question.to_dict()
        self.assertEqual(set(payload), {"field", "question", "why"})
        self.assertTrue(payload["question"])
        self.assertTrue(payload["why"])


class TestConstraintConflict(unittest.TestCase):
    """约束自相矛盾 → ConstraintConflict，不许静默妥协。"""

    def test_cost_zero_or_negative_conflict(self) -> None:
        for bad in (0, -1, -15.0):
            with self.subTest(bom_max_cny=bad):
                data = doc_dict()
                data["cost"]["bom_max_cny"] = bad
                with self.assertRaises(ConstraintConflict) as ctx:
                    Contract.from_dict(data)
                self.assertIn("成本", str(ctx.exception))

    def test_illegal_layers_conflict(self) -> None:
        for bad in (0, 3, 5, 100, -2):
            with self.subTest(layers=bad):
                data = doc_dict()
                data["mechanical"]["layers"] = bad
                with self.assertRaises(ConstraintConflict) as ctx:
                    Contract.from_dict(data)
                self.assertIn("层数", str(ctx.exception))

    def test_size_too_small_conflict(self) -> None:
        for bad in ([5, 5], [8, 40], [12, 12]):
            with self.subTest(size=bad):
                data = doc_dict()
                data["mechanical"]["max_size_mm"] = bad
                with self.assertRaises(ConstraintConflict) as ctx:
                    Contract.from_dict(data)
                self.assertIn("尺寸", str(ctx.exception))

    def test_qty_conflict(self) -> None:
        for bad in (0, -2):
            with self.subTest(qty=bad):
                data = doc_dict()
                data["cost"]["qty"] = bad
                with self.assertRaises(ConstraintConflict) as ctx:
                    Contract.from_dict(data)
                self.assertIn("数量", str(ctx.exception))

    def test_conflict_lists_all_points(self) -> None:
        data = doc_dict()
        data["cost"]["bom_max_cny"] = 0
        data["mechanical"]["layers"] = 3
        with self.assertRaises(ConstraintConflict) as ctx:
            Contract.from_dict(data)
        self.assertGreaterEqual(len(ctx.exception.conflicts), 2)


# --------------------------------------------------------------------------- #
# 2. locked 与 JSON 往返
# --------------------------------------------------------------------------- #


class TestLockedAndRoundTrip(unittest.TestCase):
    def test_locked_preserved_as_is(self) -> None:
        locked = [
            "power.input=usb-c-5v",
            {"id": "F1", "assert": "LED 亮度周期 2.0±0.5s"},
            ["mechanical.max_size_mm", 40, 30],
        ]
        data = doc_dict()
        data["locked"] = deepcopy(locked)
        contract = Contract.from_dict(data)
        self.assertEqual(contract.locked, locked)
        self.assertEqual(contract.to_dict()["locked"], locked)
        self.assertIsNot(contract.locked, data["locked"], "locked 必须深拷贝，不能共享引用")

    def test_locked_participates_in_equality(self) -> None:
        data = doc_dict()
        first = Contract.from_dict(data)
        data["locked"] = ["cost.bom_max_cny=15"]
        second = Contract.from_dict(data)
        self.assertNotEqual(first, second, "locked 不同必须导致契约不相等")
        third = Contract.from_dict(doc_dict())
        self.assertEqual(first, third)

    def test_dict_roundtrip_equality(self) -> None:
        data = doc_dict()
        data["locked"] = ["power.input=usb-c-5v", {"id": "F1"}]
        contract = Contract.from_dict(data)
        restored = Contract.from_dict(contract.to_dict())
        self.assertEqual(contract, restored)
        self.assertEqual(contract.to_dict(), restored.to_dict())

    def test_json_roundtrip_equality(self) -> None:
        contract = Contract.from_dict(doc_dict())
        restored = Contract.from_json(contract.to_json())
        self.assertEqual(contract, restored)
        self.assertEqual(contract.to_json(), restored.to_json())

    def test_parsed_contract_json_roundtrip(self) -> None:
        with offline_env():
            contract = parse(REQ_555)
        restored = Contract.from_json(contract.to_json())
        self.assertEqual(contract, restored)
        self.assertEqual(contract.to_dict(), restored.to_dict())


# --------------------------------------------------------------------------- #
# 3. 规则解析（离线、确定性）
# --------------------------------------------------------------------------- #


class TestIntakeRulePath(unittest.TestCase):
    def test_555_sentence_yields_four_constraint_categories(self) -> None:
        with offline_env():
            contract = parse(REQ_555)
        # 供电
        self.assertEqual(contract.power.input, "usb-c-5v")
        self.assertEqual(contract.power.battery, "li-ion-3.7v")
        # 功能：至少覆盖呼吸灯，且每条断言可机判
        self.assertTrue(any("呼吸" in item.desc for item in contract.functions))
        self.assertTrue(
            any("555" in item.desc for item in contract.functions),
            f"应识别 555：{[item.desc for item in contract.functions]}",
        )
        for function in contract.functions:
            self.assertRegex(function.assert_, r"[0-9<>≤≥=±]", f"{function.id} 断言不可机判")
        # 机械
        self.assertEqual(contract.mechanical.max_size_mm, [40, 30])
        self.assertEqual(contract.mechanical.layers, 2)
        # 成本
        self.assertEqual(contract.cost.bom_max_cny, 15)
        self.assertEqual(contract.cost.qty, 1)
        # 接口 + 锁定
        self.assertTrue(any(item.type == "usb-c" for item in contract.interfaces))
        self.assertEqual(contract.locked, [])
        # 工程名遵循 ASCII 小写短横线约定
        self.assertEqual(contract.project, "li-ion-555-breathing")

    def test_rule_parse_is_deterministic(self) -> None:
        with offline_env():
            first = parse(REQ_555)
            second = parse(REQ_555)
        self.assertEqual(first, second)
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_missing_size_raises_needinfo_mentions_size(self) -> None:
        with offline_env():
            with self.assertRaises(NeedInfo) as ctx:
                parse(REQ_NO_SIZE)
        questions = "\n".join(str(item) for item in ctx.exception.questions)
        self.assertIn("尺寸", questions)

    def test_missing_cost_raises_needinfo_mentions_cost(self) -> None:
        with offline_env():
            with self.assertRaises(NeedInfo) as ctx:
                parse(REQ_NO_COST)
        questions = "\n".join(str(item) for item in ctx.exception.questions)
        self.assertIn("成本", questions)

    def test_missing_function_raises_needinfo(self) -> None:
        text = "锂电池供电的板子，40×30mm 以内，物料 15 元内"
        with offline_env():
            with self.assertRaises(NeedInfo) as ctx:
                parse(text)
        questions = "\n".join(str(item) for item in ctx.exception.questions)
        self.assertIn("功能", questions)

    def test_zero_cost_text_raises_conflict(self) -> None:
        text = "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 0 元内"
        with offline_env():
            with self.assertRaises(ConstraintConflict) as ctx:
                parse(text)
        self.assertIn("成本", str(ctx.exception))

    def test_negative_cost_text_raises_conflict(self) -> None:
        text = "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 -5 元"
        with offline_env():
            with self.assertRaises(ConstraintConflict):
                parse(text)

    def test_empty_text_raises_needinfo(self) -> None:
        with offline_env():
            with self.assertRaises(NeedInfo) as ctx:
                parse("   ")
        self.assertTrue(ctx.exception.questions)

    def test_rule_path_never_calls_network(self) -> None:
        """offline_env 已把 urlopen 换成 AssertionError，能解析成功即证明没联网。"""
        with offline_env():
            contract = parse(REQ_555)
        self.assertIsInstance(contract, Contract)

    def test_allow_llm_false_never_consults_model(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "WISHBOARD_BASE_URL": "http://127.0.0.1:1/v1",
                "WISHBOARD_MODEL": "fake-model",
                "WISHBOARD_API_KEY": "",
            },
            clear=False,
        ):
            contract = parse(REQ_555, allow_llm=False)
        self.assertEqual(contract.cost.bom_max_cny, 15)


# --------------------------------------------------------------------------- #
# 4. 渲染
# --------------------------------------------------------------------------- #


class TestRender(unittest.TestCase):
    def test_render_markdown_contains_constraints(self) -> None:
        with offline_env():
            contract = parse(REQ_555)
        markdown = render_markdown(contract)
        self.assertIn("需求契约", markdown)
        self.assertIn("供电", markdown)
        self.assertIn("功能（可机检断言）", markdown)
        self.assertIn("接口", markdown)
        self.assertIn("机械", markdown)
        self.assertIn("成本", markdown)
        self.assertIn("锁定约束", markdown)
        self.assertIn("40×30mm", markdown)
        self.assertIn("15", markdown)
        self.assertIn("F1", markdown)
        self.assertIn(contract.functions[0].assert_, markdown)

    def test_render_shows_empty_locked(self) -> None:
        contract = Contract.from_dict(doc_dict())
        self.assertIn("（无锁定约束）", render_markdown(contract))


# --------------------------------------------------------------------------- #
# 5. CLI 退出码与输出
# --------------------------------------------------------------------------- #


class TestCLI(unittest.TestCase):
    def test_success_prints_contract_json(self) -> None:
        with offline_env():
            code, stdout, stderr = run_cli("contract", REQ_555)
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertEqual(payload["power"]["input"], "usb-c-5v")
        self.assertEqual(payload["mechanical"]["max_size_mm"], [40, 30])
        self.assertEqual(payload["cost"]["bom_max_cny"], 15)

    def test_success_with_json_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "out" / "contract.json"
            with offline_env():
                code, stdout, stderr = run_cli(
                    "contract", REQ_555, "--json", str(target)
                )
            self.assertEqual(code, 0, stderr)
            self.assertTrue(target.is_file(), "--json 必须落盘")
            self.assertEqual(
                json.loads(target.read_text(encoding="utf-8")),
                json.loads(stdout),
            )

    def test_need_info_exits_2_and_prints_questions(self) -> None:
        with offline_env():
            code, stdout, stderr = run_cli("contract", REQ_NO_SIZE)
        self.assertEqual(code, 2)
        self.assertIn("尺寸", stderr)
        self.assertIn("为什么必须问", stderr)
        self.assertEqual(stdout, "")

    def test_conflict_exits_1(self) -> None:
        text = "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 0 元内"
        with offline_env():
            code, stdout, stderr = run_cli("contract", text)
        self.assertEqual(code, 1)
        self.assertIn("冲突", stderr)

    def test_file_input(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            requirement = Path(temp_dir) / "req.txt"
            requirement.write_text(REQ_555, encoding="utf-8")
            with offline_env():
                code, stdout, stderr = run_cli("contract", "--file", str(requirement))
            self.assertEqual(code, 0, stderr)
            self.assertEqual(json.loads(stdout)["project"], "li-ion-555-breathing")

    def test_missing_requirement_is_usage_error(self) -> None:
        with offline_env():
            code, stdout, stderr = run_cli("contract")
        self.assertEqual(code, 1)
        self.assertIn("缺少需求原文", stderr)

    def test_render_subcommand(self) -> None:
        with offline_env():
            code, stdout, stderr = run_cli("render", REQ_555)
        self.assertEqual(code, 0, stderr)
        self.assertIn("需求契约", stdout)
        self.assertIn("呼吸", stdout)

    def test_validate_authored_contract(self) -> None:
        """人工定稿的契约也必须过同一套校验，不能“人写的就算”。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "contract.json"
            target.write_text(
                json.dumps(doc_dict(), ensure_ascii=False), encoding="utf-8"
            )
            code, stdout, stderr = run_cli("validate", str(target))
        self.assertEqual(code, 0, stderr)
        self.assertIn("通过校验", stdout)

    def test_validate_rejects_invalid_contract(self) -> None:
        broken = doc_dict()
        broken["functions"] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "contract.json"
            target.write_text(
                json.dumps(broken, ensure_ascii=False), encoding="utf-8"
            )
            code, stdout, stderr = run_cli("validate", str(target))
        self.assertEqual(code, 1)
        self.assertIn("不合法", stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
