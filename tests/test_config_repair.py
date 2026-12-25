from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core.config as config_module
from core.config import Config, ensure_defaults


def test_empty_config_gets_all_defaults() -> None:
    raw, added = ensure_defaults({})
    assert raw["llm"] == {"backend": "ollama"}
    assert raw["ollama"]["model"] == "qwen3.5:4b"
    assert raw["database"]["path"] == "data/bot.db"
    assert raw["vision"] == {"enabled": False, "max_bytes": 5 * 1024 * 1024}
    assert raw["chat"]["quiet_hours"]["start"] == "23:00"
    assert raw["mode"] == "chat_and_moderate"
    assert added  # something was added


def test_existing_values_are_never_overwritten() -> None:
    raw, added = ensure_defaults({
        "guild_id": 12345,
        "mode": "chat_only",
        "ollama": {"model": "qwen3:8b", "temperature": 1.0},
    })
    assert raw["guild_id"] == 12345
    assert raw["mode"] == "chat_only"
    assert raw["ollama"]["model"] == "qwen3:8b"
    assert raw["ollama"]["temperature"] == 1.0
    # ...but the missing ollama keys are still filled in.
    assert raw["ollama"]["top_p"] == 0.95
    assert "guild_id" not in added
    assert "ollama.model" not in added


def test_none_and_scalar_sections_are_replaced() -> None:
    raw, added = ensure_defaults({"ollama": None, "database": "oops", "vision": 42})
    assert isinstance(raw["ollama"], dict)
    assert raw["ollama"]["model"] == "qwen3.5:4b"
    assert raw["database"]["path"] == "data/bot.db"
    assert raw["vision"]["enabled"] is False
    assert "ollama" in added and "database" in added and "vision" in added


def test_invalid_mode_is_reset() -> None:
    raw, added = ensure_defaults({"mode": "everything_forever"})
    assert raw["mode"] == "chat_and_moderate"
    assert "mode" in added


def test_load_repairs_in_memory_without_rewriting_file(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("# user comment\nguild_id: 7\nollama:\n  model: qwen3:8b\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_PATH", path)
    cfg = Config.load()
    assert cfg.guild_id == 7
    assert cfg.model == "qwen3:8b"
    # Missing sections filled in memory...
    assert cfg.raw["llm"]["backend"] == "ollama"
    assert cfg.raw["vision"]["enabled"] is False
    # ...but the file on disk is untouched (comments preserved).
    assert "# user comment" in path.read_text(encoding="utf-8")
    assert "llm:" not in path.read_text(encoding="utf-8")


def test_repair_cli_writes_only_when_something_missing(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("guild_id: 7\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_PATH", path)
    config_module._repair_cli()
    out = capsys.readouterr().out
    assert "repaired" in out
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["guild_id"] == 7
    assert data["ollama"]["model"] == "qwen3.5:4b"
    # Second run: nothing to do, file left as-is.
    before = path.read_text(encoding="utf-8")
    config_module._repair_cli()
    assert "all defaults present" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == before
