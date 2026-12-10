"""
Phase 3: discussions on disk, session token counting, and the scribe.

Builds on phase 2 (all five members, rotation, PASS, @mentions) and adds:

- `/new <title>`  start a discussion (folder, discussion.md, log.jsonl)
- `/open`         pick a past discussion from a modal list
- `/end`          run the scribe now and start a new session
- `/tokens`       show the current session's token estimate
- `/help`         list commands

Private data lives outside the repo (see src/store.py). When a session grows
past `session_token_limit`, the scribe rewrites discussion.md, the old copy is
backed up to history/, and a fresh session starts from the new memory.
"""

import asyncio
import re
from functools import partial
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal
from textual.screen import ModalScreen
from textual.widgets import Header, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from src.config import load_config
from src.llm import get_client, call_llm, ReplyTruncatedError
from src import store

CSS = """
Input {
    dock: bottom;
}

Horizontal {
    height: 1fr;
}

#chat-log {
    width: 1fr;
}

#side-panel {
    width: 34;
    padding: 0 1;
    border-left: solid $panel;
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
    "  /end           save with the scribe and start a new session\n"
    "  /tokens        show this session's token estimate\n"
    "  /sidebar       show or hide the side panel\n"
    "  /help          show this help\n"
    "  @name          address specific members (e.g. @critic @mentor)"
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
        yield Input(id="user-input", placeholder="Message the council…  (/help for commands)")

    def on_mount(self) -> None:
        self.ready = False

        # --- Discussion state ---
        self.discussion_id: str | None = None
        self.discussion_title: str = ""
        self.discussion_text: str = ""  # scribe's memory, part of the system prompt

        # --- Session state (one context window inside a discussion) ---
        self.transcript_lines: list[str] = []  # only the current session
        self.session_tokens: int = 0

        self.round_start = 0
        self._warned_no_discussion = False
        self.side_panel_visible = False

        try:
            self.config = load_config()
            self.client = get_client()
            self.model = self.config["member_model"]
            self.scribe_model = self.config.get("scribe_model", self.model)
            self.max_tokens = self.config.get("max_reply_tokens", 400)
            self.scribe_max_tokens = self.config.get("scribe_max_tokens", 1500)
            self.session_limit = self.config.get("session_token_limit", 12000)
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
        """Refresh the right-hand panel: members, discussion, token count."""
        title = self.discussion_title or "(none)"
        did = self.discussion_id or "—"
        lines = [
            "Members",
            *[f"  {m['name']}" for m in MEMBERS],
            "",
            "Discussion",
            f"  {title}",
            f"  {did}",
            "",
            "Session",
            f"  ~{self.session_tokens} tokens",
            f"  limit {self.session_limit}",
        ]
        self.side_panel.update("\n".join(lines))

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

    def _reload_map(self) -> None:
        self.map_text = store.read_map_text(self.data_dir)

    def _start_session(self, divider: bool = True) -> None:
        """Begin a fresh session: clear the transcript, draw a divider."""
        self.transcript_lines = []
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

        def ask(msgs: list[dict]) -> str:
            return asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.max_tokens),
                self.client,
                self.model,
                msgs,
            )

        try:
            reply = await ask(messages)
        except ReplyTruncatedError:
            # The reply was cut off before any text. Ask once more, briefly.
            brief = user + "\n\n(Reply in 2 short sentences. Be brief.)"
            try:
                reply = await ask([
                    {"role": "system", "content": system},
                    {"role": "user", "content": brief},
                ])
            except Exception:
                self.write_chat(
                    f"({member['name']}'s reply ran too long and was skipped.)",
                    style="dim",
                )
                return None
        except Exception as exc:
            self.write_chat(f"[Error calling {member['name']}]: {exc}", style="red")
            return None

        return reply.strip()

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
            output = await asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.scribe_max_tokens),
                self.client,
                self.scribe_model,
                messages,
            )
        except Exception as exc:
            self.write_chat(f"[Scribe error]: {exc}", style="red")
            self._set_input_enabled(True)
            return

        body, description = self._parse_scribe_output(output)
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
        elif command == "/end":
            await self.run_scribe()
        elif command == "/tokens":
            self.write_chat(
                f"~{self.session_tokens} tokens in this session "
                f"(memory + messages), limit {self.session_limit}.",
                style="grey",
            )
        elif command == "/sidebar":
            self._toggle_side_panel()
        else:
            self.write_chat(f"Unknown command: {command}  (try /help)", style="yellow")
        self.write_spacer()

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
        self.write_chat(f"[You]: {user_text}", style=user_color)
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

            if not reply:
                text = "(empty response)"
                self.write_chat(f"[{member['name']}]: {text}", style="grey italic")
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {text}")
                self._log("member", member["name"], text)
            else:
                self.write_chat(f"[{member['name']}]: {reply}", style=member_color)
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {reply}")
                self._log("member", member["name"], reply)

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
