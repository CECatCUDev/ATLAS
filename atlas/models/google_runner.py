"""Google (Gemini) runner for ATLAS."""
from typing import Optional
from atlas.models.base import BaseRunner


class GoogleRunner(BaseRunner):
    def __init__(self, model_id: str, api_key: str):
        super().__init__(model_id, api_key)
        from google import genai
        self._genai = genai
        self._client = genai.Client(api_key=api_key)

    def run(
        self,
        system_prompt: Optional[str],
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        genai = self._genai

        # Build Gemini contents from messages
        contents = []
        for msg in messages:
            role = "model" if msg["role"] == "assistant" else "user"
            contents.append(
                genai.types.Content(
                    role=role,
                    parts=[genai.types.Part(text=msg["content"])],
                )
            )

        response = self._client.models.generate_content(
            model=self.model_id,
            contents=contents,
            config=genai.types.GenerateContentConfig(
                system_instruction=system_prompt if system_prompt else None,
                max_output_tokens=max_tokens,
                temperature=temperature,
            ),
        )
        return response.text if response.text else "(empty response)"

    @property
    def display_name(self) -> str:
        return f"Gemini ({self.model_id})"
