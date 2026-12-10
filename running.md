# Running the Council

## Prerequisites
- Python 3.11+
- `COUNCIL_API_KEY` and `VELONA_BASE_URL` set in your environment

## Setup

```bash
# 1. Set env vars (add to ~/.bashrc to make permanent)
export COUNCIL_API_KEY=sk-your-key-here
export VELONA_BASE_URL=https://velona.in/v1

# 2. Install dependencies
pip install textual openai

# 3. Copy and configure
cp config.example.toml config.toml
# (already done if you have config.toml)
```

## Run (Phase 2 — all five members)

```bash
python -m src.chat
```

## Usage

- Type a message and press Enter. All five council members respond in rotating order.
- **@mention specific members**: type `@critic` or `@mentor @dreamer` to address only those
  members. They must reply (no PASS).
- Members who reply with exactly `PASS` are not shown as messages; one dim line shows who passed
  that round.
- Ctrl+C to quit.

## Current scope (Phase 2)

- All five members: Architect, Dreamer, Critic, Pragmatist, Mentor.
- Round loop with rotating start order so everyone sometimes reacts to others.
- PASS handling — members may silently skip a round.
- @mentions — address specific members, they cannot PASS.
- Per-member colors from `config.toml`.
- No discussion management yet (no `/new`, `/open`, polls, scribe, etc.).
- Conversation is in-memory only (no `log.jsonl` or `discussion.md` yet).
