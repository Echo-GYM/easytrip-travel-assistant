"""EasyTrip 全局配置。

所有可变量都从 .env 读取，密钥不落在代码里。
成本相关的三个开关（输出上限、日 token 预算、单价）决定这个项目能花多少钱。
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

# 项目根目录的 .env 优先，其次 backend/.env
load_dotenv(PROJECT_DIR / ".env")
load_dotenv(BACKEND_DIR / ".env")


def _env(key: str, default: str = "") -> str:
    value = os.getenv(key)
    return default if value is None or value.strip() == "" else value.strip()


class Settings:
    """运行期配置。改完 .env 重启服务即可生效。"""

    def __init__(self) -> None:
        # ---- 大模型：任何 OpenAI 兼容接口都能接（千问 / DeepSeek / 智谱 等）----
        self.llm_base_url = _env(
            "LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        self.llm_api_key = _env("LLM_API_KEY")
        self.llm_model = _env("LLM_MODEL", "qwen-turbo")
        self.llm_timeout = float(_env("LLM_TIMEOUT", "45"))
        self.llm_temperature = float(_env("LLM_TEMPERATURE", "0.2"))
        # 关掉"思考模式"能省掉大量看不见的输出 token（qwen3 系列默认可能开思考）。
        # 留空 = 不传该字段（兼容不认识它的平台）；填 false = 请求体带 enable_thinking=false
        _think = _env("LLM_ENABLE_THINKING", "").lower()
        self.enable_thinking = None if _think == "" else (_think == "true")

        # ---- 成本刹车：单次输出上限 + 每日 token 预算，超了自动降级本地模式 ----
        self.max_output_tokens = int(_env("MAX_OUTPUT_TOKENS", "400"))
        self.daily_token_budget = int(_env("DAILY_TOKEN_BUDGET", "60000"))
        self.price_in = float(_env("PRICE_IN_PER_MTOK", "0.5"))   # 元 / 百万 输入 token
        self.price_out = float(_env("PRICE_OUT_PER_MTOK", "1.5"))  # 元 / 百万 输出 token

        # ---- 记忆与 RAG ----
        self.short_memory_turns = int(_env("SHORT_MEMORY_TURNS", "3"))
        self.rag_top_k = int(_env("RAG_TOP_K", "3"))
        self.rag_snippet_chars = int(_env("RAG_SNIPPET_CHARS", "100"))

        # ---- 兜底 ----
        self.allow_rule_fallback = _env("ALLOW_RULE_FALLBACK", "true").lower() != "false"
        self.db_path = Path(_env("DB_PATH", str(BACKEND_DIR / "data" / "easytrip.db")))

        # ---- 默认管理员（仅本地演示；正式部署请通过环境变量覆盖）----
        self.admin_username = _env("ADMIN_USERNAME", "admin")
        self.admin_password = _env("ADMIN_PASSWORD", "admin123")

        # ---- 天气（可选）：默认走 Open-Meteo 免费接口（不用注册、不用密钥）----
        # WEATHER_PROVIDER: auto（默认，有阿里云 AppCode 就优先阿里云）/ openmeteo / aliyun / rule
        self._weather_provider_raw = _env("WEATHER_PROVIDER", "auto").lower()
        self.weather_appcode = _env("WEATHER_APPCODE")
        # 阿里云那条必须填你订购页给出的真实调用地址；留空即视为不启用
        self.weather_url = _env("WEATHER_URL")
        self.weather_timeout = float(_env("WEATHER_TIMEOUT", "6"))

    @property
    def weather_provider(self) -> str:
        """解析出真正要用的数据源，forecast() 按它分派。"""
        raw = self._weather_provider_raw
        aliyun_ok = bool(self.weather_appcode and self.weather_url)
        if raw in ("rule", "openmeteo"):
            return raw
        if raw == "aliyun":
            return "aliyun" if aliyun_ok else "rule"
        return "aliyun" if aliyun_ok else "openmeteo"

    @property
    def weather_ready(self) -> bool:
        """是否走真实接口（rule 之外的都算）。"""
        return self.weather_provider != "rule"

    @property
    def api_ready(self) -> bool:
        return bool(self.llm_api_key)

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens / 1_000_000 * self.price_in
            + completion_tokens / 1_000_000 * self.price_out
        )

    def snapshot(self) -> dict:
        """给前端/报告用的配置快照（不含密钥）。"""
        return {
            "model": self.llm_model,
            "base_url": self.llm_base_url,
            "api_ready": self.api_ready,
            "max_output_tokens": self.max_output_tokens,
            "daily_token_budget": self.daily_token_budget,
            "price_in_per_mtok": self.price_in,
            "price_out_per_mtok": self.price_out,
            "rag_top_k": self.rag_top_k,
            "short_memory_turns": self.short_memory_turns,
            "weather_ready": self.weather_ready,
            "weather_provider": self.weather_provider,
            "weather_source": "api" if self.weather_ready else "rule",
            "max_days": 7,
        }


settings = Settings()