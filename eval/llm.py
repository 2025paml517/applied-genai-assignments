"""Thin chat clients. Every client returns the same ``LLMResponse`` so the harness is provider-agnostic."""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
import yaml

CONFIG_PATH = Path(__file__).resolve().parents[1] / "models" / "config.yaml"


@dataclass
class LLMResponse:
    text: str
    thinking: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    latency_s: float = 0.0
    done_reason: str = ""


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class OllamaClient:
    """Calls Ollama's /api/chat. Registry params map as: max_tokens -> num_predict, think -> think."""

    def __init__(self, model: str, base_url: str = "http://localhost:11434", timeout: int = 1800):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def chat(self, messages: list[dict[str, str]], params: dict[str, Any]) -> LLMResponse:
        options = {
            "temperature": params.get("temperature", 0),
            "seed": params.get("seed", 42),
            "num_ctx": params.get("num_ctx", 8192),
            "num_predict": params.get("max_tokens", 1024),
        }
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False, "options": options}
        if "think" in params:
            body["think"] = params["think"]
        start = time.perf_counter()
        resp = requests.post(f"{self.base_url}/api/chat", json=body, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        message = data.get("message", {})
        return LLMResponse(
            text=message.get("content", "") or "",
            thinking=message.get("thinking", "") or "",
            tokens_in=int(data.get("prompt_eval_count", 0)),
            tokens_out=int(data.get("eval_count", 0)),
            latency_s=time.perf_counter() - start,
            done_reason=data.get("done_reason", ""),
        )

    def info(self) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        try:
            meta["ollama_version"] = requests.get(f"{self.base_url}/api/version", timeout=10).json().get("version")
            for tag in requests.get(f"{self.base_url}/api/tags", timeout=10).json().get("models", []):
                if tag.get("name") == self.model:
                    meta["digest"] = tag.get("digest")
                    meta["details"] = tag.get("details")
        except requests.RequestException as exc:
            meta["error"] = str(exc)
        return meta


class OpenAICompatClient:
    """For hosted open-weight endpoints (Groq, Together, OpenRouter, ...) exposing /chat/completions."""

    def __init__(self, model: str, base_url: str, api_key_env: str, timeout: int = 600):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = os.environ.get(api_key_env, "")
        self.timeout = timeout
        if not self.api_key:
            raise RuntimeError(f"set the {api_key_env} environment variable")

    def chat(self, messages: list[dict[str, str]], params: dict[str, Any]) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": params.get("temperature", 0),
            "seed": params.get("seed", 42),
            "max_tokens": params.get("max_tokens", 1024),
        }
        if isinstance(params.get("think"), str):
            body["reasoning_effort"] = params["think"]
        start = time.perf_counter()
        resp = requests.post(
            f"{self.base_url}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        choice = data["choices"][0]
        usage = data.get("usage", {})
        return LLMResponse(
            text=choice["message"].get("content") or "",
            thinking=choice["message"].get("reasoning") or choice["message"].get("reasoning_content") or "",
            tokens_in=int(usage.get("prompt_tokens", 0)),
            tokens_out=int(usage.get("completion_tokens", 0)),
            latency_s=time.perf_counter() - start,
            done_reason=choice.get("finish_reason", ""),
        )

    def info(self) -> dict[str, Any]:
        return {"provider": "openai_compatible", "base_url": self.base_url}


def make_client(model: str, config: dict[str, Any] | None = None):
    config = config or load_config()
    entry = config["models"].get(model)
    if entry is None:
        raise KeyError(f"model '{model}' is not in models/config.yaml; available: {list(config['models'])}")
    if entry.get("provider", "ollama") == "ollama":
        return OllamaClient(model, entry.get("base_url", "http://localhost:11434"))
    return OpenAICompatClient(entry.get("model_name", model), entry["base_url"], entry["api_key_env"])
