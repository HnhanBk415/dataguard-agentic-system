"""Typed application settings loaded from environment variables and settings.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_repo_root() -> Path:
    # backend/src/dataguard/core/settings.py -> repo root is 5 levels up
    return Path(__file__).resolve().parents[4]


class AppSettings(BaseSettings):
    """Runtime settings for DataGuard backend (no hardcoded secrets)."""

    model_config = SettingsConfigDict(
        env_prefix="DATAGUARD_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "local"
    repo_root: Path = Field(default_factory=_default_repo_root)
    db_path: Path = Path("var/dataguard.sqlite")
    config_dir: Path = Path("backend/configs")
    datasets_dir: Path = Path("datasets")

    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ]
    )
    timezone: str = "Asia/Ho_Chi_Minh"

    session_secret: str = "change-me-local-demo-secret"
    llm_provider: str = "anthropic"
    llm_model: str = "claude-sonnet-4-20250514"
    llm_timeout_seconds: int = 30
    repair_max_iterations: int = 3
    repair_max_candidates_per_group: int = 20
    repair_z3_timeout_ms: int = 2000
    policy_z3_timeout_ms: int = 2000

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("cors_origins must be a comma-separated string or list of origins")

    def resolve_path(self, path: Path) -> Path:
        return path if path.is_absolute() else (self.repo_root / path).resolve()

    @property
    def resolved_db_path(self) -> Path:
        return self.resolve_path(self.db_path)

    @property
    def resolved_config_dir(self) -> Path:
        return self.resolve_path(self.config_dir)

    @property
    def resolved_datasets_dir(self) -> Path:
        return self.resolve_path(self.datasets_dir)

    def load_yaml_config(self, filename: str) -> dict[str, Any]:
        target = self.resolved_config_dir / filename
        if not target.exists():
            return {}
        with target.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
        return data if isinstance(data, dict) else {}


def load_settings(**overrides: Any) -> AppSettings:
    """Create typed AppSettings with optional yaml defaults and explicit overrides."""
    base = AppSettings(**overrides)
    yaml_cfg = base.load_yaml_config("settings.yaml")
    if not yaml_cfg:
        return base

    merged: dict[str, Any] = {}
    app_cfg = yaml_cfg.get("app", {})
    llm_cfg = yaml_cfg.get("llm", {})
    repair_cfg = yaml_cfg.get("repair", {})
    policy_cfg = yaml_cfg.get("policy", {})

    if "timezone" in app_cfg and "timezone" not in overrides:
        merged["timezone"] = app_cfg["timezone"]
    if "cors_origins" in app_cfg and "cors_origins" not in base.model_fields_set:
        merged["cors_origins"] = app_cfg["cors_origins"]
    if "provider" in llm_cfg and "llm_provider" not in base.model_fields_set:
        merged["llm_provider"] = llm_cfg["provider"]
    if "model" in llm_cfg and "llm_model" not in base.model_fields_set:
        merged["llm_model"] = llm_cfg["model"]
    if "timeout_seconds" in llm_cfg and "llm_timeout_seconds" not in overrides:
        merged["llm_timeout_seconds"] = llm_cfg["timeout_seconds"]
    if "max_iterations" in repair_cfg and "repair_max_iterations" not in overrides:
        merged["repair_max_iterations"] = repair_cfg["max_iterations"]
    if (
        "max_candidates_per_group" in repair_cfg
        and "repair_max_candidates_per_group" not in overrides
    ):
        merged["repair_max_candidates_per_group"] = repair_cfg["max_candidates_per_group"]
    if "z3_timeout_ms" in repair_cfg and "repair_z3_timeout_ms" not in overrides:
        merged["repair_z3_timeout_ms"] = repair_cfg["z3_timeout_ms"]
    if "z3_timeout_ms" in policy_cfg and "policy_z3_timeout_ms" not in overrides:
        merged["policy_z3_timeout_ms"] = policy_cfg["z3_timeout_ms"]

    merged.update(overrides)
    return AppSettings(**merged)
