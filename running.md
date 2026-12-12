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

# 3. Copy and configure (these two files stay private — they are gitignored)
cp config.example.toml config.toml
cp about_me.example.md about_me.md
# (already done if you have config.toml / about_me.md)
```

## Run (Phase 5 — discussions, sessions, scribe, past-discussion requests, blind polls)

```bash
python -m src.chat
```

You can launch it from any directory: prompt files (`council_rules.md`, `personas/`,
`scribe.md`) and `config.toml` are always read from the repo root.

## Where your private data lives

`config.toml` sets `data_dir`. The default is `../council_data` — a **sibling of the
council repo**, so git can never see or push your chats:

```
gitdemo/
├── council/            ← the code (git repo)
└── council_data/       ← your private data (NOT in git)
    ├── map.md
    └── discussions/<id>/
        ├── discussion.md
        ├── log.jsonl
        └── history/<timestamp>.md
```

The app refuses to start if `data_dir` points inside the repo. Relative paths in
`data_dir` are resolved against the repo root.

## Usage

- **Chat**: type a message and press Enter. All five members respond in rotating order.
- **@mention**: type `@critic` or `@mentor @dreamer` to address only those members
  (they must reply — no PASS).
- **PASS**: a member who replies exactly `PASS` is not shown; one dim line lists who passed.
- **Past-discussion request**: a member may end a reply with `[REQUEST_DISCUSSION: <id>]`
  (hidden from you). You get `Mentor wants to read "<id>". Allow? (y/n)`. Type `y` or `n`.
  If yes, that discussion's memory is added to the session as a `[Shared file: <id>]` block
  (it stays for the rest of the session) and the member speaks once more. If no, a short
  `[User declined access to <id>]` note is kept instead.
- **Poll**: `/poll Question? | option A | option B` runs a blind poll. You vote first
  (type the number or the option text), then each member votes privately. Nobody sees the
  others' votes. When all have voted, a panel appears with tally bars and each reason.
  Press `Esc` to close it. The poll and its result are added to the session so the scribe
  keeps them in the discussion memory.
- **Side panel**: hidden by default so the chat reads like plain text. Use `/sidebar` to
  bring in (or hide) the panel showing members, the current discussion and the token count.
- `Ctrl+Q` or `Ctrl+C` to quit — the scribe saves first if a discussion is open.

### Commands
| Command | What it does |
|---|---|
| `/new <title>` | Start a new discussion (creates its folder + `discussion.md`) |
| `/open` | Pick a past discussion from a list (arrow keys, Enter, Esc to cancel) |
| `/poll Q? \| A \| B \| C` | Blind poll: you and each member vote privately, then reveal |
| `/end` | Run the scribe now and start a fresh session |
| `/tokens` | Show this session's token estimate and the limit |
| `/sidebar` | Show or hide the side panel (members, discussion, tokens) |
| `/help` | List the commands |

## Sessions and the scribe

- One **discussion** = one topic, one folder, many **sessions**.
- A session is one context window. The side panel (`/sidebar`) shows the session's token
  estimate (`~N tokens`, roughly characters ÷ 4) and the limit from `config.toml`.
- When the session passes `session_token_limit` the scribe compresses it:
  - the old `discussion.md` is copied to `history/<timestamp>.md`,
  - a new `discussion.md` is written, and `map.md` gets a fresh one-line description,
  - the chat shows a `─── new session ───` divider; old messages stay visible but are
    no longer sent to the AI.
- Chatting with no discussion open works, but nothing is saved (you get a warning).

## Reply length (avoiding cut-off replies)

`max_reply_tokens` in `config.toml` (default 650) caps how long a member's reply may be.
The model is a **reasoning** model: it spends tokens thinking before it writes, and those
count against the cap. If the cap runs out during thinking, the API returns no text at all.

The app handles that quietly instead of showing a red error:
- it asks the member **once more, briefly** ("reply in 2 short sentences"), and
- if that also runs out, it shows a dim line like
  `(Mentor's reply ran too long and was skipped.)` and moves on — the round keeps going.

If you see this often, raise `max_reply_tokens` (e.g. to 800). Real API failures still show
a red `[Error calling ...]` line so you can spot genuine problems.

## Current scope (Phase 5)

Done: config loading, Velona client, all five members, rotation, PASS, @mentions,
colors, `/new`, `/open`, `log.jsonl`, token counter, scribe + session switch, `map.md`,
history backups, save-on-quit, toggleable side panel (`/sidebar`), past-discussion
requests (tag → y/n → shared file → member speaks again), blind polls (`/poll`:
user votes first, each member votes privately, results panel with tally bars + reasons,
poll kept in the session for the scribe).

Not yet: cost display and extra error polish (phase 6).
