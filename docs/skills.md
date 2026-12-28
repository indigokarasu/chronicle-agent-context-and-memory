# Skills that extend Chronicle

None of these are required. Each is an optional Hermes skill in its own repository, with its own install steps.

The standard way is a [connector](connectors.md): one small file in the skill's own repository, with the same methods for every skill, that works from Hermes and from the [memory server](server.md). Weave, Sands, Bower, Styx and Taste each have one. Reading is all it does unless you turn on more, and a fact it proposes waits for review.

| Skill | Connector file | What it needs under `options` | Proposes facts |
|---|---|---|:---:|
| Weave | `scripts/weave_connector.py` | `db`: the path of `weave.sqlite` | |
| Sands | `scripts/sands_connector.py` | `events`: a file of calendar events, or `google`: a sign-in file | ✓ |
| Bower | `scripts/bower_connector.py` | nothing where Bower keeps its files in the usual place; else `db`: the path of `drive.db` | |
| Styx | `scripts/styx_connector.py` | `transactions` and `merchants`: the paths of `transactions.db` and `styx.db` | |
| Taste | `scripts/taste_connector.py` | `data`: the skill's data folder | |

In the memory server, one command looks at a skill's data without writing anything, and the same command with `add` connects it:

```bash
python3 -m chronicle_server source try calendar --connector /path/to/sands/scripts/sands_connector.py \
  --options '{"events": "/path/to/events.json"}'
```

A skill can suggest how it is best searched, such as by date for a calendar, so there is nothing else to set. Your own settings come first.

The three older ways still work as they did:

- It keeps its own SQLite database, which Chronicle searches read-only. The records stay in that file; Chronicle keeps pointers and vectors so recall can find them. List each database under `federation.local_dbs` and set `retrieval.federated_channel: true`, which is off by default.
- It writes journal files to `~/.hermes/commons/journals/`, which Chronicle reads when `sources.ocas_journals` is enabled (the default is `auto`). Gzipped journals (`.gz`, `.gzip`) are read too.
- It records facts through Chronicle's own tools or scripts.

## Structured data

| Skill | What it adds | How it reaches Chronicle |
|---|---|---|
| [Weave](https://github.com/indigokarasu/weave) | People and relationships: contacts, how people know each other, preferences and shared experiences, each with its source | Federated database |
| [Styx](https://github.com/indigokarasu/styx) | Spending: bank transactions, with garbled merchant names resolved to real businesses | Federated database |
| [Taste](https://github.com/indigokarasu/taste) | Preferences learned from what you actually buy and book: reservations, deliveries, hotel stays, purchases | Federated database |
| [Sands](https://github.com/indigokarasu/sands) | Calendar: create, find and change events across calendars in plain language | A weekly job writes travel, medical and personal events into Chronicle as facts |
| [Bower](https://github.com/indigokarasu/bower) | Google Drive: organizes files and notes the people and things they mention | Journal entries that Chronicle reviews as candidates, each with its source; Bower never writes to the store itself |

## Upkeep and recall

| Skill | What it does |
|---|---|
| [Finch](https://github.com/indigokarasu/finch) | Mines past sessions for corrections, breakthroughs and standing rules. Findings about the user go to Chronicle instead of becoming global behaviour, and it keeps `MEMORY.md` short. |
| [UserContext](https://github.com/indigokarasu/UserContext) | Writes a short daily block into `USER.md`: where the user is, the theme of the week, and yesterday, today and tomorrow. It draws on the calendar, recent sessions, email and Chronicle, so a new session starts with what is current instead of having to search for it. |

## Declaring a federated database

```yaml
memory:
  retrieval:
    federated_channel: true
  federation:
    local_dbs:
      - name: weave
        path: /absolute/path/to/weave.sqlite
        read_only: true
```

Give an absolute path. Chronicle opens the file read-only and reads its schema itself, so no database needs special support in Chronicle. Each query searches the first three declared databases unless you raise `federation.channel_max_dbs`.
