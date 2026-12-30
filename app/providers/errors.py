from __future__ import annotations


class ProviderError(Exception):
    """Base exception for external model/provider errors."""


class TransientProviderError(ProviderError):
    """Retryable provider error (e.g. rate limit, 5xx, network timeout)."""


class PermanentProviderError(ProviderError):
    """Non-retryable provider error (e.g. 4xx, bad auth, invalid payload)."""


class InvalidLLMOutput(PermanentProviderError):
    """LLM output failed schema validation even after the repair retry (output is untrusted)."""


class StartupCheckError(Exception):
    """Raised when fail-fast startup verification fails."""
