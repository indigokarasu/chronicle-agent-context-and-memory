# Chronicle Memory

Chronicle gives Claude a long-term memory that stays on your computer. Tell Claude to remember something
in one session and it can find it in the next. You can ask what is saved, correct it, or have it
forgotten.

It works in Claude Code, and in Cowork when the session runs on your own computer. Web chat cannot start
a program on your computer, so the memory does not work there.

The memory is not tied to Claude. Chronicle also runs as a [Hermes](https://hermes-agent.nousresearch.com)
plugin and as a memory server for any agent that speaks MCP, and several agents can share one memory.

## What you need

Python 3.9 or newer, available as `python3`. Nothing else is installed or downloaded. Check it with:

```bash
python3 --version
```

It is tested on Linux and macOS. It has not been tried on Windows, where `python3` has to work in your
terminal.

## Install it

In a Claude Code session, version 2.1.275 or newer, type:

```text
/plugin install chronicle --marketplace indigokarasu/chronicle-agent-context-and-memory
```

## Use it

The memory is ready when the plugin is installed. Try these:

- "Remember that the Lisbon launch moved to 14 May."
- "What do you remember about the Lisbon launch?"
- "That changed: the Lisbon launch is on 21 May now."
- "Forget what I told you about the Lisbon launch."
- "What have you saved?"

Claude saves something when you ask it to, or when it offers and you say yes. When you say that a saved
fact has changed, it corrects that memory and tells you. It does not record your conversations.

## If you already have a Chronicle memory

You do not have to start again. This works for a memory from Chronicle in Hermes, or from an older version.
Tell Claude:

> "Use the Chronicle memory I already have."

Claude looks for it on your computer, shows you what it found, and opens the one you choose. The file is
copied first, to `~/.chronicle/backups`. Your memories and their embeddings stay, and Claude can read
everything in it. Start a new session afterwards.
[The guide](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/server.md#open-a-memory-you-already-have)
has the command, and says what happens when Hermes uses the same file.

## What it runs, keeps and sends

**Runs.** One Python program, `chronicle_server/`, which Claude starts with the session and stops at the
end. It runs as you, on your computer. While it runs, it keeps its own memory file in order. There are no
hooks, and nothing keeps running after the session.

**Keeps.** Everything is in one folder, `~/.chronicle`, which only your user account can read:

| File | What is in it |
|---|---|
| `chronicle.db` | Each memory that was saved, when, by which agent, and the history of corrections |
| `config.json` | Settings |
| `clients.json` | Which agents may use the memory and what each one may read |
| `backups/` | Copies from before you opened a memory you already had |
| `clients.lock` | Empty. It keeps two agents from changing `clients.json` at the same moment |

The plugin writes no log of its calls. The memory file is not encrypted: anyone who can read your files
can read it. Memories stay until you delete them.

**Sends.** Nothing, on a new install: the program opens no network connection. What Claude finds in the
memory becomes part of your conversation with Claude, like anything else it reads. Two things are off
until you turn them on yourself:

- *Search by meaning* sends the text of memories and searches to an embedding model. You turn it on in
  `config.json`, or with the environment variables `CHRONICLE_EMBED_MODEL` and `CHRONICLE_EMBED_BASE_URL`.
  Chronicle accepts only an address on your computer or private network, unless you also set
  `allow_remote`. If you set `CHRONICLE_EMBED_API_KEY`, that key goes to the same address.
- *Connected sources*, in `config.json`, let it read other databases on your computer.

The program contains the whole Chronicle engine, so its code also has parts that only the Hermes plugin
uses, such as reading conversations and keeping a Git copy. This plugin does not turn them on.

The [privacy page](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/privacy.md)
says the same for every way to run Chronicle. The author receives nothing.

## If you already use Chronicle's memory server

The plugin uses the folder you already have. Set `CHRONICLE_SERVER_HOME` if it is not `~/.chronicle`. Your
settings, sources and agents stay as they are. If you made that folder with `init`, search by meaning is
on, and looks for an embedding model on your own computer. If there is no agent named `claude` yet, the
plugin adds one that can save, and that reads only its own memories.

To let Claude read what another agent saved, add that agent's name to `reads` for `claude` in
`clients.json`, for example `"reads": ["codex"]`. To shut Claude out, set `"enabled": false` there.
[The guide](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/server.md)
covers other agents, running it on a server, and search by meaning.

## Delete your data

- **One memory:** ask Claude to forget it. It no longer comes back in any search or list, but its
  text stays in the history inside `chronicle.db`.
- **Everything:** close Claude, then delete the folder `~/.chronicle`, or the one you set in
  `CHRONICLE_SERVER_HOME`. This also deletes what other agents saved there. Removing the plugin does not
  delete the folder.

## If something is wrong

- **The memory tools are missing.** Run `/mcp` in Claude Code to see the error. Most often `python3` is
  missing or older than 3.9.
- **It does not find something.** Search goes by words. Ask with words that are in the memory, or turn on
  search by meaning.
- **Anything else.** [Open an issue](https://github.com/indigokarasu/chronicle-agent-context-and-memory/issues).
  Report a security problem
  [privately](https://github.com/indigokarasu/chronicle-agent-context-and-memory/security/advisories/new).
  Please leave your memories out of both.

MIT license. Made by Indigo Karasu.
