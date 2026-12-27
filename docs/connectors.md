# Write a connector

A connector lets Chronicle read a store it knows nothing about: contacts, a calendar, a file
index. Every connector has the same few methods, and an agent uses them the same way whether
it runs in Hermes or talks to the [memory server](server.md).

A connector is one Python file. It belongs in the project whose data it reads, not here. It
imports nothing from Chronicle, so the project works without Chronicle, and Chronicle works
without the project.

`tests/fixtures_connector.py` is a complete small example.

## The methods

The file defines `connector(options)` and returns an object with these methods. This is
interface version 1.

| Method | Returns | Required |
|---|---|:---:|
| `describe()` | what the store is and which methods it supports | ✓ |
| `health()` | `{"ok": true, "records": 120, "as_of": "2026-01-31", "detail": "..."}` | ✓ |
| `get(id)` | one record, or `None` | ✓ |
| `search(query, limit=20, type=None)` | a list of records, best first | ✓ |
| `changes(since=None, limit=100)` | records that changed since a point | |
| `propose(since=None, limit=100)` | facts it suggests for memory | |
| `act(action, args)` | the result of changing something in the outside service | |

`describe()` returns:

```python
{"interface": 1, "name": "letters", "version": "1.0", "title": "Letters",
 "about": "Letters sent and received, one record per letter.",
 "record_types": ["letter"],
 "supports": ["describe", "health", "get", "search", "changes"]}
```

If it supports `act`, it also lists `actions`, one entry for each:
`[{"name": "send", "description": "Send a letter.", "args": {"id": "which letter"}}]`.

A **record** has these fields and no others. Only `id` and `type` are required, plus a
`title` or a `text`:

```python
{"id": "42", "type": "letter", "title": "Boiler service",
 "text": "Fakeville Heating comes on 12 March", "when": "2026-01-10",
 "updated": "2026-01-11", "link": "https://example.com/42", "source_ref": "inbox", "group": "boiler"}
```

`when` is the date the record is about, `updated` when it last changed. Both start
`YYYY-MM-DD`. `source_ref` says where your store got it. Records with the same `group`, such as
the mails of one conversation or the dates of one weekly class, count as one search result.

**`health`** gives `as_of`: the date of the newest thing your store holds, such as the last
change to a record. It must come from the data, not from the clock or the date of the file. A
feed that stopped months ago still lists its old records without an error, and `as_of` is how
anyone can tell.

**`changes`** returns `{"records": [...], "deleted": ["7"], "next": "...", "more": false}`.
`next` is any text you choose. It comes back as `since` for the next page while `more` is
true, and after the last page it marks where to go on another day. If your store cannot tell
what changed, list everything and add `"full": true`; Chronicle works out the difference, and
drops the records that are no longer listed. If part of your store could not be read this time,
add `"partial": true`, and nothing is dropped.
Without `changes`, a store can be searched directly but is not part of `memory_search`.

**`propose`** returns `{"facts": [...], "next": "...", "more": false}`. Each fact names the
record it came from:

```python
{"subject": "user", "attribute": "traveling_to", "value": "Trip to Fakeville on 2026-02-01",
 "record_id": "t1", "confidence": 0.7, "quote": "Train, two nights", "valid_from": "2026-02-01"}
```

## What Chronicle does around it

- **Reading only.** Open your store read-only. `act` is the one method that may change
  anything, and Chronicle refuses each action until the config lists it by name.
- **Review.** A proposed fact is not a memory. It waits in a queue no search looks at until
  someone accepts it with `connector_review`. A rejected one does not come back.
- **Limits.** A caller without access to your connector is told it does not exist.
- **Secrets.** Passwords, codes and card numbers in your records are hidden before anyone
  sees them.
- **Failures.** If a method fails, the caller learns its name and the kind of error, not the
  data or the path. The details go to the log.

## Two rules for your side

- **What must never be read stays out at the source.** If your store has folders, calendars or
  labels someone may want kept from their agents, take a list of them in `options`, and leave
  those records out of every method, `get` included.
- **Keep sign-ins away from the data.** Take the path of a sign-in file in `options`. Never
  return anything from it, and never read a table that holds keys or tokens.

Methods can be called from several threads at once, so open a database connection per call.

## Check it

Make a small store with made-up data, then:

```bash
python3 scripts/check_connector.py /path/to/my_connector.py --options '{"db": "/path/to/made-up.db"}'
```

It lists every problem, or says that the connector conforms. If yours has no `changes`, add
`--query "pottery"` with words that find a few of its records. From a test, in any repository:

```python
import sys
sys.path.insert(0, "/path/to/chronicle-agent-context-and-memory")
from engine.conformance import check

assert check(my_connector.connector, {"db": made_up_db}) == []
```

## Use it

In the memory server, add it to `sources` in `config.json`:

```json
{"name": "letters", "connector": "/path/to/letters_connector.py", "options": {"db": "/path/to/letters.db"}}
```

In Hermes, add it to `config.yaml`. The agent then has `chronicle_connector_read`:

```yaml
memory:
  federation:
    connectors:
      - name: letters
        path: /path/to/letters_connector.py
        options: {db: /path/to/letters.db}
        # propose: true          # it may suggest facts for review
        # actions: [send]        # it may do this one thing
```

To keep it to some of your agents, add
`read_acl: '{"mode": "owner_only", "allow": ["desk"]}'` with their names. Nobody else can read it
then, also not the agent the session was started for.

A connector runs as part of Chronicle, with the same rights. List only files you trust.
