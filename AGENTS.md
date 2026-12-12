# Council: a personal AI council (TUI)

## What this is
A terminal app where the user talks with a council of 5 AI members who have distinct personalities.
They react to him and to each other, run blind polls, and a scribe keeps a compact .md memory per
discussion so every session stays small and cheap. The user is the center: discussions are about
his life, ideas, projects and code (members discuss code, they do not write it).

## Working with the user
- The user wants to understand every piece. After each change, explain what you did and why in plain words.
- Explain any permission request in 1-2 sentences.
- Never commit. After each good-enough change, ask the user to commit.
- Create and maintain `running.md` (how to run and test the app).
- Build one phase at a time (see "Build phases"). Stop after each phase so the user can test.

## Stack
- Python 3.11+
- Textual for the TUI
- `openai` Python SDK pointed at velona (OpenAI-compatible) via `base_url`
- Config in `config.toml` (copy from `config.example.toml`); API key from env var `COUNCIL_API_KEY`. Never hardcode or commit the key.
- Storage is plain files (md + jsonl). No database.

## Folder layout

Code lives in the repo. All private data lives OUTSIDE the repo, in `data_dir` from
`config.toml` (default `../council_data`), so chats can never be committed or pushed.

```
council/                     # the git repo — code only, safe to push
├── AGENTS.md
├── README.md
├── running.md
├── config.example.toml      # template (committed)
├── config.toml              # private — copy of the template (gitignored)
├── about_me.example.md      # template (committed)
├── about_me.md              # private, user-written facts (gitignored)
├── council_rules.md         # shared rules for all members
├── scribe.md                # scribe prompt
├── personas/                # architect, dreamer, critic, pragmatist, mentor
└── src/                     # code (agents decide files; keep Code Map updated)

../council_data/             # private data (outside the repo; gitignored path)
├── map.md                   # one line per discussion (created by app)
└── discussions/<id>/
    ├── discussion.md        # scribe's compact memory of this discussion
    ├── log.jsonl            # every message ever (for the user's eyes; never sent to AI)
    └── history/             # previous versions of discussion.md
```

`src/store.py` refuses to start if `data_dir` resolves inside the repo.

## Core concepts
- **Discussion**: one topic. One folder, one `discussion.md`, many sessions.
- **Session**: one context window inside a discussion. When the session's token count passes
  `session_token_limit`, the scribe updates `discussion.md` and a new session starts from it.
  Old messages stay visible in the UI (dimmed, with a divider) but are never sent to the AI again.
- **map.md**: one line per discussion: `- <id> | <title> | <one-line description> | updated <date>`.

## Round algorithm
1. User sends a message.
2. If it @mentions members (e.g. `@critic @mentor`), only those respond, and they may not PASS. Otherwise all five may respond.
3. Speaking order rotates each round (start index +1) so everyone sometimes gets to react to the others.
4. Members are called one after another. Each sees the session so far, including earlier replies this round.
5. A reply that is exactly `PASS` is not shown as a message; show one dim line per round, e.g. `passed: Critic, Mentor`.
6. At most one reply per member per round. Then it's the user's turn.

## Context for each member call (order matters for prompt caching: keep this prefix stable)
- system message = `council_rules.md` + `personas/<member>.md` + `about_me.md` + `map.md` + current `discussion.md`
- user message = current session transcript as lines `[User]: ...`, `[Architect]: ...`, then a final line
  `Your turn, <Member>. Reply or PASS.`
- Never put timestamps or other changing values in the system message.

## Requests for past discussions
If a reply contains `[REQUEST_DISCUSSION: <id>]`, remove the tag from the displayed text and ask the user:
`Mentor wants to read "<id>". Allow? (y/n)`. If yes, add that discussion's `discussion.md` to the session
as a `[Shared file: <id>]` block (it stays for the rest of the session) and call that member once more.
If no, add a short note `[User declined access to <id>]` to the transcript.

## Polls (blind)
Command: `/poll Question? | option A | option B | option C`
- Each member is called separately with the session context + the poll. Nobody sees others' votes.
- Members must reply with JSON only: `{"vote": "<option>", "reason": "<one line>"}`. Strip code fences, parse
  robustly, retry once on invalid output, then mark the vote invalid.
- The user also votes before the reveal.
- Reveal all votes together in a results panel: tally bars + each reason.
- Append the poll and result to the session transcript (so members and scribe know about it).

## Commands
`/new <title>`, `/open` (pick from map.md), `/poll ...`, `/end` (run scribe now), `/tokens`, `/help`, `@name`.

## Scribe
- Prompt in `scribe.md`. Input: old `discussion.md` + current session transcript. Output: the new `discussion.md`,
  followed by a final line `MAP: <one-line description>` which the app uses to update map.md (and strips from the file).
- Runs when the session passes the token limit, on `/end`, and on quitting.
- Before overwriting, copy the old `discussion.md` into `history/<timestamp>.md`.

## UI
- Chat area: each message labeled with the member's name in their color.
- Side panel: members, current discussion, session token count (and cost estimate if prices are set in config).
- Poll results in their own panel or modal.
- API errors never crash the app: show an error line and allow retry.

## Build phases (one at a time; stop after each, explain, ask the user to test and commit)
1. `config.toml` loading + velona client + minimal Textual chat with ONE member (Architect).
2. All five members: round loop, rotation, PASS handling, @mentions, colors.
3. Discussions: `/new`, `/open`, log.jsonl, token counter, scribe + session switch, map.md.
4. Past-discussion requests with y/n.
5. Blind polls.
6. Polish: cost display, history backups, error handling.

Later, not now: guest members via `/invite` (Reader, Future You, Rival, Scholar, Jester).

## Code Map

| File | Purpose | Key functions | Talks to |
|---|---|---|---|
| `src/__init__.py` | Makes `src/` a Python package | — | — |
| `src/config.py` | Loads `config.toml` via `tomllib` | `load_config()` (default path = repo root) | `config.toml` |
| `src/llm.py` | Reads env vars, creates OpenAI-compatible Velona client; returns reply + token usage, flags replies cut off by the token limit, maps API errors to short friendly lines | `get_client()`, `call_llm()`, `LLMReply`, `ReplyTruncatedError`, `is_transient()`, `describe_error()` | Velona API via `openai` SDK |
| `src/store.py` | All disk I/O for private data (outside the repo): discussions, log, map, history backups, token estimate | `resolve_data_dir()`, `new_discussion()`, `read_map()`, `write_map_entry()`, `read_map_text()`, `load_discussion()`, `save_discussion()`, `list_history()`, `restore_history()`, `append_log()`, `estimate_tokens()`, `discussion_dir()` | `config.toml` (data_dir), `<data_dir>/map.md`, `<data_dir>/discussions/*` |
| `src/chat.py` | Textual TUI — members, discussions, sessions, scribe, past-discussion requests, blind polls, cost display, history restore, commands | `CouncilChat`: `on_mount()`, `on_input_submitted()`, `handle_command()`, `run_scribe()`, `run_poll()`, `_parse_poll_args()`, `_match_option()`, `_parse_poll_json()`, `_poll_member()`, `_ask_poll_vote()`, `_format_poll_block()`, `_next_user_line()`, `_show_picker()`, `_show_history()`, `_on_discussion_picked()`, `_new_discussion()`, `_activate_discussion()`, `_start_session()`, `_recount_tokens()`, `_add_usage()`, `_session_cost()`, `_ask_with_retry()`, `_set_input_enabled()`, `_update_side_panel()`, `_toggle_side_panel()`, `write_chat()`, `build_system_message()`, `build_user_message()`, `parse_mentions()`, `_get_rotated_members()`, `call_member()`, `_extract_requests()`, `_ask_yes_no()`, `_handle_requests()`, `action_quit()`; `DiscussionPicker`, `PollResults` modals | `src/config.py`, `src/llm.py`, `src/store.py`, `council_rules.md`, `scribe.md`, `personas/*.md` (all 5), `about_me.md` |
| `config.toml` | App configuration (model, limits, colors, data_dir) — private, gitignored | — | `src/config.py` |
| `config.example.toml` | Template for config.toml (committed) | — | — |
| `council_rules.md` | Shared rules prompt for all members | — | System prompt |
| `personas/*.md` | Per-member personality prompts | — | System prompt |
| `about_me.md` | User-written facts every member reads — private, gitignored | — | System prompt |
| `about_me.example.md` | Template for about_me.md (committed) | — | — |
| `scribe.md` | Scribe prompt (used when a session is compressed) | — | `src/chat.py` → Velona API |
| `running.md` | How to run and test | — | — |
| `.gitignore` | Files excluded from git | — | — |
