from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.utils import load_json, save_json_atomic

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent

if load_dotenv is not None:
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on", "כן"}


def _env_int(name: str, default: int) -> int:
    val = os.getenv(name)
    if val is None:
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


class AppSettings(BaseModel):
    ai_provider: str = Field(default_factory=lambda: os.getenv("AI_PROVIDER", "gemini").strip() or "gemini")

    gemini_api_key: str = Field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = Field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
    )

    groq_api_key: str = Field(default_factory=lambda: os.getenv("GROQ_API_KEY", "").strip())
    groq_model: str = Field(
        default_factory=lambda: os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
        or "llama-3.3-70b-versatile"
    )

    openrouter_api_key: str = Field(default_factory=lambda: os.getenv("OPENROUTER_API_KEY", "").strip())
    openrouter_model: str = Field(
        default_factory=lambda: os.getenv("OPENROUTER_MODEL", "google/gemma-3-27b-it:free").strip()
        or "google/gemma-3-27b-it:free"
    )

    ollama_base_url: str = Field(
        default_factory=lambda: os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1").strip()
        or "http://localhost:11434/v1"
    )
    ollama_model: str = Field(
        default_factory=lambda: os.getenv("OLLAMA_MODEL", "qwen2.5:14b").strip() or "qwen2.5:14b"
    )

    openai_compat_base_url: str = Field(default_factory=lambda: os.getenv("OPENAI_COMPAT_BASE_URL", "").strip())
    openai_compat_api_key: str = Field(default_factory=lambda: os.getenv("OPENAI_COMPAT_API_KEY", "").strip())
    openai_compat_model: str = Field(default_factory=lambda: os.getenv("OPENAI_COMPAT_MODEL", "").strip())

    transcription_engine: str = Field(
        default_factory=lambda: os.getenv("TRANSCRIPTION_ENGINE", "local_whisper").strip() or "local_whisper"
    )
    whisper_model: str = Field(
        default_factory=lambda: os.getenv("WHISPER_MODEL", "ivrit-ai/whisper-large-v3-turbo-ct2").strip()
        or "ivrit-ai/whisper-large-v3-turbo-ct2"
    )
    whisper_language: str = Field(
        default_factory=lambda: os.getenv("WHISPER_LANGUAGE", "he").strip() or "he"
    )

    rpm_delay_seconds: int = Field(default_factory=lambda: max(0, _env_int("RPM_DELAY_SECONDS", 15)))
    prefer_zoom_captions: bool = Field(default_factory=lambda: _env_bool("PREFER_ZOOM_CAPTIONS", True))
    trim_silence: bool = Field(default_factory=lambda: _env_bool("TRIM_SILENCE", True))

    zoom_cookies_browser: str = Field(default_factory=lambda: os.getenv("ZOOM_COOKIES_BROWSER", "").strip())
    zoom_cookies_file: str = Field(default_factory=lambda: os.getenv("ZOOM_COOKIES_FILE", "").strip())


SECRET_FIELDS = {
    "gemini_api_key",
    "groq_api_key",
    "openrouter_api_key",
    "openai_compat_api_key",
}


class SettingsManager:
    """Manages env defaults + persisted runtime settings under <workspace>/_config/settings.json."""

    def __init__(self, workspace_dir: Path | None = None) -> None:
        env_ws = os.getenv("WORKSPACE_DIR", "workspace").strip() or "workspace"
        if workspace_dir is not None:
            self.workspace_dir = Path(workspace_dir)
        else:
            p = Path(env_ws)
            self.workspace_dir = p if p.is_absolute() else (PROJECT_ROOT / p)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

    @property
    def config_dir(self) -> Path:
        d = self.workspace_dir / "_config"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def settings_path(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def cookies_upload_path(self) -> Path:
        return self.config_dir / "cookies.txt"

    def set_workspace_dir(self, workspace_dir: Path) -> None:
        self.workspace_dir = Path(workspace_dir)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

    def get_settings(self) -> AppSettings:
        base = AppSettings().model_dump()
        saved = load_json(self.settings_path, default={})
        if isinstance(saved, dict):
            for k, v in saved.items():
                if k in base and v is not None:
                    # Keep env API keys if saved override is empty
                    if k in SECRET_FIELDS and v == "":
                        continue
                    base[k] = v
        # Normalize bounds
        base["rpm_delay_seconds"] = max(0, min(600, int(base.get("rpm_delay_seconds", 15))))
        return AppSettings.model_validate(base)

    def get_public_settings(self) -> dict[str, Any]:
        s = self.get_settings()
        cookies_file_exists = bool(s.zoom_cookies_file and Path(s.zoom_cookies_file).exists()) or (
            self.cookies_upload_path.exists()
        )
        return {
            "ai_provider": s.ai_provider,
            "gemini_model": s.gemini_model,
            "has_gemini_key": bool(s.gemini_api_key),
            "groq_model": s.groq_model,
            "has_groq_key": bool(s.groq_api_key),
            "openrouter_model": s.openrouter_model,
            "has_openrouter_key": bool(s.openrouter_api_key),
            "ollama_base_url": s.ollama_base_url,
            "ollama_model": s.ollama_model,
            "openai_compat_base_url": s.openai_compat_base_url,
            "openai_compat_model": s.openai_compat_model,
            "has_openai_compat_key": bool(s.openai_compat_api_key),
            "transcription_engine": s.transcription_engine,
            "whisper_model": s.whisper_model,
            "whisper_language": s.whisper_language,
            "rpm_delay_seconds": s.rpm_delay_seconds,
            "prefer_zoom_captions": s.prefer_zoom_captions,
            "trim_silence": s.trim_silence,
            "zoom_cookies_browser": s.zoom_cookies_browser,
            "zoom_cookies_file": s.zoom_cookies_file,
            "has_cookies_file": cookies_file_exists,
            "active_model": self.get_active_model_label(s),
        }

    @staticmethod
    def get_active_model_label(s: AppSettings) -> str:
        p = s.ai_provider
        if p == "gemini":
            return s.gemini_model
        if p == "groq":
            return s.groq_model
        if p == "openrouter":
            return s.openrouter_model
        if p == "ollama":
            return s.ollama_model
        if p == "openai_compat":
            return s.openai_compat_model or "custom"
        if p == "manual":
            return "Zero-API Manual"
        return p

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.get_settings().model_dump()
        for key, value in patch.items():
            if key.startswith("clear_") and value is True:
                target = key.removeprefix("clear_")
                if target in SECRET_FIELDS:
                    current[target] = ""
                continue
            if key not in current or value is None:
                continue
            if key in SECRET_FIELDS:
                if isinstance(value, str) and value.strip():
                    current[key] = value.strip()
                continue
            current[key] = value

        validated = AppSettings.model_validate(current)
        data_to_save = validated.model_dump()
        save_json_atomic(self.settings_path, data_to_save)
        return self.get_public_settings()


settings_manager = SettingsManager()
