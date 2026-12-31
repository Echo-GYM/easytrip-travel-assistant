"""FastAPI 入口：HTTP 接口 + 静态演示页。

启动： python -m uvicorn backend.app.main:app --port 8000
打开： http://127.0.0.1:8000/  （零依赖演示页）
"""
from __future__ import annotations

import time

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, memory, planner, rag, tools, weather
from .config import PROJECT_DIR, settings

app = FastAPI(title="EasyTrip 轻量行程助手", version="1.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)
    thread_id: str = Field(default="demo-thread", max_length=64)
    memory_mode: str = Field(default="persist", pattern="^(persist|short)$")


class ProfileRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=20)
    value: str = Field(..., min_length=1, max_length=100)


class AuthRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=20)
    password: str = Field(..., min_length=6, max_length=100)


def current_user(authorization: str = Header(default="")) -> dict:
    token = ""
    if authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    user = db.get_user_by_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return user


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可查看全局 Token 与花费")
    return user


def ensure_thread_writable(thread_id: str, user: dict) -> None:
    """已有会话只能由属主继续写入；管理员的全局视角是只读审计视角。"""
    owner_id = db.get_thread_owner(thread_id)
    if owner_id and owner_id != user["user_id"]:
        if user.get("role") == "admin":
            raise HTTPException(status_code=403, detail="管理员可查看他人记录，但不能向他人会话写入消息；请新开自己的会话")
        raise HTTPException(status_code=403, detail="不能操作其他用户的会话")


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    rag.index()


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "config": settings.snapshot(),
        "rag": rag.stats(),
        "cities": tools.cities(),
        "attractions": len(tools.load_attractions()),
    }


# ---------------------------------------------------------------- 登录注册
def _auth_payload(user: dict, token: str) -> dict:
    return {
        "token": token,
        "user": {"user_id": user["user_id"], "username": user["username"], "role": user["role"]},
    }


@app.post("/api/auth/register")
def register(req: AuthRequest) -> dict:
    try:
        user = db.create_user(req.username, req.password, role="user")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token = db.create_auth_token(user["user_id"])
    return _auth_payload(user, token)


@app.post("/api/auth/login")
def login(req: AuthRequest) -> dict:
    user = db.verify_user(req.username, req.password)
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = db.create_auth_token(user["user_id"])
    return _auth_payload(user, token)


@app.get("/api/auth/me")
def me(user: dict = Depends(current_user)) -> dict:
    return {"user": {"user_id": user["user_id"], "username": user["username"], "role": user["role"]}}


@app.post("/api/auth/logout")
def logout(authorization: str = Header(default="")) -> dict:
    if authorization.startswith("Bearer "):
        db.delete_auth_token(authorization[7:].strip())
    return {"ok": True}


# ---------------------------------------------------------------- 对话与记录
@app.post("/api/chat")
async def chat(req: ChatRequest, user: dict = Depends(current_user)) -> dict:
    ensure_thread_writable(req.thread_id, user)
    return await planner.handle_chat(
        message=req.message.strip(),
        thread_id=req.thread_id,
        user_id=user["user_id"],
        memory_mode=req.memory_mode,
    )


@app.get("/api/history")
def history(
    thread_id: str,
    limit: int = 30,
    scope: str = "mine",
    user: dict = Depends(current_user),
) -> dict:
    # 管理员可查看任意会话；普通用户只能按自己的 user_id 过滤。
    if user["role"] == "admin" and scope == "all":
        messages = db.get_messages(thread_id, limit=limit)
    else:
        messages = db.get_messages(thread_id, limit=limit, user_id=user["user_id"])
    return {"thread_id": thread_id, "messages": messages}


@app.get("/api/threads")
def threads(scope: str = "mine", user: dict = Depends(current_user)) -> dict:
    if user["role"] == "admin" and scope == "all":
        return {"threads": db.list_all_threads(), "scope": "all"}
    return {"threads": db.list_threads(user["user_id"]), "scope": "mine"}


@app.get("/api/profiles")
def profiles(user: dict = Depends(current_user)) -> dict:
    return {"user_id": user["user_id"], "profile": db.get_profiles(user["user_id"])}


@app.post("/api/profiles")
def save_profile(req: ProfileRequest, user: dict = Depends(current_user)) -> dict:
    db.upsert_profile(user["user_id"], req.key, req.value, source="manual")
    return {"ok": True, "profile": db.get_profiles(user["user_id"])}


@app.delete("/api/profiles/{key}")
def delete_profile(key: str, user: dict = Depends(current_user)) -> dict:
    db.delete_profile(user["user_id"], key)
    return {"ok": True, "profile": db.get_profiles(user["user_id"])}


@app.post("/api/memory/clear")
def clear_short_memory(thread_id: str, user: dict = Depends(current_user)) -> dict:
    """只清空进程内短记忆，用来演示"重启/清空后短期上下文丢失"。"""
    ensure_thread_writable(thread_id, user)
    memory.clear(thread_id)
    return {"ok": True, "thread_id": thread_id, "short_memory": 0}


@app.get("/api/attractions")
def attractions(city: str, tags: str = "", limit: int = 12) -> dict:
    tag_list = [t for t in tags.split(",") if t]
    return tools.search_attractions(city=city, tags=tag_list, limit=limit)


@app.get("/api/kb/search")
def kb_search(q: str, k: int = 3) -> dict:
    return {"query": q, "hits": rag.retrieve(q, k=k)}


@app.get("/api/weather")
async def weather_api(city: str, days: int = 3, start: str = "") -> dict:
    """按城市查天气：默认走 Open-Meteo 免费接口，配了阿里云 AppCode+调用地址就优先阿里云，
    接口不通时逐日降级为本地季节常识（不联网）。"""
    if not tools.city_exists(city):
        return {"ok": False, "reason": f"暂不支持 {city}", "cities": tools.cities()}
    days = max(1, min(days, tools.MAX_DAYS))
    start_date = planner._start_date(planner._parse_cn_date(start)) if start else None
    fc = await weather.forecast(city, start_date, days)
    return {
        "ok": True,
        "city": city,
        # source 以实际拿到的数据为准：接口挂了就老实标 rule，不冒充实况
        "source": next((w.get("source") for w in fc if w.get("source")), "rule"),
        "provider": settings.weather_provider,
        "summary": weather.summary(fc),
        "forecast": fc,
    }


@app.get("/api/usage")
def usage(admin: dict = Depends(require_admin)) -> dict:
    # Token 与花费是管理员视角的全局运营数据；普通用户前端不展示，接口也返回 403。
    summary = db.usage_summary(None)
    summary["daily_token_budget"] = settings.daily_token_budget
    summary["budget_used_ratio"] = round(
        (summary["prompt_tokens_24h"] + summary["completion_tokens_24h"]) / settings.daily_token_budget, 4
    )
    return summary


@app.get("/api/plans")
def plans(limit: int = 10, scope: str = "mine", user: dict = Depends(current_user)) -> dict:
    if user["role"] == "admin" and scope == "all":
        return {"plans": db.list_all_plans(limit=max(1, min(limit, 100))), "scope": "all"}
    return {"plans": db.list_plans(user["user_id"], limit=max(1, min(limit, 100))), "scope": "mine"}


_demo_dir = PROJECT_DIR / "demo"
if _demo_dir.exists():
    app.mount("/demo", StaticFiles(directory=str(_demo_dir), html=True), name="demo")


@app.get("/")
def root() -> RedirectResponse:
    return RedirectResponse(url="/demo/index.html")
