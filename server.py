#!/usr/bin/env python3
"""Agent2API 的 MCP server —— 把面板 /api 的能力包成 MCP 工具。

这个进程不实现任何业务：登录、拼路径、发 HTTP、把响应原样回给模型。
所有能力都来自 Agent2API 自己的管理接口，和界面按钮走同一条链。

工具与 Agent2API 内置助手（assistant-tools.ts）的 20 只一一对应，
唯一没有对应的是「读取附件」—— 那是聊天附件，不在 /api 上，见 README。

依赖：Python 3.8+ 标准库，零 pip。

环境变量：
    A2A_BASE          Agent2API 地址，默认 http://127.0.0.1:3065
    A2A_USER          面板管理员账号
    A2A_PASS          面板管理员密码
    A2A_TOKEN         直接给 accessToken（设置后跳过登录，绕开人机验证）
    A2A_API_KEY       网关 Key（sk-a2a-…）；实测 /api/* 也认它，桌面版只能靠它
    A2A_ALLOW_WRITES  置 1 才开放写操作与消耗额度的操作（默认只读）
    A2A_TIMEOUT       单次 HTTP 超时秒数，默认 30
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import http.cookiejar

BASE = os.environ.get("A2A_BASE", "http://127.0.0.1:3065").rstrip("/")
USER = os.environ.get("A2A_USER", "")
PASS = os.environ.get("A2A_PASS", "")
TOKEN = os.environ.get("A2A_TOKEN", "")
API_KEY = os.environ.get("A2A_API_KEY", "")
ALLOW_WRITES = os.environ.get("A2A_ALLOW_WRITES") == "1"
TIMEOUT = float(os.environ.get("A2A_TIMEOUT", "30"))

_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(_JAR))
_LOGGED_IN = False
WRITE_DENIED = "已拒绝：本 server 处于只读模式（需要环境变量 A2A_ALLOW_WRITES=1）。"


def log(msg):
    """诊断只走 stderr —— stdout 是 MCP 协议通道。"""
    print(f"[a2a-mcp] {msg}", file=sys.stderr, flush=True)


def _login():
    global _LOGGED_IN
    if _LOGGED_IN:
        return
    if TOKEN or API_KEY:
        _LOGGED_IN = True
        return
    if not USER:
        _LOGGED_IN = True
        return
    body = json.dumps({"username": USER, "password": PASS}).encode()
    req = urllib.request.Request(f"{BASE}/api/panel/login", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"面板登录失败：HTTP {exc.code} {detail}") from None
    _LOGGED_IN = True
    log("面板登录成功")


def api(method, path, payload=None, api_key=None):
    """一次管理接口请求 → (状态码, 文本)。失败不抛，交给调用方当数据处理。

    api_key 是「网关 Key」，只有真打上游的接口（模型测试、生图）需要；
    它和面板会话是两套凭证，所以走 x-api-key 头，不覆盖面板的 Authorization。
    """
    _login()
    data = None
    headers = {}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    api_key = api_key or API_KEY
    if api_key:
        # 只走 x-api-key：实测把网关 Key 放进 Authorization 会顶掉面板会话，
        # /api/models/test 会回 invalid_api_key。
        headers["x-api-key"] = api_key
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with _OPENER.open(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _pretty(status, text, limit=40000):
    try:
        body = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        body = text
    if len(body) > limit:
        body = body[:limit] + "\n…（已截断）"
    return f"HTTP {status}\n{body}"


def q(args, mapping):
    """把工具参数按 mapping（工具参数名 → 查询参数名）拼成查询串，空值丢掉。"""
    pairs = {}
    for tool_key, api_key in mapping.items():
        value = args.get(tool_key)
        if value is not None and value != "":
            pairs[api_key] = value
    return ("?" + urllib.parse.urlencode(pairs)) if pairs else ""


# ── 只读工具 ────────────────────────────────────────────────────────────

def t_list_accounts(args):
    return _pretty(*api("GET", "/api/accounts" + q(args, {"provider": "provider", "enabled": "enabled"})))


def t_account_detail(args):
    aid = urllib.parse.quote(args.get("id", ""))
    if not aid:
        return "缺少参数 id。"
    status, detail = api("GET", f"/api/accounts/{aid}")
    usage_status, usage = api("GET", f"/api/accounts/usage?id={aid}")
    return _pretty(status, detail) + "\n\n--- 用量快照 ---\n" + _pretty(usage_status, usage)


def t_routing_queue(args):
    return _pretty(*api("GET", "/api/routing/queue" + q(args, {"model": "model"})))


def t_usage_report(args):
    return _pretty(*api("GET", "/api/stats/summary" + q(args, {
        "range": "range", "startDate": "startDate", "endDate": "endDate", "apiKey": "apiKey"})))


def t_credit_report(args):
    return _pretty(*api("GET", "/api/stats/credits" + q(args, {
        "range": "range", "startDate": "startDate", "endDate": "endDate"})))


def t_request_logs(args):
    return _pretty(*api("GET", "/api/stats/requests" + q(args, {
        "limit": "limit", "offset": "offset", "status": "status", "provider": "provider",
        "model": "model", "range": "range", "startDate": "startDate", "endDate": "endDate"})))


def t_runtime_logs(args):
    return _pretty(*api("GET", "/api/logs" + q(args, {
        "limit": "limit", "level": "level", "sinceId": "sinceId"})))


def t_list_models(args):
    """manage 只列内置家的模型；自定义供应商的模型藏在 /api/custom-providers 里，
    所以这里把两边拼起来回 —— 否则用户那台全是自定义家时，工具会答「一个模型都没有」。"""
    manage = api("GET", "/api/models/manage")
    custom = api("GET", "/api/custom-providers")
    out = _pretty(*manage) + "\n\n--- 自定义供应商的模型 ---\n" + _pretty(*custom)
    return out


def _custom_providers():
    status, text = api("GET", "/api/custom-providers")
    if status != 200:
        return []
    try:
        return (json.loads(text).get("data") or {}).get("providers") or []
    except json.JSONDecodeError:
        return []


def _custom_provider_of(model_id, provider_hint=""):
    """在自定义供应商里找「哪家挂着这个模型」。给出 provider 时直接按 id 找。"""
    for prov in _custom_providers():
        if provider_hint and prov.get("id") != provider_hint:
            continue
        if any(m.get("id") == model_id for m in prov.get("models") or []):
            return prov
    return None


def _save_custom_models(prov):
    """整表保存：接口要求把 models + mappings 一起提交，所以先改本地副本再整体写回。"""
    return api("POST", "/api/custom-providers/models", {
        "providerId": prov["id"],
        "models": prov.get("models") or [],
        "mappings": prov.get("mappings") or [],
    })


def t_account_balance(args):
    """查余额；refresh=true 会先让服务端真去上游拉一次（可能慢、可能耗额度）。"""
    if args.get("refresh"):
        if not ALLOW_WRITES:
            return WRITE_DENIED + "（刷新会真打上游）"
        target = args.get("id")
        body = {"id": target} if target else {"ids": []}
        api("POST", "/api/accounts/usage/start", body)
    return _pretty(*api("GET", "/api/accounts/usage" + q(args, {"id": "id"})))


def t_custom_providers(args):
    return _pretty(*api("GET", "/api/custom-providers"))


# ── 改动类 / 消耗额度类（默认锁住）─────────────────────────────────────

def t_set_model_enabled(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    if not args.get("id"):
        return "缺少参数 id。"
    enabled = bool(args.get("enabled", True))
    prov = _custom_provider_of(args["id"], args.get("provider", ""))
    if prov:  # 自定义供应商：整表保存，走 /api/custom-providers/models
        for model in prov.get("models") or []:
            if model.get("id") == args["id"]:
                model["enabled"] = enabled
        status, text = _save_custom_models(prov)
        return f"（自定义供应商 {prov['id']}，整表保存）\n" + _pretty(status, text)
    return _pretty(*api("POST", "/api/models/state", {"id": args["id"], "enabled": enabled}))


def t_set_model_mapping(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    missing = [k for k in ("provider", "id", "alias", "action") if not args.get(k)]
    if missing:
        return f"缺少参数：{', '.join(missing)}"
    action = args["action"]
    if str(args["provider"]).startswith("custom-"):
        prov = _custom_provider_of(args["id"], args["provider"])
        if prov is None:
            return f"自定义供应商 {args['provider']} 里没有模型 {args['id']}。"
        mappings = [m for m in (prov.get("mappings") or [])
                    if not (m.get("alias") == args["alias"] and m.get("target") == args["id"])]
        if action != "remove":
            mappings.append({"alias": args["alias"], "target": args["id"],
                             "enabled": action != "disable"})
        prov["mappings"] = mappings
        status, text = _save_custom_models(prov)
        return f"（自定义供应商 {prov['id']}，整表保存）\n" + _pretty(status, text)
    if action == "remove":
        return _pretty(*api("POST", "/api/models/mappings/remove",
                            {"alias": args["alias"], "target": args["id"], "provider": args["provider"]}))
    return _pretty(*api("POST", "/api/models/mappings", {
        "alias": args["alias"], "target": args["id"], "provider": args["provider"],
        "enabled": action == "enable"}))


def t_set_model_capability(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    if not (args.get("provider") and args.get("id")):
        return "缺少参数 provider 或 id。"
    caps = args.get("capabilities") or {}
    if str(args["provider"]).startswith("custom-"):
        prov = _custom_provider_of(args["id"], args["provider"])
        if prov is None:
            return f"自定义供应商 {args['provider']} 里没有模型 {args['id']}。"
        for model in prov.get("models") or []:
            if model.get("id") == args["id"]:
                # 只写用户覆盖的稀疏表，别把补齐值一起存成「用户设定」
                merged = dict(model.get("capabilities") or {})
                merged.update(caps)
                model["capabilities"] = merged
        status, text = _save_custom_models(prov)
        return f"（自定义供应商 {prov['id']}，整表保存）\n" + _pretty(status, text)
    return _pretty(*api("POST", "/api/models/capabilities", {
        "provider": args["provider"], "id": args["id"], "capabilities": caps}))


def t_test_model(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED + "（测试是真打上游、会记账）"
    if not (args.get("provider") and args.get("id")):
        return "缺少参数 provider 或 id。"
    if not args.get("apiKey"):
        return "缺少参数 apiKey：这是真打上游的请求，需要一把网关 Key（/api/keys 里创建）。"
    payload = {"provider": args["provider"], "model": args["id"],
               "test_id": "mcp-" + os.urandom(4).hex()}
    if args.get("prompt"):
        payload["prompt"] = args["prompt"]
    return _pretty(*api("POST", "/api/models/test", payload, api_key=args["apiKey"]))


def t_set_account_order(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    queue = args.get("queue") or []
    if not isinstance(queue, list) or not queue:
        return "缺少参数 queue（账号 id 数组，从队首到队尾）。"
    return _pretty(*api("POST", "/api/accounts/reorder", {"queue": [str(x) for x in queue]}))


def t_move_account(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    if not args.get("id"):
        return "缺少参数 id。"
    direction = "down" if args.get("direction") == "down" else "up"
    return _pretty(*api("POST", f"/api/accounts/{urllib.parse.quote(args['id'])}/move",
                        {"direction": direction}))


def t_set_account_enabled(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    if not args.get("id"):
        return "缺少参数 id。"
    return _pretty(*api("PATCH", f"/api/accounts/{urllib.parse.quote(args['id'])}",
                        {"enabled": bool(args.get("enabled", True))}))


def t_import_accounts(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED
    payload = args.get("json")
    if payload is None:
        return "缺少参数 json（账号对象或对象数组）。"
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            return f"json 解析失败：{exc}"
    if isinstance(payload, list):
        return _pretty(*api("POST", "/api/accounts/import", payload))
    return _pretty(*api("POST", "/api/accounts", payload))


def t_generate_image(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED + "（生图会消耗额度）"
    if not (args.get("model") and args.get("prompt")):
        return "缺少参数 model 或 prompt。"
    if not args.get("apiKey"):
        return "缺少参数 apiKey：生图会真打上游，需要一把网关 Key。"
    # confirmed：生图接口在「确认模式」下要求这个字段；本 server 的确认就是 A2A_ALLOW_WRITES
    body = {"model": args["model"], "prompt": args["prompt"], "confirmed": True}
    if args.get("n") is not None:
        body["n"] = args["n"]
    if args.get("session"):
        body["session"] = args["session"]
    return _pretty(*api("POST", "/api/assistant/images/generations", body, api_key=args["apiKey"]))


def t_edit_image(args):
    if not ALLOW_WRITES:
        return WRITE_DENIED + "（编辑图片会消耗额度）"
    if not (args.get("model") and args.get("prompt")):
        return "缺少参数 model 或 prompt。"
    if not args.get("apiKey"):
        return "缺少参数 apiKey：编辑图片会真打上游，需要一把网关 Key。"
    body = {"model": args["model"], "prompt": args["prompt"], "confirmed": True}
    if args.get("images"):
        body["images"] = args["images"]
    if args.get("session"):
        body["session"] = args["session"]
    return _pretty(*api("POST", "/api/assistant/images/edits", body, api_key=args["apiKey"]))


def t_raw_get(args):
    """只读逃生口：给还没包成工具的面板接口用。"""
    path = args.get("path", "")
    if not path.startswith("/api/"):
        return "只允许 /api/ 开头的路径。"
    if path.startswith("/api/panel") or path.startswith("/api/backup"):
        return "该前缀涉及登录与备份，不开放。"
    return _pretty(*api("GET", path))


# ── 工具表 ─────────────────────────────────────────────────────────────

def tool(name, desc, schema, run):
    return {"name": name, "description": desc, "inputSchema": schema, "run": run}


OBJ = {"type": "object", "properties": {}}

TOOLS = [
    # 只读
    tool("a2a_list_accounts", "列出账号：启用状态、优先级、可用模型数，可按 provider / enabled 过滤。",
         {"type": "object", "properties": {
             "provider": {"type": "string", "description": "供应商 id，如 megaseek"},
             "enabled": {"type": "string", "description": "1 只看启用，0 只看禁用"}}}, t_list_accounts),
    tool("a2a_account_detail", "单个账号详情：凭证状态、限流、并发、代理、限制器，附一份用量快照。",
         {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}, t_account_detail),
    tool("a2a_routing_queue", "路由队列：候选账号顺序、被跳过的账号与原因、当前策略。",
         {"type": "object", "properties": {"model": {"type": "string", "description": "可选，只看某个模型"}}},
         t_routing_queue),
    tool("a2a_usage_report", "用量报表：Token 用量、成功率、按供应商/账号排行与趋势。",
         {"type": "object", "properties": {
             "range": {"type": "string", "description": "时间范围，如 1 / 7 / 30（天）"},
             "startDate": {"type": "string"}, "endDate": {"type": "string"},
             "apiKey": {"type": "string", "description": "只统计某把网关 Key"}}}, t_usage_report),
    tool("a2a_credit_report", "积分消耗报表：按账号与按天统计。",
         {"type": "object", "properties": {
             "range": {"type": "string"}, "startDate": {"type": "string"}, "endDate": {"type": "string"}}},
         t_credit_report),
    tool("a2a_request_logs", "请求日志：状态、耗时、账号、积分、错误与重试（不读对话正文）。",
         {"type": "object", "properties": {
             "limit": {"type": "integer"}, "offset": {"type": "integer"},
             "status": {"type": "string"}, "provider": {"type": "string"}, "model": {"type": "string"},
             "range": {"type": "string"}, "startDate": {"type": "string"}, "endDate": {"type": "string"}}},
         t_request_logs),
    tool("a2a_runtime_logs", "运行日志：凭证、插件、定时任务的脱敏摘要。",
         {"type": "object", "properties": {
             "limit": {"type": "integer"}, "level": {"type": "string"}, "sinceId": {"type": "integer"}}},
         t_runtime_logs),
    tool("a2a_list_models", "列出模型、映射与推理等级（含禁用条目与已关闭的映射）。", OBJ, t_list_models),
    tool("a2a_account_balance", "账号余额 / 剩余额度快照。refresh=true 会真去上游拉一次（需写权限）。",
         {"type": "object", "properties": {
             "id": {"type": "string"}, "refresh": {"type": "boolean"}}}, t_account_balance),
    tool("a2a_custom_providers", "列出自定义供应商：名称、Base URL、协议、模型清单。", OBJ, t_custom_providers),

    # 改动类（默认锁住）
    tool("a2a_set_model_enabled", "启用 / 禁用模型（只改对外可用性）；自定义供应商的模型会自动按整表保存处理。",
         {"type": "object", "properties": {
             "id": {"type": "string"}, "enabled": {"type": "boolean"},
             "provider": {"type": "string", "description": "可选；自定义供应商同名模型重名时用"}},
          "required": ["id"]}, t_set_model_enabled),
    tool("a2a_set_model_mapping", "新增 / 启用 / 禁用 / 删除模型映射名。",
         {"type": "object", "properties": {
             "provider": {"type": "string"}, "id": {"type": "string"},
             "alias": {"type": "string"}, "action": {"enum": ["add", "enable", "disable", "remove"]}},
          "required": ["provider", "id", "alias", "action"]}, t_set_model_mapping),
    tool("a2a_set_model_capability", "改模型能力位：maxInputTokens / maxOutputTokens / supportsToolCall / supportsImages / supportsVideo / supportsReasoning。",
         {"type": "object", "properties": {
             "provider": {"type": "string"}, "id": {"type": "string"},
             "capabilities": {"type": "object", "description": "只写要改的键"}},
          "required": ["provider", "id", "capabilities"]}, t_set_model_capability),
    tool("a2a_test_model", "对模型发一次真实请求，回报连通性与耗时（消耗额度）。",
         {"type": "object", "properties": {
             "provider": {"type": "string"}, "id": {"type": "string"},
             "prompt": {"type": "string"},
             "apiKey": {"type": "string", "description": "网关 Key（真打上游必需）"}},
          "required": ["provider", "id", "apiKey"]}, t_test_model),
    tool("a2a_set_account_order", "整队重排账号（从队首到队尾的 id 数组）；提供商顺位也由它表达：同 provider 的 id 连在一起，谁在前谁先试。",
         {"type": "object", "properties": {"queue": {"type": "array", "items": {"type": "string"}}},
          "required": ["queue"]}, t_set_account_order),
    tool("a2a_move_account", "把某个账号在队列里上移 / 下移一位。",
         {"type": "object", "properties": {
             "id": {"type": "string"}, "direction": {"enum": ["up", "down"]}},
          "required": ["id"]}, t_move_account),
    tool("a2a_set_account_enabled", "启用 / 禁用账号（禁用 = 移出转发队列，高危）。",
         {"type": "object", "properties": {
             "id": {"type": "string"}, "enabled": {"type": "boolean"}}, "required": ["id"]},
         t_set_account_enabled),
    tool("a2a_import_accounts", "导入账号：数组走批量导入接口，单个对象走新增接口（同身份会更新凭证，高危）。",
         {"type": "object", "properties": {
             "json": {"description": "账号对象或对象数组（也可以是 JSON 字符串）"}},
          "required": ["json"]}, t_import_accounts),
    tool("a2a_generate_image", "按文本生成图片（消耗额度，需要可用的图片模型）。",
         {"type": "object", "properties": {
             "model": {"type": "string"}, "prompt": {"type": "string"}, "n": {"type": "integer"},
             "apiKey": {"type": "string", "description": "网关 Key（必需）"},
             "session": {"type": "string", "description": "助手会话 ID（接口要求；没有就用不了这条链路）"}},
          "required": ["model", "prompt", "apiKey"]}, t_generate_image),
    tool("a2a_edit_image", "编辑图片 / 按参考图生成（消耗额度）。images 可写 assistant-image:ID。",
         {"type": "object", "properties": {
             "model": {"type": "string"}, "prompt": {"type": "string"},
             "images": {"type": "array", "items": {"type": "string"}},
             "apiKey": {"type": "string", "description": "网关 Key（必需）"},
             "session": {"type": "string", "description": "助手会话 ID（接口要求）"}},
          "required": ["model", "prompt", "apiKey"]}, t_edit_image),
    tool("a2a_raw_get", "只读逃生口：直接 GET 任意 /api/ 路径，用于尚未封装的面板接口。",
         {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}, t_raw_get),
]

BY_NAME = {t["name"]: t for t in TOOLS}
PROTOCOL_VERSION = "2024-11-05"


def handle(msg):
    method, msg_id = msg.get("method"), msg.get("id")

    if method == "initialize":
        result = {
            "protocolVersion": msg.get("params", {}).get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agent2api-mcp", "version": "0.2.0"},
        }
    elif method in ("notifications/initialized", "initialized"):
        return None
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": t["name"], "description": t["description"],
                             "inputSchema": t["inputSchema"]} for t in TOOLS]}
    elif method == "tools/call":
        params = msg.get("params", {})
        found = BY_NAME.get(params.get("name"))
        if found is None:
            return _error(msg_id, -32602, f"未知工具：{params.get('name')}")
        try:
            text = found["run"](params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}]}
        except Exception as exc:
            result = {"content": [{"type": "text", "text": f"工具执行失败：{exc}"}], "isError": True}
    else:
        if msg_id is None:
            return None
        return _error(msg_id, -32601, f"不支持的方法：{method}")

    if msg_id is None:
        return None
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def main():
    log(f"就绪：base={BASE} 账号={'有' if (USER or TOKEN or API_KEY) else '无'} 写权限={'开' if ALLOW_WRITES else '关'} 工具={len(TOOLS)}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            log(f"收到非 JSON 行，已忽略：{line[:120]}")
            continue
        resp = handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
