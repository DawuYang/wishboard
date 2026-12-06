"""WishBoard 命令行入口（S0 需求契约层）。

用法::

    python -m wishboard contract "锂电池供电、Type-C 充电的 555 呼吸灯板，40×30mm 以内，物料 15 元内"
    python -m wishboard contract --file req.txt --json out.json
    python -m wishboard render "…" --out acceptance.md

退出码约定（与 docs/03-验收表.md 的失败分类对应）：

========  =========================================================
0         成功：契约通过校验，JSON 已打印（``--json`` 时同时落盘）
1         失败：``ContractInvalid`` 结构不合法 / ``ConstraintConflict`` 约束冲突
2         需要追问：``NeedInfo``，打印问题清单，不编造默认值
========  =========================================================
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .contract import ContractInvalid, ConstraintConflict, NeedInfo, Contract
from .intake import parse
from .render import render_markdown

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NEED_INFO = 2


class _UsageError(Exception):
    """命令行用法错误（不是契约错误）。"""


def _configure_streams() -> None:
    """尽量把标准输出切到 UTF-8：契约含中文与 ×/± 等符号，避免 Windows 控制台编码报错。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m wishboard",
        description="许愿板 WishBoard：一句话需求 → 可机检需求契约（S0）",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="{contract,render}")

    contract_parser = subparsers.add_parser(
        "contract", help="解析一句话需求并输出契约 JSON"
    )
    _add_requirement_arguments(contract_parser)
    contract_parser.add_argument(
        "--json",
        metavar="PATH",
        help="把契约 JSON 同时写入指定文件（目录不存在会自动创建）",
    )

    render_parser = subparsers.add_parser(
        "render", help="解析一句话需求并输出 Markdown 验收表"
    )
    _add_requirement_arguments(render_parser)
    render_parser.add_argument(
        "--out", metavar="PATH", help="把 Markdown 验收表写入指定文件"
    )

    validate_parser = subparsers.add_parser(
        "validate", help="校验一份已有契约 JSON（人工定稿的契约也走同一套判定）"
    )
    validate_parser.add_argument(
        "file", metavar="PATH", help="契约 JSON 文件路径"
    )
    validate_parser.add_argument(
        "--out", metavar="PATH", help="校验通过后把 Markdown 验收表写入指定文件"
    )
    return parser


def _add_requirement_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "text",
        nargs="?",
        help="需求原文（位置参数），例如 \"锂电池供电、Type-C 充电的 555 呼吸灯板…\"",
    )
    parser.add_argument(
        "--file",
        "-f",
        metavar="PATH",
        help="从 UTF-8 文本文件读取需求原文（与位置参数二选一）",
    )


def _load_requirement(args: argparse.Namespace) -> str:
    positional = (args.text or "").strip()
    file_path = args.file
    if positional and file_path:
        raise _UsageError("需求原文只能提供一次：位置参数与 --file 二选一")
    if file_path:
        try:
            return Path(file_path).read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise _UsageError(f"读取需求文件失败：{exc}") from exc
        except UnicodeDecodeError as exc:
            raise _UsageError(f"需求文件不是 UTF-8 文本：{exc}") from exc
    if positional:
        return positional
    raise _UsageError("缺少需求原文：请用位置参数传入，或用 --file 指定文本文件")


def _load_contract(args: argparse.Namespace) -> Contract:
    requirement = _load_requirement(args)
    return parse(requirement)


def _print_note(error: Exception) -> None:
    """打印错误对象上的附加说明（例如规则兜底原因）。"""
    note = getattr(error, "note", "")
    if note:
        print(f"  注：{note}", file=sys.stderr)


def _print_need_info(error: NeedInfo) -> None:
    print("需要补充信息后才能生成契约（不编造默认值）：", file=sys.stderr)
    for index, question in enumerate(error.questions, start=1):
        print(f"  {index}. {question}", file=sys.stderr)
        why = getattr(question, "why", "")
        if why:
            print(f"     为什么必须问：{why}", file=sys.stderr)
    _print_note(error)


def _print_conflict(error: ConstraintConflict) -> None:
    print("约束冲突（不静默妥协，请调整需求）：", file=sys.stderr)
    for item in error.conflicts:
        print(f"  - {item}", file=sys.stderr)
    _print_note(error)


def _cmd_contract(args: argparse.Namespace) -> int:
    try:
        contract = _load_contract(args)
    except _UsageError as exc:
        print(f"用法错误：{exc}", file=sys.stderr)
        return EXIT_ERROR
    except NeedInfo as exc:
        _print_need_info(exc)
        return EXIT_NEED_INFO
    except ConstraintConflict as exc:
        _print_conflict(exc)
        return EXIT_ERROR
    except ContractInvalid as exc:
        print(f"契约结构不合法：{exc}", file=sys.stderr)
        _print_note(exc)
        return EXIT_ERROR

    payload = contract.to_json()
    if args.json:
        target = Path(args.json)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(payload + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"写入契约 JSON 失败：{exc}", file=sys.stderr)
            return EXIT_ERROR
        print(f"[wishboard] 契约已写入 {target}", file=sys.stderr)
    print(payload)
    return EXIT_OK


def _cmd_render(args: argparse.Namespace) -> int:
    try:
        contract = _load_contract(args)
    except _UsageError as exc:
        print(f"用法错误：{exc}", file=sys.stderr)
        return EXIT_ERROR
    except NeedInfo as exc:
        _print_need_info(exc)
        return EXIT_NEED_INFO
    except ConstraintConflict as exc:
        _print_conflict(exc)
        return EXIT_ERROR
    except ContractInvalid as exc:
        print(f"契约结构不合法：{exc}", file=sys.stderr)
        _print_note(exc)
        return EXIT_ERROR

    markdown = render_markdown(contract)
    if args.out:
        target = Path(args.out)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(markdown, encoding="utf-8")
        except OSError as exc:
            print(f"写入验收表失败：{exc}", file=sys.stderr)
            return EXIT_ERROR
        print(f"[wishboard] 验收表已写入 {target}", file=sys.stderr)
    sys.stdout.write(markdown)
    return EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    """校验人工定稿的契约 JSON，走与解析路径完全相同的三层判定。

    用途：S0 的契约可能由人定稿（例如按真实选型回填充电电流），
    此时仍需证明它通过同一套 schema/完整性/冲突校验，而不是“人写的就算”。
    """
    path = Path(args.file)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(f"读取契约文件失败：{exc}", file=sys.stderr)
        return EXIT_ERROR
    try:
        contract = Contract.from_json(text)
        contract.validate()
    except NeedInfo as exc:
        _print_need_info(exc)
        return EXIT_NEED_INFO
    except ConstraintConflict as exc:
        _print_conflict(exc)
        return EXIT_ERROR
    except ContractInvalid as exc:
        print(f"契约结构不合法：{exc}", file=sys.stderr)
        _print_note(exc)
        return EXIT_ERROR

    print(f"✓ 契约通过校验：{path}")
    print(f"  工程 {contract.project}｜功能 {len(contract.functions)} 项"
          f"｜接口 {len(contract.interfaces)} 项"
          f"｜尺寸 {contract.mechanical.max_size_mm[0]}×{contract.mechanical.max_size_mm[1]}mm"
          f"｜BOM ≤ {contract.cost.bom_max_cny} 元"
          f"｜锁定 {len(contract.locked)} 项")
    if args.out:
        target = Path(args.out)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(render_markdown(contract), encoding="utf-8")
        except OSError as exc:
            print(f"写入验收表失败：{exc}", file=sys.stderr)
            return EXIT_ERROR
        print(f"[wishboard] 验收表已写入 {target}", file=sys.stderr)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """CLI 主函数；返回进程退出码。"""
    _configure_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "contract":
        return _cmd_contract(args)
    if args.command == "render":
        return _cmd_render(args)
    if args.command == "validate":
        return _cmd_validate(args)
    parser.print_help()
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
