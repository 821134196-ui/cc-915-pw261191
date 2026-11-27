#!/usr/bin/env python3
"""命令行入口：python -m release_gate.cli <command>。

示例：
  python -m release_gate.cli serve              # 启动整套服务
  python -m release_gate.cli model A            # 单独启动模型 A
  python -m release_gate.cli model B            # 单独启动模型 B
  python -m release_gate.cli gateway            # 单独启动网关
  python -m release_gate.cli scenario bias      # 切换 B 场景
  python -m release_gate.cli replay --rounds 1  # 影子回放
  python -m release_gate.cli gate               # 执行门禁评估
  python -m release_gate.cli rollout advance    # 推进路由
  python -m release_gate.cli rollout rollback   # 回滚
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request

from .config import GATEWAY_PORT, MODEL_A_PORT, MODEL_B_PORT


def _api(path: str, method: str = "GET", payload: dict | None = None) -> dict:
    base = f"http://127.0.0.1:{GATEWAY_PORT}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return json.loads(exc.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地模型发布门禁 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve")
    p_model = sub.add_parser("model")
    p_model.add_argument("name", choices=["A", "B"])
    sub.add_parser("gateway")

    p_scn = sub.add_parser("scenario")
    p_scn.add_argument("name", choices=["bias", "slow", "clean"])

    p_rep = sub.add_parser("replay")
    p_rep.add_argument("--rounds", type=int, default=1)

    sub.add_parser("gate")
    p_roll = sub.add_parser("rollout")
    p_roll.add_argument("action", choices=["advance", "rollback"])
    sub.add_parser("state")
    sub.add_parser("reset")

    args = parser.parse_args(argv)

    if args.cmd == "serve":
        from .run_all import main as run_all
        run_all()
        return 0
    if args.cmd == "model":
        from .model_server import serve
        serve(args.name, MODEL_A_PORT if args.name == "A" else MODEL_B_PORT)
        return 0
    if args.cmd == "gateway":
        from .app import serve
        serve(GATEWAY_PORT)
        return 0

    if args.cmd == "scenario":
        print(json.dumps(_api("/api/scenario", "POST", {"scenario": args.name}),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "replay":
        print(json.dumps(_api("/api/replay", "POST", {"rounds": args.rounds}),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "gate":
        print(json.dumps(_api("/api/gate/evaluate", "POST", {}),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "rollout":
        print(json.dumps(_api(f"/api/rollout/{args.action}", "POST", {}),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "state":
        print(json.dumps(_api("/api/state"), ensure_ascii=False, indent=2))
    elif args.cmd == "reset":
        print(json.dumps(_api("/api/reset", "POST", {}), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
