from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.orm import Session
from ...models import LLMConfiguration
from ...security import decrypt
from .fallback import FallbackLLM
from .providers import LLMClient, LLMError


class NoLLMConfigured(LLMError):
    pass


def _client(cfg: LLMConfiguration) -> LLMClient:
    c = LLMClient(cfg.provider, cfg.model, decrypt(cfg.api_key_enc), cfg.base_url)
    c.org_id = cfg.org_id
    return c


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


def classifier_llm(llm, cfg, model: str | None):
    """Classifying every incoming email is the bulk of the AI calls, so it may use a cheaper model of the same provider and
    key (rule classification_model, e.g. a Flash-Lite). The organization's normal AI steps in if that model fails."""
    model = (model or "").strip()
    if not model or cfg is None or model == cfg.model:
        return llm
    lite_cfg = SimpleNamespace(id=f"{cfg.id}:{model}", provider=cfg.provider, model=model)
    lite = LLMClient(cfg.provider, model, decrypt(cfg.api_key_enc), cfg.base_url)
    lite.org_id = getattr(cfg, "org_id", None)
    return FallbackLLM(lite, lite_cfg, llm, cfg)


def reviewer_llm(db: Session, org_id) -> tuple[LLMClient | FallbackLLM, LLMConfiguration]:
    """The AI for the second-opinion review agent: preferably a DIFFERENT model from the one that extracted the data (the
    backup provider), so the check is independent; the main provider steps in if the backup is unavailable."""
    cfg = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id, LLMConfiguration.is_active.is_(True)))
    backup = db.scalar(select(LLMConfiguration).where(LLMConfiguration.org_id == org_id, LLMConfiguration.is_fallback.is_(True),
                                                      LLMConfiguration.id != (cfg.id if cfg else None)))
    if cfg is None and backup is None:
        raise NoLLMConfigured("No AI provider is configured. Add an API key under Settings > AI Providers.")
    if cfg is None or backup is None:
        one = cfg or backup
        return _client(one), one
    return FallbackLLM(_client(backup), backup, _client(cfg), cfg), backup
