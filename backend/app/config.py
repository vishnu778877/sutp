from functools import lru_cache
from zoneinfo import ZoneInfo
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    environment: str = "development"
    # "Today" and the year of dates written without one (e.g. "pickup 3/5") are decided in this timezone, not UTC, so an
    # email read at 8pm Eastern is not already "tomorrow". Any IANA name, e.g. America/Chicago, America/Los_Angeles.
    business_timezone: str = "America/New_York"
    database_url: str = "postgresql+psycopg://automate:automate@localhost:55433/automate"
    # 32-byte urlsafe base64 Fernet key. Required in production.
    master_key: str = ""
    jwt_secret: str = "dev-only-change-me"
    # sign-in lasts until the user signs out: the browser renews its token while the app is used (POST /auth/refresh), so
    # only a session unused for this long (180 days) ends by itself
    jwt_ttl_minutes: int = 60 * 24 * 180
    allow_signup: bool = True
    # Password sign-up has no email verification, so someone could register another person's address first and later capture
    # that person's "Continue with Google" login. Set false to keep only the first (bootstrap) account and admin-created users
    # on passwords, and let everyone else use Google (which proves email ownership).
    allow_password_signup: bool = True
    # Comma-separated email domains allowed to create a NEW account (empty = any). Use it so only your company's addresses can
    # sign up, since new organizations inherit the server's shared Truckstop / AI settings.
    allowed_email_domains: str = ""

    frontend_url: str = "http://localhost:3000"
    public_api_url: str = "http://localhost:8000"

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:3000/api/gmail/oauth/callback"
    gmail_pubsub_topic: str = ""  # projects/<p>/topics/<t>
    pubsub_push_audience: str = ""
    pubsub_push_service_account: str = ""

    # Server-wide defaults. Copied into any organization that has no AI provider / Truckstop settings of its own
    # (see services/env_defaults.py). Anything saved in the UI takes precedence and is never overwritten.
    llm_provider: str = ""  # openai | anthropic | gemini | openai_compatible
    llm_model: str = ""
    llm_api_key: str = ""
    llm_base_url: str = ""
    # optional backup, used automatically when the main provider fails (rate limit, outage, bad key ...)
    llm_fallback_provider: str = ""
    llm_fallback_model: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_base_url: str = ""  # e.g. https://api.groq.com/openai/v1 for provider openai_compatible
    truckstop_environment: str = "integration"  # integration (staging) | production
    truckstop_client_id: str = ""
    truckstop_client_secret: str = ""
    truckstop_username: str = ""
    truckstop_password: str = ""
    truckstop_post_as_user_id: str = ""
    truckstop_default_commodity_id: int | None = None  # used when an email names no commodity / one with no Truckstop match

    @field_validator("truckstop_default_commodity_id", mode="before")
    @classmethod
    def _blank_is_unset(cls, v):
        return None if isinstance(v, str) and not v.strip() else v  # "TRUCKSTOP_DEFAULT_COMMODITY_ID=" must not crash startup
    truckstop_load_action_id: str = ""  # from Truckstop's credentials email; blank keeps the built-in default
    truckstop_load_action_option: str = ""

    storage_backend: str = "local"  # local | s3
    storage_local_dir: str = "./data/attachments"
    s3_bucket: str = ""
    s3_prefix: str = "attachments/"

    # mock integrations must never be on in production
    allow_mock_integrations: bool = False

    worker_poll_seconds: float = 2.0
    worker_threads: int = 3  # parallel job threads per worker process
    # How quickly new mail is noticed without Pub/Sub push: each mailbox is checked every GMAIL_POLL_SECONDS (unless the
    # organization picked its own interval in Email Integration; minimum 5), and the scheduler looks for due work every
    # SCHEDULER_TICK_SECONDS. Worst-case detection delay is roughly the sum of the two.
    gmail_poll_seconds: int = 10
    scheduler_tick_seconds: float = 2.0
    max_attachment_bytes: int = 25 * 1024 * 1024
    rate_limit_per_minute: int = 240

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""


    @model_validator(mode="after")
    def _guards(self):
        if self.environment == "production":
            weak = self.jwt_secret in ("dev-only-change-me", "") or self.jwt_secret.startswith("change-me") or len(self.jwt_secret) < 32
            if weak:
                raise ValueError("JWT_SECRET must be a random value of at least 32 characters when ENVIRONMENT=production")
        try:
            ZoneInfo(self.business_timezone)
        except Exception:
            raise ValueError(f"BUSINESS_TIMEZONE '{self.business_timezone}' is not a valid IANA timezone (e.g. America/New_York)")
        return self


def email_domain_allowed(email: str) -> bool:
    allowed = {d.strip().lower().lstrip("@") for d in get_settings().allowed_email_domains.split(",") if d.strip()}
    return not allowed or email.rsplit("@", 1)[-1].lower() in allowed


@lru_cache
def get_settings() -> Settings:
    return Settings()
