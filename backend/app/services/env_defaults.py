"""Server-wide defaults from environment variables (LLM_*, TRUCKSTOP_*) so a deployment needs no per-user UI setup.

Rule: an organization that already has its own settings is never touched. Values saved in the UI always win, and removing
them in the UI does not bring the env defaults back until the next restart / new organization."""
import logging
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from ..config import get_settings
from ..models import LLMConfiguration, Organization, TruckstopIntegration
from ..security import encrypt, mask
from .activity import log_activity
from .llm.providers import PROVIDERS
from .truckstop import service as ts

log = logging.getLogger(__name__)


def llm_env_ready() -> bool:
    s = get_settings()
    return bool(s.llm_provider and s.llm_model and s.llm_api_key)


def truckstop_env_ready() -> bool:
    s = get_settings()
    return bool(s.truckstop_client_id and s.truckstop_client_secret and s.truckstop_username and s.truckstop_password)


def _seed_llm(db: Session, org_id) -> bool:
    s = get_settings()
    if not llm_env_ready():
        return False
    if s.llm_provider not in {p["key"] for p in PROVIDERS}:
        log.warning("LLM_PROVIDER=%r is not one of %s; ignoring env AI defaults", s.llm_provider, [p["key"] for p in PROVIDERS])
        return False
    if db.scalar(select(func.count()).select_from(LLMConfiguration).where(LLMConfiguration.org_id == org_id)):
        return False
    db.add(LLMConfiguration(org_id=org_id, label="Server default", provider=s.llm_provider, model=s.llm_model,
                            base_url=s.llm_base_url or None, api_key_enc=encrypt(s.llm_api_key),
                            api_key_masked=mask(s.llm_api_key) or "", is_active=True))
    db.flush()
    log_activity(db, org_id, "llm_seeded_from_env", "integration", None, f"AI provider set from server settings: {s.llm_provider}/{s.llm_model}")
    if s.llm_fallback_provider and s.llm_fallback_model and s.llm_fallback_api_key:
        if s.llm_fallback_provider not in {p["key"] for p in PROVIDERS}:
            log.warning("LLM_FALLBACK_PROVIDER=%r is not a known provider; ignoring the env backup", s.llm_fallback_provider)
        else:
            db.add(LLMConfiguration(org_id=org_id, label="Server backup", provider=s.llm_fallback_provider, model=s.llm_fallback_model,
                                    base_url=s.llm_fallback_base_url or None, api_key_enc=encrypt(s.llm_fallback_api_key),
                                    api_key_masked=mask(s.llm_fallback_api_key) or "", is_active=False, is_fallback=True))
            db.flush()
            log_activity(db, org_id, "llm_backup_seeded_from_env", "integration", None,
                         f"Backup AI provider set from server settings: {s.llm_fallback_provider}/{s.llm_fallback_model}")
    return True


def _seed_truckstop(db: Session, org_id) -> bool:
    s = get_settings()
    if not truckstop_env_ready():
        return False
    if s.truckstop_environment not in ("integration", "production"):
        log.warning("TRUCKSTOP_ENVIRONMENT=%r must be integration or production; ignoring env Truckstop defaults", s.truckstop_environment)
        return False
    if ts.is_configured(ts.get_integration(db, org_id)):
        return False
    integ = ts.save_credentials(db, org_id, environment=s.truckstop_environment, client_id=s.truckstop_client_id,
                                client_secret=s.truckstop_client_secret, username=s.truckstop_username,
                                password=s.truckstop_password, post_as_user_id=s.truckstop_post_as_user_id or None)
    mapping = dict(integ.mapping_config or {})
    if s.truckstop_default_commodity_id is not None:
        mapping.setdefault("default_commodity_id", s.truckstop_default_commodity_id)
    if s.truckstop_load_action_id:
        mapping.setdefault("load_action", {"loadActionId": s.truckstop_load_action_id,
                                           **({"loadActionOption": s.truckstop_load_action_option} if s.truckstop_load_action_option else {})})
    integ.mapping_config = mapping
    db.flush()
    log_activity(db, org_id, "truckstop_seeded_from_env", "integration", None,
                 f"Truckstop credentials set from server settings ({s.truckstop_environment})")
    return True


def seed_org_from_env(db: Session, org_id) -> list[str]:
    """Apply env defaults to one organization. Returns what was seeded. Safe to call repeatedly and from concurrent processes."""
    done = []
    for name, fn in (("llm", _seed_llm), ("truckstop", _seed_truckstop)):
        try:
            with db.begin_nested():  # a lost race (unique constraint) must not poison the caller's transaction
                if fn(db, org_id):
                    done.append(name)
        except IntegrityError:
            log.info("env defaults for %s already applied concurrently", name)
    return done


def next_series(db: Session) -> int:
    return (db.scalar(select(func.max(Organization.load_series))) or 0) + 1


def setup_new_org(db: Session, org_id) -> list[str]:
    """A brand-new organization (sign-up): its own Truckstop number series, then the env defaults. When the server's
    Truckstop settings post as a named Truckstop user (another person's), automatic posting starts OFF: loads wait for
    review until an admin sets this organization's own user (Settings) and turns posting on."""
    from .rules import save_rules
    org = db.get(Organization, org_id)
    if org.load_series is None:
        org.load_series = next_series(db)
        db.flush()
    done = seed_org_from_env(db, org_id)
    others = db.scalar(select(func.count()).select_from(Organization).where(Organization.id != org_id))
    if "truckstop" in done and get_settings().truckstop_post_as_user_id and others:
        save_rules(db, org_id, {"auto_posting_enabled": False})
        log_activity(db, org_id, "auto_posting_held", "integration", None,
                     "Automatic posting is off until this organization's own Truckstop user (Post as user ID) is set")
    return done


def seed_all_orgs(db: Session) -> dict[str, list[str]]:
    """Run at API/worker startup so existing organizations pick up newly added env values."""
    if not (llm_env_ready() or truckstop_env_ready()):
        return {}
    out = {}
    for org_id in db.scalars(select(Organization.id)).all():
        done = seed_org_from_env(db, org_id)
        if done:
            out[str(org_id)] = done
    db.commit()
    if out:
        log.info("applied env defaults: %s", out)
    return out
