# Running the Council

## Prerequisites
- Python 3.11+
- `VELONA_API_KEY` and `VELONA_BASE_URL` set in your environment

## Setup

```bash
# 1. Set env vars (add to ~/.bashrc to make permanent)
export VELONA_API_KEY=sk-your-key-here
export VELONA_BASE_URL=https://velona.in/v1

# 2. Install dependencies
pip install textual openai

# 3. Copy and configure
cp config.example.toml config.toml
# (already done if you have config.toml)
```

## Run (Phase 1 — single-member chat)

```bash
python -m src.chat
```

## Usage

- Type a message and press Enter to talk to the Architect.
- Ctrl+C to quit.

## Current scope (Phase 1)
- One member only: the Architect.
- No discussion management yet (no `/new`, `/open`, polls, scribe, etc.).
- Conversation is in-memory only (no `log.jsonl` or `discussion.md` yet).
