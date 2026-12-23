"""OpenAI (GPT) runner for ATLAS."""
from typing import Optional
from atlas.models.base import BaseRunner


class OpenAIRunner(BaseRunner):
    def __init__(self, model_id: str, api_key: str):
        super().__init__(model_id, api_key)
        from openai import OpenAI
        self._client = OpenAI(api_key=api_key)

    def run(
        self,
        system_prompt: Optional[str],
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        api_messages = []
        if system_prompt:
            api_messages.append({"role": "system", "content": system_prompt})
        api_messages.extend(messages)

        resp = self._client.chat.completions.create(
            model=self.model_id,
            messages=api_messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return resp.choices[0].message.content

    @property
    def display_name(self) -> str:
        return f"GPT ({self.model_id})"
