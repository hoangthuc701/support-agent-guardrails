"""Chat Completions client with tool calling (the OpenAI shape most vendors and gateways speak).

Plain httpx, no SDK, so swapping the model is a change to .env.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass

import httpx
from dotenv import load_dotenv

load_dotenv()

RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


@dataclass
class Settings:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = ""
    price_in: float | None = None  # USD per 1M tokens, if known
    price_out: float | None = None
    timeout_s: float = 120.0
    max_tokens: int = 1024

    @classmethod
    def from_env(cls) -> "Settings":
        def env(name: str, default: str = "") -> str:
            return os.getenv("LLM_" + name, default).strip()

        def price(name: str) -> float | None:
            raw = env(name)
            return float(raw) if raw else None

        return cls(
            base_url=env("BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            api_key=env("API_KEY"),
            model=env("MODEL"),
            price_in=price("PRICE_IN_PER_M"),
            price_out=price("PRICE_OUT_PER_M"),
            timeout_s=float(env("TIMEOUT_S", "120")),
            max_tokens=int(env("MAX_TOKENS", "1024")),
        )

    def cost(self, tokens_in: int, tokens_out: int) -> float | None:
        if self.price_in is None or self.price_out is None:
            return None
        return (tokens_in * self.price_in + tokens_out * self.price_out) / 1_000_000


def _post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    """POST with retries on rate limits and transient server errors."""
    for attempt in range(4):
        try:
            r = httpx.post(url, headers=headers, json=body, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt == 3:
                raise
        else:
            if r.status_code not in RETRY_STATUS or attempt == 3:
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
                return r.json()
        time.sleep(2 ** attempt * 2)
    raise RuntimeError("unreachable")


def chat(s: Settings, messages: list[dict], tools: list[dict]) -> tuple[dict, int, int]:
    """One model step. Returns (assistant message, input tokens, output tokens)."""
    if not s.api_key or not s.model:
        raise RuntimeError("Set LLM_API_KEY and LLM_MODEL (see .env.example)")
    for attempt in range(4):
        data = _post(
            f"{s.base_url}/chat/completions",
            {"Authorization": f"Bearer {s.api_key}", "content-type": "application/json"},
            {"model": s.model, "max_tokens": s.max_tokens, "temperature": 0,
             "messages": messages, "tools": tools, "tool_choice": "auto"},
            s.timeout_s,
        )
        if data.get("choices"):
            break
        # Some gateways report overload as HTTP 200 with an error body; treat it as transient.
        if attempt == 3:
            raise RuntimeError(f"no choices in response: {str(data)[:300]}")
        time.sleep(2 ** attempt * 3)
    msg = data["choices"][0]["message"]
    usage = data.get("usage") or {}
    return msg, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
