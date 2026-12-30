"""三级记忆。

1. 短记忆：进程内 dict + deque，只保留最近 N 轮，程序重启即消失（InMemorySaver 的等价实现）。
2. 持续记忆：SQLite 里的 messages 表，重启后能恢复同一个 thread 的历史（PostgresSaver 的等价实现）。
3. 长记忆：profiles 表里的用户画像（预算/节奏/忌口/同行人），跨会话、跨 thread 生效。

三者的区别就是这个项目答辩最容易被问的点：短记忆只活在一次运行里，
持续记忆活在一个会话里，长记忆活在这个用户身上。
"""
from __future__ import annotations

import re
from collections import deque

from .config import settings

_short: dict[str, deque] = {}

PROFILE_PRIORITY = ["城市偏好", "预算", "节奏", "忌口", "同行人", "身份", "称呼", "爱好"]


def push(thread_id: str, role: str, content: str) -> None:
    keep = settings.short_memory_turns * 2
    buf = _short.setdefault(thread_id, deque(maxlen=keep))
    buf.append({"role": role, "content": content})


def get(thread_id: str) -> list[dict]:
    return list(_short.get(thread_id, []))


def clear(thread_id: str) -> None:
    _short.pop(thread_id, None)


def clear_all() -> None:
    _short.clear()


def profile_block(profile: dict) -> str:
    """把画像压成一行短文本塞进提示词，控制在 60 字内，不喂全部历史。"""
    if not profile:
        return ""
    keys = [k for k in PROFILE_PRIORITY if k in profile]
    keys += [k for k in profile if k not in keys]
    parts = [f"{k}={profile[k]}" for k in keys[:5]]
    return "用户画像：" + "；".join(parts)


# ---------------------------------------------------------------- 规则化画像抽取
# 大模型可用时由 save_user_preference 工具写入；不可用时用这套规则兜底，
# 保证"长记忆"这条路在没有 API 的情况下也能演示。
_RULES: list[tuple[str, str, str]] = [
    ("预算", r"(?:预算|人均|总共|花费)[^\d]{0,4}(\d{2,5})\s*元?", "预算"),
    ("节奏", r"(轻松|慢节奏|不累|别太累|太累|躺平|特种兵|紧凑|赶时间)", "节奏"),
    ("忌口", r"(不吃辣|不能吃辣|忌口[^，。]{0,6}|素食|海鲜过敏|不吃海鲜)", "忌口"),
    ("同行人", r"(带老人|带父母|带小孩|带孩子|和同学|一个人|独自|情侣|两个人)", "同行人"),
    ("身份", r"(学生|研究生|大四|大三|上班族)", "身份"),
    ("城市偏好", r"我(?:常驻|在|住在)([北京南京杭州成都西安石家庄]{2,3})", "城市偏好"),
    ("称呼", r"我(?:叫|是)([\u4e00-\u9fa5]{2,4})(?:，|。|$)", "称呼"),
    ("爱好", r"(喜欢|爱)(拍照|美食|历史|爬山|逛博物馆|夜游)", "爱好"),
]


def extract_preferences(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for key, pattern, _label in _RULES:
        m = re.search(pattern, text)
        if not m:
            continue
        value = m.group(1) if m.groups() else m.group(0)
        value = value.strip("，。 ")
        if key == "节奏":
            value = "轻松" if value in {"轻松", "慢节奏", "不累", "躺平"} else "紧凑"
        found[key] = value
    return found