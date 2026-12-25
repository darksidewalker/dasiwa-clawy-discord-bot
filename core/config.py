"""Load YAML config and expose mutable runtime state."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import load_dotenv

load_dotenv()

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "config.yaml"

BotMode = Literal["moderate_only", "chat_and_moderate", "chat_only"]
VALID_MODES: tuple[BotMode, ...] = ("moderate_only", "chat_and_moderate", "chat_only")


@dataclass
class RuntimeState:
    """Things that can change at runtime without a restart.

    Persona/mood are NOT here — they live in PersonaManager (core/persona.py),
    which persists to config/personas.json.
    """
    paused: bool = False
    model_override: str | None = None
    mode_override: BotMode | None = None
    # Sleep mode
    sleeping: bool = False
    wake_at: float = 0.0   # unix timestamp; 0.0 = no auto-wake scheduled
    # Ollama thinking toggle. None = use YAML default (ollama.think).
    think_override: bool | None = None
    # Chat gating — session overrides
    quiet_hours_enabled_override: bool | None = None
    quiet_hours_start_override: str | None = None   # "HH:MM"
    quiet_hours_end_override: str | None = None     # "HH:MM"
    quiet_hours_timezone_override: str | None = None
    chat_allowed_roles_override: list[str] | None = None
    # Proactive reply chance override (None = use YAML)
    proactive_chance_override: float | None = None


# Defaults for every setting the bot reads. Used to repair older or
# partial config.yaml files: missing keys are added, existing values are
# never overwritten. Values mirror the shipped config/config.yaml (and
# the .get() fallbacks in the properties below, where they differ).
DEFAULTS: dict[str, Any] = {
    "guild_id": 0,
    "owner_id": 0,
    "log_channel_id": 0,
    "command_prefix": "",
    "respond_to_persona_name": False,
    "dynamic_mood": False,
    "mode": "chat_and_moderate",
    "max_autonomous_timeout_seconds": 600,
    "permissions": {"mod_roles": ["Moderator"]},
    "protected_roles": ["Admin", "Moderator", "Owner"],
    "ignored_channels": [],
    "nsfw_channels": [],
    "allowed_actions": ["reply", "delete", "warn", "timeout", "assign_role", "remove_role", "ignore"],
    "database": {
        "path": "data/bot.db",
        "chat_keep_last_turns": 50,
        "chat_context_turns": 5,
        "chat_summary_enabled": True,
        "chat_summary_keep_recent_turns": 12,
        "chat_summary_batch_turns": 24,
        "chat_summary_max_chars": 1400,
    },
    "llm": {"backend": "ollama"},
    "ollama": {
        "model": "qwen3.5:4b",
        "temperature": 0.85,
        "top_p": 0.95,
        "top_k": 64,
        "num_ctx": 4096,
        "num_thread": 6,
        "num_predict": 1024,
        "timeout_seconds": 90,
        "think": False,
    },
    "moderation": {
        "honeypot_enabled": False,
        "honeypot_channel_id": 0,
        "blocklist_enabled": False,
        "blocklist_file": "config/blocklist.json",
        "proactive_reply_cooldown_seconds": 300,
        "proactive_reply_chance": 0.02,
        "spam_threshold": 6,
        "spam_window_seconds": 10,
        "spam_strike_threshold": 3,
        "spam_timeout_seconds": 600,
        "mention_max": 4,
        "mention_window_seconds": 30,
        "mention_reset_seconds": 120,
        "mention_timeout_seconds": 300,
    },
    "move": {"max_batch": 25, "post_notice": True},
    "notify_user": {
        "enabled": True, "dm": True, "channel_notice": True, "notice_seconds": 20,
    },
    "expressions": {
        "enabled": True, "allow_reactions": True, "allow_stickers": True,
        "allow_attachments": True, "prompt_limit": 30, "max_reactions_per_message": 3,
    },
    "triggers": {"enabled": True, "max_per_message": 1},
    "vision": {"enabled": False, "max_bytes": 5 * 1024 * 1024},
    "chat": {
        "allowed_roles": [],
        "quiet_hours": {"enabled": False, "start": "23:00", "end": "07:00", "timezone": "UTC"},
    },
}


def ensure_defaults(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """Fill missing settings in *raw* from DEFAULTS, in place.

    Existing values are never overwritten. A section that is missing,
    None, or not a mapping is replaced by its defaults. An invalid
    `mode` is reset to the default. Returns (raw, added) where *added*
    lists dotted paths that were added or repaired.
    """
    import copy

    if not isinstance(raw, dict):
        raw = {}
    added: list[str] = []

    def _fill(section: dict[str, Any], defaults: dict[str, Any], prefix: str = "") -> None:
        for key, default in defaults.items():
            path = f"{prefix}{key}"
            if isinstance(default, dict):
                value = section.get(key)
                if not isinstance(value, dict):
                    section[key] = copy.deepcopy(default)
                    added.append(path)
                else:
                    _fill(value, default, f"{path}.")
            elif key not in section:
                section[key] = copy.deepcopy(default)
                added.append(path)

    _fill(raw, DEFAULTS)
    if raw.get("mode") not in VALID_MODES:
        raw["mode"] = DEFAULTS["mode"]
        if "mode" not in added:
            added.append("mode")
    return raw, added


# Hardware presets: Ollama tuning only. Selected by env
# CLAWY_PRESET or a `preset:` key in config.yaml; preset values win over
# the file for the keys they set, everything else (guild, personas,
# moderation, ...) is untouched. Presets never set llm.backend: with
# Strata selected, the preset's temperature/top_k feed Strata as the
# fallback and the model/context come from the strata app instead.
# Ollama models must be pulled first.
#
# cpu   — smallest possible working setup (Qwen3.5 2B, 2048 ctx, CPU-friendly)
# gpu8  — 8 GB VRAM (Qwen3.5 9B, 8192 ctx)
# gpu12 — 12 GB VRAM (Qwen3.6 27B q4_K_M, 16384 ctx; weights spill to RAM)
# gpu16 — 16+ GB VRAM (Qwen3.6 35B-A3B MoE, 3B active, 32768 ctx; spill to RAM)
# The 27B/35B-A3B weights exceed the card, so Ollama offloads the rest to
# system RAM — budget 16-32 GB RAM for gpu12/gpu16.
PRESETS: dict[str, dict[str, Any]] = {
    "cpu": {
        "ollama": {
            "model": "qwen3.5:2b", "temperature": 0.75, "top_p": 0.95,
            "top_k": 40, "num_ctx": 2048, "num_thread": 4,
            "num_predict": 1024, "timeout_seconds": 120, "think": False,
        },
    },
    "gpu8": {
        "ollama": {
            "model": "qwen3.5:9b", "temperature": 0.85, "top_p": 0.95,
            "top_k": 64, "num_ctx": 8192, "num_thread": 4,
            "num_predict": 256, "timeout_seconds": 60, "think": False,
        },
    },
    "gpu12": {
        "ollama": {
            "model": "qwen3.6:27b-q4_K_M", "temperature": 0.85, "top_p": 0.95,
            "top_k": 64, "num_ctx": 16384, "num_thread": 4,
            "num_predict": 320, "timeout_seconds": 90, "think": False,
        },
    },
    "gpu16": {
        "ollama": {
            "model": "qwen3.6:35b-a3b", "temperature": 0.9, "top_p": 0.95,
            "top_k": 64, "num_ctx": 32768, "num_thread": 4,
            "num_predict": 512, "timeout_seconds": 120, "think": False,
        },
    },
}


def apply_preset(raw: Any) -> str | None:
    """Apply the selected preset (env CLAWY_PRESET > raw['preset']) to
    *raw* in place. Returns the preset name, or None if none/invalid."""
    name = os.environ.get("CLAWY_PRESET") or (raw.get("preset") if isinstance(raw, dict) else None)
    name = str(name).strip().lower() if name else ""
    if name not in PRESETS:
        return None
    for section, values in PRESETS[name].items():
        if not isinstance(raw.get(section), dict):
            raw[section] = {}
        raw[section].update(values)
    raw["preset"] = name
    return name


@dataclass
class Config:
    raw: dict[str, Any] = field(default_factory=dict)
    state: RuntimeState = field(default_factory=RuntimeState)

    @classmethod
    def load(cls) -> "Config":
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        apply_preset(raw)
        raw, _ = ensure_defaults(raw)  # in-memory only; entrypoint persists
        return cls(raw=raw)

    def reload_yaml(self) -> None:
        """Re-read config.yaml from disk. Keeps runtime state untouched."""
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            self.raw = yaml.safe_load(f) or {}
        apply_preset(self.raw)
        self.raw, _ = ensure_defaults(self.raw)

    # ---- env ----
    @property
    def discord_token(self) -> str:
        tok = os.environ.get("DISCORD_TOKEN", "").strip()
        if not tok or tok.startswith("paste-"):
            raise RuntimeError("DISCORD_TOKEN is missing. Set it in .env")
        return tok

    @property
    def ollama_url(self) -> str:
        return os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")

    # ---- LLM backend (ollama | strata) ----
    # Strata is the OpenAI-compatible server on the TrueNAS host
    # (strata-truenas.yaml: port 30081, /v1). Ollama stays the default so
    # existing setups are untouched; set LLM_BACKEND=strata (env) or
    # llm.backend in config.yaml to switch. Both backends expose the same
    # health()/generate_text() interface via core/ollama_client.py.
    @property
    def backend(self) -> str:
        v = os.environ.get("LLM_BACKEND") or self.raw.get("llm", {}).get("backend") or "ollama"
        v = str(v).strip().lower()
        return v if v in ("ollama", "strata", "openai") else "ollama"

    @property
    def strata_url(self) -> str:
        url = (
            os.environ.get("STRATA_URL")
            or self.raw.get("llm", {}).get("strata_url")
            or "http://192.168.0.250:30081/v1"
        )
        url = str(url).rstrip("/")
        # Strata speaks OpenAI at /v1; accept a bare host:port too.
        if not url.endswith("/v1"):
            url += "/v1"
        return url

    @property
    def strata_api_key(self) -> str:
        return str(os.environ.get("STRATA_API_KEY") or self.raw.get("llm", {}).get("strata_api_key") or "").strip()

    @property
    def strata_ssl_verify(self) -> bool:
        """Verify the TLS cert of STRATA_URL. Default False: the
        strata.truenas.lan proxy uses a self-signed LAN CA that Python
        does not trust out of the box. Set STRATA_SSL_VERIFY=1 (or
        llm.ssl_verify: true) if the CA is installed."""
        v = os.environ.get("STRATA_SSL_VERIFY")
        if v is None:
            v = self.raw.get("llm", {}).get("ssl_verify")
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on")

    @property
    def strata_model(self) -> str:
        return str(
            os.environ.get("STRATA_MODEL")
            or self.raw.get("llm", {}).get("model")
            or "qwen4-35b-a3b-gsq-rco-iq3_xxs-abliterated"
        )

    # Per-request Strata variables (sent in _build_payload). The
    # container-side variables (FAMILY, MODEL, CONTEXT, PARALLEL, KV,
    # DRAFTING, VISION, API_KEY) are set on the strata app itself and
    # only show up here as the model id / key / context ceiling.
    @property
    def strata_reasoning_effort(self) -> str | None:
        """Explicit effort, or None to derive from the !think toggle:
        think off -> 'none' (no reasoning tokens), on -> 'low'."""
        v = os.environ.get("STRATA_REASONING_EFFORT") or self.raw.get("llm", {}).get("reasoning_effort")
        if v is None:
            return None
        v = str(v).strip().lower()
        return v if v in ("none", "off", "low", "medium", "high", "xhigh") else None

    @property
    def strata_top_k(self) -> int:
        v = os.environ.get("STRATA_TOP_K") or self.raw.get("llm", {}).get("top_k")
        return int(v) if v is not None else self.top_k

    @property
    def strata_temperature(self) -> float:
        v = os.environ.get("STRATA_TEMPERATURE") or self.raw.get("llm", {}).get("temperature")
        return float(v) if v is not None else self.temperature

    @property
    def strata_top_p(self) -> float:
        v = os.environ.get("STRATA_TOP_P") or self.raw.get("llm", {}).get("top_p")
        return float(v) if v is not None else self.top_p

    @property
    def strata_seed(self) -> int | None:
        v = os.environ.get("STRATA_SEED") or self.raw.get("llm", {}).get("seed")
        return int(v) if v is not None else None

    @property
    def llm_url(self) -> str:
        """Base URL of the active backend (for logs / !diag)."""
        return self.strata_url if self.backend != "ollama" else self.ollama_url

    @property
    def llm_timeout(self) -> int:
        """Timeout for LLM calls. Strata loads lazily on first request
        (observed ~20 s), so it gets a longer default than Ollama."""
        v = os.environ.get("LLM_TIMEOUT_SECONDS") or self.raw.get("llm", {}).get("timeout_seconds")
        if v is not None:
            return int(v)
        return 180 if self.backend != "ollama" else self.ollama_timeout

    # ---- discord basics ----
    @property
    def guild_id(self) -> int:
        return int(self.raw.get("guild_id", 0))

    @property
    def owner_id(self) -> int:
        return int(self.raw.get("owner_id", 0))

    @property
    def log_channel_id(self) -> int:
        return int(self.raw.get("log_channel_id", 0))

    @property
    def command_prefix(self) -> str:
        return self.raw.get("command_prefix", "!")

    @property
    def protected_roles(self) -> list[str]:
        return list(self.raw.get("protected_roles", []))

    @property
    def ignored_channels(self) -> list[str]:
        return list(self.raw.get("ignored_channels", []))

    @property
    def nsfw_channels(self) -> list[str]:
        """Channel names marked as NSFW/adult. Moderation is relaxed for adult content there."""
        return list(self.raw.get("nsfw_channels", []))

    @property
    def dynamic_mood(self) -> bool:
        """If True, the LLM can autonomously switch its mood based on conversation context."""
        return bool(self.raw.get("dynamic_mood", False))

    # ---- mode ----
    @property
    def mode(self) -> BotMode:
        if self.state.mode_override:
            return self.state.mode_override
        m = self.raw.get("mode", "chat_and_moderate")
        if m not in VALID_MODES:
            m = "chat_and_moderate"
        return m  # type: ignore[return-value]

    @property
    def chat_enabled(self) -> bool:
        return self.mode in ("chat_and_moderate", "chat_only")

    @property
    def moderation_enabled(self) -> bool:
        return self.mode in ("chat_and_moderate", "moderate_only")

    # ---- storage ----
    @property
    def db_path(self) -> str:
        return str(self.raw.get("database", {}).get("path", "data/bot.db"))

    @property
    def chat_keep_last_turns(self) -> int:
        return int(self.raw.get("database", {}).get("chat_keep_last_turns", 50))

    @property
    def chat_context_turns(self) -> int:
        return int(self.raw.get("database", {}).get("chat_context_turns", 8))

    @property
    def chat_summary_enabled(self) -> bool:
        return bool(self.raw.get("database", {}).get("chat_summary_enabled", True))

    @property
    def chat_summary_keep_recent_turns(self) -> int:
        return int(self.raw.get("database", {}).get("chat_summary_keep_recent_turns", 12))

    @property
    def chat_summary_batch_turns(self) -> int:
        return int(self.raw.get("database", {}).get("chat_summary_batch_turns", 24))

    @property
    def chat_summary_max_chars(self) -> int:
        return int(self.raw.get("database", {}).get("chat_summary_max_chars", 1400))

    # ---- ollama ----
    @property
    def model(self) -> str:
        if self.state.model_override:
            return self.state.model_override
        if self.backend != "ollama":
            return self.strata_model
        return self.raw.get("ollama", {}).get("model", "qwen2.5:3b")

    @property
    def temperature(self) -> float:
        return float(self.raw.get("ollama", {}).get("temperature", 0.3))

    @property
    def top_p(self) -> float:
        return float(self.raw.get("ollama", {}).get("top_p", 0.95))

    @property
    def top_k(self) -> int:
        return int(self.raw.get("ollama", {}).get("top_k", 40))

    @property
    def num_ctx(self) -> int:
        return int(self.raw.get("ollama", {}).get("num_ctx", 4096))

    @property
    def num_predict(self) -> int:
        """Max tokens to generate. -1 = unlimited (Ollama default is 128)."""
        return int(self.raw.get("ollama", {}).get("num_predict", 256))

    @property
    def ollama_timeout(self) -> int:
        return int(self.raw.get("ollama", {}).get("timeout_seconds", 30))

    @property
    def num_thread(self) -> int:
        """Threads Ollama uses for inference. Default 4 if not set."""
        return int(self.raw.get("ollama", {}).get("num_thread", 4))

    @property
    def think(self) -> bool:
        """
        Whether Ollama should run the model's reasoning trace before answering.
        Resolution: runtime !think override > YAML ollama.think > False.
        """
        if self.state.think_override is not None:
            return self.state.think_override
        return bool(self.raw.get("ollama", {}).get("think", False))

    # ---- chat gating ----

    @property
    def chat_allowed_roles(self) -> list[str]:
        """Role NAMES that are allowed to chat with Clawy.
        Empty list = everyone can chat (current default behavior).
        Session override via !chatroles takes precedence over YAML.
        """
        if self.state.chat_allowed_roles_override is not None:
            return list(self.state.chat_allowed_roles_override)
        return list(self.raw.get("chat", {}).get("allowed_roles", []))

    @property
    def quiet_hours_enabled(self) -> bool:
        if self.state.quiet_hours_enabled_override is not None:
            return self.state.quiet_hours_enabled_override
        return bool(self.raw.get("chat", {}).get("quiet_hours", {}).get("enabled", False))

    @property
    def quiet_hours_start(self) -> str:
        """24h HH:MM string (e.g. '23:00'). Session override > YAML > '23:00'."""
        if self.state.quiet_hours_start_override is not None:
            return self.state.quiet_hours_start_override
        return str(self.raw.get("chat", {}).get("quiet_hours", {}).get("start", "23:00"))

    @property
    def quiet_hours_end(self) -> str:
        if self.state.quiet_hours_end_override is not None:
            return self.state.quiet_hours_end_override
        return str(self.raw.get("chat", {}).get("quiet_hours", {}).get("end", "07:00"))

    @property
    def quiet_hours_timezone(self) -> str:
        """IANA timezone name (e.g. 'Europe/Berlin'). Default: UTC."""
        if self.state.quiet_hours_timezone_override is not None:
            return self.state.quiet_hours_timezone_override
        return str(self.raw.get("chat", {}).get("quiet_hours", {}).get("timezone", "UTC"))

    @property
    def proactive_reply_chance(self) -> float:
        """0.0 = off, 1.0 = reply to every message."""
        if self.state.proactive_chance_override is not None:
            return self.state.proactive_chance_override
        return float(self.raw.get("moderation", {}).get("proactive_reply_chance", 0.0))

    # ---- moderation ----
    @property
    def mod(self) -> dict[str, Any]:
        return self.raw.get("moderation", {})

    @property
    def allowed_actions(self) -> set[str]:
        return set(self.raw.get("allowed_actions", []))

    @property
    def max_autonomous_timeout_seconds(self) -> int:
        return int(self.raw.get("max_autonomous_timeout_seconds", 600))

    @property
    def respond_to_persona_name(self) -> bool:
        """
        If True, the bot replies when addressed by the ACTIVE PERSONA's name
        (e.g. 'Seraphael hello' triggers a response when seraphael is active).
        If False (default), only the bot's Discord display name triggers replies,
        avoiding confusion when personas change.
        """
        return bool(self.raw.get("respond_to_persona_name", False))

    # ---- move ----
    @property
    def move_max_batch(self) -> int:
        return int(self.raw.get("move", {}).get("max_batch", 25))

    @property
    def move_post_notice(self) -> bool:
        return bool(self.raw.get("move", {}).get("post_notice", True))

    # ---- notify_user (DM + channel notice on delete/move/purge) ----
    @property
    def notify_user_enabled(self) -> bool:
        """Master switch for user notifications on delete/move/purge.
        When False, both DM and channel notice are suppressed everywhere."""
        return bool(self.raw.get("notify_user", {}).get("enabled", True))

    @property
    def notify_user_dm(self) -> bool:
        """Whether to DM the affected user. Best-effort — silent if DMs disabled.
        Has no effect when notify_user.enabled is False."""
        return bool(self.raw.get("notify_user", {}).get("dm", True))

    @property
    def notify_user_channel_notice(self) -> bool:
        """Whether to post the auto-deleting channel notice.
        Has no effect when notify_user.enabled is False."""
        return bool(self.raw.get("notify_user", {}).get("channel_notice", True))

    @property
    def notify_user_notice_seconds(self) -> int:
        """How long the channel notice stays visible before auto-deleting.
        Clamped to [3, 300]."""
        v = int(self.raw.get("notify_user", {}).get("notice_seconds", 20))
        return max(3, min(v, 300))

    # ---- expressions (reactions / stickers / media pool) ----
    @property
    def expressions_enabled(self) -> bool:
        """Master switch for emoji reactions, stickers, and media attachments.
        When False, none of the expressions.* features fire and the prompt
        injection that advertises them to the LLM is skipped."""
        return bool(self.raw.get("expressions", {}).get("enabled", True))

    @property
    def expressions_allow_reactions(self) -> bool:
        return bool(self.raw.get("expressions", {}).get("allow_reactions", True))

    @property
    def expressions_allow_stickers(self) -> bool:
        return bool(self.raw.get("expressions", {}).get("allow_stickers", True))

    @property
    def expressions_allow_attachments(self) -> bool:
        return bool(self.raw.get("expressions", {}).get("allow_attachments", True))

    @property
    def expressions_prompt_limit(self) -> int:
        """How many of each category (emoji / stickers / media) to advertise
        in the system prompt per turn. Higher = more variety but more tokens
        spent. Random sampling so the LLM sees different items over time.
        Clamped to [3, 100]."""
        v = int(self.raw.get("expressions", {}).get("prompt_limit", 30))
        return max(3, min(v, 100))

    @property
    def expressions_max_reactions(self) -> int:
        """Hard cap on how many reactions Clawy may add per message.
        Discord's hard limit is 20, but anything above ~3 is visual spam.
        Clamped to [1, 20]."""
        v = int(self.raw.get("expressions", {}).get("max_reactions_per_message", 3))
        return max(1, min(v, 20))

    # ---- triggers (deterministic media-on-keyword) ----
    @property
    def triggers_enabled(self) -> bool:
        """Master switch for keyword/regex triggers that auto-post media.
        When False, the triggers manager is loaded but never consulted by
        the moderation pipeline."""
        return bool(self.raw.get("triggers", {}).get("enabled", True))

    @property
    def triggers_max_per_message(self) -> int:
        """Maximum number of triggers that may fire on a single user message.
        Default and recommended value is 1 — more than one media post in
        response to a single message looks like spam. Clamped to [1, 5]."""
        v = int(self.raw.get("triggers", {}).get("max_per_message", 1))
        return max(1, min(v, 5))


# Module-level singleton
CFG = Config.load()


def _repair_cli() -> None:
    """`python3 -m core.config --repair`: add missing defaults to the
    on-disk config.yaml (used by docker-entrypoint.sh at startup).
    Writes only when something was added, so an up-to-date file keeps
    its comments."""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except Exception as e:
        print(f"[clawy] --repair: could not read {CONFIG_PATH} ({e})")
        return
    raw, added = ensure_defaults(raw)
    if not added:
        print("[clawy] config.yaml: all defaults present")
        return
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, sort_keys=False, default_flow_style=False)
    except Exception as e:
        print(f"[clawy] --repair: config.yaml not writable ({e}) — defaults kept in memory only")
        return
    print(f"[clawy] config.yaml repaired, added: {', '.join(added)}")


def _preset_cli(name: str) -> None:
    """`python3 -m core.config --preset NAME`: write the preset's
    ollama.*/llm.* tuning into config.yaml (entrypoint startup step).
    Other sections are untouched."""
    if name not in PRESETS:
        print(f"[clawy] --preset: unknown preset {name!r} (choices: {', '.join(PRESETS)})")
        return
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except Exception as e:
        print(f"[clawy] --preset: could not read {CONFIG_PATH} ({e})")
        return
    before = yaml.safe_dump(raw, sort_keys=False)
    raw["preset"] = name
    for section, values in PRESETS[name].items():
        if not isinstance(raw.get(section), dict):
            raw[section] = {}
        raw[section].update(values)
    if yaml.safe_dump(raw, sort_keys=False) == before:
        print(f"[clawy] preset {name!r} already applied")
        return
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, sort_keys=False, default_flow_style=False)
    except Exception as e:
        print(f"[clawy] --preset: config.yaml not writable ({e})")
        return
    print(f"[clawy] preset {name!r} applied (ollama/llm tuning)")


if __name__ == "__main__":
    _argv = __import__("sys").argv
    if "--repair" in _argv:
        _repair_cli()
    elif "--preset" in _argv:
        _preset_cli(_argv[_argv.index("--preset") + 1] if _argv.index("--preset") + 1 < len(_argv) else "")
