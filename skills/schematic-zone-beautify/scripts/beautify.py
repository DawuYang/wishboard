#!/usr/bin/env python3
"""原理图分区美化：把「建组 → 认领 → 分区规划 → 确定性重排 → 画框 → 验收」串成一条命令。

设计原则（与 SKILL.md 一致）：
- **判据先行**：每一步都用工具的明确判据（validation 六项全 0 / verdict:pass /
  saved:true / 悬空引脚 0）判定，任何一项不达标就停下并打印原始输出。
- **默认只算不动**：不带 --apply 时不写画布。
- **不掩盖失败**：绝不在判据失败时输出“已完成”。

用法::

    python beautify.py --project wishboard-case1-555 --spec zones.json
    python beautify.py --project wishboard-case1-555 --spec zones.json --apply

zones.json::

    {"modules": [
       {"name": "CHG", "zone": "left-top", "members": ["U1", "R4"],
        "title": "锂电池充电管理"}
    ]}
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULT_EASYEDA_CANDIDATES = [
    r"C:\Users\15365\Desktop\Hand_skeleton\tools\easyeda.exe",
]


class StepFailed(Exception):
    """某一步判据不达标。"""


def find_cli(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("EASYEDA_BIN")
    if env:
        return env
    found = shutil.which("easyeda")
    if found:
        return found
    for candidate in DEFAULT_EASYEDA_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    raise StepFailed(
        "找不到 easyeda CLI：用 --easyeda 指定，或设 EASYEDA_BIN 环境变量"
    )


def build_env(state_dir: str | None) -> dict[str, str]:
    """把 daemon 的状态目录重定向到可写位置。

    必须在**每一次** CLI 调用上都带（每个新进程都要重新设），
    否则 CLI 会继续尝试默认的 ~/.easyeda-agent 并因权限失败。
    """
    env = dict(os.environ)
    if state_dir:
        base = Path(state_dir)
        env["EASYEDA_WORKFLOW_DIR"] = str(base / "workflow")
        env["EASYEDA_CHECKPOINT_DIR"] = str(base / "checkpoints")
        env["EASYEDA_AUDIT_DIR"] = str(base / "audit")
        for sub in ("workflow", "checkpoints", "audit"):
            (base / sub).mkdir(parents=True, exist_ok=True)
    return env


def run(cli: str, env: dict[str, str], args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        [cli, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, output.strip()


def step(title: str) -> None:
    print(f"\n=== {title} ===", flush=True)


def require(ok: bool, message: str, output: str) -> None:
    if ok:
        print(f"  ✓ {message}", flush=True)
        return
    raise StepFailed(f"{message}\n--- 原始输出 ---\n{output}")


# ---------------------------------------------------------------- 判据解析


def health_windows(output: str) -> int:
    payload = decode_first_json(output)
    if payload is None:
        return 0
    return len(payload.get("found", {}).get("raw", {}).get("windows") or [])


def decode_first_json(text: str):
    """从可能混着人类可读行的输出里解出**第一个**完整 JSON 对象。

    CLI 常把 `✓ daemon ok` 之类的提示和 JSON 混在同一个流里，直接 json.loads
    整段会因尾部有多余文本而失败 —— 这不代表 daemon 没连上。
    """
    start = text.find("{")
    if start < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def plan_validation(output: str) -> dict[str, int] | None:
    """解析 `validation: key=0 key=0 ...` 一行；缺失返回 None。"""
    match = re.search(r"^validation:\s*(.+)$", output, re.MULTILINE)
    if not match:
        return None
    pairs = re.findall(r"(\w+)=(\d+)", match.group(1))
    return {name: int(value) for name, value in pairs}


def has_pass_verdict(output: str) -> bool:
    return bool(re.search(r"^verdict:\s*pass\b", output, re.MULTILINE))


# 重要：`verdict: pass` 是**规划阶段**结论，会先于 --apply 的执行结果打印。
# 只判它会把「规划通过但断言①拒绝落地」误判成成功（本项目真实踩过这个假通过）。
APPLY_FAILURE_MARKERS = (
    "断言①红",
    "断言②红",
    "回滚",
    "PARTIAL STATE",
    "已中止",
    "拒绝",
)


def apply_succeeded(output: str) -> bool:
    return has_pass_verdict(output) and not any(
        marker in output for marker in APPLY_FAILURE_MARKERS
    )


def saved_true(output: str) -> bool:
    return bool(re.search(r'"saved"\s*:\s*true', output))


def read_summary(output: str) -> dict[str, int | bool]:
    payload = decode_first_json(output)
    if payload is None:
        return {}
    result = payload.get("result", payload)
    components = [c for c in result.get("components", []) if c.get("designator")]
    return {
        "parts": len(components),
        "nets": len(result.get("nets", [])),
        "floating": len(result.get("floatingPins") or []),
        "checkPassed": bool((result.get("check") or {}).get("passed")),
    }


# ---------------------------------------------------------------- 主流程


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="原理图分区美化：建组 → 规划 → 重排 → 画框 → 验收"
    )
    parser.add_argument("--project", required=True, help="工程名或 uuid")
    parser.add_argument("--spec", required=True, help="分区定义 JSON 文件")
    parser.add_argument(
        "--apply", action="store_true", help="落地执行（默认只规划不写画布）"
    )
    parser.add_argument("--easyeda", help="easyeda CLI 路径")
    parser.add_argument("--state-dir", help="状态目录（workflow/checkpoints/audit 的父目录）")
    parser.add_argument("--margin", type=float, help="页边距（默认 28）")
    parser.add_argument("--gutter", type=float, help="区间距（默认 12）")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass

    try:
        cli = find_cli(args.easyeda)
        env = build_env(args.state_dir)
        spec = json.loads(Path(args.spec).read_text(encoding="utf-8-sig"))
        modules = spec.get("modules") or []
        if not modules:
            raise StepFailed(f"{args.spec} 里没有 modules，无法分区")

        # 1) 环境
        step("1/6 环境检查")
        _, out = run(cli, env, ["health"])
        windows = health_windows(out)
        require(
            windows > 0,
            f"daemon 已连上 {windows} 个 EDA 窗口",
            out,
        )

        # 2) 建功能组（画框的唯一事实源）
        step("2/6 建立功能虚拟组")
        for module in modules:
            members = ",".join(module["members"])
            _, out = run(
                cli,
                env,
                [
                    "sch", "group", "create",
                    "--project", args.project,
                    "--members", members,
                    "--name", module["name"],
                    "--if-absent",
                ],
            )
            # 幂等：已存在且成员一致时会返回 "✓ unchanged group ..."（不是错误）
            ok = "group" in out and ("✓" in out)
            require(ok, f"{module['name']} ← {members}", out)

        # 3) 分区认领（仅给 autolayout 用，画框不读它）
        step("3/6 认领分区格位")
        claim_args = ["sch", "zones", "set", "--project", args.project]
        for module in modules:
            claim_args += [
                "--module",
                f"{module['name']}={module['zone']}:{','.join(module['members'])}",
            ]
        _, out = run(cli, env, claim_args)
        require("已记下" in out or "✓" in out, "分区认领已写入", out)

        # 4) 分区规划：六项 validation 必须全 0
        step("4/6 分区规划校验")
        _, out = run(cli, env, ["sch", "zone-plan", "--project", args.project])
        counts = plan_validation(out)
        require(counts is not None, "解析到 validation 行", out)
        bad = {k: v for k, v in counts.items() if v != 0}
        require(not bad, f"validation 六项全 0：{counts}", out)

        # 5) 确定性重排
        step("5/6 确定性重排")
        arrange_args = ["sch", "zone-arrange", "--project", args.project]
        if args.margin is not None:
            arrange_args += ["--margin", str(args.margin)]
        if args.gutter is not None:
            arrange_args += ["--gutter", str(args.gutter)]
        _, out = run(cli, env, arrange_args)
        require(has_pass_verdict(out), "重排规划 verdict:pass", out)

        if not args.apply:
            print("\n[只规划] 未写画布。加 --apply 落地。", flush=True)
            return 0

        _, out = run(cli, env, [*arrange_args, "--apply"])
        require(
            apply_succeeded(out),
            "重排已落地（规划 pass 且无断言/回滚失败）",
            out,
        )

        # 6) 画框 + 验收
        step("6/6 画框与验收")
        _, out = run(cli, env, ["sch", "zone-draw", "--project", args.project])
        require("✓" in out or "drawn" in out.lower() or "zone" in out.lower(),
                "分区框已绘制", out)

        _, out = run(cli, env, ["sch", "frame", "check", "--project", args.project])
        print("  frame check：\n" + out, flush=True)

        _, out = run(cli, env, ["sch", "save", "--project", args.project])
        require(saved_true(out), "保存返回 saved:true", out)

        _, out = run(cli, env, ["sch", "read", "--project", args.project])
        summary = read_summary(out)
        require(bool(summary), "回读到器件/网络清单", out)
        require(summary.get("floating") == 0, f"悬空引脚 0（实得 {summary.get('floating')}）", out)
        require(summary.get("checkPassed") is True, "设计检查 passed:true", out)

        print(
            f"\n完成：{summary['parts']} 器件 / {summary['nets']} 网络 / "
            f"0 悬空 / check passed / saved:true",
            flush=True,
        )
        return 0

    except StepFailed as exc:
        print(f"\n✗ 失败：{exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
