from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.config as config_module
from core.config import Config, PRESETS, apply_preset


def test_all_presets_exist_and_tune_ollama() -> None:
    assert set(PRESETS) == {"cpu", "gpu8", "gpu12", "gpu16"}
    expected = {
        "cpu": ("qwen3.5:2b", 2048, 1024),
        "gpu8": ("qwen3.5:9b", 8192, 256),
        "gpu12": ("qwen3.6:27b-q4_K_M", 16384, 320),
        "gpu16": ("qwen3.6:35b-a3b", 32768, 512),
    }
    for name, (model, ctx, predict) in expected.items():
        ollama = PRESETS[name]["ollama"]
        assert ollama["model"] == model
        assert ollama["num_ctx"] == ctx
        assert ollama["num_predict"] == predict
        assert ollama["think"] is False


def test_apply_preset_from_env_preserves_user_values(monkeypatch) -> None:
    monkeypatch.setenv("CLAWY_PRESET", "cpu")
    raw = {"guild_id": 42, "ollama": {"model": "custom:1b", "temperature": 1.5}}
    assert apply_preset(raw) == "cpu"
    assert raw["preset"] == "cpu"
    assert raw["guild_id"] == 42  # untouched
    assert raw["ollama"]["model"] == "qwen3.5:2b"  # preset wins for its keys
    assert raw["ollama"]["num_ctx"] == 2048
    assert raw["ollama"]["temperature"] == 0.75


def test_apply_preset_from_config_key_and_invalid_ignored(monkeypatch) -> None:
    monkeypatch.delenv("CLAWY_PRESET", raising=False)
    raw = {"preset": "gpu8"}
    assert apply_preset(raw) == "gpu8"
    assert raw["ollama"]["model"] == "qwen3.5:9b"
    assert apply_preset({"preset": "nope"}) is None
    assert apply_preset({}) is None


def test_preset_does_not_clobber_strata_backend(monkeypatch) -> None:
    monkeypatch.delenv("CLAWY_PRESET", raising=False)
    monkeypatch.delenv("LLM_BACKEND", raising=False)
    raw = {"preset": "gpu16", "llm": {"backend": "strata"}}
    assert apply_preset(raw) == "gpu16"
    assert raw["llm"]["backend"] == "strata"  # preset only tunes ollama.*
    assert raw["ollama"]["model"] == "qwen3.6:35b-a3b"
    # Env LLM_BACKEND still wins over the file (property, not apply_preset).
    monkeypatch.setenv("LLM_BACKEND", "strata")
    assert Config(raw=raw).backend == "strata"


def test_load_applies_preset(monkeypatch, tmp_path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("guild_id: 7\npreset: gpu12\n", encoding="utf-8")
    monkeypatch.delenv("CLAWY_PRESET", raising=False)
    monkeypatch.setattr(config_module, "CONFIG_PATH", path)
    cfg = Config.load()
    assert cfg.guild_id == 7
    assert cfg.model == "qwen3.6:27b-q4_K_M"
    assert cfg.num_ctx == 16384


def test_preset_cli_writes_file(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("guild_id: 7\nollama:\n  model: qwen3.5:4b\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_PATH", path)
    config_module._preset_cli("gpu8")
    assert "preset 'gpu8' applied" in capsys.readouterr().out
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["guild_id"] == 7
    assert data["preset"] == "gpu8"
    assert data["ollama"]["model"] == "qwen3.5:9b"
    assert data["ollama"]["num_ctx"] == 8192
    # Unknown preset is a no-op.
    config_module._preset_cli("nope")
    assert "unknown preset" in capsys.readouterr().out
