"""Velona LLM client — reads env vars, creates OpenAI-compatible client."""

import os
from openai import OpenAI


class ReplyTruncatedError(RuntimeError):
    """The model ran out of tokens before writing any visible reply.

    Reasoning models spend tokens thinking before they write. If the budget runs
    out during that thinking, the API returns no text at all
    (content=None, finish_reason='length').
    """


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


def call_llm(
    client: OpenAI,
    model: str,
    messages: list[dict],
    *,
    max_tokens: int = 400,
) -> str:
    """Send messages to the LLM and return the reply text.

    Returns the reply text, or raises OpenAI exception on failure.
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

    return content
