"""
Phase 2: All five council members with round loop, rotation, PASS handling,
@mentions, and per-member colors.

The council (Architect, Dreamer, Critic, Pragmatist, Mentor) takes turns
responding to the user and to each other in rotating order so every member
sometimes gets to react to the others.
"""

import asyncio
import re
from functools import partial
from pathlib import Path

from rich.text import Text
from textual.app import App, ComposeResult
from textual.widgets import Header, RichLog, Input

from src.config import load_config
from src.llm import get_client, call_llm

CSS = """
Input {
    dock: bottom;
}
"""

# Neutral ordering — every round rotates by +1 so order changes.
MEMBERS = [
    {"name": "Architect", "persona": "personas/architect.md", "color_key": "architect"},
    {"name": "Dreamer", "persona": "personas/dreamer.md", "color_key": "dreamer"},
    {"name": "Critic", "persona": "personas/critic.md", "color_key": "critic"},
    {"name": "Pragmatist", "persona": "personas/pragmatist.md", "color_key": "pragmatist"},
    {"name": "Mentor", "persona": "personas/mentor.md", "color_key": "mentor"},
]


class CouncilChat(App):
    """Talk to all five members of your AI council."""

    TITLE = "Council"
    CSS = CSS

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield RichLog(id="chat-log", wrap=True, highlight=True, markup=True, auto_scroll=True)
        yield Input(id="user-input", placeholder="Message the council…")

    def on_mount(self) -> None:
        self.ready = False
        # Flat chronological transcript lines, e.g. "[User]: hello", "[Architect]: hi"
        self.transcript_lines: list[str] = []
        # Index into MEMBERS; rotates +1 each round so everyone leads sometimes
        self.round_start = 0

        try:
            self.config = load_config()
            self.client = get_client()
            self.model = self.config["member_model"]
            self.max_tokens = self.config.get("max_reply_tokens", 400)
            self._colors = self.config.get("colors", {})

            # --- Load shared system parts (everything except the persona) ---
            self.shared_system_parts: list[str] = []
            for filename in [
                "council_rules.md",
                # persona inserted here per-member call
                "about_me.md",
            ]:
                p = Path(filename)
                if p.exists():
                    self.shared_system_parts.append(p.read_text().strip())
                else:
                    self.write_chat(f"[Warning]: {filename} not found", style="yellow")

            # Optional: map.md — may not exist yet
            map_path = Path("map.md")
            if map_path.exists():
                self.shared_system_parts.append(map_path.read_text().strip())

            # --- Read all persona files up front ---
            self.persona_texts: dict[str, str] = {}
            for m in MEMBERS:
                p = Path(m["persona"])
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
        parts = list(self.shared_system_parts)
        # Insert the persona right after council_rules (index 0 → position 1)
        persona = self.persona_texts.get(member["name"], "")
        parts.insert(1, persona)
        return "\n\n".join(parts)

    def build_user_message(self, member_name: str) -> str:
        """Full user message: transcript lines + final 'Your turn' prompt.

        The max-tokens note helps the model self-regulate so it doesn't get
        cut off mid-response.
        """
        lines = list(self.transcript_lines)
        lines.append(f"Your turn, {member_name}. Keep replies under {self.max_tokens} tokens. Reply or PASS.")
        return "\n".join(lines)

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

        try:
            reply = await asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.max_tokens),
                self.client,
                self.model,
                messages,
            )
        except Exception as exc:
            self.write_chat(f"[Error calling {member['name']}]: {exc}", style="red")
            return None

        return reply.strip()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        user_text = event.value.strip()
        if not user_text or not self.ready:
            return

        self.log_input.value = ""
        self.log_input.disabled = True

        # --- Show user's message ---
        user_color = self._colors.get("user", "white")
        self.write_chat(f"[You]: {user_text}", style=user_color)
        self.write_spacer()
        self.transcript_lines.append(f"[User]: {user_text}")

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
                self.write_chat(f"[{member['name']}]: (empty response)", style="grey italic")
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: (empty response)")
            else:
                self.write_chat(f"[{member['name']}]: {reply}", style=member_color)
                self.write_spacer()
                self.transcript_lines.append(f"[{member['name']}]: {reply}")

        # --- Show one dim line per round with who passed ---
        if passes:
            self.write_chat(f"passed: {', '.join(passes)}", style="grey italic")
            self.write_spacer()

        # --- Rotate start for next round ---
        self.round_start = (self.round_start + 1) % len(MEMBERS)

        self.log_input.disabled = False


def main() -> None:
    CouncilChat().run()


if __name__ == "__main__":
    main()
