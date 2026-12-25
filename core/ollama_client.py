"""Async LLM clients. No external deps beyond aiohttp.

Two backends behind one interface (health() / generate_text()), selected by
CFG.backend (env LLM_BACKEND or llm.backend in config.yaml):

- OllamaClient: Ollama's native /api/chat (default, unchanged behaviour).
- StrataClient: OpenAI-compatible /v1/chat/completions, for the Strata
  server on TrueNAS (Qwen4-35B-A3B IQ3_XXS). Same sampler settings are
  mapped across; Strata returns reasoning separately in
  `reasoning_content`, so `content` is already the clean answer.

Callers import the singleton as OLLAMA (kept for compatibility); it is
whichever backend is configured. `LLM` is the same object under a clearer
name for new code.
"""
from __future__ import annotations

import base64
import logging

import aiohttp

from .config import CFG

log = logging.getLogger(__name__)


class OllamaClient:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def health(self) -> bool:
        """Return True if Ollama answers /api/tags."""
        try:
            s = await self._ensure_session()
            async with s.get(f"{CFG.ollama_url}/api/tags", timeout=5) as r:
                return r.status == 200
        except Exception as e:
            log.warning("Ollama health check failed: %s", e)
            return False

    @staticmethod
    def _build_payload(system: str, user: str, *, think: bool, images: list[str] | None = None) -> dict[str, object]:
        """Build a plain-text request with thinking explicitly controlled."""
        user_msg: dict[str, object] = {"role": "user", "content": user}
        if images:
            user_msg["images"] = images
        return {
            "model": CFG.model,
            "stream": False,
            "think": think,
            "options": {
                "temperature": CFG.temperature,
                "top_p": CFG.top_p,
                "top_k": CFG.top_k,
                "num_ctx": CFG.num_ctx,
                "num_predict": CFG.num_predict,
                "num_thread": CFG.num_thread,
            },
            "messages": [
                {"role": "system", "content": system},
                user_msg,
            ],
        }

    async def generate_text(self, system: str, user: str, images: list[str] | None = None) -> str | None:
        """Generate an ordinary text response without requiring structured output."""
        payload = self._build_payload(system, user, think=CFG.think, images=images)
        try:
            s = await self._ensure_session()
            async with s.post(
                f"{CFG.ollama_url}/api/chat",
                json=payload,
                timeout=aiohttp.ClientTimeout(total=CFG.llm_timeout),
            ) as r:
                if r.status != 200:
                    body = await r.text()
                    log.warning("Ollama HTTP %s: %s", r.status, body[:300])
                    return None
                data = await r.json()
        except Exception as e:
            log.warning("Ollama text request failed: %s", e)
            return None

        content = (data.get("message") or {}).get("content", "").strip()
        if not content:
            log.warning("Ollama returned an empty text response")
            return None
        log.info("Ollama raw text response: %r", content[:500])
        return self._clean_text(content)

    @staticmethod
    def _clean_text(content: str) -> str:
        """Remove common reasoning wrappers while preserving ordinary prose."""
        import re as _re

        content = _re.sub(
            r"<\|channel>thought.*?<channel\|>",
            "", content, flags=_re.DOTALL,
        ).strip()
        content = _re.sub(
            r"<think>.*?</think>",
            "", content, flags=_re.DOTALL,
        ).strip()
        if content.startswith("```") and content.endswith("```"):
            content = _re.sub(r"^```[a-zA-Z]*\n?", "", content)
            content = _re.sub(r"```$", "", content).strip()
        return content


class StrataClient:
    """OpenAI-compatible client for the Strata server (TrueNAS).

    Differences from Ollama, handled here so callers don't care:
    - /v1/chat/completions, `max_tokens` instead of num_predict
    - no `think` flag / num_ctx (server-side: 131072 ctx); the !think
      toggle maps to `reasoning_effort` (off -> none, on -> low), and
      `top_k` is sent as a request field
    - images as content parts with data: URLs, not a bare `images` list
    - reasoning comes back in `reasoning_content`, not inline
    - `max_tokens` counts reasoning tokens too, so the Ollama default
      (120) would starve the answer: floor it at 1024 here.
    """

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = None
            if CFG.strata_url.startswith("https://") and not CFG.strata_ssl_verify:
                connector = aiohttp.TCPConnector(ssl=False)  # self-signed LAN CA
            self._session = aiohttp.ClientSession(connector=connector)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if CFG.strata_api_key:
            headers["Authorization"] = f"Bearer {CFG.strata_api_key}"
        return headers

    async def health(self) -> bool:
        """Return True if Strata answers GET /v1/models."""
        try:
            s = await self._ensure_session()
            async with s.get(f"{CFG.strata_url}/models", headers=self._headers(), timeout=5) as r:
                return r.status == 200
        except Exception as e:
            log.warning("Strata health check failed: %s", e)
            return False

    @staticmethod
    def _data_url(image_b64: str) -> str:
        """Wrap a raw base64 image (as produced by core/vision.py) in a
        data: URL, sniffing the MIME type from the magic bytes."""
        try:
            head = base64.b64decode(image_b64[:24], validate=False)
        except Exception:
            head = b""
        if head[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        elif head[:4] == b"\x89PNG":
            mime = "image/png"
        elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            mime = "image/webp"
        elif head[:4] in (b"GIF8",):
            mime = "image/gif"
        else:
            mime = "image/jpeg"
        return f"data:{mime};base64,{image_b64}"

    @staticmethod
    def _build_payload(system: str, user: str, images: list[str] | None = None) -> dict[str, object]:
        if images:
            content: list[dict[str, object]] = [{"type": "text", "text": user}]
            for image in images:
                content.append({
                    "type": "image_url",
                    "image_url": {"url": StrataClient._data_url(image)},
                })
            user_msg: dict[str, object] = {"role": "user", "content": content}
        else:
            user_msg = {"role": "user", "content": user}
        payload: dict[str, object] = {
            "model": CFG.model,
            "stream": False,
            "temperature": CFG.strata_temperature,
            "top_p": CFG.strata_top_p,
            "top_k": CFG.strata_top_k,
            "max_tokens": max(CFG.num_predict, 1024),
            "messages": [
                {"role": "system", "content": system},
                user_msg,
            ],
        }
        # Strata's reasoning knob: explicit STRATA_REASONING_EFFORT wins,
        # otherwise mirror the !think toggle (off -> none, on -> low).
        effort = CFG.strata_reasoning_effort or ("low" if CFG.think else "none")
        if effort:
            payload["reasoning_effort"] = effort
        if CFG.strata_seed is not None:
            payload["seed"] = CFG.strata_seed
        return payload

    async def generate_text(self, system: str, user: str, images: list[str] | None = None) -> str | None:
        """Generate an ordinary text response without requiring structured output."""
        payload = self._build_payload(system, user, images=images)
        try:
            s = await self._ensure_session()
            async with s.post(
                f"{CFG.strata_url}/chat/completions",
                json=payload,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=CFG.llm_timeout),
            ) as r:
                if r.status != 200:
                    body = await r.text()
                    log.warning("Strata HTTP %s: %s", r.status, body[:300])
                    return None
                data = await r.json()
        except Exception as e:
            log.warning("Strata text request failed: %s", e)
            return None

        try:
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
        except AttributeError:
            content = ""
        if not content:
            log.warning("Strata returned an empty text response")
            return None
        log.info("Strata raw text response: %r", content[:500])
        return OllamaClient._clean_text(content)


def _make_client() -> OllamaClient | StrataClient:
    if CFG.backend in ("strata", "openai"):
        return StrataClient()
    return OllamaClient()


# Singletons: OLLAMA kept as the historic import name, LLM as the clear one.
OLLAMA = _make_client()
LLM = OLLAMA
