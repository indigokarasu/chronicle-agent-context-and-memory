# Chronicle Memory

Chronicle gives Claude a long-term memory that stays on your computer. Tell Claude to remember something
in one session and it can find it in the next. You can also connect your own messages, mail, calendar or notes.
Claude then looks there by itself when an answer may depend on you. You don't have to mention the memory.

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

The memory is ready when the plugin is installed. In Claude Code, start a new session or run `/reload-plugins`
first. Try these:

- "Remember that the Lisbon launch moved to 14 May."
- "What do you remember about the Lisbon launch?"
- "That changed: the Lisbon launch is on 21 May now."
- "Forget what I told you about the Lisbon launch."
- "What have you saved?"

Claude looks in the memory by itself when your question may depend on you: your people, plans, dates, purchases,
places, work and preferences. It doesn't do that for general questions. If it looks too seldom or too often, tell it
so, or put a line about it in your `CLAUDE.md`.

Claude saves something when you ask it to, or when it offers and you say yes. When you say that a saved
fact has changed, it corrects that memory and tells you. It does not record your conversations.

## Connect your own messages, calendar or notes

Nothing is connected until you ask for it. Say, for example:

- "Connect my messages to the memory."
- "Connect my calendar, but not the one called Work."
- "What can I connect?"

Claude tells you what it would read, asks what to leave out, and shows you how much there is before anything is
added. After your yes, you can just ask: "What is on Tuesday?" It works from the next session on.

| What | From where |
|---|---|
| Messages, mail, calls, voicemails | The apps on your Mac |
| WhatsApp | WhatsApp for Mac |
| Calendar | The Calendar app on your Mac, or a file of events |
| Google Keep | A download from Google Takeout |
| AI chats | Claude Code on this computer, and the downloads that Claude and ChatGPT offer |
| People, spending, places, Drive files | The databases of [Weave](https://github.com/indigokarasu/weave), [Styx](https://github.com/indigokarasu/styx), [Taste](https://github.com/indigokarasu/taste) and [Bower](https://github.com/indigokarasu/bower), if you use them |

The files that read them, called connectors, are not part of this plugin. The first seven come from
[chronicle-connectors](https://github.com/indigokarasu/chronicle-connectors), and the calendar from
[Sands](https://github.com/indigokarasu/sands). Claude asks before it downloads one.

- **They only read.** Your messages and calendars are never changed, and no password is asked for.
- **On a Mac**, most of these need Full Disk Access for the app that Claude Code runs in, such as Terminal. You turn it
  on yourself, in System Settings > Privacy & Security. Everything that runs in that app can then read nearly every file
  on your Mac, so do it only if you are fine with that. If macOS offers single folders instead, choose those.
- **To undo it**, say "Disconnect my messages". Its text is taken out of the search index.

Do this in Claude Code in a terminal. In Cowork, commands run on a separate virtual machine, which cannot reach the
memory. A source that you connected in Claude Code can be searched in Cowork too.

## If you already have a Chronicle memory

You do not have to start again. This works for a memory from Chronicle in Hermes, or from an older version.
Tell Claude:

> "Use the Chronicle memory I already have."

Claude looks for it on your computer, shows you what it found, and opens the one you choose. The file is
copied first, to `~/.chronicle/backups`. Your memories and their embeddings stay, and Claude can read
everything in it. Start a new session afterwards. This too has to be done in Claude Code in a terminal, not in Cowork.
[The guide](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/server.md#open-a-memory-you-already-have)
has the command, and says what happens when Hermes uses the same file.

## What it runs, keeps and sends

**Runs.** One Python program, `chronicle_server/`, which Claude starts with the session and stops at the
end. It runs as you, on your computer. While it runs, it keeps its own memory file in order, and reads the sources
you connected about once an hour. There are no hooks, and nothing keeps running after the session.

**Keeps.** Everything is in one folder, `~/.chronicle`, which only your user account can read:

| File | What is in it |
|---|---|
| `chronicle.db` | Each memory that was saved, when, by which agent, and the history of corrections |
| `config.json` | Settings |
| `clients.json` | Which agents may use the memory and what each one may read |
| `index/` | Only if you connected something: a copy of its text, for searching |
| `backups/` | Copies from before you opened a memory you already had |
| `clients.lock` | Empty. It keeps two agents from changing `clients.json` at the same moment |

The plugin writes no log of its calls. The memory file and the index are not encrypted: anyone who can read your files
can read them. Memories stay until you delete them. The index follows its source: what you delete there is gone from the
index after the next reading, except where you chose to keep it.

**Sends.** Nothing, on a new install: the program opens no network connection. What Claude finds in the
memory becomes part of your conversation with Claude, like anything else it reads. That includes connected sources,
and so what other people wrote to you. Two things are off until you turn them on:

- *Connected sources* let it read other data on your computer ([above](#connect-your-own-messages-calendar-or-notes)).
  Their text stays on your computer, apart from what Claude finds and reads.
- *Search by meaning* sends the text of memories, connected sources and searches to an embedding model. You turn it on in
  `config.json`, or with the environment variables `CHRONICLE_EMBED_MODEL` and `CHRONICLE_EMBED_BASE_URL`.
  Chronicle accepts only an address on your computer or private network, unless you also set
  `allow_remote`. If you set `CHRONICLE_EMBED_API_KEY`, that key goes to the same address.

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
- **A connected source:** say "Disconnect my messages". The messages themselves are not touched.

## If something is wrong

- **The memory tools are missing.** Run `/mcp` in Claude Code to see the error. Most often `python3` is
  missing or older than 3.9.
- **It does not find something.** A new install searches by words, so ask with words that are in the text. To
  search by meaning, install `numpy` for your `python3`, run [Ollama](https://ollama.com) with `nomic-embed-text`, and
  set `"engine": {"embeddings": {"model": "auto"}}` in `~/.chronicle/config.json`.
- **A connected source is old or empty.** Ask "Is my calendar still connected?" On a Mac, check Full Disk Access first.
- **Anything else.** [Open an issue](https://github.com/indigokarasu/chronicle-agent-context-and-memory/issues).
  Report a security problem
  [privately](https://github.com/indigokarasu/chronicle-agent-context-and-memory/security/advisories/new).
  Please leave your memories out of both.

MIT license. Made by Indigo Karasu.
