"""Application configuration loaded from .env via pydantic-settings."""

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Tests set ENV_FILE="" so they can never load real credentials.
ENV_FILE = os.environ.get("ENV_FILE", str(PROJECT_ROOT / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE or None,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # "development" or anything else. Only development may run without API_TOKENS.
    app_env: str = "development"
    # Who may call the API: "alice:<token>,bob:<token>", tokens of 32+ characters.
    api_tokens: str = ""

    # PostgreSQL / Pool
    database_url: str
    db_min_pool_size: int = Field(default=2, ge=1)
    db_max_pool_size: int = Field(default=20, ge=1)
    db_statement_timeout_ms: int = Field(default=5000, ge=500)
    db_pool_timeout_seconds: float = Field(default=10.0, gt=0)
    db_checkpoint_schema: str = "langgraph"
    checkpoint_min_pool_size: int = Field(default=1, ge=1)
    checkpoint_max_pool_size: int = Field(default=10, ge=1)

    # LLM settings
    google_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_temperature: float = 0.2
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_max_concurrency: int = Field(default=20, ge=1)

    # API request guardrails
    chat_max_message_chars: int = Field(default=4000, ge=1)
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    http_max_connections: int = Field(default=100, ge=1)
    http_max_keepalive_connections: int = Field(default=20, ge=0)

    # Web Search & Scrape
    tavily_api_key: str = ""
    serper_api_key: str = ""
    firecrawl_api_key: str = ""

    # Enrichment / Scraping (RocketReach / Hunter / Apollo)
    rocketreach_api_key: str = ""
    hunter_api_key: str = ""
    apollo_api_key: str = ""
    http_timeout_seconds: float = 15.0

    # Google OAuth (Gmail drafts + Sheets consent flow)
    google_client_id: str = ""
    google_client_secret: str = ""
    google_oauth_redirect_uri: str = "http://localhost:8000/auth/google/callback"
    google_oauth_scopes: str = (
        "https://www.googleapis.com/auth/gmail.compose "
        "https://www.googleapis.com/auth/spreadsheets "
        "https://www.googleapis.com/auth/userinfo.email"
    )
    google_oauth_success_redirect: str = ""
    google_oauth_state_ttl_seconds: int = Field(default=600, ge=60, le=3600)

    # Email Drafting (Gmail API; tokens come from the OAuth consent flow)
    gmail_sender_email: str = ""

    # Google Sheets
    google_sheets_default_id: str = ""

    # Behavior toggles & TTL
    enable_hitl_approval: bool = True
    contact_ttl_days: int = Field(default=30, ge=1)
    default_discover_target_count: int = Field(default=10, ge=1, le=50)

    # Document / Resume attachments
    uploads_dir: str = "uploads"
    max_attachment_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    max_bulk_drafts: int = Field(default=10, ge=1, le=25)


settings = Settings()
