"""Primary + backup AI provider behind the single LLMClient.generate_json interface.

The primary answers normally. If it fails (rate limit/quota, outage, timeout, revoked key, unavailable model, broken JSON) the
same request goes to the backup. A provider that failed for an infrastructure reason is skipped for a short cooldown so a
quota-exhausted free tier is not hit again on every call. Output-size errors (LLMTruncated) are NOT passed on: the caller retries
the same model with a larger limit."""
import logging
import time
from .providers import LLMError, LLMTruncated

log = logging.getLogger(__name__)

COOLDOWN_SECONDS = 60
_cooldown_until: dict[str, float] = {}  # per config id, per process


def _infrastructure_failure(msg: str) -> bool:
    """True when retrying the same provider right away is pointless (as opposed to one bad generation)."""
    return not any(x in msg for x in ("malformed JSON", "did not return JSON", "not an object", "HTTP 400"))


class FallbackLLM:
    def __init__(self, primary, primary_cfg, backup, backup_cfg):
        self.primary, self.primary_cfg, self.backup, self.backup_cfg = primary, primary_cfg, backup, backup_cfg
        self.last_cfg = primary_cfg          # which provider produced the most recent answer
        self.events: list[dict] = []         # fallbacks that actually happened (for the activity log)

    def _cooling(self, cfg) -> bool:
        return _cooldown_until.get(str(cfg.id), 0) > time.monotonic()

    def generate_json(self, system, user, json_schema=None, max_tokens=8000):
        order = [(self.primary, self.primary_cfg), (self.backup, self.backup_cfg)]
        if self._cooling(self.primary_cfg):
            order.reverse()  # primary recently failed: try the backup first, the primary only as a last resort
        errors = []
        for i, (client, cfg) in enumerate(order):
            try:
                res = client.generate_json(system, user, json_schema, max_tokens)
            except LLMTruncated:
                raise
            except LLMError as e:
                msg = str(e)
                if _infrastructure_failure(msg):
                    _cooldown_until[str(cfg.id)] = time.monotonic() + COOLDOWN_SECONDS
                errors.append((cfg, msg))
                log.warning("AI provider %s/%s failed: %s", cfg.provider, cfg.model, msg[:200])
                continue
            self.last_cfg = cfg
            if cfg is not self.primary_cfg:
                why = next((m for c, m in errors if c is self.primary_cfg), "primary provider skipped (recent failure)")
                self.events.append({"from": f"{self.primary_cfg.provider}/{self.primary_cfg.model}",
                                    "to": f"{cfg.provider}/{cfg.model}", "reason": why[:200]})
            return res
        raise LLMError("; ".join(f"{c.provider}/{c.model}: {m[:160]}" for c, m in errors))

    def read_image(self, data, mime, max_tokens=4000):
        order = [(self.primary, self.primary_cfg), (self.backup, self.backup_cfg)]
        if self._cooling(self.primary_cfg):
            order.reverse()
        errors = []
        for client, cfg in order:
            try:
                text = client.read_image(data, mime, max_tokens)
            except LLMError as e:
                if _infrastructure_failure(str(e)):
                    _cooldown_until[str(cfg.id)] = time.monotonic() + COOLDOWN_SECONDS
                errors.append((cfg, str(e)))
                continue
            self.last_cfg = cfg
            return text
        raise LLMError("; ".join(f"{c.provider}/{c.model}: {m[:160]}" for c, m in errors))
