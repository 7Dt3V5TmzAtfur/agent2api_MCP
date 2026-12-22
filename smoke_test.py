#!/usr/bin/env python3
"""冒烟测试：把一个真实 Agent2API 的工具挨个打一遍。

    A2A_BASE=http://127.0.0.1:3065 A2A_USER=admin A2A_PASS='密码' python3 smoke_test.py
    # 加 --write 才会碰写操作（会真的改配置，脚本自己负责改回去）

它和 Claude Code 走同一条路：拉起 server.py、tools/call、读结果。
写操作需要的账号 / 模型 id 由只读结果自动发现；实例是空的就跳过并说明。
"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# 优先用 run-desktop.sh：环境变量（key、开关）都集中在那里，别再重复传一遍
LAUNCHER = os.path.join(HERE, "run-desktop.sh")
SERVER = os.path.join(HERE, "server.py")
CMD = [LAUNCHER] if os.access(LAUNCHER, os.X_OK) else [sys.executable, SERVER]

READ_CALLS = [
    ("a2a_list_accounts", {}),
    ("a2a_list_models", {}),
    ("a2a_account_balance", {}),
    ("a2a_routing_queue", {}),
    ("a2a_usage_report", {}),
    ("a2a_credit_report", {}),
    ("a2a_request_logs", {"limit": 5}),
    ("a2a_runtime_logs", {"limit": 5}),
    ("a2a_custom_providers", {}),
    ("a2a_raw_get", {"path": "/api/session?accounts=index&models=0"}),
]


class Mcp:
    def __init__(self):
        self.proc = subprocess.Popen(CMD, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, bufsize=1,
                                     env=os.environ.copy())
        self.n = 0
        self.call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "smoke", "version": "0"}})

    def call(self, method, params=None):
        self.n += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        return json.loads(line) if line else None

    def tool(self, name, args=None):
        """→ (是否被工具自己判为失败, 文本首行, 解析后的 body 或 None)"""
        resp = self.call("tools/call", {"name": name, "arguments": args or {}})
        if resp is None or "error" in resp:
            return True, str(resp), None
        result = resp["result"]
        text = result["content"][0]["text"] if result.get("content") else ""
        body = None
        if "\n" in text and text.startswith("HTTP "):
            try:
                body = json.loads(text.split("\n", 1)[1])
            except json.JSONDecodeError:
                body = None
        return bool(result.get("isError")), text.split("\n")[0], body

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)


def first_model(mcp):
    _, _, body = mcp.tool("a2a_list_models")
    models = ((body or {}).get("data") or {}).get("models") or []
    for row in models:
        mid = row.get("id") or row.get("model")
        provider = row.get("provider") or row.get("providerId")
        if mid and provider:
            return provider, mid, row
    # 内置家没有模型时，退到自定义供应商（它们的模型不在 manage 里）
    _, _, providers = mcp.tool("a2a_custom_providers")
    for prov in ((providers or {}).get("data") or {}).get("providers") or []:
        for model in prov.get("models") or []:
            if model.get("id"):
                return prov["id"], model["id"], model
    return None


def first_account(mcp):
    _, _, body = mcp.tool("a2a_list_accounts")
    rows = ((body or {}).get("data") or {}).get("accounts") or []
    for row in rows:
        if row.get("id"):
            return row["id"]
    return None


def report(flag, name, detail):
    mark = "✗" if flag else "✓"
    print(f"{mark} {name:<26} {detail[:150]}")


def main():
    write = "--write" in sys.argv
    mcp = Mcp()
    failures = 0
    try:
        listed = mcp.call("tools/list")["result"]["tools"]
        print(f"tools/list → {len(listed)} 只\n")

        print("── 只读 ──")
        for name, args in READ_CALLS:
            failed, head, _ = mcp.tool(name, args)
            failures += failed
            report(failed, name, head)

        print("\n── 改动（会改配置，跑完会改回）──")
        model = first_model(mcp)
        account = first_account(mcp)
        if not write:
            print("（未加 --write，跳过）")
        elif not model:
            print("（实例里没有模型，跳过；先加一个账号 / 模型再测）")
        else:
            provider, mid, row = model
            was_enabled = bool(row.get("enabled", True))
            steps = [
                ("a2a_set_model_enabled", {"id": mid, "enabled": not was_enabled}),
                ("a2a_set_model_enabled", {"id": mid, "enabled": was_enabled}),
                ("a2a_set_model_mapping", {"provider": provider, "id": mid,
                                           "alias": "mcp-smoke", "action": "add"}),
                ("a2a_set_model_mapping", {"provider": provider, "id": mid,
                                           "alias": "mcp-smoke", "action": "remove"}),
                ("a2a_set_model_capability", {"provider": provider, "id": mid,
                                              "capabilities": {"maxInputTokens": 200000}}),
            ]
            if account:
                steps += [
                    ("a2a_set_account_enabled", {"id": account, "enabled": False}),
                    ("a2a_set_account_enabled", {"id": account, "enabled": True}),
                    ("a2a_move_account", {"id": account, "direction": "down"}),
                    ("a2a_move_account", {"id": account, "direction": "up"}),
                ]
            else:
                print("（没有账号，账号类工具跳过）")
            for name, args in steps:
                failed, head, _ = mcp.tool(name, args)
                failures += failed
                report(failed, name, f"{json.dumps(args, ensure_ascii=False)[:110]} → {head}")
    finally:
        mcp.close()

    print(f"\n{'全部通过' if failures == 0 else f'{failures} 项失败'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
