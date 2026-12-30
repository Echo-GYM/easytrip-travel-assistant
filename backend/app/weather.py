"""天气服务：优先调阿里云市场「天气预报」接口，没配 AppCode 就退到季节常识。

设计要点（写报告可以直接用）：
1. **不是必需依赖**：没配 AppCode、接口报错、超时，都自动退到本地季节规则，
   行程照常生成，只是 weather.source 从 api 变成 rule，前端会标出来。
2. **缓存**：同一城市同一天只查一次（6 小时过期），100 次免费试用额度足够答辩用。
3. **只取排程需要的字段**：白天天气、温度区间、是否有雨，其余字段一律不落库不传给模型，
   避免把大段 JSON 塞进上下文把 token 顶上去。

接口（阿里云市场「天气预报查询」，按行政区划码 + 日期查）：
    GET https://tinaji.market.alicloudapi.com/area-to-weather-date
    Header: Authorization: APPCODE <你的AppCode>
    Query : area=杭州&areaCode=330100&date=2026-12-30
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta

import httpx

from .config import settings

# 行政区划码（阿里云市场这套接口用 6 位区划码，不是经纬度）
CITY_AREA_CODE = {
    "北京": "110000",
    "南京": "320100",
    "成都": "510100",
    "杭州": "330100",
    "西安": "610100",
    "石家庄": "130100",
}

RAIN_WORDS = ("雨", "雪", "雷", "冰雹", "阵雨")
_cache: dict[tuple[str, str], tuple[float, dict]] = {}
CACHE_TTL = 6 * 3600


def _kind(text: str, high: int | None) -> str:
    text = text or ""
    if any(w in text for w in RAIN_WORDS):
        return "rain"
    if high is not None and high >= 33:
        return "hot"
    if "晴" in text:
        return "sun"
    return "cloud"


def _num(value) -> int | None:
    """从 '12℃' '5~12℃' 'low:5' 这类脏数据里抠出一个整数。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    digits = "".join(ch if ch.isdigit() or ch == "-" else " " for ch in str(value)).split()
    for token in digits:
        try:
            return int(token)
        except ValueError:
            continue
    return None


def _pick(node, keys) -> dict | None:
    """在返回 JSON 里找第一个含这些字段的字典（不同服务商字段名不统一，做兼容）。"""
    if isinstance(node, dict):
        lowered = {str(k).lower(): v for k, v in node.items()}
        if any(k in lowered for k in keys):
            return node
        for v in node.values():
            found = _pick(v, keys)
            if found:
                return found
    elif isinstance(node, list):
        for v in node:
            found = _pick(v, keys)
            if found:
                return found
    return None


def _extract(payload) -> dict | None:
    node = _pick(payload, ("weather", "weatherday", "dayweather", "condition", "text"))
    if not node:
        return None
    lowered = {str(k).lower(): v for k, v in node.items()}
    text = ""
    for k in ("weather", "weatherday", "dayweather", "condition", "text", "weathertext"):
        if k in lowered and isinstance(lowered[k], str):
            text = lowered[k]
            break
    low = high = None
    for k in ("temphigh", "high", "maxtemp", "temp_max", "temperaturehigh"):
        if k in lowered:
            high = _num(lowered[k])
            break
    for k in ("templow", "low", "mintemp", "temp_min", "temperaturelow"):
        if k in lowered:
            low = _num(lowered[k])
            break
    if high is None:
        for k in ("temperature", "temp", "temprange"):
            if k in lowered:
                raw = str(lowered[k])
                parts = [p for p in raw.replace("℃", "").replace("°", "").split("~") if p.strip()]
                if len(parts) >= 2:
                    low, high = _num(parts[0]), _num(parts[1])
                elif parts:
                    high = _num(parts[0])
                break
    if not text and low is None and high is None:
        return None
    return {"text": text or "多云", "low": low, "high": high}


def _rule(city: str, d: date) -> dict:
    """没接接口时的季节常识兜底：给"典型天气"，明确标注 source=rule，不假装是预报。"""
    m = d.month
    north = city in ("北京", "石家庄", "西安")
    if m in (12, 1, 2):
        options = [("晴", -4, 7), ("多云", -2, 9), ("阴有小雨", 2, 10)] if north else [
            ("阴有小雨", 3, 11), ("多云", 4, 12), ("小雨转阴", 2, 9)
        ]
    elif m in (3, 4, 5):
        options = [("多云，间有风沙", 10, 24), ("晴", 12, 26), ("小雨", 9, 20)] if north else [
            ("多云有阵雨", 12, 23), ("阴", 14, 24), ("晴转多云", 13, 25)
        ]
    elif m in (6, 7, 8):
        options = [("晴热，午后多雷阵雨", 25, 34), ("雷阵雨", 24, 32), ("多云", 26, 35)] if north else [
            ("闷热，阵雨", 26, 34), ("多云有雷雨", 25, 33), ("晴热", 27, 35)
        ]
    else:
        options = [("晴，秋高气爽", 12, 24), ("多云", 14, 25), ("小雨", 10, 19)] if north else [
            ("多云，偶有小雨", 15, 25), ("阴", 16, 26), ("晴", 17, 27)
        ]
    text, low, high = options[d.toordinal() % len(options)]
    return {
        "date": d.isoformat(),
        "text": text,
        "low": low,
        "high": high,
        "kind": _kind(text, high),
        "rainy": any(w in text for w in RAIN_WORDS),
        "source": "rule",
    }


async def _fetch_api(client: httpx.Client, city: str, d: date) -> dict | None:
    code = CITY_AREA_CODE.get(city)
    if not code:
        return None
    try:
        resp = await client.get(
            settings.weather_url,
            params={"area": city, "areaCode": code, "date": d.isoformat()},
            headers={"Authorization": f"APPCODE {settings.weather_appcode}"},
        )
        if resp.status_code != 200:
            return None
        data = _extract(resp.json())
    except Exception:
        return None
    if not data:
        return None
    return {
        "date": d.isoformat(),
        "text": data["text"],
        "low": data["low"],
        "high": data["high"],
        "kind": _kind(data["text"], data["high"]),
        "rainy": any(w in data["text"] for w in RAIN_WORDS),
        "source": "api",
    }


async def forecast(city: str, start: date | None = None, days: int = 2) -> list[dict]:
    """返回连续 days 天的天气，逐日一条，顺序与行程天序一致。"""
    start = start or date.today()
    days = max(1, min(int(days), 7))
    dates = [start + timedelta(days=i) for i in range(days)]

    out: list[dict] = []
    if not settings.weather_ready:
        for d in dates:
            out.append(_rule(city, d))
        return out

    now = time.time()
    missing = [d for d in dates if (city, d.isoformat()) not in _cache or now - _cache[(city, d.isoformat())][0] > CACHE_TTL]
    if missing:
        async with httpx.AsyncClient(timeout=settings.weather_timeout) as client:
            for d in missing:
                got = await _fetch_api(client, city, d)
                if got:
                    _cache[(city, d.isoformat())] = (now, got)

    for d in dates:
        hit = _cache.get((city, d.isoformat()))
        out.append(hit[1] if hit else _rule(city, d))
    return out


def rule_forecast(city: str, start: date | None = None, days: int = 2) -> list[dict]:
    """同步版本：只用季节常识，不联网。规则模式（没配 key）走这条。"""
    start = start or date.today()
    days = max(1, min(int(days), 7))
    return [_rule(city, start + timedelta(days=i)) for i in range(days)]


def is_rainy_day(w: dict) -> bool:
    return bool(w.get("rainy"))


def summary(weather: list[dict]) -> str:
    """给模型/前端的一句话天气摘要，控制在 60 字内。"""
    if not weather:
        return ""
    parts = []
    for w in weather[:7]:
        t = w.get("text", "")
        if w.get("rainy"):
            parts.append(f"{w.get('date','')[-5:]} {t}")
    if parts:
        return "有雨的日期：" + "、".join(parts)
    return f"{weather[0].get('text','')}为主，{weather[0].get('low','')}~{weather[0].get('high','')}℃"


def describe(city: str, w: dict) -> str:
    src = "接口" if w.get("source") == "api" else "季节性常识"
    return (
        f"{city} {w.get('date','')} {w.get('text','')} "
        f"{w.get('low','?')}~{w.get('high','?')}℃（来源：{src}）"
    )


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")