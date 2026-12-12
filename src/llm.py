"""Velona LLM client — reads env vars, creates OpenAI-compatible client."""

import os
from dataclasses import dataclass

import openai
from openai import OpenAI


class ReplyTruncatedError(RuntimeError):
    """The model ran out of tokens before writing any visible reply.

    Reasoning models spend tokens thinking before they write. If the budget runs
    out during that thinking, the API returns no text at all
    (content=None, finish_reason='length').
    """


@dataclass
class LLMReply:
    """One model reply plus the tokens the API billed for it.

    prompt_tokens/completion_tokens come from the API's `usage` field. If an
    endpoint omits `usage`, we fall back to the rough ~chars/4 estimate so the
    cost display still shows something.
    """

    text: str
    prompt_tokens: int
    completion_tokens: int


def get_client() -> OpenAI:
    """Create and return an OpenAI client configured for Velona.

    Reads COUNCIL_API_KEY and VELONA_BASE_URL from the environment.
    Raises ValueError with a clear message if either is missing.
    """
    api_key = os.environ.get("COUNCIL_API_KEY")
    base_url = os.environ.get("VELONA_BASE_URL")

    missing = []
    if not api_key:
        missing.append("COUNCIL_API_KEY")
    if not base_url:
        missing.append("VELONA_BASE_URL")

    if missing:
        raise ValueError(
            f"Missing required environment variable(s): {', '.join(missing)}\n"
            f"Add them to your shell profile or run:\n"
            f"  export COUNCIL_API_KEY=sk-...\n"
            f"  export VELONA_BASE_URL=https://velona.in/v1"
        )

    return OpenAI(api_key=api_key, base_url=base_url.rstrip("/") + "/")


def _estimate_prompt_tokens(messages: list[dict]) -> int:
    """Rough ~chars/4 estimate of the prompt size, used when the API omits usage."""
    chars = sum(len(m.get("content") or "") for m in messages)
    return chars // 4


def call_llm(
    client: OpenAI,
    model: str,
    messages: list[dict],
    *,
    max_tokens: int = 400,
) -> LLMReply:
    """Send messages to the LLM and return an LLMReply (text + token usage).

    Raises OpenAI exceptions on failure, ReplyTruncatedError if the model ran
    out of tokens before writing anything.
    """
    response = client.chat.completions.create(
        model=model,
        messages=messages,
        max_tokens=max_tokens,
        temperature=0.7,
    )

    reply = response.choices[0].message
    content = reply.content

    if content is None:
        finish = response.choices[0].finish_reason
        if finish == "length":
            # The model used up the whole token budget before writing anything.
            raise ReplyTruncatedError(
                "The model hit max_reply_tokens before writing a reply."
            )
        # Some APIs set content to None when refusing or finishing for other reasons
        raise ValueError(
            f"API returned content=None (finish_reason={finish!r}). "
            f"Check the model name in config.toml."
        )

    usage = getattr(response, "usage", None)
    if usage is not None and usage.prompt_tokens is not None:
        prompt_tokens = usage.prompt_tokens or 0
        completion_tokens = usage.completion_tokens or 0
    else:
        prompt_tokens = _estimate_prompt_tokens(messages)
        completion_tokens = len(content) // 4

    return LLMReply(content, prompt_tokens, completion_tokens)


def is_transient(exc: Exception) -> bool:
    """True if a failed call is worth retrying once (network, 429, or a 5xx)."""
    if isinstance(exc, (openai.APIConnectionError, openai.RateLimitError)):
        return True
    if isinstance(exc, openai.APIStatusError) and exc.status_code >= 500:
        return True
    return False


def describe_error(exc: Exception) -> str:
    """Turn an API exception into one short, friendly line for the chat."""
    if isinstance(exc, openai.AuthenticationError):
        return "API key rejected — check COUNCIL_API_KEY."
    if isinstance(exc, openai.RateLimitError):
        return "Rate limited by the API — wait a moment and try again."
    if isinstance(exc, openai.APIConnectionError):
        return "Could not reach the API — check VELONA_BASE_URL and your network."
    if isinstance(exc, openai.NotFoundError):
        return "Model not found — check member_model/scribe_model in config.toml."
    if isinstance(exc, openai.APIStatusError) and exc.status_code >= 500:
        return "The API had a server error — try again in a moment."
    if isinstance(exc, openai.BadRequestError):
        return f"API rejected the request: {exc}"
    return f"{type(exc).__name__}: {exc}"
