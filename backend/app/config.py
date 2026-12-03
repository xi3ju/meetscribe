"""MeetScribe settings — all configuration via environment variables."""
import os
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "MeetScribe"
    environment: str = "development"
    secret_key: str = "dev-only-change-me-in-production-use-a-long-random-secret"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    database_url: str = "sqlite:///./meetscribe.db"
    redis_url: str = "redis://localhost:6379/0"
    storage_root: str = "./storage"
    max_upload_mb: int = 100
    transcription_provider: str = "local"  # local | none
    summary_provider: str = "local"  # local | ollama
    cloud_ai_enabled: bool = False
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    cors_origins: str = "http://localhost:3000"
    rate_limit_login: str = "30/minute"
    rate_limit_upload: str = "60/minute"
    rate_limit_process: str = "30/minute"
    rate_limit_chat: str = "60/minute"
    # TRACEN resilience tunables (see app/resilience.py + docs/RESILIENCE.md).
    cache_ttl_seconds: int = 300  # cached transcripts/summaries expire after 5 min
    cache_max_entries: int = 1000
    idempotency_ttl_hours: int = 24
    job_max_attempts: int = 3  # processing attempts before the dead-letter queue
    job_retry_base_seconds: float = 10.0
    ollama_timeout_seconds: float = 60.0
    ollama_connect_timeout_seconds: float = 5.0
    ollama_max_retries: int = 3
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_reset_seconds: float = 60.0

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
