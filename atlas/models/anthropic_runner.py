"""Anthropic (Claude) runner for ATLAS."""
from typing import Optional
from atlas.models.base import BaseRunner


class AnthropicRunner(BaseRunner):
    def __init__(self, model_id: str, api_key: str):
        super().__init__(model_id, api_key)
        import anthropic
        self._client = anthropic.Anthropic(api_key=api_key)

    def run(
        self,
        system_prompt: Optional[str],
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        kwargs = dict(
            model=self.model_id,
            max_tokens=max_tokens,
            messages=messages,
        )
        if system_prompt:
            kwargs["system"] = system_prompt

        resp = self._client.messages.create(**kwargs)

        # Extract text, skipping ThinkingBlocks
        for block in resp.content:
            if hasattr(block, "text"):
                return block.text
        return str(resp.content)

    @property
    def display_name(self) -> str:
        return f"Claude ({self.model_id})"
