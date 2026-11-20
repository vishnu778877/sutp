from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    environment: str = "development"
    database_url: str = "postgresql+psycopg://automate:automate@localhost:55433/automate"
    # 32-byte urlsafe base64 Fernet key. Required in production.
    master_key: str = ""
    jwt_secret: str = "dev-only-change-me"
    jwt_ttl_minutes: int = 60 * 12
    allow_signup: bool = True

    frontend_url: str = "http://localhost:3000"
    public_api_url: str = "http://localhost:8000"

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:3000/api/gmail/oauth/callback"
    gmail_pubsub_topic: str = ""  # projects/<p>/topics/<t>
    pubsub_push_audience: str = ""
    pubsub_push_service_account: str = ""

    storage_backend: str = "local"  # local | s3
    storage_local_dir: str = "./data/attachments"
    s3_bucket: str = ""
    s3_prefix: str = "attachments/"

    # mock integrations must never be on in production
    allow_mock_integrations: bool = False

    worker_poll_seconds: float = 2.0
    max_attachment_bytes: int = 25 * 1024 * 1024
    rate_limit_per_minute: int = 240

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
