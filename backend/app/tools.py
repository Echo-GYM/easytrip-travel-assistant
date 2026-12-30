"""本地行程计算：筛选、就近排序、分天、闭馆校验、预算核算。

这是整个项目"省钱"的关键——所有需要算力的活儿都在这里用纯 Python 完成，
大模型只拿到算好的结果做整理，不用去背景点、算钱、排路线。
"""
from __future__ import annotations

import json
import math
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable

DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "attractions.json"

PACES = {"轻松": 2, "标准": 3, "紧凑": 4}
MAX_DAYS = 7  # 最长支持 7 天规划
INDOOR_TAGS = {"博物馆", "室内", "文创"}
OUTDOOR_TAGS = {"自然", "爬山", "散步"}
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
SLOTS = {
    1: ["10:00"],
    2: ["09:30", "14:30"],
    3: ["08:30", "13:00", "15:30"],
    4: ["08:30", "11:00", "13:30", "16:00"],
}
NIGHT_SLOT = "19:00"


@lru_cache(maxsize=1)
def load_attractions() -> list[dict]:
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def cities() -> list[str]:
    return sorted({a["city"] for a in load_attractions()})


def city_exists(city: str) -> bool:
    return city in cities()


SPOT_ALIASES = {
    "兵马俑": "秦始皇帝陵博物院(兵马俑)",
    "秦兵马俑": "秦始皇帝陵博物院(兵马俑)",
    "秦始皇兵马俑": "秦始皇帝陵博物院(兵马俑)",
    "秦始皇陵": "秦始皇帝陵博物院(兵马俑)",
    "秦始皇帝陵": "秦始皇帝陵博物院(兵马俑)",
    "大熊猫": "成都大熊猫繁育研究基地",
    "看熊猫": "成都大熊猫繁育研究基地",
    "熊猫基地": "成都大熊猫繁育研究基地",
    "大熊猫基地": "成都大熊猫繁育研究基地",
    "大熊猫繁育基地": "成都大熊猫繁育研究基地",
    "升旗": "天安门广场",
    "升国旗": "天安门广场",
    "看国旗": "天安门广场",
}

_GENERIC_SPOT_KEYS = {"博物馆", "博物院", "公园", "广场", "步行街", "古城墙", "城墙"}


def _spot_keys(spot: dict) -> set[str]:
    """生成景点可匹配名称：主名、括号内别名、手动简称（如“兵马俑”）。"""
    name = str(spot.get("name", ""))
    keys = {name, name.split("(")[0].split("（")[0]}
    for part in re.split(r"[()（）/、，,\s\-—_·]+", name):
        part = part.strip()
        if len(part) >= 2 and part not in _GENERIC_SPOT_KEYS:
            keys.add(part)
    for alias, target in SPOT_ALIASES.items():
        if target == name:
            keys.add(alias)
    return {k.replace(" ", "") for k in keys if k and len(k) >= 2}


def match_spot(pool: list[dict], text: str | None) -> dict | None:
    """按全称/括号名/常用简称匹配景点；长名称优先，避免“博物馆”抢匹配。"""
    if not text:
        return None
    want = str(text).replace(" ", "")
    if not want:
        return None

    alias_target = SPOT_ALIASES.get(want)
    if alias_target:
        hit = next((a for a in pool if a["name"] == alias_target), None)
        if hit:
            return hit

    candidates: list[tuple[int, dict]] = []
    for spot in pool:
        for key in _spot_keys(spot):
            if key in want or (len(want) >= 2 and want in key):
                # 命中的 key 越长越具体；用户输入完整景点名时也优先。
                candidates.append((len(key), spot))
                break
    if not candidates:
        return None
    return max(candidates, key=lambda x: x[0])[1]


def find_spot_in_text(text: str, city: str | None = None) -> dict | None:
    """从自然语言里反推景点，可用于“看兵马俑”反推西安。"""
    pool = [a for a in load_attractions() if not city or a["city"] == city]
    if not text:
        return None
    normalized = str(text).replace(" ", "")
    best: tuple[int, dict] | None = None
    for spot in pool:
        for key in _spot_keys(spot):
            if len(key) >= 2 and key in normalized:
                if best is None or len(key) > best[0]:
                    best = (len(key), spot)
                break
    return best[1] if best else None


# ---------------------------------------------------------------- 基础计算
def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def _parse_open(spec: str) -> tuple[int, int]:
    if "全天" in spec:
        return 0, 24 * 60
    start, end = spec.split("-")
    return _minutes(start), _minutes(end)


def distance_km(a: dict, b: dict) -> float:
    r = 6371.0
    lat1, lon1, lat2, lon2 = map(math.radians, [a["lat"], a["lon"], b["lat"], b["lon"]])
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * r * math.asin(math.sqrt(h))


def _score(item: dict, tags: Iterable[str], want_free: bool) -> float:
    tags = list(tags)
    score = item.get("hot", 5) * 0.6
    score += sum(3.0 for t in tags if t in item["tags"])
    if want_free and item["price"] == 0:
        score += 2.0
    if "免费" in item["tags"]:
        score += 0.3
    return score


def _weather_adjust(item: dict, rainy: bool) -> float:
    """天气对景点选择的加权：雨天室内加分、户外减分；晴天户外小幅加分。"""
    tags = set(item["tags"])
    if rainy:
        if tags & INDOOR_TAGS:
            return 5.0
        if tags & {"自然", "爬山"}:
            return -4.0
        if tags & {"散步", "拍照"}:
            return -1.5
        return 0.0
    if tags & OUTDOOR_TAGS:
        return 1.0
    return 0.0


def _meal_transport(daily_budget: int | None) -> tuple[int, int]:
    """按预算档位估餐饮与市内交通（人均/天）。"""
    if daily_budget is None:
        return 95, 20
    if daily_budget < 150:
        return 70, 15
    if daily_budget < 300:
        return 95, 25
    return 140, 40


# ---------------------------------------------------------------- 对外工具 1：景点筛选
def search_attractions(
    city: str,
    tags: list[str] | None = None,
    max_price: int | None = None,
    limit: int = 8,
) -> dict:
    tags = tags or []
    items = [a for a in load_attractions() if a["city"] == city]
    if not items:
        return {"ok": False, "error": f"暂不支持城市「{city}」", "supported": cities()}
    if max_price is not None:
        items = [a for a in items if a["price"] <= max_price]
    items.sort(key=lambda a: -_score(a, tags, want_free="免费" in tags))
    picked = items[:limit]
    return {
        "ok": True,
        "city": city,
        "count": len(picked),
        "items": [
            {
                "name": a["name"],
                "area": a["area"],
                "price": a["price"],
                "hours": a["hours"],
                "open": a["open"],
                "tags": a["tags"],
            }
            for a in picked
        ],
        "note": "价格为门票参考价，学生证多数可半价",
    }


# ---------------------------------------------------------------- 对外工具 2：生成行程
def build_itinerary(
    city: str,
    days: int = 2,
    daily_budget: int | None = None,
    pace: str = "标准",
    tags: list[str] | None = None,
    start: str | None = None,
    total_budget: int | None = None,  # 全团总预算（"预算2500 2个人"这种）；放最后避免破坏位置参数调用
    weather: list[dict] | None = None,  # 每天一条：{"day":1,"text":"小雨","low":5,"high":12,"rainy":true}
    people: int = 1,  # 同行人数，用于把"总预算"折成"人均"
    start_with: str | None = None,  # 用户指定的第一站，如"第一天从天安门开始"
    per_person_budget: int | None = None,  # 用户明确说"人均/每人 X 元"时的总额
    end_with: str | None = None,  # 用户指定的最后一天景点，如"最后一天去西湖"
    day_anchor_day: int | None = None,  # 用户指定的第 N 天重点项，如"第二天看升旗"
    day_anchor_name: str | None = None,
    must_visit: str | None = None,  # 用户明确想看但未指定日期的景点，如“想看兵马俑”
) -> dict:
    days = max(1, min(int(days), MAX_DAYS))  # 最长 7 天：再长景点池撑不住，token 也会涨
    pace = pace if pace in PACES else "标准"
    tags = [t for t in (tags or []) if t]
    per_day = PACES[pace]
    people = max(1, min(int(people or 1), 20))
    # 预算语义：total_budget=全团总额，per_person_budget=人均总额，daily_budget=人均单日。
    # 统一折算成"人均日预算"再排程，避免 2500 被当成每天 2500（那样 4 天会算成 1 万）。
    if per_person_budget and not total_budget:
        total_budget = int(per_person_budget) * people
    budget_input = int(total_budget) if total_budget else None
    if budget_input and not daily_budget:
        daily_budget = max(40, budget_input // people // days)
    if daily_budget and not budget_input:  # 只给了日预算时，反推"全团总额"用于显示
        budget_input = daily_budget * people * days

    pool = [a for a in load_attractions() if a["city"] == city]
    if not pool:
        return {"ok": False, "error": f"暂不支持城市「{city}」", "supported": cities()}

    # 先解析必去景点：即使门票高于单日预算，也不能在候选阶段直接丢掉用户明确点名的需求。
    must_spot = match_spot(pool, must_visit)

    if daily_budget:  # 单张门票就超过一天预算的景点，默认不进候选；必去景点例外，超支最后明确提示。
        affordable = [a for a in pool if a["price"] <= daily_budget]
        if must_spot and must_spot not in affordable:
            affordable.append(must_spot)
        pool = affordable or pool

    parsed_start = _parse_start(start)
    start_date_assumed = parsed_start is None
    # 未指定日期时按今天计算星期/闭馆；不能写死周一，否则会和天气默认日期不一致。
    start_date = parsed_start or date.today()
    weekday_index = start_date.weekday() + 1
    date_note = (
        f"未指定出发日期，先按今天 {start_date.isoformat()}（{WEEKDAYS[weekday_index - 1]}）"
        "估算星期、天气和闭馆安排；告诉我具体日期后可按真实日期重排。"
        if start_date_assumed else None
    )

    # 用户点名"第一天从天安门开始"/"最后一天去西湖"：先把该景点钉死，再按就近补别的
    def _find_anchor(want_name: str | None) -> dict | None:
        if not want_name:
            return None
        return match_spot(pool, want_name)

    anchor = _find_anchor(start_with)
    tail_anchor = _find_anchor(end_with)
    if tail_anchor is anchor:
        tail_anchor = None

    mid_anchor = None
    mid_day_idx: int | None = None
    requested_anchor_day: int | None = None
    if day_anchor_name and day_anchor_day:
        requested_anchor_day = max(1, min(days, int(day_anchor_day)))
        if requested_anchor_day == 1 and anchor is None:
            anchor = _find_anchor(day_anchor_name)
        elif requested_anchor_day == days and tail_anchor is None:
            tail_anchor = _find_anchor(day_anchor_name)
        elif 1 < requested_anchor_day < days:
            mid_day_idx = requested_anchor_day - 1
            mid_anchor = _find_anchor(day_anchor_name)

    ranked = sorted(pool, key=lambda a: -_score(a, tags, want_free="免费" in tags))
    need = days * per_day
    candidates = ranked[: max(need * 2, need)]
    # 有雨天时把城里的室内/博物馆也拉进候选池，否则候选里没几个馆，"雨天优先室内"排不出来
    if weather and any(w.get("rainy") for w in weather[:days]):
        candidates = candidates + [
            a for a in ranked if a not in candidates and (set(a["tags"]) & INDOOR_TAGS)
        ]
    for extra in (anchor, tail_anchor, mid_anchor, must_spot):  # 点名的景点分数低也要排进去
        if extra and extra not in candidates:
            candidates.insert(0, extra)
    spare = [a for a in ranked if a not in candidates]

    # 景点池不够铺满时（比如 7 天 × 3 个 > 该城景点数），把名额均摊：前几天多一个、后面少一个
    total_slots = min(need, len(candidates))
    base, extra = divmod(total_slots, days)

    day_lists: list[list[dict]] = []
    remaining = list(candidates)
    wx_days = list(weather or [])
    for day_index in range(days):
        k = base + (1 if day_index < extra else 0)
        if not remaining or k <= 0:
            break
        wd = ((weekday_index - 1 + day_index) % 7) + 1
        w = wx_days[day_index] if day_index < len(wx_days) else None
        rainy = bool(w and w.get("rainy"))

        def _rank(a: dict, wd=wd, rainy=rainy) -> float:
            # 当天闭馆的直接压到最后（还有 _fix_closed_days 兜底）；下雨天室内加分、户外减分
            base_score = _score(a, tags, want_free="免费" in tags)
            weather_adj = _weather_adjust(a, rainy) if w else 0.0
            closed_penalty = -100.0 if wd in a.get("closed_days", []) else 0.0
            near_bonus = 0.0
            focus_anchor = None
            if anchor and day_index == 0:
                focus_anchor = anchor
            elif mid_anchor and mid_day_idx == day_index:
                focus_anchor = mid_anchor
            if focus_anchor and a != focus_anchor:
                # 目标日围着点名景点排，避免"第二天看升旗"却把远距离景点塞进同一天
                near_bonus = 4.0 * max(0.0, (15.0 - distance_km(focus_anchor, a))) / 15.0
            elif focus_anchor and a == focus_anchor:
                near_bonus = 50.0
            return -(base_score + weather_adj + closed_penalty + near_bonus)

        ordered = sorted(remaining, key=_rank)
        picked = _pick_day(ordered, k, rainy=rainy)
        day_focus = anchor if day_index == 0 else (mid_anchor if mid_day_idx == day_index else None)
        if day_focus and day_focus not in picked:
            # 兜底：点名景点必须出现在目标日，挤掉当天分最低的一个
            picked = [day_focus] + picked[: max(0, k - 1)]
        for item in picked:
            if item in remaining:
                remaining.remove(item)
        day_lists.append(picked)

    if not day_lists:
        return {"ok": False, "error": "没有可用景点，请调整条件"}

    protected_names = {
        a["name"] for a in (anchor, tail_anchor, mid_anchor, must_spot) if a
    }
    day_lists, warnings = _fix_closed_days(
        day_lists, weekday_index, spare, tags, protected_names=protected_names
    )

    # 闭馆对调后点名景点可能被换到别的天，这里再钉回第 1 天第一站
    if anchor and day_lists:
        home = next((i for i, items in enumerate(day_lists) if any(a["name"] == anchor["name"] for a in items)), None)
        if home not in (None, 0):
            old = next(a for a in day_lists[home] if a["name"] == anchor["name"])
            day_lists[home].remove(old)
            day_lists[0].append(old)
        elif home is None:
            day_lists[0].insert(0, anchor)
        day_lists[0] = [anchor] + [a for a in day_lists[0] if a["name"] != anchor["name"]]

    # "最后一天去西湖"：挪到最后一天，并放在当天第一站
    if tail_anchor and day_lists:
        last = len(day_lists) - 1
        cap = max(base + 1, 3)  # 别把最后一天塞爆
        home = next(
            (i for i, items in enumerate(day_lists) if any(a["name"] == tail_anchor["name"] for a in items)),
            None,
        )
        if home is None:
            day_lists[last].append(tail_anchor)
        elif home != last:
            day_lists[home].remove(tail_anchor)
            day_lists[last].append(tail_anchor)
        while len(day_lists[last]) > cap:
            spare.append(day_lists[last].pop())
        day_lists[last] = [tail_anchor] + [a for a in day_lists[last] if a["name"] != tail_anchor["name"]]

    # "第二天看升旗"：闭馆对调后仍钉回用户指定的中间日期，并作为当天首站
    resolved_mid_day: int | None = None
    if mid_anchor and day_lists and mid_day_idx is not None:
        target_idx = min(mid_day_idx, len(day_lists) - 1)
        if 0 < target_idx < len(day_lists) - 1:
            resolved_mid_day = target_idx + 1
            cap = max(base + 1, 3)
            target = day_lists[target_idx]
            home = next(
                (i for i, items in enumerate(day_lists) if any(a["name"] == mid_anchor["name"] for a in items)),
                None,
            )
            if home is not None and home != target_idx:
                old = next(a for a in day_lists[home] if a["name"] == mid_anchor["name"])
                day_lists[home].remove(old)
                target.append(old)
            elif home is None:
                target.append(mid_anchor)
            while len(target) > cap:
                victim = next((a for a in reversed(target) if a["name"] != mid_anchor["name"]), None)
                if victim is None:
                    break
                target.remove(victim)
                spare.append(victim)
            day_lists[target_idx] = [mid_anchor] + [a for a in target if a["name"] != mid_anchor["name"]]

    # 用户点名的锚点若正好闭馆，不能假装已对调：保留用户指定位置，并明确提示冲突。
    pinned_slots = [
        (0, anchor, "第一天"),
        (len(day_lists) - 1 if day_lists else 0, tail_anchor, "最后一天"),
    ]
    if mid_anchor and mid_day_idx is not None and day_lists:
        pinned_slots.append((min(mid_day_idx, len(day_lists) - 1), mid_anchor, f"第{requested_anchor_day}天"))
    for idx, spot, label in pinned_slots:
        if not spot or idx >= len(day_lists):
            continue
        wd = ((weekday_index - 1 + idx) % 7) + 1
        in_day = any(a["name"] == spot["name"] for a in day_lists[idx])
        if in_day and wd in spot.get("closed_days", []):
            warnings.append(
                f"{spot['name']} {WEEKDAYS[wd - 1]}闭馆；因你指定{label}前往，"
                "行程仍保留该安排，建议改期或更换当天首站。"
            )

    # “想看兵马俑”但没指定日期：作为必去项兜底排进最宽松的一天，预算压缩时也不能换掉。
    if must_spot and day_lists and not any(
        a["name"] == must_spot["name"] for items in day_lists for a in items
    ):
        target_idx = min(range(len(day_lists)), key=lambda i: len(day_lists[i]))
        cap = max(base + 1, 3)
        target = day_lists[target_idx]
        if len(target) >= cap:
            victim = next((a for a in reversed(target) if a["name"] not in protected_names), None)
            if victim is not None:
                target.remove(victim)
                spare.append(victim)
        target.append(must_spot)

    plan_days: list[dict] = []
    for idx, items in enumerate(day_lists):
        if not items:
            continue
        wd = ((weekday_index - 1 + idx) % 7) + 1
        items.sort(key=lambda a: 1 if "夜游" in a["tags"] else 0)
        scheduled, warns = _schedule(items, wd)
        warnings.extend(warns)
        plan_days.append({"day": len(plan_days) + 1, "weekday": WEEKDAYS[wd - 1], "items": scheduled})

    if not plan_days:
        return {"ok": False, "error": "没有可用景点，请调整条件"}

    meal, transport = _meal_transport(daily_budget)
    if daily_budget:  # 预算特别紧时先把餐饮压到"能吃饱"档，否则光吃饭就超了
        room = daily_budget - transport - 30
        if meal > room:
            meal = max(50, int(room))
    plan_days = _price_days(plan_days, meal, transport)

    total = sum(d["subtotal"] for d in plan_days)
    budget_total = daily_budget * len(plan_days) if daily_budget else None

    trimmed: list[str] = []
    if budget_total and total > budget_total:
        plan_days, total, trimmed = _trim_to_budget(
            plan_days, budget_total, city, weekday_index, meal, transport,
            protected_names=protected_names,
        )

    budget_ok = budget_total is None or total <= budget_total
    if budget_total and not budget_ok:
        if must_spot:
            warnings.append(
                f"已优先保留你明确想去的{must_spot['name']}；按当前档位人均仍需 {total} 元，"
                f"超出预算 {budget_total} 元，建议增加预算、减少天数或降低住宿/餐饮档位。"
            )
        else:
            warnings.append(
                f"按当前档位仍需人均 {total} 元，超出预算 {budget_total} 元：建议减 1 天、换免费景点或降低住宿档位"
            )

    for d in plan_days:
        for item in d["items"]:
            if item.get("reserve"):
                warnings.append(f"{item['name']} 需提前实名预约")
    if trimmed:
        warnings.append("为压预算，已用免费景点替换：" + "、".join(trimmed))

    # 天气提示写进 warnings，前端和模型都能看到
    plan_weather: list[dict] = []
    for idx, d in enumerate(plan_days):
        if idx >= len(wx_days):
            break
        w = dict(wx_days[idx])
        w["day"] = d["day"]
        plan_weather.append(w)
        if w.get("rainy"):
            warnings.append(
                f"第{d['day']}天 {w.get('text','有雨')}，已优先安排室内/博物馆，户外景点建议带伞或改期"
            )
        elif w.get("kind") == "hot":
            warnings.append(f"第{d['day']}天 高温 {w.get('high')}℃，户外时段建议避开正午")

    flag_note = None
    if day_anchor_name and any(word in str(day_anchor_name) for word in ("升旗", "国旗")):
        flag_note = (
            "升旗仪式时间随日出变化，需提前查询当日官方时间并尽早安检入场；"
            "时间轴中的常规时段不代表升旗时刻。"
        )
        warnings.append(flag_note)
        if requested_anchor_day:
            target_day = next((d for d in plan_days if d["day"] == requested_anchor_day), None)
            if target_day and target_day.get("items") and "天安门" in target_day["items"][0].get("name", ""):
                target_day["items"][0]["time"] = "清晨"
                target_day["items"][0]["note"] = "升旗/广场开放时间随日出变化，需提前查询并带身份证安检"

    return {
        "ok": True,
        "city": city,
        "days": len(plan_days),
        "pace": pace,
        "tags": tags,
        "daily_budget": daily_budget,
        "people": people,
        "budget_input": budget_input,  # 用户说的"预算"原值（全团）
        "start_with": anchor["name"] if anchor else None,
        "end_with": tail_anchor["name"] if tail_anchor else None,
        "must_visit": must_spot["name"] if must_spot else None,
        "day_anchor": (
            {
                "day": requested_anchor_day,
                "name": (mid_anchor or anchor or tail_anchor)["name"],
            }
            if requested_anchor_day and (mid_anchor or anchor or tail_anchor)
            else None
        ),
        "flag_note": flag_note,
        "start_weekday": WEEKDAYS[weekday_index - 1],
        "start_date": start_date.isoformat(),
        "start_date_assumed": start_date_assumed,
        "date_note": date_note,
        "weather": plan_weather,
        "days_plan": plan_days,
        "total": {
            "ticket": sum(d["ticket"] for d in plan_days),
            "meal": sum(d["meal"] for d in plan_days),
            "transport": sum(d["transport"] for d in plan_days),
            "per_person": total,
            "budget_total": budget_total,      # 人均总预算（沿用旧字段名，前端/测试都在用）
            "per_person_budget": budget_total,
            "group_total": (total * people) if people > 1 else total,
            "people": people,
            "budget_input": budget_input,      # 用户原话里的"预算 X 元"（全团）
            "budget_ok": budget_ok,
        },
        "warnings": _dedup(warnings),
        "spots": [i["name"] for d in plan_days for i in d["items"]],
    }


def _parse_start(start: str | None) -> date | None:
    if not start:
        return None
    try:
        return date.fromisoformat(start)
    except ValueError:
        return None


def _pick_day(pool: list[dict], k: int, rainy: bool = False) -> list[dict]:
    """每天先取当前分数最高的，再按地理距离就近补齐，避免一天跨半座城。
    rainy=True 时，在"距离差不多"的候选里优先室内、回避爬山/自然类。"""
    if not pool:
        return []
    first = pool.pop(0)
    day = [first]
    while len(day) < k and pool:
        cx = sum(i["lat"] for i in day) / len(day)
        cy = sum(i["lon"] for i in day) / len(day)
        centre = {"lat": cx, "lon": cy}

        def _key(a: dict) -> float:
            d = distance_km(a, centre)
            if rainy:
                tags = set(a["tags"])
                if tags & INDOOR_TAGS:
                    d -= 8.0
                elif tags & {"自然", "爬山"}:
                    d += 6.0
            return d

        nxt = min(pool, key=_key)
        pool.remove(nxt)
        day.append(nxt)
    return day


def _fix_closed_days(
    day_lists: list[list[dict]],
    weekday_start: int,
    spare: list[dict],
    tags: list[str] | None = None,
    protected_names: set[str] | None = None,
) -> tuple[list[list[dict]], list[str]]:
    """周一闭馆是出行最容易踩的坑：先和其它天对调，换不了再用当天开门的备选顶替。"""
    notes: list[str] = []
    protected_names = protected_names or set()
    used_names = {a["name"] for items in day_lists for a in items}

    def wd_of(index: int) -> int:
        return ((weekday_start - 1 + index) % 7) + 1

    for i, items in enumerate(day_lists):
        wd = wd_of(i)
        for j in range(len(items)):
            item = items[j]
            if wd not in item.get("closed_days", []):
                continue
            if item["name"] in protected_names:
                # 用户明确指定的日期锚点最后还会被钉回目标日；这里不要先对调，避免出现“已对调”但仍在原位的矛盾提示。
                continue

            swapped = False
            for k, other in enumerate(day_lists):
                if k == i or wd_of(k) in item.get("closed_days", []):
                    continue
                for m, other_item in enumerate(other):
                    if wd in other_item.get("closed_days", []):
                        continue
                    other[m], items[j] = item, other_item
                    notes.append(f"{item['name']} {WEEKDAYS[wd - 1]}闭馆，已与第{k + 1}天对调")
                    swapped = True
                    break
                if swapped:
                    break
            if swapped:
                continue

            options = [
                a for a in spare if a["name"] not in used_names and wd not in a.get("closed_days", [])
            ]
            alt = (
                max(options, key=lambda a: _score(a, tags or [], "免费" in (tags or [])))
                if options
                else None
            )
            if alt:
                used_names.discard(item["name"])
                used_names.add(alt["name"])
                items[j] = alt
                notes.append(f"{item['name']} {WEEKDAYS[wd - 1]}闭馆，已替换为 {alt['name']}")
            else:
                notes.append(f"{item['name']} {WEEKDAYS[wd - 1]}闭馆，建议调整出行日期")
    return day_lists, notes


def _schedule(items: list[dict], weekday: int) -> tuple[list[dict], list[str]]:
    """按"上一个玩完 + 40 分钟路程"顺序排时间，避免两个景点时间重叠。"""
    slots = list(SLOTS.get(len(items), SLOTS[4]))
    if items and "夜游" in items[-1]["tags"] and len(slots) > 1:
        slots[-1] = NIGHT_SLOT

    out, warns = [], []
    cursor = _minutes(slots[0])
    for idx, item in enumerate(items):
        open_at, close_at = _parse_open(item["open"])
        want = _minutes(slots[idx]) if idx < len(slots) else cursor
        start = max(cursor, want, open_at)
        if start + item["hours"] * 60 > close_at + 30:
            warns.append(f"{item['name']} 开放 {item['open']}，这个时段偏晚，建议压缩时间")
        out.append(
            {
                "time": f"{start // 60:02d}:{start % 60:02d}",
                "name": item["name"],
                "area": item["area"],
                "hours": item["hours"],
                "price": item["price"],
                "tags": item["tags"],
                "open": item["open"],
                "reserve": item.get("reserve", False),
                "note": item.get("tip", ""),
            }
        )
        cursor = start + int(item["hours"] * 60) + 40
    return out, warns


def _price_days(days_plan: list[dict], meal: int, transport: int) -> list[dict]:
    for d in days_plan:
        d["ticket"] = sum(i["price"] for i in d["items"])
        d["meal"] = meal
        d["transport"] = transport
        d["subtotal"] = d["ticket"] + d["meal"] + d["transport"]
    return days_plan


def _trim_to_budget(days_plan, budget_total, city, weekday, meal, transport, protected_names=None):
    """超预算就用手里的免费景点，逐个换掉最贵的非保护景点；用户点名的必去项不替换。"""
    trimmed: list[str] = []
    protected_names = protected_names or set()
    pool = [a for a in load_attractions() if a["city"] == city]
    for _ in range(8):
        total = sum(d["subtotal"] for d in days_plan)
        if total <= budget_total:
            break
        target = None
        for d in days_plan:
            for idx, item in enumerate(d["items"]):
                if (
                    item["price"] > 0
                    and item["name"] not in protected_names
                    and (target is None or item["price"] > target[2]["price"])
                ):
                    target = (d, idx, item)
        if target is None:
            break
        d, idx, item = target
        used_names = {i["name"] for day in days_plan for i in day["items"]}
        alt = next(
            (
                a
                for a in pool
                if a["name"] not in used_names
                and a["price"] == 0
                and weekday not in a.get("closed_days", [])
            ),
            None,
        )
        if alt is None:
            break
        d["items"][idx] = {
            "time": item["time"],
            "name": alt["name"],
            "area": alt["area"],
            "hours": alt["hours"],
            "price": 0,
            "tags": alt["tags"],
            "open": alt["open"],
            "reserve": alt.get("reserve", False),
            "note": alt.get("tip", "") + "（为压预算替换）",
        }
        trimmed.append(f"{item['name']}→{alt['name']}")
        _price_days(days_plan, meal, transport)
    return days_plan, sum(d["subtotal"] for d in days_plan), trimmed


def _dedup(items: list[str]) -> list[str]:
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


# ---------------------------------------------------------------- 给大模型看的紧凑文本
def plan_to_text(plan: dict) -> str:
    """把结构化行程压成短文本，作为工具结果回给模型，尽量少占 token。"""
    if not plan.get("ok"):
        return f"生成失败：{plan.get('error')}"
    head = f"{plan['city']}{plan['days']}天/{plan['pace']}/人均日预算{plan.get('daily_budget') or '未定'}"
    lines = [head]
    if plan.get("date_note"):
        lines.append(plan["date_note"])
    for d in plan["days_plan"]:
        spots = " → ".join(
            f"{i['time']} {i['name']}({i['price']}元,{i['hours']}h)" for i in d["items"]
        )
        lines.append(f"D{d['day']} {d['weekday']} {spots}")
    wx = plan.get("weather") or []
    if wx:
        lines.append(
            "天气：" + "；".join(
                f"D{w['day']} {w.get('date','')} {w.get('text','?')} {w.get('low','')}~{w.get('high','')}℃".replace(
                    " ~", "~"
                )
                for w in wx
            )
        )
    t = plan["total"]
    ppl = int(t.get("people") or plan.get("people") or 1)
    tail = f"合计人均{t['per_person']}元(门票{t['ticket']}/餐{t['meal']}/交通{t['transport']})"
    if ppl > 1:
        tail += f" {ppl}人合计{t['per_person'] * ppl}元"
    if t["budget_total"]:
        if ppl > 1 and t.get("budget_input"):
            tail += f" 预算{ppl}人共{t['budget_input']}元→人均{t['budget_total']}元{'未超' if t['budget_ok'] else '超出'}"
        else:
            tail += f" 预算人均{t['budget_total']}元{'未超' if t['budget_ok'] else '超出'}"
    if plan.get("start_with"):
        tail += f" 第1天已从{plan['start_with']}开始"
    if plan.get("end_with"):
        tail += f" 最后一天已安排{plan['end_with']}"
    if plan.get("day_anchor") and not plan.get("start_with") and not plan.get("end_with"):
        da = plan["day_anchor"]
        tail += f" 第{da['day']}天首站已安排{da['name']}"
    if plan.get("must_visit"):
        tail += f" 必去保留{plan['must_visit']}"
    lines.append(tail)
    if plan["warnings"]:
        lines.append("提醒：" + "; ".join(plan["warnings"][:4]))
    return "\n".join(lines)


def plan_brief(plan: dict) -> str:
    """一句话结论，规则模式和降级提示都用它。"""
    if not plan.get("ok"):
        return plan.get("error", "生成失败")
    t = plan["total"]
    budget = (
        f"预算 {t['budget_total']} 元，{'没超' if t['budget_ok'] else '超了一点'}"
        if t["budget_total"]
        else ""
    )
    return f"{plan['city']} {plan['days']} 天，人均约 {t['per_person']} 元，{budget}".strip()