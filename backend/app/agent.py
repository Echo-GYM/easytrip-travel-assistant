"""Agent：函数调用（function calling）循环。

大模型在这里只干三件事：理解用户说了什么、决定调哪个本地工具、把工具结果整理成短结论。
景点筛选、排期、算钱全部由 tools.py 在本地完成，所以 token 消耗极低，也不会编造景点。
"""
from __future__ import annotations

import json
from datetime import date

from . import db, llm, memory, rag, tools, weather
from .config import settings

SYSTEM_PROMPT = (
    "你是 EasyTrip 行程助手，只处理旅游行程与出行咨询。硬性规则：\n"
    "1. 用户要行程/路线/规划时，必须调用 build_itinerary 拿到真实排程；问某地贴士、注意事项时调用 get_travel_tips；"
    "只想看景点时调用 search_attractions。严禁自己编造景点、门票、开放时间。\n"
    "2. 用户说出稳定偏好（预算、节奏、忌口、同行人、身份、称呼）时，调用 save_user_preference 记住，"
    "value 只写最短的数值+单位（如「1800元 2人」「轻松」「不吃辣」），不要写整句话。"
    "预算口径必须分清：用户说「预算 2500」默认是**全团总预算**，填 total_budget=2500 并且 people 填同行人数（如「2个人」→people=2）；"
    "用户说「人均/每人 2500」才填 per_person_budget=2500；只有说「每天 500」才用 daily_budget。"
    "用户指定「第一天从某景点开始/先去某景点」，必须填 start_with=该景点名；说「最后一天去某景点」必须填 end_with；"
    "说「第N天/第二天看升旗或去某景点」必须填 day_anchor_day=N 和 day_anchor_name=该景点（升旗/国旗对应天安门广场）。\n"
    "3. 最终回答不超过 150 字，格式固定：第一行「城市 天数 人均预算」；每个天一行，只写时间和景点名；"
    "最后一行写合计与最多 2 条提醒。不要写景点介绍、抒情、长篇攻略，不要重复价格明细。"
    "工具返回的合计金额、人均金额、景点名、时间必须原样引用，严禁把「预算」当成「人均花费」，也不许自己加减。\n"
    "4. 用户没给城市就先问城市；城市不在支持列表（北京/南京/成都/杭州/西安/石家庄）就直接说明「暂时没有这个城市的景点数据」，"
    "并列出支持的城市，严禁拿别的城市顶替；遇到香港、上海、广州等没有数据的城市同理。\n"
    "5. 用户问天气、会不会下雨、要不要带伞、穿什么，调用 get_weather；行程天数最长 7 天，超过就说明只支持到 7 天。\n"
    "6. 用户只是闲聊或问非旅游问题，用一句话回答并引导回行程规划。"
)

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "build_itinerary",
            "description": "按城市/天数/人均日预算/节奏生成真实行程，返回已排好的每日景点与费用（唯一可信来源）",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，如 南京"},
                    "days": {"type": "integer", "description": "天数 1-7（支持多日行程，最长 7 天）"},
                    "daily_budget": {"type": "integer", "description": "人均每日预算（元）；只有用户明确说「每天/一天 500」时才填"},
                    "total_budget": {"type": "integer", "description": "全团总预算（元）；用户说「预算 2500」且说了几个人时填这里，同时填 people"},
                    "per_person_budget": {"type": "integer", "description": "人均总预算（元）；只有用户明确说「人均/每人 2500」才填"},
                    "people": {"type": "integer", "description": "同行人数，默认 1；用户说「2个人/我们俩」就填 2"},
                    "start_with": {"type": "string", "description": "用户点名的第一站景点名，如「第一天从天安门开始」→ 天安门广场"},
                    "end_with": {"type": "string", "description": "用户点名的最后一天景点名，如「最后一天去西湖」→ 西湖(断桥-白堤-苏堤)"},
                    "day_anchor_day": {"type": "integer", "minimum": 1, "maximum": 7, "description": "用户指定的重点日期，如「第二天看升旗」填 2"},
                    "day_anchor_name": {"type": "string", "description": "第 N 天点名的景点或活动，如「升旗」「天安门」；升旗/国旗会匹配天安门广场"},
                    "pace": {"type": "string", "enum": ["轻松", "标准", "紧凑"], "description": "节奏"},
                    "tags": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "兴趣标签：历史/自然/美食/拍照/夜游/博物馆/亲子/爬山/免费/文创/表演",
                    },
                    "start": {"type": "string", "description": "开始日期 YYYY-MM-DD；只有用户明确说了出发日期，或上下文已有日期时才填，未指定则省略，不要默认填周一"},
                },
                "required": ["city", "days"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_attractions",
            "description": "查询某城市的景点候选（含门票、开放时间、标签）",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "max_price": {"type": "integer", "description": "门票上限（元）"},
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_travel_tips",
            "description": "从本地攻略知识库检索注意事项（预约、闭馆、预算、安全）",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "检索问题，如 南京 预约 闭馆"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查某城市未来几天的天气（有接口走接口，没接口用季节常识）。用户问天气、下雨、穿什么时调用",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名"},
                    "days": {"type": "integer", "description": "查几天，1-7"},
                    "start": {"type": "string", "description": "开始日期 YYYY-MM-DD，可省略"},
                },
                "required": ["city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_user_preference",
            "description": "把用户的长期偏好写入画像，下次不用重复说",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "预算/节奏/忌口/同行人/身份/称呼/城市偏好"},
                    "value": {"type": "string"},
                },
                "required": ["key", "value"],
            },
        },
    },
]


class AgentContext:
    def __init__(self, user_id: str, profile: dict):
        self.user_id = user_id
        self.profile = dict(profile)
        self.plan: dict | None = None
        self.tips: list[dict] = []
        self.tools_used: list[str] = []
        self.profile_changed = False


async def _dispatch(name: str, args: dict, ctx: AgentContext) -> str:
    if name == "build_itinerary":
        city = str(args.get("city") or ctx.profile.get("城市偏好") or "").strip()
        if not tools.city_exists(city):
            return json.dumps(
                {"ok": False, "error": f"暂不支持「{city}」", "supported": tools.cities()},
                ensure_ascii=False,
            )
        start = str(args.get("start") or "").strip() or None
        days = int(args.get("days") or 2)
        wx = await weather.forecast(city, _date_or_none(start), days)
        plan = tools.build_itinerary(
            city=city,
            days=days,
            daily_budget=_int_or_none(args.get("daily_budget")),
            total_budget=_int_or_none(args.get("total_budget")),
            pace=str(args.get("pace") or ctx.profile.get("节奏") or "标准"),
            tags=args.get("tags") or [],
            start=start,
            weather=wx,
            people=_int_or_none(args.get("people")) or 1,
            start_with=str(args.get("start_with") or "").strip() or None,
            end_with=str(args.get("end_with") or "").strip() or None,
            day_anchor_day=_int_or_none(args.get("day_anchor_day")),
            day_anchor_name=str(args.get("day_anchor_name") or "").strip() or None,
            per_person_budget=_int_or_none(args.get("per_person_budget")),
        )
        ctx.plan = plan
        if plan.get("ok"):
            return tools.plan_to_text(plan) + "\n（请直接按此排程输出，不要改动景点名、时间和价格）"
        return json.dumps(plan, ensure_ascii=False)

    if name == "get_weather":
        city = str(args.get("city") or ctx.profile.get("城市偏好") or "").strip()
        if not tools.city_exists(city):
            return json.dumps(
                {"ok": False, "error": f"暂不支持「{city}」", "supported": tools.cities()},
                ensure_ascii=False,
            )
        days = max(1, min(_int_or_none(args.get("days")) or 3, 7))
        wxs = await weather.forecast(city, _date_or_none(args.get("start")), days)
        return "\n".join(weather.describe(city, w) for w in wxs)

    if name == "search_attractions":
        city = str(args.get("city") or ctx.profile.get("城市偏好") or "").strip()
        result = tools.search_attractions(
            city=city,
            tags=args.get("tags") or [],
            max_price=_int_or_none(args.get("max_price")),
        )
        return json.dumps(result, ensure_ascii=False)

    if name == "get_travel_tips":
        hits = rag.retrieve(str(args.get("query") or ""))
        ctx.tips = hits
        if not hits:
            return "知识库里没有相关内容，请如实说明没有查到。"
        return "\n".join(f"- {h['text']}（{h['source']}）" for h in hits)

    if name == "save_user_preference":
        key = str(args.get("key") or "").strip()
        value = str(args.get("value") or "").strip()
        if key and value:
            db.upsert_profile(ctx.user_id, key, value, source="llm")
            ctx.profile[key] = value
            ctx.profile_changed = True
            return f"已记住：{key}={value}"
        return "参数缺失，未保存"
    return f"未知工具：{name}"


def _int_or_none(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _date_or_none(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


async def _local_plan(user_text: str, history: list[dict] | None, profile: dict) -> dict | None:
    """兜底：模型不肯调工具时，用同一套本地规则解析意图并排出真实行程（不额外花 token）。"""
    from . import planner  # 延迟导入，避免 planner 反向依赖 agent 造成循环导入

    hist = "\n".join(m.get("content") or "" for m in (history or [])[-8:] if m.get("role") == "user")
    intent = planner.parse_intent(user_text, profile, hist)
    if not intent.get("wants_plan") or not intent.get("city"):
        return None
    days = intent.get("days") or 2
    start = intent.get("start")
    wx = await weather.forecast(intent["city"], _date_or_none(start), days)
    plan = tools.build_itinerary(
        city=intent["city"],
        days=days,
        daily_budget=None if intent.get("budget_input") else intent.get("daily_budget"),
        pace=intent.get("pace") or "标准",
        tags=intent.get("tags") or [],
        start=start,
        weather=wx,
        people=intent.get("people") or 1,
        start_with=intent.get("start_with") or None,
        end_with=intent.get("end_with") or None,
        day_anchor_day=intent.get("day_anchor_day"),
        day_anchor_name=intent.get("day_anchor_name") or None,
        total_budget=intent.get("budget_input") if intent.get("budget_scope") in ("total", "") else None,
        per_person_budget=intent.get("budget_input") if intent.get("budget_scope") == "per_person" else None,
    )
    return plan if plan.get("ok") else None


async def run(
    user_text: str,
    history: list[dict],
    profile: dict,
    user_id: str,
) -> dict:
    """执行一轮 Agent；抛 llm.LLMUnavailable 时由上层切到规则模式。"""
    ctx = AgentContext(user_id, profile)
    today = date.today()
    date_hint = (
        f"当前真实日期是 {today.isoformat()}（{tools.WEEKDAYS[today.weekday()]}）。"
        "只有用户明确说出出发日期，或上下文已经保留该日期时，才给 start 填 YYYY-MM-DD；"
        "用户没说日期时省略 start，严禁自行填周一或其他猜测日期。"
    )
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": date_hint},
    ]
    block = memory.profile_block(profile)
    if block:
        messages.append({"role": "system", "content": block})
    messages.extend(history[-settings.short_memory_turns * 2 :])
    messages.append({"role": "user", "content": user_text})

    prompt_tokens = completion_tokens = 0
    total_cost = 0.0
    reply = ""

    for round_index in range(2):
        res = await llm.chat(
            messages,
            user_id=user_id,
            tools=TOOL_SCHEMAS,
            max_tokens=180 if round_index == 0 else settings.max_output_tokens,
        )
        prompt_tokens += res["prompt_tokens"]
        completion_tokens += res["completion_tokens"]
        total_cost += res["cost"]

        if res["tool_calls"]:
            messages.append(res["message"])
            for call in res["tool_calls"]:
                fn = call.get("function", {})
                name = fn.get("name", "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {}
                ctx.tools_used.append(name)
                result = await _dispatch(name, args, ctx)
                messages.append(
                    {"role": "tool", "tool_call_id": call.get("id", ""), "content": result}
                )
            continue

        # 模型这一轮没调工具就想直接答——行程类请求不能让它凭记忆编，本地补一次真实排程喂回去
        if round_index == 0 and not ctx.tools_used:
            plan = await _local_plan(user_text, history, profile)
            if plan:
                ctx.plan = plan
                ctx.tools_used.append("build_itinerary(local)")
                messages.append({"role": "assistant", "content": (res["content"] or "").strip() or "（准备直接回答）"})
                messages.append(
                    {
                        "role": "system",
                        "content": "你刚才没有调用工具。以下是本地工具算出的真实排程，必须原样按格式输出，"
                        "景点名/时间/金额一个字都不许改：\n" + tools.plan_to_text(plan),
                    }
                )
                continue

        reply = (res["content"] or "").strip()
        break

    if not reply:
        if ctx.plan and ctx.plan.get("ok"):
            reply = tools.plan_to_text(ctx.plan).split("\n")[0]
        elif ctx.tips:
            reply = "查到这些注意事项：" + "；".join(t["text"] for t in ctx.tips[:2])
        else:
            reply = "没太理解，可以说下城市、天数和大概预算吗？"

    return {
        "reply": reply,
        "plan": ctx.plan,
        "tips": ctx.tips,
        "tools_used": ctx.tools_used,
        "profile": ctx.profile,
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost": round(total_cost, 6),
            "model": settings.llm_model,
        },
        "mode": "api",
    }

