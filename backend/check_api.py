r"""API 连通性自检：一条命令确认「地址对不对、模型在不在售、function calling 能不能用、一次花多少钱」。

用法（在项目根目录）：
    .\.venv\Scripts\python.exe -m backend.check_api
    .\.venv\Scripts\python.exe -m backend.check_api --base https://xxx/compatible-mode/v1
    .\.venv\Scripts\python.exe -m backend.check_api --model qwen3.7-flash
    .\.venv\Scripts\python.exe -m backend.check_api --list      # 只列可用模型
    .\.venv\Scripts\python.exe -m backend.check_api --try-all   # 挨个试几个常见地址，看你的 key 认哪个

它做三件事：
1. GET {base}/models  —— 把账号下真正在售的模型 ID 打出来（不用瞎猜名字）；
2. POST 一次最小对话 —— 验证 key、地址、模型三者是否匹配，并打印真实 usage 与花费；
3. 带 tools 再发一次 —— 确认该模型支持 function calling（Agent 的工具调用靠它）。

不写数据库、不改任何配置，失败就退出，安全可反复跑。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

from .app.config import settings


def _mask(key: str) -> str:
    if not key:
        return "(空)"
    return key[:8] + "*" * 6 + key[-4:] if len(key) > 14 else key[:4] + "***"


def _say(icon: str, text: str) -> None:
    print(f"{icon} {text}")


def list_models(client: httpx.Client, base: str, key: str) -> list[str]:
    r"""GET /models。有的平台不开放这个端点，404 就返回空列表，不影响后面的对话测试。"""
    try:
        r = client.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"})
    except Exception as exc:
        msg = str(exc)
        if "getaddrinfo" in msg or "Name or service not known" in msg or "11001" in msg:
            _say("✗", f"域名解析失败：{base}")
            _say("→", "这个地址在当前网络下不存在，八成是从控制台复制时被截断了。")
            _say("→", "回控制台点右侧「复制」按钮拿完整 Base URL，或先用 --try-all 试常见地址。")
        else:
            _say("!", f"/models 请求异常：{exc}")
        return []
    if r.status_code != 200:
        _say("!", f"/models 返回 {r.status_code}（部分平台不开放此端点，可忽略）：{r.text[:160]}")
        return []
    data = r.json().get("data") or []
    ids = [m.get("id", "") for m in data if m.get("id")]
    return ids


def chat_once(client: httpx.Client, base: str, key: str, model: str, with_tools: bool, no_think: bool = False) -> dict | None:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "只回复两个字：收到"}],
        "max_tokens": 32,
        "temperature": 0.2,
    }
    if no_think:
        payload["enable_thinking"] = False
    if with_tools:
        payload["messages"] = [
            {"role": "user", "content": "帮我查一下南京有哪些景点，用工具查。"}
        ]
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "search_attractions",
                    "description": "按城市检索景点",
                    "parameters": {
                        "type": "object",
                        "properties": {"city": {"type": "string"}},
                        "required": ["city"],
                    },
                },
            }
        ]
        payload["tool_choice"] = "auto"

    t0 = time.time()
    try:
        r = client.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=payload,
        )
    except Exception as exc:
        _say("✗", f"请求发不出去：{exc}")
        return None
    cost_ms = int((time.time() - t0) * 1000)

    if r.status_code != 200:
        _say("✗", f"HTTP {r.status_code}（{cost_ms} ms）")
        body = r.text[:400]
        print(f"   响应体：{body}")
        if r.status_code == 401:
            _say("→", "401 = key 不对或不属于这个地址。检查：key 是否抄全；是否拿的是另一个平台（dashscope / qianwenai）的 key。")
        elif r.status_code == 403:
            _say("→", "403 = key 没权限调这个模型，通常是没开通/没实名，去控制台「模型广场」开通一下。")
        elif r.status_code == 404:
            _say("→", "404 = 地址或模型 ID 不存在。先跑 --list 看真实模型 ID；地址要含 /compatible-mode/v1。")
        elif r.status_code == 429:
            _say("→", "429 = 限流或余额不足，等一会儿或去账单页充值。")
        return None

    data = r.json()
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    usage = data.get("usage") or {}
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    cost = settings.cost(pt, ct)
    _say("✓", f"HTTP 200（{cost_ms} ms）  model={data.get('model')}")
    print(f"   tokens: 输入 {pt} / 输出 {ct} → 本次约 ¥{cost:.6f}")
    if with_tools:
        calls = msg.get("tool_calls") or []
        if calls:
            names = ", ".join(c.get("function", {}).get("name", "?") for c in calls)
            _say("✓", f"function calling 可用，模型调用了：{names}")
        else:
            _say("!", "模型没返回 tool_calls（可能不支持工具调用，或这次它选择直接说话）")
            print(f"   回复：{str(msg.get('content'))[:120]}")
    else:
        print(f"   回复：{str(msg.get('content'))[:80]}")
    return {"prompt_tokens": pt, "completion_tokens": ct, "cost": cost}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=settings.llm_base_url, help="覆盖 LLM_BASE_URL")
    ap.add_argument("--model", default=settings.llm_model, help="覆盖 LLM_MODEL")
    ap.add_argument("--key", default=settings.llm_api_key, help="覆盖 LLM_API_KEY")
    ap.add_argument("--list", action="store_true", help="只列出可用模型")
    ap.add_argument("--try-all", action="store_true", help="挨个试几个常见地址，找出你这个 key 认哪个")
    ap.add_argument("--no-think", action="store_true", help="请求体带 enable_thinking=false，对比输出 token 能省多少")
    args = ap.parse_args()

    base = args.base.rstrip("/")
    print("=" * 60)
    _say("·", f"地址：{base}")
    _say("·", f"模型：{args.model}")
    _say("·", f"密钥：{_mask(args.key)}")
    print("=" * 60)
    if not args.key:
        _say("✗", "LLM_API_KEY 是空的，先把 key 填进项目根目录的 .env")
        return 2

    if args.try_all:
        candidates = []
        for c in (
            base,
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "https://cn-beijing.maas.qianwenai.com/compatible-mode/v1",
            "https://api.deepseek.com/v1",
        ):
            if c.rstrip("/") not in candidates:
                candidates.append(c.rstrip("/"))
        print("逐个试探 key 属于哪个平台：\n")
        with httpx.Client(timeout=20) as client:
            for c in candidates:
                print("-" * 60)
                _say("·", c)
                try:
                    r = client.post(
                        f"{c}/chat/completions",
                        headers={"Authorization": f"Bearer {args.key}", "Content-Type": "application/json"},
                        json={
                            "model": args.model,
                            "messages": [{"role": "user", "content": "hi"}],
                            "max_tokens": 8,
                        },
                    )
                except Exception as exc:
                    _say("✗", f"连不上：{str(exc)[:80]}")
                    continue
                if r.status_code == 200:
                    _say("✓", "这个地址可用！把它填进 LLM_BASE_URL")
                    print(f"   返回：{r.text[:150]}")
                    return 0
                _say("✗", f"HTTP {r.status_code}：{r.text[:120]}")
                if r.status_code in (401, 403):
                    _say("→", "key 不属于这个平台（或没开通该模型）")
        print("-" * 60)
        _say("!", "没有一个地址通过：确认 key 是「千问AI平台 → 按量付费」里创建的那把，并把 Base URL 完整复制")
        return 1

    if not base.endswith("/compatible-mode/v1") and "compatible" not in base:
        _say("!", "地址看着不像 OpenAI 兼容端点，通常应以 /compatible-mode/v1 结尾")

    with httpx.Client(timeout=30) as client:
        ids = list_models(client, base, args.key)
        if ids:
            _say("✓", f"账号下可用模型 {len(ids)} 个")
            cheap = [i for i in ids if any(k in i.lower() for k in ("flash", "turbo", "lite", "mini"))]
            if cheap:
                print("   便宜档候选：" + ", ".join(cheap[:12]))
            if args.model not in ids:
                _say("!", f"你配的 {args.model} 不在这个列表里，建议换成上面某个 ID")
            if args.list:
                return 0
        elif args.list:
            _say("!", "该平台未开放 /models，无法列模型")
            return 1

        print("-" * 60 + "\n① 最小对话测试")
        if chat_once(client, base, args.key, args.model, with_tools=False, no_think=args.no_think) is None:
            return 1

        print("-" * 60 + "\n② function calling 测试")
        if chat_once(client, base, args.key, args.model, with_tools=True, no_think=args.no_think) is None:
            return 1

    print("=" * 60)
    _say("✓", "全部通过：地址、key、模型、工具调用都对得上，可以 .\\run.ps1 起了")
    _say("·", "记得把 PRICE_IN_PER_MTOK / PRICE_OUT_PER_MTOK 改成官网单价，前端花费才是准的")
    return 0


if __name__ == "__main__":
    sys.exit(main())