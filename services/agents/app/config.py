from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Agent service settings. Values come from the environment; see .env.example."""

    model_config = SettingsConfigDict(env_prefix="AGENTS_", extra="ignore")

    env: str = "development"
    service_token: str = "dev-only-change-me"  # noqa: S105 - placeholder, overridden in every real env
    ollama_url: str = "http://localhost:11434"
    local_model: str = "llama3.1:8b"  # TS-E0-06 / ADR-0004 addendum
    embedding_model: str = "nomic-embed-text"
    # TalentScout MongoDB as the app user (TS-E1-06); audit events go to the audit database.
    mongodb_uri: str = ""
    audit_db: str = "talentscout_audit"
    app_db: str = "talentscout"
    # Run checkpoints (TS-E3-06): a SQLite file on the agents volume, so paused runs survive restarts.
    checkpoint_db: str = "/data/checkpoints/runs.sqlite"
    # TS-E4-02: agents use tools only through the MCP tool server (same service token).
    mcp_url: str = "http://mcp-tools:8100/mcp"


@lru_cache
def get_settings() -> Settings:
    return Settings()
