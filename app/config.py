"""Configuration management for DiscVault."""

from __future__ import annotations

import json
import os
from pathlib import Path
from pydantic import BaseModel, Field


class Settings(BaseModel):
    device: str = Field(default_factory=lambda: os.getenv("DISCVAULT_DEVICE", "/dev/sr0"))
    media_dir: str = Field(default_factory=lambda: os.getenv("DISCVAULT_MEDIA_DIR", "/media"))
    staging_dir: str = Field(default_factory=lambda: os.getenv("DISCVAULT_STAGING_DIR", "/staging"))
    config_dir: str = Field(default_factory=lambda: os.getenv("DISCVAULT_CONFIG_DIR", "/config"))

    auto_rip: bool = True
    eject_after_rip: bool = True
    delete_staging_after_encode: bool = True

    dvd_format: str = "mkv"  # mkv (best for Jellyfin subtitles) | mp4
    handbrake_preset: str = "auto"
    handbrake_quality_rf: int = 20
    dvd_min_title_seconds: int = 600

    cd_format: str = "flac"  # flac | mp3

    tmdb_api_key: str = ""
    discord_webhook_url: str = ""
    cloud_sync_enabled: bool = False
    rclone_remote: str = ""


def settings_path(config_dir: str | None = None) -> Path:
    base = Path(config_dir or os.getenv("DISCVAULT_CONFIG_DIR", "/config"))
    return base / "settings.json"


def load_settings(config_dir: str | None = None) -> Settings:
    path = settings_path(config_dir)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return Settings(**data)
        except Exception:
            pass
    return Settings()


def save_settings(settings: Settings) -> Settings:
    path = settings_path(settings.config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    return settings
