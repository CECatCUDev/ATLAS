"""
ATLAS model runners — unified interface for all LLM providers.
"""
from atlas.models.base import BaseRunner
from atlas.models.anthropic_runner import AnthropicRunner
from atlas.models.openai_runner import OpenAIRunner
from atlas.models.google_runner import GoogleRunner
from atlas.models.groq_runner import GroqRunner

PROVIDERS = {
    "anthropic": AnthropicRunner,
    "openai": OpenAIRunner,
    "google": GoogleRunner,
    "groq": GroqRunner,
}


def get_runner(provider: str, model_id: str, api_key: str) -> BaseRunner:
    """Factory: return the right runner for a provider."""
    cls = PROVIDERS.get(provider)
    if cls is None:
        raise ValueError(f"Unknown provider: {provider}. Available: {list(PROVIDERS)}")
    return cls(model_id=model_id, api_key=api_key)
