from sqlalchemy import select
from sqlalchemy.orm import Session
from ...models import LLMConfiguration
from ...security import decrypt
from .providers import LLMClient, LLMError


class NoLLMConfigured(LLMError):
    pass


def active_llm(db: Session, org_id) -> tuple[LLMClient, LLMConfiguration]:
    cfg = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id, LLMConfiguration.is_active.is_(True)))
    if cfg is None:
        raise NoLLMConfigured("No AI provider is configured. Add an API key under Settings > AI Providers.")
    return LLMClient(cfg.provider, cfg.model, decrypt(cfg.api_key_enc), cfg.base_url), cfg
