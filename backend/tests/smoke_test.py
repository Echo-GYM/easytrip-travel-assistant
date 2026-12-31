"""端到端冒烟测试（不依赖网络、不花钱）。

运行： .\.venv\Scripts\python.exe -m backend.tests.smoke_test

覆盖：
1. 健康检查 / 景点库 / RAG 检索
2. 行程生成（本地排程：分天、就近、预算、闭馆）
3. 对话接口 + 三级记忆（短记忆、持续记忆、长记忆）
4. 大模型调用链路：用本地 mock 服务模拟 OpenAI 兼容接口，验证请求构造、用量记账
5. function calling 循环：验证工具调用 → 工具结果 → 最终回答
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

# 自测必须不花钱：即使 .env 里配了真实 key，也强制走本地规则模式（mock 用例会自己塞假 key）
os.environ["LLM_API_KEY"] = ""

from fastapi.testclient import TestClient

from datetime import date

from backend.app import agent, db, llm, memory, planner, rag, tools, weather
from backend.app.config import settings
from backend.app.main import app

OK = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global OK
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {name}" + (f" | {extra}" if extra else ""))
    if cond:
        OK += 1
    else:
        raise AssertionError(name)


def test_http():
    with TestClient(app) as client:
        r = client.get("/api/health").json()
        check("健康检查", r["ok"] and r["attractions"] > 40, f"景点 {r['attractions']} 个，切片 {r['rag']['chunks']} 条")

        check("未登录不能对话", client.post("/api/chat", json={"message": "南京2天"}).status_code == 401)

        auth = client.post("/api/auth/register", json={"username": "smoke-user", "password": "smoke123"})
        if auth.status_code == 400:
            auth = client.post("/api/auth/login", json={"username": "smoke-user", "password": "smoke123"})
        check("普通用户注册/登录", auth.status_code == 200 and auth.json()["user"]["role"] == "user")
        token = auth.json()["token"]
        H = {"Authorization": f"Bearer {token}"}

        admin_auth = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        check("默认管理员登录", admin_auth.status_code == 200 and admin_auth.json()["user"]["role"] == "admin")
        AH = {"Authorization": f"Bearer {admin_auth.json()['token']}"}

        check("普通用户不能看全局花费", client.get("/api/usage", headers=H).status_code == 403)
        usage = client.get("/api/usage", headers=AH).json()
        check("管理员可看全局花费", "calls_24h" in usage and "daily_token_budget" in usage)

        r = client.get("/api/kb/search", params={"q": "南京 周一 闭馆"}).json()
        check("RAG 检索", len(r["hits"]) >= 1, r["hits"][0]["text"][:30] if r["hits"] else "")

        r = client.post("/api/chat", headers=H, json={"message": "南京玩两天，预算500，轻松一点", "thread_id": "smoke-1"}).json()
        check("对话生成行程", bool(r["plan"]) and r["plan"]["ok"], r["reply"].splitlines()[0])
        check("预算核算", r["plan"]["total"]["per_person"] > 0, f"人均 {r['plan']['total']['per_person']} 元")

        r2 = client.post("/api/chat", headers=H, json={"message": "加上想看清真建筑和博物馆", "thread_id": "smoke-1"}).json()
        check("多轮对话应答", bool(r2["reply"]), r2["reply"][:30])

        client.post("/api/chat", headers=H, json={"message": "北京3天，2个人，预算1500", "thread_id": "smoke-day"})
        rd = client.post("/api/chat", headers=H, json={"message": "第二天看升国旗", "thread_id": "smoke-day"}).json()
        d2_first = (((rd.get("plan") or {}).get("days_plan") or [{}] * 2)[1].get("items") or [{}])[0].get("name")
        check("对话中继承天数并钉住第二天升旗",
              bool(rd.get("plan")) and rd["plan"].get("day_anchor", {}).get("day") == 2
              and d2_first == "天安门广场",
              f"D2 首站={d2_first}")

        rm = client.post("/api/chat", headers=H, json={"message": "西安3天，总预算300，想看兵马俑", "thread_id": "smoke-must"}).json()
        must_plan_http = rm.get("plan") or {}
        must_warn_http = "；".join(must_plan_http.get("warnings", []))
        check("接口低预算仍保留兵马俑",
              "秦始皇帝陵博物院(兵马俑)" in (must_plan_http.get("spots") or [])
              and "秦始皇帝陵博物院(兵马俑)→" not in must_warn_http,
              must_warn_http or rm.get("reply", "")[:80])

        r3 = client.post("/api/chat", headers=H, json={"message": "我叫李雷，是在读学生，预算有点紧", "thread_id": "smoke-2"}).json()
        prof = client.get("/api/profiles", headers=H).json()["profile"]
        check("长记忆写入画像", any(k in prof for k in ("称呼", "身份", "预算")), json.dumps(prof, ensure_ascii=False))

        r4 = client.post("/api/chat", headers=H, json={"message": "南京两天怎么排", "thread_id": "smoke-3"}).json()
        check("跨会话仍带画像", "李雷" in json.dumps(prof, ensure_ascii=False), r4["reply"].splitlines()[0])

        hist = client.get("/api/history", headers=H, params={"thread_id": "smoke-1"}).json()
        check("持续记忆落库", len(hist["messages"]) >= 4, f"{len(hist['messages'])} 条")

        # 另一个普通用户不能通过指定 thread_id 读到 smoke-user 的消息；管理员可以全局查看。
        other = client.post("/api/auth/register", json={"username": "smoke-other", "password": "smoke123"})
        if other.status_code == 400:
            other = client.post("/api/auth/login", json={"username": "smoke-other", "password": "smoke123"})
        OH = {"Authorization": f"Bearer {other.json()['token']}"}
        other_hist = client.get("/api/history", headers=OH, params={"thread_id": "smoke-1"}).json()
        check("普通用户历史隔离", other_hist["messages"] == [], f"{len(other_hist['messages'])} 条")
        forbidden = client.post("/api/chat", headers=OH, json={"message": "继续", "thread_id": "smoke-1"})
        check("禁止写入他人会话", forbidden.status_code == 403, f"HTTP {forbidden.status_code}")
        admin_write = client.post("/api/chat", headers=AH, json={"message": "管理员尝试代聊", "thread_id": "smoke-1"})
        check("管理员全局记录只读", admin_write.status_code == 403, f"HTTP {admin_write.status_code}")
        admin_hist = client.get("/api/history", headers=AH, params={"thread_id": "smoke-1", "scope": "all"}).json()
        check("管理员可查看任意历史", len(admin_hist["messages"]) >= 4, f"{len(admin_hist['messages'])} 条")
        admin_threads = client.get("/api/threads", headers=AH, params={"scope": "all"}).json()
        check("管理员可查看所有会话", any(t["thread_id"] == "smoke-1" for t in admin_threads["threads"]))
        admin_plans = client.get("/api/plans", headers=AH, params={"scope": "all"}).json()
        check("管理员可查看所有行程", len(admin_plans["plans"]) >= 1 and "username" in admin_plans["plans"][0])

        client.post("/api/memory/clear", headers=H, params={"thread_id": "smoke-3"})
        check("清空短记忆", len(memory.get("smoke-3")) == 0, "清空后进程内缓冲为 0 条")


class MockHandler(BaseHTTPRequestHandler):
    """模拟 OpenAI 兼容接口，用于验证真实 HTTP 调用链路。"""

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        has_tools = bool(body.get("tools"))
        auth_ok = self.headers.get("Authorization", "").startswith("Bearer ")
        if not has_tools:
            payload = {
                "choices": [{"message": {"role": "assistant", "content": "行程已排好：D1 中山陵 → 南京博物院。"}}],
                "usage": {"prompt_tokens": 820, "completion_tokens": 96},
            }
        else:
            payload = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "build_itinerary",
                                        "arguments": json.dumps(
                                            {"city": "南京", "days": 2, "daily_budget": 250, "pace": "轻松"},
                                            ensure_ascii=False,
                                        ),
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 700, "completion_tokens": 40},
            }
        data = json.dumps(payload).encode()
        self.send_response(200 if auth_ok else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # 静默
        pass


def test_llm_path():
    server = HTTPServer(("127.0.0.1", 8899), MockHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    backup = (settings.llm_base_url, settings.llm_api_key, settings.llm_model)
    settings.llm_base_url = "http://127.0.0.1:8899/v1"
    settings.llm_api_key = "test-key"
    settings.llm_model = "mock-model"
    try:
        res = asyncio.run(llm.chat([{"role": "user", "content": "你好"}], user_id="smoke-llm"))
        check("大模型 HTTP 调用", "行程" in res["content"], f"prompt={res['prompt_tokens']} completion={res['completion_tokens']}")
        check("用量记账", res["cost"] > 0, f"本次约 ¥{res['cost']:.6f}")

        out = asyncio.run(agent.run("南京两天，预算500，轻松", [], {}, "smoke-llm"))
        check("function calling 链路", out["plan"] is not None and out["plan"]["ok"], "工具：" + ",".join(out["tools_used"]))
    finally:
        settings.llm_base_url, settings.llm_api_key, settings.llm_model = backup
        server.shutdown()


def test_rules():
    plan = tools.build_itinerary("北京", 3, 400, "标准", ["历史"])
    check("多天排程", plan["ok"] and len(plan["days_plan"]) == 3)
    names = plan["spots"]
    check("不重复景点", len(names) == len(set(names)))

    cheap = tools.build_itinerary("杭州", 2, 120, "紧凑", ["免费"])
    check("低预算自动换免费景点", cheap["total"]["per_person"] <= 240 or cheap["total"]["budget_ok"] is False,
          f"人均 {cheap['total']['per_person']} 元")

    bad = tools.build_itinerary("火星", 2)
    check("不支持城市有兜底", bad["ok"] is False and "火星" in bad["error"])

    # 7 天规划：之前上限 5 天，且景点池不够会导致"说 7 天只排 3 天"
    long_plan = tools.build_itinerary("杭州", 7, None, "标准", [], "2026-12-30")
    check("最长 7 天", long_plan["ok"] and len(long_plan["days_plan"]) == 7,
          f"实际 {len(long_plan.get('days_plan', []))} 天")
    check("7 天不重复", len(long_plan["spots"]) == len(set(long_plan["spots"])),
          f"景点 {len(long_plan['spots'])} 个")
    check("指定日期对应真实星期",
          long_plan["start_date"] == "2026-12-30"
          and long_plan["days_plan"][0]["weekday"] == tools.WEEKDAYS[date(2026, 12, 30).weekday()],
          long_plan["days_plan"][0]["weekday"])
    over = tools.build_itinerary("北京", 9, None, "标准")
    check("超过 7 天自动截断", len(over["days_plan"]) <= 7, f"实际 {len(over['days_plan'])} 天")

    default_date_plan = tools.build_itinerary("北京", 1)
    check("未指定日期默认今天",
          default_date_plan["start_date"] == date.today().isoformat()
          and default_date_plan["days_plan"][0]["weekday"] == tools.WEEKDAYS[date.today().weekday()]
          and default_date_plan.get("start_date_assumed") is True,
          f"{default_date_plan['start_date']} {default_date_plan['days_plan'][0]['weekday']}")
    check("默认日期给出说明", bool(default_date_plan.get("date_note")))

    # 不支持城市不能被画像里的城市顶替（之前"去香港"被答成北京）
    intent = planner.parse_intent("去香港3天5000预算", {"城市偏好": "北京"})
    check("不支持城市不落回画像", intent["unsupported"] == "香港" and intent["city"] == "",
          json.dumps(intent, ensure_ascii=False))
    reply = planner.rule_reply("去香港3天5000预算", {"城市偏好": "北京"})
    check("明确拒绝并给支持列表", reply["plan"] is None and "香港" in reply["reply"])

    # 日期解析 + 天气降级
    # 注意别写死年份：过了 12-30 再说"12.30号"本就应该落到明年，所以这里只校验月日、
    # "给出的日期不会在过去"和天数，跟运行当天是几号无关。
    intent = planner.parse_intent("12.30号去杭州7天")
    start_dt = date.fromisoformat(intent["start"])
    check(
        "日期解析",
        start_dt.month == 12 and start_dt.day == 30 and start_dt >= date.today() and intent["days"] == 7,
        str(intent["start"]),
    )

    today = date.today()
    jan4_this_year = date(today.year, 1, 4)
    expected_jan4 = jan4_this_year if jan4_this_year >= today else date(today.year + 1, 1, 4)
    ny_intent = planner.parse_intent("1月4号南京一个人玩3天预算2000，第一天去南京博物院")
    check("跨年日期默认未来",
          ny_intent["start"] == expected_jan4.isoformat(),
          f"解析为 {ny_intent['start']}，今天 {today.isoformat()}")
    ny_plan = tools.build_itinerary(city="南京", days=3, start=ny_intent["start"], start_with="南京博物院")
    check("1月4号星期与日期一致",
          ny_plan["start_date"] == expected_jan4.isoformat()
          and ny_plan["days_plan"][0]["weekday"] == tools.WEEKDAYS[expected_jan4.weekday()]
          and ny_plan["days_plan"][0]["items"][0]["name"] == "南京博物院",
          f"{ny_plan['start_date']} {ny_plan['days_plan'][0]['weekday']}")
    if expected_jan4.weekday() == 0:
        check("指定首站闭馆时提示真实冲突",
              any("南京博物院" in w and "闭馆" in w and "指定" in w for w in ny_plan["warnings"])
              and not any("南京博物院" in w and "已与第" in w for w in ny_plan["warnings"]),
              "；".join(ny_plan["warnings"][:3]))
    explicit_old = planner.parse_intent("2026-01-04南京3天")
    check("明确年份不自动跨年", explicit_old["start"] == "2026-01-04", explicit_old["start"])

    wx = weather.rule_forecast("北京", date(2026, 12, 30), 3)
    check("天气兜底可用", len(wx) == 3 and all(w["source"] == "rule" for w in wx), wx[0]["text"])

    # 雨天要优先室内：同一档条件下，标记全程下雨后应出现博物馆/室内
    rainy_plan = tools.build_itinerary("北京", 2, None, "标准", [], None, weather=[
        {"date": "2026-12-30", "text": "中雨", "low": 3, "high": 8, "rainy": True, "kind": "rain", "source": "rule"},
        {"date": "2026-12-31", "text": "小雨", "low": 3, "high": 8, "rainy": True, "kind": "rain", "source": "rule"},
    ])
    indoor = sum(
        1
        for d in rainy_plan["days_plan"]
        for s in d["items"]
        if {"室内", "博物馆"} & set(s.get("tags") or [])
    )
    check("雨天优先室内", indoor >= 2 and any("雨" in w for w in rainy_plan["warnings"]),
          f"室内类 {indoor} 个 / 共 {len(rainy_plan['spots'])} 个")

    # 人数 + 预算口径："预算2500 2个人" 是两人合计，不能按每天 2500 算成 1 万
    bj = planner.parse_intent("12月31号北京4天，第一天从天安门开始 预算2500 2个人")
    check("人数与预算口径", bj["people"] == 2 and bj["budget_input"] == 2500 and bj["budget_scope"] == "total",
          f"people={bj['people']} budget={bj['budget_input']}/{bj['budget_scope']} 人均日={bj['daily_budget']}")
    bj_plan = tools.build_itinerary(city="北京", days=4, people=2, total_budget=2500, start_with="天安门")
    check("两人预算折算", 1200 <= bj_plan["total"]["budget_total"] <= 1300 and bj_plan["total"]["budget_ok"],
          f"人均预算 {bj_plan['total']['budget_total']} 元（2500/2 取整），人均花费 {bj_plan['total']['per_person']} 元")

    # 点名第一站：必须出现在第 1 天第一项
    check("第一天从指定景点开始", bj_plan["start_with"] == "天安门广场"
          and bj_plan["days_plan"][0]["items"][0]["name"] == "天安门广场",
          "D1 首站 " + bj_plan["days_plan"][0]["items"][0]["name"]
          + " → " + bj_plan["days_plan"][0]["items"][1]["name"])

    # 多轮继承：第二句没说天数和预算，也要从上一句接住
    hist = "12月31号去杭州3天，第一天去西湖，预算1800两个人"
    follow = planner.parse_intent("不，我想最后一天去西湖", {}, hist)
    check("多轮继承天数/人数/预算",
          follow["days"] == 3 and follow["people"] == 2 and follow["budget_input"] == 1800,
          f"days={follow['days']} people={follow['people']} budget={follow['budget_input']}")

    # 当前句明确“一个人/1天300”时，必须覆盖历史和画像里的 2 人、旧预算；“大熊猫”要能反查景点。
    solo_panda = planner.parse_intent(
        "成都看大熊猫1天300，一个人",
        {"预算": "1000", "同行人": "2人"},
        "去香港3天5000预算，两个人",
    )
    check("明确单人单日预算覆盖旧画像",
          solo_panda["city"] == "成都" and solo_panda["people"] == 1
          and solo_panda.get("people_explicit") is True
          and solo_panda["budget_input"] == 300
          and solo_panda.get("budget_explicit") is True
          and solo_panda["daily_budget"] == 300,
          json.dumps({k: solo_panda.get(k) for k in
                      ("city", "people", "budget_input", "budget_scope", "daily_budget")},
                     ensure_ascii=False))
    panda_plan = tools.build_itinerary(
        city="成都", days=1, people=1, per_person_budget=300, must_visit="大熊猫",
    )
    check("低预算单日仍安排大熊猫基地",
          panda_plan["ok"] and "成都大熊猫繁育研究基地" in panda_plan["spots"],
          "；".join(panda_plan.get("warnings", [])) or str(panda_plan.get("spots")))

    # 即使上一轮在南京，当前句的兵马俑景点反推也应优先于历史城市。
    bmy_with_hist = planner.parse_intent(
        "第一天去看兵马俑",
        {"预算": "1500元 2人", "同行人": "2人"},
        "1月4号南京一个人玩3天预算2000",
    )
    check("历史城市不抢走当前兵马俑意图",
          bmy_with_hist["city"] == "西安"
          and bmy_with_hist["must_visit"] == "秦始皇帝陵博物院(兵马俑)",
          json.dumps({k: bmy_with_hist.get(k) for k in ("city", "must_visit", "start_with")},
                     ensure_ascii=False))

    # "最后一天去西湖" 要钉在最后一天
    tail_plan = tools.build_itinerary(city="杭州", days=3, people=2, total_budget=1800, end_with="西湖")
    check("最后一天按指定景点收尾",
          tail_plan["end_with"] == "西湖(断桥-白堤-苏堤)"
          and tail_plan["days_plan"][-1]["items"][0]["name"] == "西湖(断桥-白堤-苏堤)",
          "D3 首站 " + tail_plan["days_plan"][-1]["items"][0]["name"])

    # 多轮中途日锚点："第二天看升国旗"要继承北京 3 天，并把升旗匹配到天安门广场 D2 首站
    flag_intent = planner.parse_intent("第二天看升国旗", {}, "北京3天，2个人，预算1500")
    check("识别第N天升旗锚点",
          flag_intent["city"] == "北京" and flag_intent["days"] == 3
          and flag_intent["day_anchor_day"] == 2 and "国旗" in flag_intent["day_anchor_name"],
          json.dumps({k: flag_intent.get(k) for k in ("city", "days", "day_anchor_day", "day_anchor_name")}, ensure_ascii=False))
    flag_plan = tools.build_itinerary(
        city="北京", days=3, people=2, total_budget=1500,
        day_anchor_day=2, day_anchor_name="升国旗",
    )
    check("第二天升旗钉到天安门首站",
          flag_plan["ok"] and flag_plan["day_anchor"] == {"day": 2, "name": "天安门广场"}
          and flag_plan["days_plan"][1]["items"][0]["name"] == "天安门广场"
          and flag_plan["days_plan"][1]["items"][0]["time"] == "清晨"
          and bool(flag_plan.get("flag_note")),
          "D2 首站 " + flag_plan["days_plan"][1]["items"][0]["time"] + " " + flag_plan["days_plan"][1]["items"][0]["name"])

    # 只说景点名也要能反推城市；“看兵马俑”不能被兜底城市正则误判成“看兵马”等假城市
    bhd = planner.parse_intent("我想去中山陵", {})
    check("只说景点能反推城市", bhd["city"] == "南京", bhd["city"] or "未识别")
    bmy = planner.parse_intent("第一天去看兵马俑", {})
    check("兵马俑表达反推西安且不误判城市",
          bmy["city"] == "西安" and not bmy["unsupported"] and "兵马俑" in bmy["start_with"],
          json.dumps({k: bmy.get(k) for k in ("city", "unsupported", "start_with")}, ensure_ascii=False))
    must_intent = planner.parse_intent("西安3天，总预算300，想看兵马俑", {})
    check("识别明确必去景点",
          must_intent["must_visit"] == "秦始皇帝陵博物院(兵马俑)",
          must_intent.get("must_visit") or "未识别")
    must_plan = tools.build_itinerary(
        city="西安", days=3, total_budget=300, must_visit="兵马俑",
    )
    must_warnings = "；".join(must_plan.get("warnings", []))
    check("低预算不替换用户指定兵马俑",
          must_plan["ok"] and "秦始皇帝陵博物院(兵马俑)" in must_plan["spots"]
          and "秦始皇帝陵博物院(兵马俑)→" not in must_warnings
          and "优先保留" in must_warnings,
          must_warnings or "无警告")
    handan = planner.parse_intent("邯郸1天200", {"预算": "1800元 2人"}, "杭州3天")
    check("生僻城市明确拒绝", handan["unsupported"] == "邯郸" and not handan["city"],
          f"unsupported={handan['unsupported'] or '空'} city={handan['city'] or '空'}")



if __name__ == "__main__":
    db.init_db()
    test_rules()
    test_llm_path()
    test_http()
    print(f"\n全部通过：{OK} 项")
    print("用量汇总：", json.dumps(db.usage_summary("smoke-llm"), ensure_ascii=False))