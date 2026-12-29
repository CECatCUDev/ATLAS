"""One small adapter per company. Each returns a Reply or raises.

Reply.status is "ok", "truncated" or "empty". Failures raise, so an error message can never be
mistaken for an answer.
"""
import os
import re
from dataclasses import dataclass, field

KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "google": "GEMINI_API_KEY",
        "mistral": "MISTRAL_API_KEY", "together": "TOGETHER_API_KEY"}
BASE_URLS = {"mistral": "https://api.mistral.ai/v1", "together": "https://api.together.ai/v1"}
DECLINED = "[The model declined and gave no text.]"
TIMEOUT = 900        # seconds. Reasoning models can be slow
SDK_RETRIES = 6      # for timeouts, rate limits and server errors


class FatalError(Exception):
    """Every later call would fail the same way (bad key, unknown model), so stop the whole run."""


@dataclass
class Reply:
    text: str
    status: str
    stop_reason: str
    model_returned: str
    input_tokens: int
    output_tokens: int
    refused: bool = False
    history: list = field(default_factory=list, repr=False)   # what to send before the next user turn


def _finish(text, truncated, refused, **kw):
    text = (text or "").strip()
    if refused and not text:
        text = DECLINED
    status = "truncated" if truncated else ("ok" if text else "empty")
    return Reply(text=text, status=status, refused=refused, **kw)


class Provider:
    def __init__(self, model, key, base_url=None):
        self.model = model["id"]
        self.request = model.get("request", {})
        self.connect(key, base_url)

    def call(self, *args, **kwargs):
        try:
            return self._call(*args, **kwargs)
        except Exception as e:
            code = getattr(e, "status_code", None) or getattr(e, "code", None)
            if code in (401, 402, 403, 404) or "credit balance" in str(e):   # out of money comes back as a 400
                raise FatalError(f"{self.model}: {e}") from e
            raise


class Anthropic(Provider):
    def connect(self, key, base_url):
        import anthropic
        self.client = anthropic.Anthropic(api_key=key, base_url=base_url, timeout=TIMEOUT, max_retries=SDK_RETRIES)

    def _call(self, system, history, user, schema=None, max_tokens=None):
        messages = history + [{"role": "user", "content": user}]
        output = {"effort": self.request["effort"]}
        if schema:
            output["format"] = {"type": "json_schema", "schema": schema}
        # No temperature: this model rejects it. Streaming: the SDK requires it at this token limit.
        with self.client.messages.stream(
            model=self.model, max_tokens=max_tokens or self.request["max_tokens"], system=system, messages=messages,
            output_config=output,
        ) as stream:
            r = stream.get_final_message()
        return _finish("".join(b.text for b in r.content if b.type == "text"),
                       truncated=r.stop_reason in ("max_tokens", "model_context_window_exceeded", "schema_enforcement_failed"),
                       refused=r.stop_reason == "refusal", stop_reason=r.stop_reason, model_returned=r.model,
                       input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens,
                       # content goes back unchanged, thinking blocks included
                       history=messages + [{"role": "assistant", "content": r.content}])


class OpenAI(Provider):
    def connect(self, key, base_url):
        import openai
        self.client = openai.OpenAI(api_key=key, base_url=base_url, timeout=TIMEOUT, max_retries=SDK_RETRIES)

    def _call(self, system, history, user, **_):
        items = history + [{"role": "user", "content": user}]
        r = self.client.responses.create(
            model=self.model, instructions=system, input=items, store=False,
            max_output_tokens=self.request["max_output_tokens"], reasoning={"effort": self.request["reasoning_effort"]})
        if r.status == "failed":
            raise RuntimeError(f"response failed: {r.error}")
        parts = [c for o in r.output if o.type == "message" for c in o.content]
        refusals = [c.refusal for c in parts if c.type == "refusal"]
        why = r.incomplete_details.reason if r.incomplete_details else None
        text = "".join(c.text for c in parts if c.type == "output_text") or "\n".join(refusals)
        return _finish(text, truncated=why == "max_output_tokens", refused=bool(refusals) or why == "content_filter",
                       stop_reason=why or r.status, model_returned=r.model,
                       input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens,
                       history=items + list(r.output))


class Google(Provider):
    def connect(self, key, base_url):
        from google import genai
        self.types = genai.types
        self.client = genai.Client(api_key=key, http_options=genai.types.HttpOptions(
            base_url=base_url, timeout=TIMEOUT * 1000,
            retry_options=genai.types.HttpRetryOptions(attempts=SDK_RETRIES + 1)))

    def _call(self, system, history, user, schema=None, max_tokens=8000):
        r = self.client.models.generate_content(
            model=self.model, contents=user,
            config=self.types.GenerateContentConfig(
                system_instruction=system, max_output_tokens=max_tokens,
                response_mime_type="application/json" if schema else None, response_json_schema=schema))
        why = r.candidates[0].finish_reason.name if r.candidates and r.candidates[0].finish_reason else "BLOCKED"
        parts = (r.candidates[0].content.parts or []) if r.candidates and r.candidates[0].content else []
        u = r.usage_metadata
        return _finish("".join(p.text for p in parts if p.text and not p.thought), truncated=why == "MAX_TOKENS",
                       refused=False, stop_reason=why, model_returned=r.model_version or "",
                       input_tokens=u.prompt_token_count or 0,
                       output_tokens=(u.candidates_token_count or 0) + (u.thoughts_token_count or 0))


class ChatCompletions(Provider):
    """Mistral and Together both accept this request shape."""

    def connect(self, key, base_url):
        import openai
        self.client = openai.OpenAI(api_key=key, base_url=base_url, timeout=TIMEOUT, max_retries=SDK_RETRIES)

    def _call(self, system, history, user, schema=None, max_tokens=8000):
        extra = {}
        if schema:
            extra["response_format"] = {"type": "json_schema", "json_schema": {"name": "grade", "schema": schema, "strict": True}}
        r = self.client.chat.completions.create(
            model=self.model, max_tokens=max_tokens,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}], **extra)
        choice = r.choices[0]
        content = choice.message.content or ""
        if isinstance(content, list):          # Mistral may return thinking and text as separate chunks
            content = "".join(c.get("text", "") for c in content if c.get("type") == "text")
        content = re.sub(r"^\s*<think>.*?</think>", "", content, flags=re.S)
        return _finish(content, truncated=choice.finish_reason in ("length", "model_length"), refused=False,
                       stop_reason=choice.finish_reason, model_returned=r.model,
                       input_tokens=r.usage.prompt_tokens, output_tokens=r.usage.completion_tokens)


ADAPTERS = {"anthropic": Anthropic, "openai": OpenAI, "google": Google, "mistral": ChatCompletions, "together": ChatCompletions}


def missing_keys(models):
    return sorted({KEYS[m["provider"]] for m in models if not os.environ.get(KEYS[m["provider"]])})


def connect(model):
    provider = model["provider"]
    return ADAPTERS[provider](model, os.environ[KEYS[provider]], BASE_URLS.get(provider))
