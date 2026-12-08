# Gas Town plugins

Deacon plugins kept here are linked into `~/gt/plugins` by `install.sh`. Each has a
`plugin.md` (the dog's instructions and gate) and a Python script that owns every
decision; the dog only does what an LLM session must (Arcade gateway calls) and
records the result. Tests: `python3 -m unittest discover gastown/plugins/<name>`.

| Plugin | Does | Cadence |
|--------|------|---------|
| `riv-relay` | Relays River's agent-addressed comments on Linear team RIV | 5m |
| `review-inbox` | Turns GitHub review requests of River into Linear RIV issues | 15m |
| `slack-triage` | Turns what needs River in Slack into Linear RIV issues | 30m |
| `phagey-sweep` | Mails phagey River's `phagey:` and @crew comments (Linear PLT and others, GitHub), plus machine health | 30m |
| `pr-feedback` | Mails the owner of River's open PRs about human feedback she hasn't answered; phagey after 4h; skips `handed-off` PRs | 30m |

`pr-feedback` is dry-run until `~/gt/.runtime/pr-feedback/DELIVER` exists, and
watches only `ArcadeAI/monorepo` until `repos.json` in the same directory adds more.
See each `plugin.md` for the rest.
