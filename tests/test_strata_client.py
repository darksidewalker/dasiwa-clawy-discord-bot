import base64
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import CFG
from core.ollama_client import StrataClient, _make_client


def _png_b64() -> str:
    # Minimal PNG magic header is enough for MIME sniffing.
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode("ascii")


def test_strata_payload_is_openai_shape_and_floors_max_tokens() -> None:
    payload = StrataClient._build_payload("system", "user")
    assert payload["stream"] is False
    assert payload["model"] == CFG.model
    assert payload["messages"] == [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "user"},
    ]
    # Reasoning tokens count against max_tokens; Ollama's 120 default
    # would starve the answer, so Strata gets a 1024 floor (long replies
    # like a recipe would otherwise cut off mid-word).
    assert payload["max_tokens"] >= 1024
    assert "think" not in payload
    assert isinstance(payload["top_k"], int)
    # config.yaml default is think: false, so effort defaults to none.
    assert payload["reasoning_effort"] == "none"
    assert "seed" not in payload


def test_strata_payload_converts_images_to_data_urls() -> None:
    payload = StrataClient._build_payload("system", "look", images=[_png_b64()])
    user_msg = payload["messages"][1]
    assert user_msg["content"][0] == {"type": "text", "text": "look"}
    image_part = user_msg["content"][1]
    assert image_part["type"] == "image_url"
    url = image_part["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")


def test_strata_url_appends_v1_and_backend_defaults_to_ollama(monkeypatch) -> None:
    monkeypatch.delenv("LLM_BACKEND", raising=False)
    monkeypatch.delenv("STRATA_URL", raising=False)
    monkeypatch.delenv("STRATA_MODEL", raising=False)
    assert CFG.backend == "ollama"
    monkeypatch.setenv("STRATA_URL", "http://192.168.0.250:30081")
    assert CFG.strata_url == "http://192.168.0.250:30081/v1"
    monkeypatch.setenv("STRATA_URL", "https://strata.truenas.lan/v1/")
    assert CFG.strata_url == "https://strata.truenas.lan/v1"


def test_strata_ssl_verify_defaults_off_for_lan_ca(monkeypatch) -> None:
    monkeypatch.delenv("STRATA_SSL_VERIFY", raising=False)
    assert CFG.strata_ssl_verify is False
    monkeypatch.setenv("STRATA_SSL_VERIFY", "1")
    assert CFG.strata_ssl_verify is True


def test_strata_request_variables_from_env(monkeypatch) -> None:
    monkeypatch.setenv("STRATA_REASONING_EFFORT", "high")
    monkeypatch.setenv("STRATA_TOP_K", "20")
    monkeypatch.setenv("STRATA_TEMPERATURE", "0.2")
    monkeypatch.setenv("STRATA_TOP_P", "0.9")
    monkeypatch.setenv("STRATA_SEED", "42")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "99")
    payload = StrataClient._build_payload("system", "user")
    assert payload["reasoning_effort"] == "high"
    assert payload["top_k"] == 20
    assert payload["temperature"] == 0.2
    assert payload["top_p"] == 0.9
    assert payload["seed"] == 42
    assert CFG.llm_timeout == 99


def test_think_toggle_maps_to_reasoning_effort(monkeypatch) -> None:
    monkeypatch.delenv("STRATA_REASONING_EFFORT", raising=False)
    original = CFG.state.think_override
    try:
        CFG.state.think_override = True
        assert StrataClient._build_payload("s", "u")["reasoning_effort"] == "low"
        CFG.state.think_override = False
        assert StrataClient._build_payload("s", "u")["reasoning_effort"] == "none"
    finally:
        CFG.state.think_override = original


def test_backend_strata_selects_strata_client_and_model(monkeypatch) -> None:
    monkeypatch.setenv("LLM_BACKEND", "strata")
    monkeypatch.setenv("STRATA_MODEL", "qwen4-35b-a3b-gsq-rco-iq3_xxs")
    assert CFG.backend == "strata"
    assert CFG.model == "qwen4-35b-a3b-gsq-rco-iq3_xxs"
    assert isinstance(_make_client(), StrataClient)
    assert CFG.llm_timeout == 180
