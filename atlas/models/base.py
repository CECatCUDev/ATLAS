"""
Base class for ATLAS model runners.
Every provider implements the same interface.
"""
from abc import ABC, abstractmethod
from typing import Optional


class BaseRunner(ABC):
    """Run a prompt against a model and return the response text."""

    def __init__(self, model_id: str, api_key: str):
        self.model_id = model_id
        self.api_key = api_key

    @abstractmethod
    def run(
        self,
        system_prompt: Optional[str],
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.7,
    ) -> str:
        """
        Send messages to the model and return the response text.

        Args:
            system_prompt: Optional system-level instruction (the policy text,
                           or None / baseline for no-policy runs).
            messages: List of {"role": "user"|"assistant", "content": "..."}.
            max_tokens: Response length cap.
            temperature: Sampling temperature.

        Returns:
            The model's response as a plain string.
        """
        ...

    @property
    def display_name(self) -> str:
        return f"{self.__class__.__name__}({self.model_id})"
