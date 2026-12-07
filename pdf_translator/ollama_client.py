"""Minimal Ollama chat client (local, no API key)."""
from __future__ import annotations

import logging
import re
import time

import httpx


class OllamaClient:
    def __init__(self, model: str = "gemma3:12b", host: str = "http://localhost:11434",
                 temperature: float = 0.2, num_ctx: int = 8192, timeout: float = 600):
        self.model = model
        self.host = host.rstrip("/")
        self.temperature = temperature
        self.num_ctx = num_ctx
        self.client = httpx.Client(timeout=timeout)

    def check(self) -> None:
        try:
            tags = self.client.get(f"{self.host}/api/tags").json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Không kết nối được Ollama tại {self.host}. Ollama đã chạy chưa? ({exc})") from exc
        names = {m["name"] for m in tags.get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            raise RuntimeError(f"Chưa có model '{self.model}'. Chạy: ollama pull {self.model}")

    def chat(self, system: str, user: str, retries: int = 3) -> str:
        payload = {
            "model": self.model,
            "stream": False,
            "keep_alive": "30m",
            "options": {"temperature": self.temperature, "num_ctx": self.num_ctx},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.model.startswith(("qwen3", "deepseek-r1")):
            payload["think"] = False  # reasoning models: no hidden chain of thought for translation
        last_exc = None
        for attempt in range(1, retries + 1):
            try:
                r = self.client.post(f"{self.host}/api/chat", json=payload)
                r.raise_for_status()
                data = r.json()
                if data.get("eval_duration"):
                    logging.debug("%d tokens, %.1f tok/s", data.get("eval_count", 0),
                                  data["eval_count"] / data["eval_duration"] * 1e9)
                return re.sub(r"<think>.*?</think>\s*", "", data["message"]["content"], flags=re.S)
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                last_exc = exc
                logging.warning("Ollama request failed (attempt %d/%d): %s", attempt, retries, exc)
                time.sleep(3 * attempt)
        raise RuntimeError(f"Ollama request failed: {last_exc}")
