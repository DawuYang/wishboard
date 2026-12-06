#!/usr/bin/env python3
"""自动解锁 `sch zone-arrange --apply` 的断言①：把「普通导线直连」的 pin 改造成带标记的桩线。

背景
----
`zone-arrange --apply` 要「件级净化 → 逐件落位 → 重连」，因此它要求**每个连接都能由
重建指令复现**——也就是必须形如「桩线 + netflag/netport/netlabel」。若某个 pin 是普通导线
直连（树上无标记），工具会在断言①拒绝，且**一次只报第一个**：

    断言①红:U1 pin2 经普通导线直连(树上无标记)—— apply 的重建指令盖不住它,拒绝

人工逐个排查很慢，本脚本做机械循环：

    跑 zone-arrange --apply → 解析出 (位号, 脚号) → 查该脚所在网络
    → disconnect → connect --kind <按网络类型> --net <网络> → 重试

直到 `verdict: pass`、或无新 pin 可解（那就停下并如实报告，不硬凑）。

用法::

    python unblock_plain_wires.py --project wishboard-case1-555 --max-rounds 20
    python unblock_plain_wires.py --project xxx --apply-arrange   # 解锁成功后直接重排

判据：只认 `verdict: pass`；任何一轮没解析出新 pin 就停止，不重复无效动作。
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

DEFAULT_EASYEDA_CANDIDATES = [r"C:\Users\15365\Desktop\Hand_skeleton\tools\easyeda.exe"]

# 全局电源网络用对应的 flag 类型，其余用 net_label
POWER_KINDS = {"VBUS_5V": "power", "BAT_P": "power", "VSYS": "power", "3V3": "power"}
GROUND_NETS = {"GND", "AGND", "PGND"}


def find_cli(explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.environ.get("EASYEDA_BIN"):
        return os.environ["EASYEDA_BIN"]
    found = shutil.which("easyeda")
    if found:
        return found
    for candidate in DEFAULT_EASYEDA_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    raise SystemExit("找不到 easyeda CLI：用 --easyeda 指定或设 EASYEDA_BIN")


def build_env(state_dir: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if state_dir:
        base = Path(state_dir)
        env["EASYEDA_WORKFLOW_DIR"] = str(base / "workflow")
        env["EASYEDA_CHECKPOINT_DIR"] = str(base / "checkpoints")
        env["EASYEDA_AUDIT_DIR"] = str(base / "audit")
        for sub in ("workflow", "checkpoints", "audit"):
            (base / sub).mkdir(parents=True, exist_ok=True)
    return env


def run(cli: str, env: dict[str, str], args: list[str]) -> str:
    proc = subprocess.run(
        [cli, *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env,
    )
    return ((proc.stdout or "") + (proc.stderr or "")).strip()


def decode_first_json(text: str):
    start = text.find("{")
    if start < 0:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def json_ok(output: str) -> bool:
    """`connect` / `disconnect` 返回的是 JSON，成功标志是 ok:true，不是文本里的 ✓。"""
    payload = decode_first_json(output)
    return bool(payload and payload.get("ok") is True)


def parse_blocking_pin(output: str) -> tuple[str, str] | None:
    """从断言①消息里取出 (位号, 脚号)。格式：`断言①红:U1 pin2 经普通导线直连`。"""
    match = re.search(r"断言①红[:：]\s*([A-Za-z]+\d+)\s*pin\s*(\d+)", output)
    if not match:
        return None
    return match.group(1), match.group(2)


def net_of_pin(cli: str, env: dict[str, str], project: str,
                designator: str, pin: str) -> str | None:
    """查某脚当前所在网络名（从真实回读，不猜）。"""
    payload = decode_first_json(
        run(cli, env, ["sch", "read", "--project", project])
    )
    if not payload:
        return None
    result = payload.get("result", payload)
    key = f"{designator}.{pin}"
    for net in result.get("nets", []):
        if key in (net.get("pins") or []):
            return net.get("net")
    return None


def kind_for(net: str) -> str:
    if net in GROUND_NETS:
        return "ground"
    return POWER_KINDS.get(net, "net_label")


def has_pass(output: str) -> bool:
    return bool(re.search(r"^verdict:\s*pass\b", output, re.MULTILINE))


# `verdict: pass` 是**规划阶段**的结论，会先于 --apply 的执行结果打印。
# 只看它会把「规划通过但断言①拒绝落地」误判成成功 —— 这是本脚本第一版的真实假通过事故。
# 因此落地成功必须同时满足：规划 pass **且** 输出里没有任何断言/回滚失败标记。
APPLY_FAILURE_MARKERS = (
    "断言①红",
    "断言②红",
    "回滚",
    "PARTIAL STATE",
    "已中止",
    "拒绝",
)


def apply_succeeded(output: str) -> bool:
    return has_pass(output) and not any(
        marker in output for marker in APPLY_FAILURE_MARKERS
    )


def explain_apply_verdict(output: str) -> str:
    """给出人能看懂的落地结论，避免把规划结论当成落地结论。"""
    if not has_pass(output):
        return "规划未通过（无 verdict:pass）"
    hits = [m for m in APPLY_FAILURE_MARKERS if m in output]
    if hits:
        return f"规划通过但落地失败（命中标记：{'、'.join(hits)}）"
    return "规划通过且落地无失败标记"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把普通导线直连改造成带标记桩线，解锁分区重排")
    parser.add_argument("--project", required=True)
    parser.add_argument("--easyeda")
    parser.add_argument("--state-dir")
    parser.add_argument("--max-rounds", type=int, default=20)
    parser.add_argument("--apply-arrange", action="store_true",
                        help="解锁成功后直接执行 zone-arrange --apply")
    parser.add_argument("--dry-run", action="store_true",
                        help="只报告会被改造的 pin，不做写入")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass

    cli, env = find_cli(args.easyeda), build_env(args.state_dir)
    fixed: list[str] = []

    for round_no in range(1, args.max_rounds + 1):
        print(f"\n--- 第 {round_no} 轮：试跑 zone-arrange --apply ---", flush=True)
        out = run(cli, env, ["sch", "zone-arrange", "--project", args.project, "--apply"])

        if apply_succeeded(out):
            print(f"✓ {explain_apply_verdict(out)}", flush=True)
            break

        blocking = parse_blocking_pin(out)
        if blocking is None:
            print("✗ 没有解析出可自动修复的 pin，停止（可能是别的断言失败）", flush=True)
            print("--- 原始输出 ---\n" + out, flush=True)
            return 1

        designator, pin = blocking
        label = f"{designator}:{pin}"
        if label in fixed:
            print(f"✗ {label} 修过一次仍在报，停止以免死循环", flush=True)
            print("--- 原始输出 ---\n" + out, flush=True)
            return 1

        net = net_of_pin(cli, env, args.project, designator, pin)
        if not net:
            print(f"✗ 查不到 {label} 的网络名，停止", flush=True)
            return 1

        kind = kind_for(net)
        print(f"  发现直连 pin：{label}（网络 {net}，将用 {kind} 标记）", flush=True)
        if args.dry_run:
            fixed.append(label)
            continue

        disc = run(cli, env, ["sch", "disconnect", "--project", args.project,
                              "--pin", label])
        print("  disconnect：" + ("ok" if json_ok(disc) else "见输出"), flush=True)

        conn = run(cli, env, ["sch", "connect", "--project", args.project,
                              "--pin", label, "--kind", kind, "--net", net])
        if not json_ok(conn):
            print(f"✗ {label} 重连失败，停止", flush=True)
            print("--- 原始输出 ---\n" + conn, flush=True)
            return 1
        fixed.append(label)
        print(f"  ✓ {label} 已改为 {kind} 桩线，重试", flush=True)
    else:
        print(f"✗ 达到最大轮数 {args.max_rounds} 仍未通过", flush=True)
        return 1

    print(f"\n共改造 {len(fixed)} 个导联：{', '.join(fixed) or '（无）'}", flush=True)

    if args.apply_arrange and not args.dry_run:
        print("\n--- 执行分区重排落地 ---", flush=True)
        out = run(cli, env, ["sch", "zone-arrange", "--project", args.project, "--apply"])
        if apply_succeeded(out):
            print(f"✓ {explain_apply_verdict(out)}", flush=True)
            return 0
        print(f"✗ {explain_apply_verdict(out)}\n" + out, flush=True)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
