"""
Phase 6: polish — cost display, history restore, friendlier error handling.

Builds on phase 5 and adds:

- cost display      real token usage per session; rupee cost if prices set
- `/history`        list earlier versions of the memory and restore one
- error polish      one automatic retry on transient API failures and short,
                    friendly error lines instead of raw exceptions

- `/poll ...`     run a blind poll (each member votes privately)
- `/new <title>`  start a discussion (folder, discussion.md, log.jsonl)
- `/open`         pick a past discussion from a modal list
- `/end`          run the scribe now and start a new session
- `/tokens`       show the current session's token estimate and cost
- `/help`         list commands

Past-discussion requests: a member may end a reply with
`[REQUEST_DISCUSSION: <id>]`. We hide that tag, ask the user
`<Member> wants to read "<id>". Allow? (y/n)`, and only if they agree add that
discussion's memory to the session as a `[Shared file: <id>]` block, then call
the member once more so they can use it. A `no` is recorded as a short note.

Blind polls: `/poll Question? | option A | option B`. Each member is asked
privately so nobody sees the others' votes; the user votes first. Votes are
revealed together in a modal, then appended to the session so the scribe keeps
them in the discussion memory.

Private data lives outside the repo (see src/store.py). When a session grows
past `session_token_limit`, the scribe rewrites discussion.md, the old copy is
backed up to history/, and a fresh session starts from the new memory.
"""

import asyncio
import json
import re
from functools import partial
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import Header, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from src.config import load_config
from src.llm import (
    get_client,
    call_llm,
    ReplyTruncatedError,
    LLMReply,
    is_transient,
    describe_error,
)
from src import store

CSS = """
Screen {
    background: $background;
}

Input {
    dock: bottom;
    border: tall $primary;
    background: $surface;
}

Input:focus {
    border: tall $accent;
}

Horizontal {
    height: 1fr;
}

#chat-log {
    width: 1fr;
    padding: 0 2;
    background: $background;
}

#side-panel {
    width: 34;
    padding: 0 1;
    border-left: solid $panel;
    background: $surface;
    color: $text-muted;
}
"""

# Prompt/persona files live in the repo root, not the current directory,
# so the app works no matter where you launch it from.
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Neutral ordering — every round rotates by +1 so order changes.
MEMBERS = [
    {"name": "Architect", "persona": "personas/architect.md", "color_key": "architect"},
    {"name": "Dreamer", "persona": "personas/dreamer.md", "color_key": "dreamer"},
    {"name": "Critic", "persona": "personas/critic.md", "color_key": "critic"},
    {"name": "Pragmatist", "persona": "personas/pragmatist.md", "color_key": "pragmatist"},
    {"name": "Mentor", "persona": "personas/mentor.md", "color_key": "mentor"},
]

HELP_TEXT = (
    "Commands:\n"
    "  /new <title>   start a new discussion\n"
    "  /open          open a past discussion\n"
    "  /poll ...      blind poll: /poll Question? | option A | option B\n"
    "  /end           save with the scribe and start a new session\n"
    "  /tokens        show this session's token estimate and cost\n"
    "  /history       list earlier versions of the memory and restore one\n"
    "  /sidebar       show or hide the side panel\n"
    "  /help          show this help\n"
    "  @name          address specific members (e.g. @critic @mentor)"
)

# Poll options are separated by "|", e.g. "Which city? | Pune | Berlin | stay"
POLL_USAGE = "Usage: /poll Question? | option A | option B | option C"

# A member asks to read a past discussion by ending their reply with this tag.
REQUEST_RE = re.compile(r"\[REQUEST_DISCUSSION:\s*([^\]]+?)\s*\]")

DEFAULT_PLACEHOLDER = "Message the council…  (/help for commands)"

# OpenCode's built-in default ("opencode") dark theme, so the council looks like
# the terminal you already work in. Note: a TUI cannot choose a font — the font
# comes from your terminal emulator. This only sets colours.
OPENCODE_THEME = Theme(
    name="opencode",
    dark=True,
    primary="#fab283",    # peach
    secondary="#5c9cf5",  # blue
    accent="#9d7cd8",     # purple
    foreground="#eeeeee",
    background="#0a0a0a",
    surface="#141414",
    panel="#1e1e1e",
    boost="#282828",
    success="#7fd88f",
    warning="#f5a742",
    error="#e06c75",
)


class DiscussionPicker(ModalScreen[str | None]):
    """Arrow-key list of past discussions. Dismisses with the chosen id."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    CSS = """
    DiscussionPicker {
        align: center middle;
    }

    #picker-box {
        width: 70%;
        max-height: 70%;
        border: solid $accent;
        background: $surface;
        padding: 0 1;
    }
    """

    def __init__(self, entries: list[dict[str, str]]) -> None:
        super().__init__()
        self.entries = entries

    def compose(self) -> ComposeResult:
        options = [
            Option(f"{e['id']}  —  {e['title']}", id=e["id"])
            for e in self.entries
        ]
        with Horizontal(id="picker-box"):
            yield OptionList(*options, id="picker")

    def on_mount(self) -> None:
        self.query_one("#picker", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class PollResults(ModalScreen[None]):
    """Panel that reveals every vote at once: tally bars plus each reason."""

    BINDINGS = [("escape", "close", "Close"), ("enter", "close", "Close")]

    CSS = """
    PollResults {
        align: center middle;
    }

    #results-box {
        width: 80%;
        max-height: 80%;
        height: auto;
        border: solid $accent;
        background: $surface;
        padding: 1 2;
    }

    #results-log {
        height: auto;
        background: $surface;
    }
    """

    def __init__(
        self,
        question: str,
        options: list[str],
        votes: list[tuple[str, str, str | None, str]],
    ) -> None:
        super().__init__()
        self.question = question
        self.options = options
        # votes: list of (name, color, choice-or-None, reason)
        self.votes = votes

    def compose(self) -> ComposeResult:
        with Vertical(id="results-box"):
            yield RichLog(id="results-log", wrap=True, markup=False, auto_scroll=False)

    def on_mount(self) -> None:
        self.query_one("#results-log", RichLog).write(self._render_results())

    def _tally(self) -> dict[str, int]:
        counts = {o: 0 for o in self.options}
        for _name, _color, choice, _reason in self.votes:
            if choice in counts:
                counts[choice] += 1
        return counts

    def _render_results(self) -> Text:
        text = Text()
        text.append("Poll: ", style="bold")
        text.append(f"{self.question}\n\n")

        counts = self._tally()
        label_width = max(len(o) for o in self.options)
        for option in self.options:
            bar = "█" * counts[option]
            text.append(f"  {option:<{label_width}}  {bar} {counts[option]}\n", style="cyan")

        text.append("\n")
        for name, color, choice, reason in self.votes:
            text.append(f"{name}: ", style=f"bold {color}")
            if choice is None:
                text.append("(invalid vote)\n")
            else:
                text.append(choice)
                if reason:
                    text.append(f" — {reason}")
                text.append("\n")

        text.append("\nPress Esc to close.", style="dim")
        return text

    def action_close(self) -> None:
        self.dismiss(None)


class CouncilChat(App):
    """Talk to all five members of your AI council."""

    TITLE = "Council"
    CSS = CSS
    BINDINGS = [("ctrl+q", "quit", "Quit")]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            yield RichLog(id="chat-log", wrap=True, highlight=True, markup=True, auto_scroll=True)
            yield Static(id="side-panel")
        yield Input(id="user-input", placeholder=DEFAULT_PLACEHOLDER)

    def on_mount(self) -> None:
        self.ready = False

        # Match the OpenCode default theme's colours (see OPENCODE_THEME).
        self.register_theme(OPENCODE_THEME)
        self.theme = "opencode"

        # --- Discussion state ---
        self.discussion_id: str | None = None
        self.discussion_title: str = ""
        self.discussion_text: str = ""  # scribe's memory, part of the system prompt

        # --- Session state (one context window inside a discussion) ---
        self.transcript_lines: list[str] = []  # only the current session
        self.session_tokens: int = 0
        # Billed tokens reported by the API this session (for the cost display).
        self.session_input_tokens: int = 0
        self.session_output_tokens: int = 0

        self.round_start = 0
        self._warned_no_discussion = False
        self.side_panel_visible = False
        self.shared_files: set[str] = set()  # past discussions shared this session
        self._choice_future: asyncio.Future | None = None  # pending y/n answer

        try:
            self.config = load_config()
            self.client = get_client()
            self.model = self.config["member_model"]
            self.scribe_model = self.config.get("scribe_model", self.model)
            self.max_tokens = self.config.get("max_reply_tokens", 400)
            self.scribe_max_tokens = self.config.get("scribe_max_tokens", 1500)
            self.session_limit = self.config.get("session_token_limit", 12000)
            # Optional prices (rupees per 1M tokens). 0 = no cost display.
            self.price_input = self.config.get("price_input_per_m", 0)
            self.price_output = self.config.get("price_output_per_m", 0)
            self._colors = self.config.get("colors", {})

            # --- Private data folder (outside the repo, checked by store) ---
            self.data_dir = store.resolve_data_dir(self.config)
            self.data_dir.mkdir(parents=True, exist_ok=True)
            (self.data_dir / "discussions").mkdir(exist_ok=True)

            # --- Stable system-prompt parts: rules + about_me ---
            # (persona is inserted per member, map + discussion are appended)
            self.base_system_parts: list[str] = []
            for filename in ["council_rules.md", "about_me.md"]:
                p = PROJECT_ROOT / filename
                if p.exists():
                    self.base_system_parts.append(p.read_text().strip())
                else:
                    self.write_chat(f"[Warning]: {filename} not found", style="yellow")

            self.map_text = store.read_map_text(self.data_dir)

            scribe_path = PROJECT_ROOT / "scribe.md"
            self.scribe_prompt = scribe_path.read_text().strip() if scribe_path.exists() else ""
            if not self.scribe_prompt:
                self.write_chat("[Warning]: scribe.md not found", style="yellow")

            # --- Read all persona files up front ---
            self.persona_texts: dict[str, str] = {}
            for m in MEMBERS:
                p = PROJECT_ROOT / m["persona"]
                if p.exists():
                    self.persona_texts[m["name"]] = p.read_text().strip()
                else:
                    self.write_chat(f"[Warning]: {m['persona']} not found", style="yellow")

            self.ready = True
            self.write_chat(
                "Council started. All five members are listening. "
                "Use @name to address specific members (e.g. @critic @mentor).",
                style="grey",
            )
            self.write_chat(
                f"Data folder: {self.data_dir}   —   /new <title> to start a discussion, "
                "/help for commands.",
                style="grey",
            )
            self._update_side_panel()
            self.side_panel.display = self.side_panel_visible
            self.log_input.focus()

        except Exception as exc:
            self.write_chat(f"[Startup Error]: {exc}", style="red")
            self.log_input.disabled = True

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def chat_log(self) -> RichLog:
        return self.query_one("#chat-log", RichLog)

    @property
    def log_input(self) -> Input:
        return self.query_one("#user-input", Input)

    @property
    def side_panel(self) -> Static:
        return self.query_one("#side-panel", Static)

    # ------------------------------------------------------------------
    # Display helpers
    # ------------------------------------------------------------------

    def write_chat(self, text: str, style: str = "") -> None:
        """Write a styled message to the chat log."""
        self.chat_log.write(Text(text, style=style))

    def write_spacer(self) -> None:
        """Add an empty line between messages for visual separation."""
        self.chat_log.write(Text(""))

    def write_sender(self, label: str, text: str, color: str) -> None:
        """Write one chat line with a bold [label] followed by the message."""
        line = Text()
        line.append(f"[{label}]", style=f"bold {color}")
        line.append(f": {text}", style=color)
        self.chat_log.write(line)

    def _member_color(self, name: str) -> str:
        """Return the configured color for a member name, or 'white'."""
        for m in MEMBERS:
            if m["name"] == name:
                return self._colors.get(m["color_key"], "white")
        return "white"

    def _set_input_enabled(self, enabled: bool) -> None:
        """Enable/disable the input box, restoring focus when enabling.

        Disabling a focused widget makes it lose focus, so we must focus it
        again afterwards or the user cannot type.
        """
        self.log_input.disabled = not enabled
        if enabled:
            self.log_input.focus()

    def _update_side_panel(self) -> None:
        """Refresh the right-hand panel: members, discussion, tokens, cost."""
        title = self.discussion_title or "(none)"
        did = self.discussion_id or "—"
        session_rows = [f"~{self.session_tokens} tokens", f"limit {self.session_limit}"]
        if self.price_input or self.price_output:
            session_rows.append(f"cost ₹{self._session_cost():.4f}")
        panel = Text()
        for heading, rows in [
            ("Members", [m["name"] for m in MEMBERS]),
            ("Discussion", [title, did]),
            ("Session", session_rows),
        ]:
            panel.append(heading + "\n", style="bold")
            for row in rows:
                panel.append(f"  {row}\n")
            panel.append("\n")
        self.side_panel.update(panel)

    def _toggle_side_panel(self) -> None:
        """Show or hide the right-hand panel (members, discussion, tokens)."""
        self.side_panel_visible = not self.side_panel_visible
        self.side_panel.display = self.side_panel_visible
        self.write_chat(
            f"Side panel {'shown' if self.side_panel_visible else 'hidden'}.",
            style="grey",
        )

    # ------------------------------------------------------------------
    # @mention parsing
    # ------------------------------------------------------------------

    @staticmethod
    def parse_mentions(text: str) -> list[dict]:
        """Return members whose name appears as @name (case-insensitive).

        Returns a list of member dicts in MEMBERS order, empty if none.
        """
        mentioned_names: set[str] = set()
        for match in re.finditer(r"@(\w+)", text):
            tag = match.group(1).lower()
            for m in MEMBERS:
                if m["name"].lower() == tag:
                    mentioned_names.add(m["name"])
        return [m for m in MEMBERS if m["name"] in mentioned_names]

    # ------------------------------------------------------------------
    # System / user message builders
    # ------------------------------------------------------------------

    def build_system_message(self, member: dict) -> str:
        """System prompt for *one* member: shared parts + their persona.

        Order (stable for prompt caching):
            council_rules.md → persona file → about_me.md → map.md → discussion.md
        """
        parts = list(self.base_system_parts)  # rules, about_me
        parts.insert(1, self.persona_texts.get(member["name"], ""))
        if self.map_text:
            parts.append(self.map_text)
        if self.discussion_text:
            parts.append(self.discussion_text)
        return "\n\n".join(p for p in parts if p)

    def build_user_message(self, member_name: str) -> str:
        """Full user message: transcript lines + final 'Your turn' prompt.

        The max-tokens note helps the model self-regulate so it doesn't get
        cut off mid-response.
        """
        lines = list(self.transcript_lines)
        lines.append(f"Your turn, {member_name}. Keep replies under {self.max_tokens} tokens. Reply or PASS.")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Discussions and sessions
    # ------------------------------------------------------------------

    def _log(self, role: str, name: str, text: str) -> None:
        """Append one message to log.jsonl (skipped if no discussion open)."""
        if self.discussion_id:
            store.append_log(self.data_dir, self.discussion_id, {"role": role, "name": name, "text": text})

    def _recount_tokens(self) -> None:
        """Recompute the session token estimate and refresh the side panel."""
        combined = self.discussion_text + "\n" + "\n".join(self.transcript_lines)
        self.session_tokens = store.estimate_tokens(combined)
        self._update_side_panel()

    def _add_usage(self, reply: LLMReply) -> None:
        """Add one API reply's billed tokens to this session's running total."""
        self.session_input_tokens += reply.prompt_tokens
        self.session_output_tokens += reply.completion_tokens

    def _session_cost(self) -> float:
        """Estimated cost in rupees for this session's billed tokens.

        Config prices are rupees per 1M tokens, hence the divide by 1_000_000.
        """
        return (
            self.session_input_tokens * self.price_input
            + self.session_output_tokens * self.price_output
        ) / 1_000_000

    def _reload_map(self) -> None:
        self.map_text = store.read_map_text(self.data_dir)

    def _start_session(self, divider: bool = True) -> None:
        """Begin a fresh session: clear the transcript, draw a divider."""
        self.transcript_lines = []
        self.shared_files = set()
        self.session_input_tokens = 0
        self.session_output_tokens = 0
        if divider:
            self.write_chat("─── new session ───", style="grey italic")
            self.write_spacer()
        self._recount_tokens()

    def _activate_discussion(self, discussion_id: str) -> None:
        """Make a discussion active and start a session from its memory."""
        self.discussion_id = discussion_id
        entry = next((e for e in store.read_map(self.data_dir) if e["id"] == discussion_id), None)
        self.discussion_title = entry["title"] if entry else discussion_id
        self.discussion_text = store.load_discussion(self.data_dir, discussion_id)
        self._reload_map()
        self._warned_no_discussion = False
        self._start_session(divider=False)
        self.write_chat(f"Opened discussion: {self.discussion_title}  ({discussion_id})", style="grey")
        self.write_spacer()

    def _new_discussion(self, title: str) -> None:
        discussion_id = store.new_discussion(self.data_dir, title)
        store.write_map_entry(self.data_dir, discussion_id, title, "no description yet")
        self._activate_discussion(discussion_id)
        self._log("system", "app", f"Started discussion {discussion_id}: {title}")

    # ------------------------------------------------------------------
    # Round mechanics
    # ------------------------------------------------------------------

    def _get_rotated_members(self) -> list[dict]:
        """Return MEMBERS rotated so self.round_start is first."""
        n = len(MEMBERS)
        return [MEMBERS[(self.round_start + i) % n] for i in range(n)]

    async def _ask_with_retry(self, call):
        """Run one API call, retrying once if the failure looks temporary.

        `call` is a zero-argument function returning an awaitable, so it can be
        invoked again for the retry (network blip, 429, 5xx).
        """
        try:
            return await call()
        except Exception as exc:
            if not is_transient(exc):
                raise
            self.write_chat("(API hiccup — retrying once…)", style="dim")
            await asyncio.sleep(1.5)
            return await call()

    async def call_member(self, member: dict) -> str | None:
        """Call one member and return their trimmed reply text.

        Returns None if the API call failed (error already shown to the user).
        """
        system = self.build_system_message(member)
        user = self.build_user_message(member["name"])

        messages: list[dict] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

        def ask(msgs: list[dict]):
            return asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.max_tokens),
                self.client,
                self.model,
                msgs,
            )

        try:
            reply = await self._ask_with_retry(lambda: ask(messages))
        except ReplyTruncatedError:
            # The reply was cut off before any text. Ask once more, briefly.
            brief = user + "\n\n(Reply in 2 short sentences. Be brief.)"
            try:
                reply = await self._ask_with_retry(lambda: ask([
                    {"role": "system", "content": system},
                    {"role": "user", "content": brief},
                ]))
            except Exception:
                self.write_chat(
                    f"({member['name']}'s reply ran too long and was skipped.)",
                    style="dim",
                )
                return None
        except Exception as exc:
            self.write_chat(
                f"[Error calling {member['name']}]: {describe_error(exc)}", style="red"
            )
            return None

        self._add_usage(reply)
        return reply.text.strip()

    # ------------------------------------------------------------------
    # Past-discussion requests
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_requests(reply: str) -> tuple[str, list[str]]:
        """Split a reply into (text with tags removed, unique requested ids).

        Members ask to read a past discussion by ending a reply with
        `[REQUEST_DISCUSSION: <id>]`. The tag is never shown to the user.
        """
        ids: list[str] = []
        for match in REQUEST_RE.finditer(reply):
            requested = match.group(1).strip()
            if requested and requested not in ids:
                ids.append(requested)
        clean = REQUEST_RE.sub("", reply)
        clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
        return clean, ids

    async def _next_user_line(self, prompt: str, placeholder: str) -> str:
        """Show a prompt and return the next line the user types.

        We create a Future and let `on_input_submitted` resolve it, so we can
        pause a command and wait for an answer (used by y/n and poll voting).
        """
        self.write_chat(prompt, style="yellow")
        self.write_spacer()
        self.log_input.placeholder = placeholder

        loop = asyncio.get_running_loop()
        self._choice_future = loop.create_future()
        self._set_input_enabled(True)
        answer = await self._choice_future

        self.log_input.placeholder = DEFAULT_PLACEHOLDER
        return answer.strip()

    async def _ask_yes_no(self, prompt: str) -> bool:
        """Show a question and wait for a y/n answer.

        Anything that is not y/n makes us ask again instead of guessing.
        """
        while True:
            answer = (await self._next_user_line(prompt, "y or n, then Enter…")).lower()
            if answer in ("y", "yes"):
                self._set_input_enabled(False)
                return True
            if answer in ("n", "no"):
                self._set_input_enabled(False)
                return False
            self.write_chat("Please answer y or n.", style="yellow")
            self.write_spacer()

    async def _handle_requests(self, member: dict, ids: list[str]) -> None:
        """Ask about each requested discussion; share the ones the user allows."""
        known = {e["id"] for e in store.read_map(self.data_dir)}
        approved: list[str] = []

        for discussion_id in ids:
            if discussion_id not in known:
                self.write_chat(f'No discussion with id "{discussion_id}" — skipping.', style="dim")
                continue
            if discussion_id in self.shared_files:
                self.write_chat(f'"{discussion_id}" is already shared this session.', style="dim")
                continue

            allowed = await self._ask_yes_no(
                f'{member["name"]} wants to read "{discussion_id}". Allow? (y/n)'
            )
            if allowed:
                content = store.load_discussion(self.data_dir, discussion_id)
                self.transcript_lines.append(f"[Shared file: {discussion_id}]\n{content}")
                self.shared_files.add(discussion_id)
                approved.append(discussion_id)
                self.write_chat(f'Shared "{discussion_id}" with {member["name"]}.', style="grey italic")
                self.write_spacer()
            else:
                self.transcript_lines.append(f"[User declined access to {discussion_id}]")
                self.write_chat(f'Declined "{discussion_id}".', style="grey italic")
                self.write_spacer()

        # Now that the shared file is in the transcript, let the member use it.
        if approved:
            reply = await self.call_member(member)
            if reply:
                self.write_sender(member["name"], reply, self._member_color(member["name"]))
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {reply}")
                self._log("member", member["name"], reply)

    # ------------------------------------------------------------------
    # Blind polls
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_poll_args(raw: str) -> tuple[str, list[str]] | None:
        """Split '/poll Question? | A | B' into (question, options).

        Returns None if there is no question or fewer than two options.
        """
        parts = [p.strip() for p in raw.split("|")]
        if not parts or not parts[0]:
            return None
        options = [p for p in parts[1:] if p]
        if len(options) < 2:
            return None
        return parts[0], options

    @staticmethod
    def _match_option(text: str, options: list[str]) -> str | None:
        """Map a free-form answer (number, letter, text) onto one option.

        Returns the matching option, or None if it cannot be matched safely.
        """
        answer = text.strip().lower()
        if not answer:
            return None
        if answer.isdigit():
            index = int(answer) - 1
            return options[index] if 0 <= index < len(options) else None
        for option in options:
            if option.lower() == answer:
                return option
        if len(answer) == 1 and answer.isalpha():
            index = ord(answer) - ord("a")
            return options[index] if 0 <= index < len(options) else None
        hits = [o for o in options if answer in o.lower() or o.lower() in answer]
        return hits[0] if len(hits) == 1 else None

    @staticmethod
    def _parse_poll_json(reply: str) -> dict | None:
        """Pull a {'vote': ..., 'reason': ...} object out of a reply.

        Tolerates code fences and stray text around the JSON. Returns None if
        no usable object is found.
        """
        cleaned = reply.strip()
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or "vote" not in data:
            return None
        return data

    async def _poll_member(self, member: dict, question: str, options: list[str]) -> dict | None:
        """Ask one member to vote and return their parsed JSON (or None).

        The poll instruction is built from the session transcript only, so a
        member never sees anyone else's vote. Invalid output is retried once.
        """
        system = self.build_system_message(member)
        instruction = (
            "\n".join(self.transcript_lines)
            + f"\n\n[Poll] {question}"
            + "\nOptions: " + " | ".join(options)
            + "\n\nReply with JSON only, no code fences, nothing else: "
            '{"vote": "<one of the options>", "reason": "<one short line>"}'
        )

        def ask(user_content: str):
            return asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.max_tokens),
                self.client,
                self.model,
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_content},
                ],
            )

        for attempt in range(2):
            try:
                reply = await self._ask_with_retry(lambda: ask(instruction))
            except Exception as exc:
                if attempt == 0:
                    continue  # retry once (e.g. a truncated reasoning reply)
                self.write_chat(
                    f"[Error polling {member['name']}]: {describe_error(exc)}", style="red"
                )
                return None

            self._add_usage(reply)
            parsed = self._parse_poll_json(reply.text)
            if parsed is not None:
                return parsed

            if attempt == 0:
                instruction += "\n\n(Your last reply was not valid. Reply with the JSON object only.)"

        return None

    async def _ask_poll_vote(self, question: str, options: list[str]) -> str:
        """Ask the user to vote before the reveal; repeat until it is valid."""
        listing = "\n".join(f"  {i + 1}) {o}" for i, o in enumerate(options))
        while True:
            answer = await self._next_user_line(
                f"Poll: {question}\n{listing}\nYour vote (number or text):",
                "your vote…",
            )
            chosen = self._match_option(answer, options)
            if chosen:
                self._set_input_enabled(False)
                return chosen
            self.write_chat("Not one of the options — try again.", style="yellow")
            self.write_spacer()

    @staticmethod
    def _format_poll_block(
        question: str,
        options: list[str],
        votes: list[tuple[str, str, str | None, str]],
    ) -> str:
        """Compact poll + result block kept in the session (for scribe/members)."""
        counts = {o: 0 for o in options}
        lines = [f"[Poll] {question}", f"- options: {' | '.join(options)}"]

        vote_bits: list[str] = []
        for name, _color, choice, _reason in votes:
            if choice is None:
                vote_bits.append(f"{name}=invalid")
            else:
                counts[choice] += 1
                vote_bits.append(f"{name}={choice}")
        lines.append("- votes: " + ", ".join(vote_bits))
        lines.append("- tally: " + ", ".join(f"{o} {counts[o]}" for o in options))
        return "\n".join(lines)

    async def run_poll(self, raw: str) -> None:
        """Run a blind poll: user votes, each member votes privately, then reveal."""
        parsed = self._parse_poll_args(raw)
        if not parsed:
            self.write_chat(POLL_USAGE, style="yellow")
            return
        question, options = parsed

        self.write_chat(f"Poll: {question}", style="bold")
        self.write_chat(
            "  " + "  |  ".join(f"{i + 1}) {o}" for i, o in enumerate(options)),
            style="grey",
        )
        self.write_spacer()

        # 1. The user votes first. Their vote is not shown to the members.
        user_vote = await self._ask_poll_vote(question, options)
        self.write_sender("You", f"{user_vote} (vote)", self._colors.get("user", "white"))
        self.write_spacer()

        # 2. Ask each member privately, collecting votes without sharing them.
        self.write_chat("Members are voting (blind)…", style="grey italic")
        self.write_spacer()
        member_votes: list[tuple[str, str, str | None, str]] = []
        for member in MEMBERS:
            data = await self._poll_member(member, question, options)
            color = self._member_color(member["name"])
            if data is None:
                member_votes.append((member["name"], color, None, ""))
            else:
                choice = self._match_option(str(data.get("vote", "")), options)
                reason = str(data.get("reason", "")).strip()
                member_votes.append((member["name"], color, choice, reason))

        user_row = ("You", self._colors.get("user", "white"), user_vote, "")
        all_votes = [user_row] + member_votes

        # 3. Reveal everyone's votes together.
        self.push_screen(
            PollResults(question, options, all_votes),
            lambda _result: self._set_input_enabled(True),
        )

        # 4. Keep the poll + result in the session so members and the scribe know.
        block = self._format_poll_block(question, options, all_votes)
        self.transcript_lines.append(block)
        self._log("system", "poll", block)
        self._recount_tokens()

    # ------------------------------------------------------------------
    # Scribe
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_scribe_output(output: str) -> tuple[str, str]:
        """Split scribe output into (memory markdown, one-line map description)."""
        lines = output.strip().splitlines()
        body = output.strip()
        description = ""
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].strip().upper().startswith("MAP:"):
                description = lines[i].split(":", 1)[1].strip()
                body = "\n".join(lines[:i]).strip()
                break
        return body, (description or "no description yet")

    async def run_scribe(self) -> None:
        """Rewrite discussion.md from the session, then start a new session."""
        if not self.discussion_id:
            self.write_chat("[Scribe]: no discussion open — nothing to save.", style="grey italic")
            return
        if not self.transcript_lines:
            self.write_chat("[Scribe]: nothing new to save.", style="grey italic")
            return
        if not self.scribe_prompt:
            self.write_chat("[Scribe]: scribe.md is missing — cannot save.", style="red")
            return

        self.log_input.disabled = True
        self.write_chat("[Scribe]: updating the discussion memory…", style="grey italic")

        user_message = (
            "[Previous discussion memory]\n"
            f"{self.discussion_text or '(empty)'}\n\n"
            "[Session transcript]\n"
            + "\n".join(self.transcript_lines)
            + f"\n\nWrite the new discussion memory for \"{self.discussion_id}\", "
            "then finish with the MAP: line."
        )
        messages = [
            {"role": "system", "content": self.scribe_prompt},
            {"role": "user", "content": user_message},
        ]

        try:
            reply = await self._ask_with_retry(
                lambda: asyncio.get_running_loop().run_in_executor(
                    None,
                    partial(call_llm, max_tokens=self.scribe_max_tokens),
                    self.client,
                    self.scribe_model,
                    messages,
                )
            )
        except Exception as exc:
            self.write_chat(f"[Scribe error]: {describe_error(exc)}", style="red")
            self._set_input_enabled(True)
            return

        self._add_usage(reply)
        body, description = self._parse_scribe_output(reply.text)
        store.save_discussion(self.data_dir, self.discussion_id, body)
        store.write_map_entry(self.data_dir, self.discussion_id, self.discussion_title, description)
        self._log("system", "scribe", "discussion.md updated")
        self.discussion_text = body

        self.write_chat("[Scribe]: memory updated, previous version saved to history/.", style="grey italic")
        self._start_session()
        self._set_input_enabled(True)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def handle_command(self, raw: str) -> None:
        self.write_chat(f"> {raw}", style="grey")
        parts = raw.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""

        if command == "/help":
            self.write_chat(HELP_TEXT, style="grey")
        elif command == "/new":
            if not argument:
                self.write_chat("Usage: /new <title>", style="yellow")
            else:
                self._new_discussion(argument)
        elif command == "/open":
            self._show_picker()
        elif command == "/poll":
            if not argument:
                self.write_chat(POLL_USAGE, style="yellow")
            else:
                await self.run_poll(argument)
        elif command == "/end":
            await self.run_scribe()
        elif command == "/tokens":
            lines = [
                f"~{self.session_tokens} tokens of context (memory + messages), "
                f"limit {self.session_limit}.",
                f"billed this session: {self.session_input_tokens} in / "
                f"{self.session_output_tokens} out.",
            ]
            if self.price_input or self.price_output:
                lines.append(f"estimated cost: ₹{self._session_cost():.4f}")
            self.write_chat("\n".join(lines), style="grey")
        elif command == "/history":
            await self._show_history()
        elif command == "/sidebar":
            self._toggle_side_panel()
        else:
            self.write_chat(f"Unknown command: {command}  (try /help)", style="yellow")
        self.write_spacer()

    async def _show_history(self) -> None:
        """List earlier versions of the memory and offer to restore one.

        Every scribe rewrite backs up the old discussion.md to history/. This
        lets the user put one of those back. The current version is backed up
        too, so a restore can itself be undone.
        """
        if not self.discussion_id:
            self.write_chat("No discussion open — nothing to show.", style="yellow")
            return

        backups = store.list_history(self.data_dir, self.discussion_id)
        if not backups:
            self.write_chat("No earlier versions saved yet.", style="grey")
            return

        self.write_chat(f"Earlier versions of discussion.md ({len(backups)}):", style="grey")
        for i, path in enumerate(backups, start=1):
            self.write_chat(f"  {i}) {path.name}", style="grey")

        answer = await self._next_user_line(
            "Restore which one? (number, or Enter to cancel)",
            "number or Enter…",
        )
        self._set_input_enabled(False)
        try:
            if not answer:
                self.write_chat("Cancelled.", style="grey italic")
                return
            if not answer.isdigit() or not (1 <= int(answer) <= len(backups)):
                self.write_chat("Not a valid number — cancelled.", style="yellow")
                return

            chosen = backups[int(answer) - 1]
            allowed = await self._ask_yes_no(
                f'Restore "{chosen.name}"? The current memory is saved first. (y/n)'
            )
            if not allowed:
                self.write_chat("Cancelled.", style="grey italic")
                return

            store.restore_history(self.data_dir, self.discussion_id, chosen)
            self.discussion_text = store.load_discussion(self.data_dir, self.discussion_id)
            self._recount_tokens()
            self.write_chat(f'Restored "{chosen.name}" into discussion.md.', style="grey italic")
        finally:
            self._set_input_enabled(True)

    def _show_picker(self) -> None:
        """List past discussions in a modal; activate the chosen one."""
        entries = store.read_map(self.data_dir)
        if not entries:
            self.write_chat("No discussions yet — use /new <title>.", style="yellow")
            return
        self.push_screen(DiscussionPicker(entries), self._on_discussion_picked)

    def _on_discussion_picked(self, discussion_id: str | None) -> None:
        if discussion_id:
            self._activate_discussion(discussion_id)
            self.write_spacer()
        self._set_input_enabled(True)

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        user_text = event.value.strip()
        if not user_text or not self.ready:
            return

        self.log_input.value = ""

        # --- A pending y/n question consumes this line as the answer ---
        if self._choice_future is not None and not self._choice_future.done():
            future, self._choice_future = self._choice_future, None
            future.set_result(user_text)
            return

        # --- Commands start with "/" and never reach the members ---
        if user_text.startswith("/"):
            await self.handle_command(user_text)
            return

        if not self.discussion_id and not self._warned_no_discussion:
            self.write_chat(
                "No discussion open — this chat is not being saved. Use /new <title> to start one.",
                style="yellow",
            )
            self._warned_no_discussion = True

        self.log_input.disabled = True

        # --- Show user's message ---
        user_color = self._colors.get("user", "white")
        self.write_sender("You", user_text, user_color)
        self.write_spacer()
        self.transcript_lines.append(f"[User]: {user_text}")
        self._log("user", "User", user_text)

        # --- Determine which members respond this round ---
        mentioned = self.parse_mentions(user_text)
        if mentioned:
            active = mentioned
            may_pass = False  # @mentioned members must reply
        else:
            active = self._get_rotated_members()
            may_pass = True  # unnamed members may PASS

        # --- Round loop: call each active member sequentially ---
        passes: list[str] = []
        for member in active:
            member_color = self._member_color(member["name"])
            reply = await self.call_member(member)

            if reply is None:
                continue  # API error already shown

            if may_pass and reply == "PASS":
                passes.append(member["name"])
                continue

            # Hide any [REQUEST_DISCUSSION: <id>] tags from what we show.
            clean_reply, requests = self._extract_requests(reply)
            if not clean_reply:
                text = "(empty response)"
                self.write_sender(member["name"], text, "grey italic")
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {text}")
                self._log("member", member["name"], text)
            else:
                self.write_sender(member["name"], clean_reply, member_color)
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {clean_reply}")
                self._log("member", member["name"], clean_reply)

            # Offer any past discussions this member asked to read.
            if requests:
                await self._handle_requests(member, requests)

        # --- Show one dim line per round with who passed ---
        if passes:
            pass_line = f"passed: {', '.join(passes)}"
            self.write_chat(pass_line, style="grey italic")
            self.write_spacer()
            self.transcript_lines.append(f"[{pass_line}]")
            self._log("system", "app", pass_line)

        # --- Rotate start for next round ---
        self.round_start = (self.round_start + 1) % len(MEMBERS)

        self._recount_tokens()

        # --- Scribe automatically when the session gets too big ---
        if self.discussion_id and self.session_tokens > self.session_limit:
            self.write_chat(
                f"Session reached ~{self.session_tokens} tokens (limit {self.session_limit}).",
                style="grey italic",
            )
            await self.run_scribe()

        self._set_input_enabled(True)

    # ------------------------------------------------------------------
    # Quitting
    # ------------------------------------------------------------------

    async def action_quit(self) -> None:
        """Save with the scribe before leaving, if a discussion is open."""
        if self.ready and self.discussion_id and self.transcript_lines:
            await self.run_scribe()
        self.exit()


def main() -> None:
    CouncilChat().run()


if __name__ == "__main__":
    main()
