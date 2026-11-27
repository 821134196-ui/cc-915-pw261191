"""一键启动：模型A(8401) + 模型B(8402) + 网关/控制面(8400)。"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from release_gate.app import serve as serve_gateway
from release_gate.config import GATEWAY_PORT, MODEL_A_PORT, MODEL_B_PORT
from release_gate.model_server import make_server


def _run(server, name: str) -> None:
    print(f"[{name}] serving on {server.server_address}")
    server.serve_forever()


def main() -> None:
    model_a = make_server(MODEL_A_PORT, "A")
    model_b = make_server(MODEL_B_PORT, "B")
    threads = [
        threading.Thread(target=_run, args=(model_a, "model-a"), daemon=True),
        threading.Thread(target=_run, args=(model_b, "model-b"), daemon=True),
    ]
    for t in threads:
        t.start()
    time.sleep(0.2)
    print("=" * 64)
    print(f" 回放页面:   http://127.0.0.1:{GATEWAY_PORT}/")
    print(f" 网关API:    http://127.0.0.1:{GATEWAY_PORT}/api/state")
    print(f" 模型A(基线): http://127.0.0.1:{MODEL_A_PORT}/health")
    print(f" 模型B(候选): http://127.0.0.1:{MODEL_B_PORT}/health")
    print("=" * 64)
    try:
        serve_gateway(GATEWAY_PORT)
    except KeyboardInterrupt:
        model_a.shutdown()
        model_b.shutdown()


if __name__ == "__main__":
    main()
