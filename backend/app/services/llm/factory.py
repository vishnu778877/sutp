from sqlalchemy import select
from sqlalchemy.orm import Session
from ...models import LLMConfiguration
from ...security import decrypt
from .fallback import FallbackLLM
from .providers import LLMClient, LLMError


class NoLLMConfigured(LLMError):
    pass


def _client(cfg: LLMConfiguration) -> LLMClient:
    return LLMClient(cfg.provider, cfg.model, decrypt(cfg.api_key_enc), cfg.base_url)


def active_llm(db: Session, org_id) -> tuple[LLMClient | FallbackLLM, LLMConfiguration]:
    """The organization's AI client. When a backup provider is set, the returned client transparently falls back to it."""
    cfg = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id, LLMConfiguration.is_active.is_(True)))
    if cfg is None:
        raise NoLLMConfigured("No AI provider is configured. Add an API key under Settings > AI Providers.")
    backup = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id, LLMConfiguration.is_fallback.is_(True),
                                                      LLMConfiguration.id != cfg.id))
    if backup is None:
        return _client(cfg), cfg
    return FallbackLLM(_client(cfg), cfg, _client(backup), backup), cfg
