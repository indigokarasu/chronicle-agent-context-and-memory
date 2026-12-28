# Privacy

Chronicle runs on your own computer or server. Its author, Indigo Karasu, runs no service for it,
receives none of your data, and has no way to see it. There is no account and no usage
tracking.

This page says what Chronicle keeps, for how long, and when something can leave your computer.
Last changed: 28 December 2026, for version 5.18.0.

## What it keeps

| How you run it | What it saves | Where |
|---|---|---|
| **Claude plugin** | The memories Claude saves when you ask, or when you say yes to its offer, and the corrections it makes when you say that something changed. No conversations and no log of calls. If you connect a source, such as your messages, a search index of it | `~/.chronicle` |
| **Memory server** for other agents | The memories an agent saves. A log of calls, which you can turn off. If you connect other data, a search index of it | `~/.chronicle`, or the folder you chose |
| **Hermes plugin** | Every turn of your conversations, and the facts it draws from them. That is what this plugin is for | The Hermes profile's folder |

These files can hold personal data, if you or your conversations put it there. They are not encrypted.
Whoever can read the files can read the memories. The server's folder is readable only by your own user
account.

## How long it keeps it

Until you delete it. A memory that you have forgotten no longer comes back in any search or list of memories,
but its text stays in the history inside the memory file. With the Hermes plugin, the conversation it came
from is also still there, and a search can still find it.

To delete everything, stop the agents that use Chronicle and delete the folder. If you set `db` in
`config.json`, the memories are in that file instead, and other agents may use it too. Uninstalling a plugin
does not delete the server's folder.

The call log starts a new file at 20 MB and keeps one older file.

## What can leave your computer

A new install of the Claude plugin, or a server whose folder `--setup` made, opens no network connection.
In general:

- **The agent you use.** What an agent finds in the memory becomes part of its conversation, so it goes
  to the company that runs that agent's model, under that company's terms.
- **An embedding model, for search by meaning.** The Hermes plugin, and a server made with `init`, look
  for one on your own computer and send it the text of memories and searches. Another address is used only
  if you set it, in the settings or with the `CHRONICLE_EMBED_` environment variables, and one outside your
  computer and private network only if you also set `allow_remote`.
- **A language model, for drawing out facts.** Off unless you set it up, with the same rule for addresses.
- **A Git copy of the history.** Off unless you turn it on, and pushed only to the address you give.

[Security](security.md) has the details.

## Questions

Ask in [an issue](https://github.com/indigokarasu/chronicle-agent-context-and-memory/issues), without
your memories in it. For something private, use
[GitHub's private report](https://github.com/indigokarasu/chronicle-agent-context-and-memory/security/advisories/new).
If this page changes, the change is in the repository's history and in the release notes.
