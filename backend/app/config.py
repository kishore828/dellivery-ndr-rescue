"""Application configuration via environment variables."""
from __future__ import annotations

import os
import secrets

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Environment: development | production
    environment: str = "development"

    # Database
    database_url: str = "sqlite:///./ndr_rescue.db"

    # TMS sandbox
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""  # empty -> auto-provision a sandbox tenant
    tms_tenant_name: str = "ndr-rescue-pilot"

    # Security
    app_secret: str = ""
    admin_password: str = ""
    admin_user: str = "admin"
    session_ttl_min: int = 720

    # Judge evaluation endpoints
    eval_enabled: bool = False

    # LLM
    llm_provider: str = "none"  # none | groq | gemini | openai_compat | zai
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""

    # Ops tuning
    reminder_after_min: int = 60
    escalate_after_min: int = 120
    poll_interval_sec: int = 45
    poll_page_size: int = 50
    rate_limit_rpm: int = 30

    # Cost model
    rto_cost_inr: float = 175.0
    msg_cost_inr: float = 0.20
    usd_inr: float = 88.0

    # Misc
    public_base_url: str = ""  # e.g. https://site.example; used to register webhook
    log_mask_pii: bool = True


def normalize_database_url(url: str) -> str:
    """Normalize PostgreSQL URLs to the installed psycopg (v3) SQLAlchemy driver
    without altering credentials, host, path, SSL params, or query params."""
    u = (url or "").strip()
    if u.startswith("postgres://"):
        return "postgresql+psycopg://" + u[len("postgres://"):]
    if u.startswith("postgresql://"):
        return "postgresql+psycopg://" + u[len("postgresql://"):]
    if u.startswith("postgresql+psycopg2://"):
        return "postgresql+psycopg://" + u[len("postgresql+psycopg2://"):]
    return u


def load_settings() -> Settings:
    s = Settings()
    s.database_url = normalize_database_url(s.database_url)
    is_prod = s.environment.lower().strip() == "production"
    if not s.app_secret or (is_prod and s.app_secret == "change-me-to-a-long-random-string"):
        if is_prod:
            raise RuntimeError("APP_SECRET must be set to a strong secret in production")
        s.app_secret = secrets.token_hex(32)
    if not s.admin_password or s.admin_password == "demo-admin":
        if is_prod:
            raise RuntimeError("ADMIN_PASSWORD must be set to a strong password in production")
        if not s.admin_password:
            s.admin_password = secrets.token_urlsafe(18)
    return s


settings = load_settings()
