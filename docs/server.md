# Use Chronicle from any agent

Chronicle started as a Hermes plugin. The memory server runs the same engine on its own and
offers it to any agent that speaks MCP, the protocol most agents use for tools: Claude Code
and Claude Desktop, Hermes, Muse, or one you wrote. It runs on your own computer or on a
server, and several agents can share one memory, each with its own limits.

If you only use Hermes, you do not need this page: install the plugin as the
[README](../README.md) says.

It needs Python 3.9 or newer and nothing else. Two things make search better if you have
them: `numpy` (`python3 -m pip install numpy`) and a local embedding model
([below](#search-by-meaning)). Without them, search goes by words.

## Get the code

```bash
git clone https://github.com/indigokarasu/chronicle-agent-context-and-memory.git ~/chronicle-server
```

## The short way: one entry, nothing to set up

If the agent runs on the same computer and can start the server itself, this entry in its MCP
settings is all it needs. Put the full path of your copy in place of `/path/to`, and a name for the
agent in place of `my-agent`:

```json
{"mcpServers": {"chronicle": {
  "command": "python3",
  "args": ["/path/to/chronicle-server/chronicle_server/__main__.py",
           "serve", "--stdio", "--client", "my-agent", "--setup"]
}}}
```

`--setup` makes the server's folder and adds the agent the first time. After that it changes nothing.
The agent can save, and reads only its own memories until you
[let it read more](#who-may-see-what). Search goes by words, so nothing is sent anywhere, and the
call log leaves out what was asked. Both are settings in `config.json`.

Two more options suit an agent that should be careful: `--save-when-asked` tells it to save only what
you ask it to keep, and to correct a memory only when you say it changed, and `--no-log` writes no call log at all.

An agent that you remove with `client remove` is added again the next time it starts with `--setup`.
To keep it out, use `client off`.

The Claude plugin is this same entry with a short skill and a listing page around it. It is made from
the files in this repository (`packaging/claude/`, `scripts/build_claude_plugin.py`).

## Set it up yourself

This is the way for more than one agent, a server that keeps running, or other data to search.

```bash
cd ~/chronicle-server
```

Create the server's folder. It is `~/.chronicle` unless you set `CHRONICLE_SERVER_HOME` or
pass `--home`, and everything the server keeps is inside it:

```bash
python3 -m chronicle_server init
```

Add each agent as a client. This one may save memories and read everyone's:

```bash
python3 -m chronicle_server client add claude --write --reads "*" --sources "*"
```

It prints a token once. Keep it if the agent will connect over HTTP; an agent that starts
the server itself does not need it.

Then pick the way that fits.

### On one computer, one agent: let the agent start it

This prints the command that adds it to Claude Code. Run what it prints:

```bash
python3 -m chronicle_server connect claude --stdio --format claude
```

Other agents have a format of their own. Put it after `--format`:

| Agent | `--format` | What it prints |
|---|---|---|
| Claude Code | `claude` | a command to run |
| Codex | `codex` | lines for `~/.codex/config.toml` |
| Gemini CLI | `gemini` | a command to run |
| Grok Build (formerly Cursor) | `grok` | a command to run |
| Hermes | `hermes` | lines for `config.yaml` |
| any other | leave it out | the JSON that most of them accept |

The one for Grok Build follows its documentation and has not been tried. Its desktop app also takes the JSON, in
`~/.cursor/mcp.json`. Gemini CLI starts no server in a folder that you haven't told it to trust; `gemini mcp list` says
whether it is connected.

### On one computer, several agents: keep it running

Start the server. It listens on `http://127.0.0.1:8790/mcp`, which only this computer can
reach:

```bash
python3 -m chronicle_server serve
```

Print what to give an agent, and put the token where it says `YOUR_TOKEN`:

```bash
python3 -m chronicle_server connect claude --format claude
```

To have it start by itself, write a service file. On Linux:

```bash
mkdir -p ~/.config/systemd/user
python3 -m chronicle_server service --format systemd > ~/.config/systemd/user/chronicle-server.service
systemctl --user enable --now chronicle-server
```

On a Mac:

```bash
mkdir -p ~/.chronicle/logs
python3 -m chronicle_server service --format launchd > ~/Library/LaunchAgents/chronicle.memory-server.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/chronicle.memory-server.plist
```

### On a server, for agents elsewhere

Set it up on the server as above and keep it running. It speaks plain HTTP and should stay
on `127.0.0.1`. Put something in front of it that adds HTTPS: a web server such as Caddy, a
tunnel, or a private network such as Tailscale.

With Caddy, this is the whole entry (`memory.example.com` stands for your own name):

```
memory.example.com {
    reverse_proxy 127.0.0.1:8790
}
```

Tell the server the name, in `config.json`:

```json
"listen": {"host": "127.0.0.1", "port": 8790, "allowed_hosts": ["memory.example.com"]}
```

Restart it, then print the settings for the agent:

```bash
python3 -m chronicle_server connect claude --format claude --url https://memory.example.com/mcp
```

A client that can only sign in through OAuth cannot use a token. It needs a gateway in front
that handles the sign-in and adds the `Authorization` header.

## What an agent can do

| Tool | What it does | Needs `write` |
|---|---|:---:|
| `memory_search` | One ranked list over saved memories and connected sources | |
| `memory_answer` | The few passages most likely to answer one question, or `found: false`. `found: true` means close, not certain: read them, and look at `words_not_in_these` | |
| `memory_about` | What is known about one person, place or thing | |
| `memory_list` | Every saved memory it may read, newest first | |
| `memory_remember`, `memory_correct`, `memory_forget` | Save, fix, take back | ✓ |
| `memory_status` | What this client may read, and how fresh it is | |
| `connector_read` | Read one connected source directly | |
| `connector_review` | Accept or reject facts a source proposes | ✓ |
| `connector_act` | Change something in a connected service; there only if you turn on an action | ✓ |

Every tool also has a readable title, and says whether it only reads and whether it can remove
something, so that an agent can ask you first.

Under Hermes, the plugin records conversations by itself. Other agents have no such hook:
they save only what they choose to save with `memory_remember`.

The server tells every agent to search by itself whenever the answer may depend on you, even if you don't mention
the memory, and not to search for general knowledge. How well an agent keeps to that is up to the agent. If yours
still waits to be asked, put the same sentence into its own instructions.

## Who may see what

`clients.json` decides, and nothing else does. What is not listed there is not readable.

```json
{"clients": [
 {"id": "claude", "access": "write", "reads": ["*"], "sources": ["*"], "can_change": "own", "token_sha256": "..."},
 {"id": "phone", "access": "read", "reads": ["claude"], "sources": ["letters"], "token_sha256": "..."}
]}
```

- `access`: a `read` client cannot write. Its database connection cannot either.
- `reads`: whose memories it may read besides its own. `"*"` is everyone's.
- `sources`: which connected sources it may read.
- `can_change`: `own` lets it correct or forget only what it saved, `any` whatever it may read.
- `hide`: optional, records it may not see in a source that it may read ([below](#hide-part-of-a-source)).
- `tools`: optional, a list of the only tools it gets.

You can change the file, or use `client off NAME`, `client on NAME`, `client rotate NAME` and
`client remove NAME`. A change counts from the next request. If the file is damaged, nobody
gets in.

### Hide part of a source

To let an agent read a source but not all of it, give its client a `hide` rule: the name of the
source and the words that keep a record out.

```json
{"id": "phone", "access": "read", "reads": [], "sources": ["purchases", "letters"],
 "hide": {"purchases": ["payroll", "salary"], "letters": ["diary"]}, "token_sha256": "..."}
```

A record is left out when its type, its title or its text contains one of the words, upper or lower
case. `"pay"` also hides `"payroll"` and `"Paypal"`, so choose words that fit. The record is gone
from every tool: searches, answers, look-ups by name and direct reads. This client can't review
facts proposed by that source, or act on it, because either could give a hidden record away.
When it reads a source page by page, the bookmark for the next page works until the server restarts.

Use `"memory"` as the source to hide saved memories by their words, and `"*"` for everything the
client may read. A rule for one source doesn't cover a memory that somebody saved from it.

If a rule names a source that doesn't exist, the client gets an error from every tool until you fix
it, and `python3 -m chronicle_server check` says which name is wrong.

Search reads about the first 40,000 characters of a record, and the rule checks the same part there.
A word that only comes later in a very long text doesn't keep it out of search.

Passwords, codes, card numbers and the like are hidden in everything the server returns,
for every client ([Security](security.md)). Member, patient, customer, claim, loyalty, order
and booking numbers are not, so that an agent can look one up or fill in a form.

### Hide a number of your own

Chronicle recognizes an account number by the words around it, so one that stands alone in a file
can still show. You can name such a number, and Chronicle then hides it everywhere:

```bash
python3 -m chronicle_server hide add --kind "bank account or routing number"
```

It asks for the number, so that it doesn't stay in your shell's history. The kind can also be
`card number`, `government ID number` or `private number`, which it uses if you give none. The number needs
at least 7 characters. One of 9 digits or more is also hidden inside a longer run of digits, as a scan can produce. A shorter
one is hidden only where it stands by itself, because inside longer numbers it would turn up by chance. Don't add a number that you want an agent to look up for you, because it is
hidden from every client. `hide list` counts what is on the list, and `hide remove` takes a number off again.

It counts from the next request. The next refresh also reads your connected records again, once, to take the
number out of the search index.

The number itself is not kept. `hidden.json` holds its length and a keyed hash, and `hidden.key` holds
the key. The list alone gives nothing away. Someone who has both files can find a nine-digit number
by trying them all, in minutes. So keep the two apart. Before you add the first number, put
`"hidden_key": "/path/to/hidden.key"` in `config.json`, with a path outside this folder. Or leave
`hidden.key` out of every backup that is not encrypted.

If one of the files is damaged or the key is missing, the server answers no requests until that is
fixed. `python3 -m chronicle_server check` says what is wrong.

### Name your local companies

Chronicle keeps the account number of a customer readable, for example at a phone or water company, and hides the
account number of a bank. It knows many companies by name, but not every local one. When it hides a customer number
that you need, or shows the account number of a bank that it doesn't know, name the company in `config.json`:

```json
"companies": {"customer": ["Example Water"], "bank": ["Example Savers"]}
```

A name can also be the part of an email address after the @. When a bank and a customer name stand near the same number, the
number is hidden. Restart the server afterwards. The next refresh reads your connected records again, once.

### Keep passport numbers readable

Chronicle hides a passport number, as it hides a Social Security number. If you want your agents to look yours up,
for example to fill in a form for a trip, put this in `config.json`:

```json
"readable": ["passport"]
```

Every client that may read the record then sees the number. Everything else stays hidden, even beside the word
"passport": Social Security, tax, driver's license, card and bank account numbers, and any number on your own list.
`passport` is the only kind this setting knows. Restart the server afterwards. The next refresh reads your connected
records again, once.

## Connect other data

A source is a database or service you already have. The server reads it, indexes it for
search and never changes it. There are two kinds.

**A connector** is a small file that comes with the data's own project. Weave, Sands, Bower,
Styx and Taste each have one ([Skills](skills.md)). Look at what it would read first. This writes nothing:

```bash
python3 -m chronicle_server source try people --connector /path/to/weave/scripts/weave_connector.py \
  --options '{"db": "/path/to/weave.sqlite"}'
```

You see whether the store can be read, how many records it has, and the newest three. If that is what you want an agent
to find, connect it:

```bash
python3 -m chronicle_server source add people --connector /path/to/weave/scripts/weave_connector.py \
  --options '{"db": "/path/to/weave.sqlite"}' --client claude
```

`--client` names the agents that may read it. You can leave it out when there is only one. `source off people` takes it out of
the search index at the next refresh and keeps its settings, and `source on people` brings it back. Start a running
server again after each of these.

The command writes this into `config.json`, where you can add more settings:

```json
"sources": [
 {"name": "people", "connector": "/path/to/weave/scripts/weave_connector.py",
  "options": {"db": "/path/to/weave.sqlite"}, "cards": true}
]
```

**A table** of any SQLite database works without a connector:

```json
"sources": [
 {"name": "letters", "path": "/path/to/letters.db", "table": "letters", "id_column": "id",
  "title_column": "subject", "columns": ["sender", "note"], "date_column": "sent"}
]
```

For a table you can also set `created_column`, `link_column`, `type`, `text` (one long text
column, or `{path, table, key_column, join_column, text_column}` when the text is in another
database) and `exclude` (`[{"column": "folder", "contains": "private"}]` leaves rows out).

Both kinds take the settings below. A connector can suggest some of them itself. What you write in `config.json` comes first.

- `by_date`: a question for the last of something gets the good matches newest first, and what lies ahead comes after
  them. A question for the next of something ("When is my next dentist visit?", "What is coming up?") gets what lies ahead
  soonest first. Other questions are ranked by match. It is on for a table with a `date_column`. Turn it off with
  `"by_date": false`. Records of the same day are not sorted by their time.
- `cards`: `memory_about` shows a record with that very name first.
- `one_per_title`: records with the same title count as one result, as for replies to a mail.
- `demote`: a pattern for records that should rank lower, such as newsletters. It is looked for in the title and the
  first 600 characters. With `by_date`, such a record isn't shown as the last or the next one while another one
  matches as well, unless you ask for it by name.
- `passages`: how many passages of up to 900 characters to keep of one record, from 1 to 1000.
  It is 48 if you leave it out. Search does not find what comes after them. Raise it for a
  source with long files. More passages take more memory, and a refresh takes longer. After a
  change, the next refresh reads that source's records again.
- `stale_days`: a refresh reports the source when its newest record is older than this. A feed
  that quietly stopped shows no other error.
- `min_keep`: how much smaller a source may get before a refresh refuses it (0.9 means at
  least 90% of its records must still be there).
- `enabled`: `false` turns the source off. `source off` and `source on` set it.

A connector also takes `propose: true`, so it can suggest facts for review, and
`actions: ["name"]`, which turns on single actions that change something. Both are off
unless you set them. A connector runs as part of the server, so use only files you trust.

Read the sources in now, and again any time:

```bash
python3 -m chronicle_server refresh
```

A running server does this by itself every hour (`refresh_minutes`, 0 for never). Only
changed records are read again. A source that fails is left as it was.

## Search by meaning

With an embedding model, search finds "crockery" when the note says "bowls". Run one that
answers the OpenAI embeddings API on this computer or your own network, for example
[Ollama](https://ollama.com) with `ollama pull nomic-embed-text`. The server looks for it on
the usual local ports. To name it, set `engine.embeddings` in `config.json`; those settings
are the ones in [Configuration](configuration.md):

```json
"engine": {"embeddings": {"model": "nomic-embed-text", "base_url": "http://127.0.0.1:11434/v1"}}
```

`close` in a result says whether it really matches. The number behind it, `close_meaning`,
and the other numbers of the ranking are settings, under `recall` in `config.json`. **They
were tuned on one person's 54 questions about their own records, with nomic-embed-text.**
Your records and another model may need other numbers. Write your own questions with known
answers, one per line, and measure before and after a change:

```
{"query": "when is the boiler serviced", "expect": "March"}
{"query": "passport number", "unknown": true}
```

```bash
python3 -m chronicle_server score questions.jsonl --client claude
```

### Another model than nomic-embed-text

Two things differ from model to model. Both are optional, and without them everything works as before.

**The words in front of a text.** Many models were trained with fixed words in front of a question and of a document.
Chronicle knows nomic's and uses them by itself. For Google's EmbeddingGemma, versions 1 and 2, name them in
`engine.embeddings`. The title of a record then goes in its own place too:

```json
"engine": {"embeddings": {"model": "embeddinggemma", "task_prefixes": "embeddinggemma"}}
```

This makes every embedding again, so with many records it is best set before the first refresh.

**The scale of the ranking.** Each model has its own numbers for "close". Put them on the scale of nomic's:

| Under `recall` | Without it | What it does |
|---|---|---|
| `scale`, `shift` | 1 and 0 | a similarity counts as similarity * `scale` + `shift` |
| `close_meaning` | 0.74 | from here on, meaning alone makes a result `close` |
| `close_memory` | as `close_meaning` | the same, for saved memories only |

To find `scale` and `shift`, take some questions with a right and a wrong record each, and compare the similarities that
both models give. For EmbeddingGemma 2, one memory with 250,000 records ended up with this, and it is only a start for yours:

```json
"recall": {"scale": 1.236, "shift": -0.227, "close_meaning": 0.71, "close_memory": 0.82}
```

Then measure with `score`, as above.

## Check and look after it

```bash
python3 -m chronicle_server check
```

opens the store and every source and says what is wrong. A connector can also tell how complete its data is, such as
`source      letters, 1204 records, from 2015-05-20, 3 cut, 12 without text`. The memories are in
`chronicle.db`. To back them up while the server runs:

```bash
sqlite3 ~/.chronicle/chronicle.db ".backup '/path/to/backup.db'"
```

`index/` can be deleted; `refresh` builds it again. `logs/calls.jsonl` lists every call with
its arguments, secrets hidden (without them in a folder that `--setup` made). Set `"log": {"arguments": false}` to leave the arguments out,
or `"calls": false` for no log.

## Open a memory you already have

A new install does not have to start empty. If you used Chronicle before, in Hermes or with an older
server, list the memories on this computer:

```bash
python3 -m chronicle_server use
```

Then open one, and name the agent that is to use it:

```bash
python3 -m chronicle_server use ~/.hermes/commons/db/chronicle/chronicle.db --client claude
```

Restart the agent, or the server if you run one. What the command does:

- **It copies the file first**, to `backups/` in the server's folder, and checks that the copy is sound.
  The settings from before are copied there too. To go back, put that `config.json` back.
- **It keeps the embeddings.** It looks up which model made them and puts that model in the settings. If
  the model answers on this computer, search by meaning works at once and nothing is embedded again. If it
  does not, search goes by words until it does, and nothing replaces the embeddings in the meantime.
- **It lets the agent read everything in it**, and correct and forget it, whoever saved it. An agent that
  can only read stays that way. To allow less, change `reads` and `can_change` in `clients.json`.

A memory that Hermes uses can stay in Hermes: both work with the same file, and Hermes goes on doing the
upkeep. If Chronicle in Hermes is too old for that, the command says so and changes nothing.

Add `--copy` to work with a copy and leave the original alone. From then on the two are separate.

If the server's folder already holds memories, they stay in their own file. The command does not merge two
memories, and it opens only databases that Chronicle made.
