"""Provider-agnostic LLM access. The org chooses provider/model/key in the UI; there is no default provider.

Every provider returns parsed JSON. The model has no tools and no access to application actions: it only returns
JSON that is then schema-validated, so document content cannot trigger application behaviour."""
import json
import re
from dataclasses import dataclass
import httpx


class LLMError(Exception):
    pass


class LLMTruncated(LLMError):
    """The model hit its output limit, so its JSON is cut off. Retry with a larger limit, never parse the partial text."""


PROVIDERS = [
    {"key": "openai", "label": "OpenAI", "needs_base_url": False},
    {"key": "anthropic", "label": "Anthropic (Claude)", "needs_base_url": False},
    {"key": "gemini", "label": "Google Gemini", "needs_base_url": False},
    {"key": "openai_compatible", "label": "OpenAI-compatible endpoint", "needs_base_url": True},
]


@dataclass
class LLMResult:
    data: dict
    usage: dict
    raw_text: str


def extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        v = json.loads(text)
    except json.JSONDecodeError:
        i, j = text.find("{"), text.rfind("}")
        if i == -1 or j <= i:
            raise LLMError("model did not return JSON")
        try:
            v = json.loads(text[i:j + 1])
        except json.JSONDecodeError as e:
            raise LLMError(f"model returned malformed JSON: {e}") from e
    if not isinstance(v, dict):
        raise LLMError("model JSON is not an object")
    return v


GEMINI_THINKING_HEADROOM = 2048


class LLMClient:
    def __init__(self, provider: str, model: str, api_key: str, base_url: str | None = None,
                 http: httpx.Client | None = None, timeout: float = 120.0):
        self.provider, self.model, self.api_key, self.base_url = provider, model, api_key, base_url
        self.http = http or httpx.Client(timeout=timeout)
        self.org_id = None  # set by the factory: whose AI bill the calls go on (services/ai_usage.py)

    def generate_json(self, system: str, user: str, json_schema: dict | None = None, max_tokens: int = 8000) -> LLMResult:
        fn = {"openai": self._openai, "openai_compatible": self._openai, "anthropic": self._anthropic,
              "gemini": self._gemini}.get(self.provider)
        if fn is None:
            raise LLMError(f"unknown provider {self.provider}")
        try:
            return fn(system, user, json_schema, max_tokens)
        except httpx.HTTPError as e:
            raise LLMError(f"{self.provider} request failed: {e}") from e

    def _post(self, url, headers, body):
        r = self.http.post(url, headers=headers, json=body)
        if r.status_code >= 400:
            msg = r.text[:400]
            raise LLMError(f"{self.provider} HTTP {r.status_code}: {msg}")
        j = r.json()
        if self.org_id is not None:
            from ..ai_usage import record
            record(self.org_id, self.provider, self.model, j)
        return j

    def _openai(self, system, user, schema, max_tokens):
        base = (self.base_url or "https://api.openai.com/v1").rstrip("/")
        body = {"model": self.model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"}}
        url, headers = f"{base}/chat/completions", {"Authorization": f"Bearer {self.api_key}"}
        try:
            j = self._post(url, headers, body)
        except LLMError as e:
            # Some OpenAI-compatible hosts (e.g. Groq) reject a reply in strict JSON mode ("Failed to generate JSON") or do not
            # support response_format at all. The prompt already demands JSON and extract_json() tolerates code fences, so retry once without it.
            if not any(x in str(e) for x in ("Failed to generate JSON", "json_validate_failed", "response_format")):
                raise
            j = self._post(url, headers, {k: v for k, v in body.items() if k != "response_format"})
        try:
            choice = j["choices"][0]
            text = choice["message"]["content"]
        except (KeyError, IndexError) as e:
            raise LLMError("unexpected OpenAI response shape") from e
        if choice.get("finish_reason") == "length":
            raise LLMTruncated("OpenAI stopped at its output limit")
        u = j.get("usage", {})
        return LLMResult(extract_json(text), {"input": u.get("prompt_tokens"), "output": u.get("completion_tokens")}, text)

    def _anthropic(self, system, user, schema, max_tokens):
        base = (self.base_url or "https://api.anthropic.com").rstrip("/")
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": [{"role": "user", "content": user}]}
        if schema:  # forced tool call = reliable structured output
            body["tools"] = [{"name": "emit_result", "description": "Return the structured result.", "input_schema": schema}]
            body["tool_choice"] = {"type": "tool", "name": "emit_result"}
        j = self._post(f"{base}/v1/messages", {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, body)
        u = j.get("usage", {})
        usage = {"input": u.get("input_tokens"), "output": u.get("output_tokens")}
        if j.get("stop_reason") == "max_tokens":  # a forced tool call cut short would otherwise validate with loads missing
            raise LLMTruncated("Anthropic stopped at max_tokens")
        for block in j.get("content", []):
            if block.get("type") == "tool_use":
                return LLMResult(block["input"], usage, json.dumps(block["input"]))
        text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
        return LLMResult(extract_json(text), usage, text)

    def _gemini(self, system, user, schema, max_tokens):
        base = (self.base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        # Gemini 2.5 "thinking" tokens count against maxOutputTokens and can leave no room for the JSON answer.
        # Extraction needs no deliberation: turn thinking off where allowed (Flash) or to the minimum (Pro), and add
        # headroom so the answer always fits.
        gen = {"responseMimeType": "application/json", "maxOutputTokens": max_tokens + GEMINI_THINKING_HEADROOM}
        m = self.model.lower()
        if m.startswith("gemini-2.5-"):
            gen["thinkingConfig"] = {"thinkingBudget": 128 if "pro" in m else 0}
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": gen}
        j = self._post(f"{base}/v1beta/models/{self.model}:generateContent", {"x-goog-api-key": self.api_key}, body)
        try:
            cand = j["candidates"][0]
            text = "".join(p.get("text", "") for p in cand["content"]["parts"])
        except (KeyError, IndexError) as e:
            raise LLMError(f"Gemini returned no content: {str(j)[:300]}") from e
        if cand.get("finishReason") == "MAX_TOKENS":
            raise LLMTruncated("Gemini stopped at its output limit")
        u = j.get("usageMetadata", {})
        return LLMResult(extract_json(text), {"input": u.get("promptTokenCount"), "output": u.get("candidatesTokenCount")}, text)

    def read_image(self, data: bytes, mime: str, max_tokens: int = 4000) -> str:
        """Transcribe the text in a screenshot/photo (vision model). Returns plain text; the result is then treated like any
        other document, i.e. it only ever reaches the schema-validated extraction step."""
        import base64
        b64 = base64.b64encode(data).decode()
        prompt = ("Transcribe ALL text visible in this image exactly as written, keeping table rows on separate lines with ' | ' "
                  "between columns. Output only the transcription, no commentary. If there is no readable text, output NOTHING.")
        try:
            if self.provider == "gemini":
                base = (self.base_url or "https://generativelanguage.googleapis.com").rstrip("/")
                body = {"contents": [{"role": "user", "parts": [{"text": prompt}, {"inlineData": {"mimeType": mime, "data": b64}}]}],
                        "generationConfig": {"maxOutputTokens": max_tokens + GEMINI_THINKING_HEADROOM}}
                m = self.model.lower()
                if m.startswith("gemini-2.5-"):
                    body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 128 if "pro" in m else 0}
                j = self._post(f"{base}/v1beta/models/{self.model}:generateContent", {"x-goog-api-key": self.api_key}, body)
                cand = j["candidates"][0]
                return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])).strip()
            if self.provider == "anthropic":
                base = (self.base_url or "https://api.anthropic.com").rstrip("/")
                body = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}, {"type": "text", "text": prompt}]}]}
                j = self._post(f"{base}/v1/messages", {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}, body)
                return "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text").strip()
            base = (self.base_url or "https://api.openai.com/v1").rstrip("/")
            body = {"model": self.model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]}
            j = self._post(f"{base}/chat/completions", {"Authorization": f"Bearer {self.api_key}"}, body)
            return (j["choices"][0]["message"]["content"] or "").strip()
        except httpx.HTTPError as e:
            raise LLMError(f"{self.provider} request failed: {e}") from e
        except (KeyError, IndexError) as e:
            raise LLMError(f"{self.provider} returned no image transcription") from e

    def test(self) -> str:
        r = self.generate_json("Reply with JSON only.", 'Return {"ok": true}.', None, max_tokens=50)
        if r.data.get("ok") is not True:
            raise LLMError(f"unexpected reply: {r.raw_text[:100]}")
        return "ok"
