"""
Phase 1: Minimal Textual chat with the Architect.

Runs a single-member council chat where you talk to the Architect.
The system prompt is built from council_rules.md + personas/architect.md
+ about_me.md, exactly as specified in AGENTS.md.
"""

import asyncio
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


class CouncilChat(App):
    """Talk to the Architect member of your AI council."""

    TITLE = "Council"
    CSS = CSS

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield RichLog(id="chat-log", wrap=True, highlight=True, markup=True, auto_scroll=True)
        yield Input(id="user-input", placeholder="Talk to the Architect...")

    def on_mount(self) -> None:
        self.ready = False
        self.messages: list[dict] = []

        try:
            self.config = load_config()
            self.client = get_client()
            self.model = self.config["member_model"]
            self.max_tokens = self.config.get("max_reply_tokens", 400)
            self._colors = self.config.get("colors", {})

            # --- Build system prompt ---
            # Order matches AGENTS.md: council_rules + persona + about_me + map + discussion
            parts: list[str] = []
            for filename in [
                "council_rules.md",
                "personas/architect.md",
                "about_me.md",
            ]:
                p = Path(filename)
                if p.exists():
                    parts.append(p.read_text().strip())
                else:
                    self.write_chat(f"[Warning]: {filename} not found", style="yellow")

            # Optional: map.md — may not exist yet
            map_path = Path("map.md")
            if map_path.exists():
                parts.append(map_path.read_text().strip())

            system_content = "\n\n".join(parts)
            self.messages.append({"role": "system", "content": system_content})

            self.ready = True
            self.write_chat(
                "Council started. The Architect is listening. (Double-click text to select it for copying)", style="grey"
            )
            self.log_input.focus()

        except Exception as exc:
            self.write_chat(f"[Startup Error]: {exc}", style="red")
            self.log_input.disabled = True

    @property
    def chat_log(self) -> RichLog:
        return self.query_one("#chat-log", RichLog)

    @property
    def log_input(self) -> Input:
        return self.query_one("#user-input", Input)

    def write_chat(self, text: str, style: str = "") -> None:
        """Write a styled message to the chat log."""
        self.chat_log.write(Text(text, style=style))

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        user_text = event.value.strip()
        if not user_text or not self.ready:
            return

        self.log_input.value = ""
        self.log_input.disabled = True

        # --- Show user message ---
        user_color = self._colors.get("user", "white")
        self.write_chat(f"[You]: {user_text}", style=user_color)
        self.messages.append({"role": "user", "content": user_text})

        # --- Call LLM (in a thread so the UI stays responsive) ---
        try:
            reply = await asyncio.get_running_loop().run_in_executor(
                None,
                partial(call_llm, max_tokens=self.max_tokens),
                self.client,
                self.model,
                self.messages,
            )
        except Exception as exc:
            self.write_chat(f"[Error]: {exc}", style="red")
            self.log_input.disabled = False
            return

        # --- Show Architect's reply ---
        if not reply:
            self.write_chat("[Architect]: (empty response)", style="grey italic")
        else:
            arch_color = self._colors.get("architect", "cyan")
            self.write_chat(f"[Architect]: {reply}", style=arch_color)
            self.messages.append({"role": "assistant", "content": reply})

        self.log_input.disabled = False


def main() -> None:
    CouncilChat().run()


if __name__ == "__main__":
    main()
