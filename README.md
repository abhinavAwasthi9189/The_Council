# The_Council

A terminal app where you talk with a council of five AI members who have distinct
personalities. They react to you and to each other, and a scribe keeps a compact memory
of each discussion so every session stays small and cheap.

See `running.md` for setup and how to run it.

## Personal files (never committed)

Two files are yours alone. Both are gitignored, so git will never see them:

| Your file | Template to copy from |
|---|---|
| `config.toml` | `config.example.toml` |
| `about_me.md` | `about_me.example.md` |

```bash
cp config.example.toml config.toml
cp about_me.example.md about_me.md
```

- The `*.example.*` files are **templates**. They are safe to commit and show the shape
  of the real files. They were compiled from earlier versions of these files, so other
  people can see the intended format at a glance.
- Copy them, then change anything you like — the templates are only a starting point.
  Add your own sections to `about_me.md`, change colors and models in `config.toml`.
- Your copies are **private**: `config.toml` holds your settings, `about_me.md` holds the
  facts your council reads, and your chat data lives outside the repo entirely
  (default `../council_data`). None of it can be committed or pushed.

## Privacy in one line

Code in the repo, your life outside it:

```
gitdemo/
├── council/          ← code (git repo, safe to push)
└── council_data/     ← your chats (outside git, never pushed)
```
