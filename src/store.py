"""Phase 3: on-disk storage for discussions.

All private chat data lives OUTSIDE the git repo, in a sibling folder
(default: ../council_data). Nothing here ever writes inside the council/
folder — `resolve_data_dir` refuses to start if it would.

Layout under the data folder:

    <data_dir>/
    ├── map.md                     # one line per discussion
    └── discussions/<id>/
        ├── discussion.md          # scribe's compact memory
        ├── log.jsonl              # every message ever (never sent to the AI)
        └── history/<timestamp>.md # previous versions of discussion.md
"""

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

# The council repo itself = parent of this file's parent (src/ -> council/).
REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_DATA_DIR = "../council_data"

# Sections the scribe writes; used for the empty starter file.
_SECTIONS = [
    "Topic",
    "Current state",
    "What the user shared",
    "Members' positions",
    "Key exchanges",
    "Decisions",
    "Poll results",
    "Open questions",
    "Action items",
]


# ----------------------------------------------------------------------
# Paths
# ----------------------------------------------------------------------

def resolve_data_dir(config: dict[str, Any]) -> Path:
    """Return the absolute data folder from config, creating nothing yet.

    Relative paths are resolved against the repo root, so the app works no
    matter which directory you launch it from.

    Refuses (raises ValueError) if the folder would land inside the repo,
    so private chats can never be committed or pushed by accident.
    """
    raw = config.get("data_dir", DEFAULT_DATA_DIR)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    path = path.resolve()

    if path == REPO_ROOT or REPO_ROOT in path.parents:
        raise ValueError(
            f"data_dir points inside the council repo ({path}).\n"
            f"Private chat data must live outside the repo, e.g. "
            f"data_dir = \"../council_data\" in config.toml."
        )
    return path


def discussion_dir(data_dir: Path, discussion_id: str) -> Path:
    """Folder that holds one discussion's files."""
    return data_dir / "discussions" / discussion_id


# ----------------------------------------------------------------------
# Creating and finding discussions
# ----------------------------------------------------------------------

def _slugify(title: str) -> str:
    """Turn a title into a safe folder name: lowercase, dashes, no symbols."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug or "discussion"


def new_discussion(data_dir: Path, title: str) -> str:
    """Create a fresh discussion folder and starter memory. Returns its id.

    The id is date + slug (e.g. "2026-12-11-starting-a-business"), with
    "-2", "-3"… appended if that id is already taken.
    """
    base = f"{date.today().isoformat()}-{_slugify(title)}"
    discussion_id = base
    counter = 2
    while discussion_dir(data_dir, discussion_id).exists():
        discussion_id = f"{base}-{counter}"
        counter += 1

    folder = discussion_dir(data_dir, discussion_id)
    (folder / "history").mkdir(parents=True, exist_ok=True)
    (folder / "log.jsonl").touch()
    (folder / "discussion.md").write_text(_starter_memory(title))
    return discussion_id


def _starter_memory(title: str) -> str:
    """Empty discussion.md so the scribe has a valid file to merge into."""
    lines = [f"## {_SECTIONS[0]}", title, ""]
    for section in _SECTIONS[1:]:
        lines += [f"## {section}", "none yet", ""]
    return "\n".join(lines).rstrip() + "\n"


# ----------------------------------------------------------------------
# map.md
# ----------------------------------------------------------------------

def read_map(data_dir: Path) -> list[dict[str, str]]:
    """Parse map.md into a list of {id, title, description, updated}.

    Lines look like:  - <id> | <title> | <description> | updated <date>
    """
    map_file = data_dir / "map.md"
    if not map_file.exists():
        return []

    entries: list[dict[str, str]] = []
    for line in map_file.read_text().splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        parts = [p.strip() for p in line[2:].split(" | ")]
        if len(parts) < 4:
            continue
        entries.append(
            {
                "id": parts[0],
                "title": parts[1],
                "description": " | ".join(parts[2:-1]),
                "updated": parts[-1],
            }
        )
    return entries


def _clean_field(text: str) -> str:
    """Keep a map.md line one line long and pipe-safe."""
    return " ".join(text.replace("|", "/").split())


def write_map_entry(data_dir: Path, discussion_id: str, title: str, description: str) -> None:
    """Add or update this discussion's line in map.md."""
    data_dir.mkdir(parents=True, exist_ok=True)
    map_file = data_dir / "map.md"

    new_line = (
        f"- {discussion_id} | {_clean_field(title)} | {_clean_field(description)} "
        f"| updated {date.today().isoformat()}"
    )

    lines = map_file.read_text().splitlines() if map_file.exists() else []
    for i, line in enumerate(lines):
        if line.strip().startswith(f"- {discussion_id} |"):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)

    map_file.write_text("\n".join(lines).rstrip() + "\n")


def read_map_text(data_dir: Path) -> str:
    """Raw map.md text, for the members' system prompt ("" if missing)."""
    map_file = data_dir / "map.md"
    return map_file.read_text().strip() if map_file.exists() else ""


# ----------------------------------------------------------------------
# discussion.md + log.jsonl
# ----------------------------------------------------------------------

def load_discussion(data_dir: Path, discussion_id: str) -> str:
    """Read a discussion's current memory ("" if the file is missing)."""
    memory = discussion_dir(data_dir, discussion_id) / "discussion.md"
    return memory.read_text().strip() if memory.exists() else ""


def save_discussion(data_dir: Path, discussion_id: str, text: str) -> None:
    """Overwrite discussion.md, first backing up the old copy to history/."""
    folder = discussion_dir(data_dir, discussion_id)
    memory = folder / "discussion.md"

    if memory.exists():
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        history = folder / "history"
        history.mkdir(parents=True, exist_ok=True)
        backup = history / f"{stamp}.md"
        # Two saves within the same second must not overwrite each other.
        counter = 2
        while backup.exists():
            backup = history / f"{stamp}-{counter}.md"
            counter += 1
        backup.write_text(memory.read_text())

    memory.write_text(text.rstrip() + "\n")


def list_history(data_dir: Path, discussion_id: str) -> list[Path]:
    """Return this discussion's history backups, oldest first."""
    folder = discussion_dir(data_dir, discussion_id) / "history"
    if not folder.exists():
        return []
    return sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime)


def restore_history(data_dir: Path, discussion_id: str, backup: Path) -> None:
    """Put a history backup back as discussion.md.

    Goes through save_discussion, so the current version is backed up first —
    restoring is itself reversible.
    """
    save_discussion(data_dir, discussion_id, backup.read_text())


def append_log(data_dir: Path, discussion_id: str, entry: dict[str, Any]) -> None:
    """Append one message to log.jsonl (the user's own full record)."""
    folder = discussion_dir(data_dir, discussion_id)
    folder.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now().isoformat(timespec="seconds"), **entry}
    with (folder / "log.jsonl").open("a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ----------------------------------------------------------------------
# Token estimate
# ----------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    """Rough token count: ~4 characters per token.

    Free and instant. Good enough to decide when a session is getting big.
    """
    return len(text) // 4
