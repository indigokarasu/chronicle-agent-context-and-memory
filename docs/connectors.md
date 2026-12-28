# Ingestion spec: how to write a connector

A connector lets Chronicle read a store it knows nothing about: letters, contacts, a chat app,
a file index. You write one Python file. Chronicle reads your records through it, makes them
searchable by meaning, and keeps them up to date.

The file belongs in the project whose data it reads. It imports nothing from Chronicle, so your
project works without Chronicle, and Chronicle works without your project.

This is **interface version 1**. It needs Chronicle 5.13.0 or newer and Python 3.9 or newer.
[A test](#test-it) checks most of what this page asks for. Where it cannot, the text says so.

- [A complete connector](#a-complete-connector)
- [The methods](#the-methods)
- [Records](#records)
- [Changes](#changes)
- [How a record becomes a search result](#how-a-record-becomes-a-search-result)
- [Leaving things out, and secrets](#leaving-things-out-and-secrets)
- [When something goes wrong](#when-something-goes-wrong)
- [Suggesting facts and changing things](#suggesting-facts-and-changing-things)
- [Test it](#test-it)
- [Use it](#use-it)
- [Versions](#versions)

## A complete connector

This one reads letters from a SQLite database. It passes the conformance test as it stands, and
Chronicle's own tests run it from this page.

```python
"""Letters from a small SQLite database, as a Chronicle connector."""
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path


class Letters:
    def __init__(self, options):
        unknown = set(options) - {"db", "skip_boxes"}
        if unknown:                       # a misspelt skip_boxes must not pass in silence
            raise ValueError("unknown option: " + ", ".join(sorted(unknown)))
        self.db = Path(options["db"]).expanduser()
        self.skip = [box.lower() for box in options.get("skip_boxes", [])]

    def _rows(self, where="1", values=(), limit=-1):
        """The one place that reads the table, so what is skipped is skipped everywhere."""
        marks = ",".join("?" * len(self.skip))
        sql = ("SELECT id, subject, note, sent, changed, box, thread FROM letters "
               "WHERE lower(coalesce(box, '')) NOT IN (%s) AND %s ORDER BY id LIMIT ?" % (marks, where))
        with closing(sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            return c.execute(sql, (*self.skip, *values, limit)).fetchall()

    @staticmethod
    def _record(row):
        number, subject, note, sent, changed, box, thread = row
        day = date.fromisoformat(sent[:10]).strftime("Sent on %A %Y-%m-%d.\n") if sent else ""
        record = {"id": str(number), "type": "letter", "title": subject, "text": day + (note or ""),
                  "when": sent, "updated": changed, "source_ref": box, "group": thread}
        return {k: v for k, v in record.items() if v}

    def describe(self):
        return {"interface": 1, "name": "letters", "version": "1.0", "title": "Letters",
                "about": "Letters sent and received, one record per letter.",
                "record_types": ["letter"],
                "supports": ["describe", "health", "get", "search", "changes"],
                "suggest": {"by_date": True}}

    def health(self):
        rows = self._rows()
        first = min((r[3] for r in rows if r[3]), default=None)
        return {"ok": True, "records": len(rows), "as_of": max((r[4] for r in rows), default=""),
                "coverage": {"without_text": sum(not r[2] for r in rows), **({"from": first} if first else {})}}

    def get(self, id):
        rows = self._rows("CAST(id AS TEXT) = ?", (id,))
        return self._record(rows[0]) if rows else None

    def search(self, query, limit=20, type=None):
        words = re.findall(r"\w+", query.lower())
        found = []
        for row in self._rows():
            text = ("%s %s" % (row[1], row[2])).lower()
            hits = sum(word in text for word in words)
            if hits:
                found.append((hits, row))
        found.sort(key=lambda x: -x[0])
        return [self._record(row) for _hits, row in found[:limit]]

    def changes(self, since=None, limit=100):
        rows = self._rows("id > ?", (int(since or 0),), limit + 1)
        page = rows[:limit]
        return {"records": [self._record(row) for row in page], "deleted": [], "full": True,
                "more": len(rows) > limit, "next": str(page[-1][0]) if page else None}


def connector(options):
    return Letters(options)
```

## The methods

The file defines `connector(options)`. It gets the options from the config as a dictionary and
returns an object with these methods.

| Method | Returns | Required |
|---|---|:---:|
| `describe()` | what the store is and which methods it supports | ✓ |
| `health()` | whether the store can be read, and how new its data is | ✓ |
| `get(id)` | one record, or `None` | ✓ |
| `search(query, limit=20, type=None)` | a list of records, best first | ✓ |
| `changes(since=None, limit=100)` | every record, or those that changed since a point | |
| `propose(since=None, limit=100)` | facts it suggests for memory | |
| `act(action, args)` | the result of changing something in the outside service | |

Without `changes`, agents can search your store directly, but its records never reach Chronicle's
own index, and `memory_search` does not find them.

Chronicle calls the methods with their arguments in this order, without names. It makes the object
once and keeps it, and several threads can call it at the same time. Open a database connection in
each call. Nobody can check that for you.

**`describe`** returns the fields shown in the example. `interface` must be the number 1.
`supports` names every method that you offer, and Chronicle calls no other. `record_types` names
every type that your records have. With `act`, add
`"actions": [{"name": "send", "description": "Send a letter.", "args": {"id": "which letter"}}]`.

It may also say how your records are best searched, under `suggest`. Whoever installs your connector
then gets that without any setup. What they write in their own config comes first.

| `suggest` | What it does |
|---|---|
| `by_date` | "When was the last ..." gets past records newest first, and "when is the next ..." gets coming records soonest first |
| `cards` | looking up a name shows the record with that very name first |
| `one_per_title` | records with the same title count as one result |
| `demote` | a pattern for records that should rank lower, such as newsletters |
| `passages` | how many passages to keep of one record, 1 to 1000 |
| `min_keep` | how much smaller the source may get before a refresh refuses it, 0 to 1 |
| `stale_days` | a refresh reports the source when its newest record is older than this many days |

Name only what differs from the usual. `by_date` is right for things that happen on a day, such as
letters, calls, visits or events. A suggestion that is not valid is dropped, and the log names it.

**`health`** returns `ok`, and may add `records`, `detail` (a sentence for a person) and `as_of`.
`as_of` is the date of the newest thing your store holds. Take it from the data, never from the
clock or the date of the file. A feed that stopped months ago still lists its old records without
an error, and `as_of` is how anyone can tell. The test requires it.

`health` can also say how complete your store is, under `coverage`, because a feed can lose a part of its
data while everything else looks fine. `from` is the first day it has records of. The rest are whole numbers:
`cut` (records that lost a part of their text), `without_text`, `unnamed` (a number or an address where a name
should be) and `left_out` (what the options keep out). Give only what applies.
`python3 -m chronicle_server check` prints it as one line, such as `letters, 1204 records, from 2015-05-20, 3 cut`.

**`get`** must find every record that `changes` lists, by its `id`, and return `None` for an id it
does not know.

**`search`** looks in your store as it is this moment. It must return a list whatever the query
holds, and never more than `limit` records. With `type`, it returns only records of that type.
Matching words is enough here. Finding things by meaning is Chronicle's part.

## Records

A record is a dictionary with these fields and no others.

| Field | What it is | Limit |
|---|---|---|
| `id` | text that names this record and no other, the same every time | 300 characters |
| `type` | one of your `record_types` | |
| `title` | what a person would call it | 500 characters |
| `text` | everything worth finding | 900,000 characters |
| `when` | the day the record is about | `YYYY-MM-DD`, a time may follow |
| `updated` | when it last changed | `YYYY-MM-DD`, a time may follow |
| `link` | a web address that opens it | `http` or `https` |
| `source_ref` | where in your store it is, such as a folder | 500 characters |
| `group` | records with the same `group` count as one search result | 300 characters |

`id`, `type`, and a `title` or a `text` are required. Leave out a field that has nothing in it.
Longer text is cut at the limit. A record with a wrong `id`, `type` or date, or with a number where
text belongs, is left out and named in the log. The others go in. A link that is not a web address,
or that has a secret in it, is dropped and the record stays.

What you put in a record decides what can be found:

- **Search reads `title` and `text` only.** `when` helps to rank newer things a little higher, but a
  date, a sender or a folder that someone may search for has to be in the text as well. Write a day with
  its weekday and a time the way a person says it: `Tuesday 2027-01-05, 9:00 AM`.
- **Make a record the size of an answer.** One chat message says too little to be found by its
  meaning. A day of one chat works well, and so does one mail or one note.
- **Stay under about 30,000 characters.** Chronicle keeps the first 48 passages of a record, each up to
  900 characters and seldom quite full. What comes after them cannot be found through
  `memory_search`. Cut a longer text into several records with the same `group`, or tell people to
  set `passages` for your source ([The memory server](server.md#connect-other-data)).
- **Write the names in.** `Pat Testley: see you at the fair` can be found. `+12025550101: see you
  at the fair` cannot, unless someone searches for the number.
- **Keep the `id` when the text changes.** Use your store's own key. With an id made from the text
  or from the position in a list, every edit looks like one record gone and another one new.
- **Return the same record when nothing changed.** Chronicle compares the whole record with what
  it saw last time. A field that differs on every read, such as "3 days ago", makes it read and
  embed everything again on every refresh.

## Changes

`changes` returns one page of records:

```python
{"records": [...], "deleted": ["7"], "next": "42", "more": True}
```

`next` is any text that you choose. While `more` is true, Chronicle passes it back as `since` to
get the next page, so it must be there and must differ from the `since` that you were given. A
page holds at most `limit` records. The server asks for 500, and the test for 2 at first and then for 500. So let
`next` name a place in the list, not a page number.

There are two ways to do it.

**List everything.** Return every record each time and add `"full": True`. Chronicle works out what
is new, what changed, and what is gone. Records that did not change cost almost nothing: they are
compared and skipped. This is the way to choose unless your store is very large or very slow. The
example does it. The `next` of a full list only leads to its next page. Chronicle does not keep it after the last
page, and the next refresh begins with `since=None`. If your service gives you a bookmark for later, keep it in memory yourself.

**List what changed.** Return only what changed after `since`. The `next` of the last page is kept
and comes back as `since` at the next refresh, even weeks later, so the last page must have one. If
nothing changed since, return no records and the same `next`. You must then also name in `deleted`
the ids of records that are gone, because Chronicle cannot tell. For the example, with a table that
notes what was deleted:

```python
class ChangedLetters(Letters):
    def changes(self, since=None, limit=100):
        at, number = (since or " 0").rsplit(" ", 1)
        rows = sorted(self._rows("(changed, id) > (?, ?)", (at, int(number))), key=lambda r: (r[4], r[0]))
        page = rows[:limit]
        if page:
            since = "%s %d" % (page[-1][4], page[-1][0])
        with closing(sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            gone = [str(r[0]) for r in c.execute("SELECT id FROM deleted_letters")]
        return {"records": [self._record(row) for row in page], "deleted": gone,
                "more": len(rows) > limit, "next": since or " 0"}
```

Whatever `next` is made of has to grow with every change. A day is not enough: a letter that changes
twice on one day would be missed the second time. Use a time or, better, a counter.

Rules for both:

- `since=None` means from the beginning. Chronicle also starts there when it has nothing of yours,
  for example after someone deleted the index.
- Sort by something that never changes order between two pages, and never list one record twice.
- Naming an id in `deleted` that Chronicle does not have is fine. You can name it every time.
- **If you could not read a part of your store, add `"partial": True`** to that page. What you did
  list goes in. What you did not list stays, and the next refresh starts from the same point. If
  you could not read anything, raise an error instead of returning an empty list.
- If a full list is suddenly more than a tenth shorter than what Chronicle has, it changes nothing
  and reports it, because a store that is half empty is usually broken. `refresh --accept-shrink`
  says that it is right, and `min_keep` in the config moves the limit. This counts from 20 records
  up, and only for full lists.
- A store that throws old things away takes them out of Chronicle too, if you list everything. When
  they should stay, list what changed, and make that an option, because a thing that someone
  deletes on purpose then stays as well.

## How a record becomes a search result

This is what the [memory server](server.md) does with a source that supports `changes`. Hermes
reads connectors directly and builds no index of them.

1. **Refresh.** The server reads every source once an hour (`refresh_minutes`), and whenever someone
   runs `refresh`. All pages of one source are taken in together at the end. If anything fails on the
   way, that source stays exactly as it was, and the other sources go on.
2. **Compare.** A record that is the same as last time is skipped. Its embeddings stay.
3. **Hide secrets.** Passwords, codes, card numbers and the like are replaced in the title and the
   text before anything is stored ([below](#leaving-things-out-and-secrets)).
4. **Cut.** The text is cut into passages of at most 900 characters, between paragraphs where that
   works, otherwise between lines, sentences or words. The first 48 are kept, or as many as
   the source's `passages` says.
5. **Store.** Each passage is stored with the title, type, day, link and group of its record.
   It can be found by its words right away. The day is `when`, or `updated` if there is no `when`.
6. **Embed.** Each passage gets one embedding, made from the title and the passage together. When the
   embedding model is off, passages wait and are found by their words until it is back. When
   another model takes its place, everything is embedded again.
7. **Search.** `memory_search` compares the question with every passage, by meaning and by words. It
   counts each `group` once, shows the best passage, and says which source and record it is from.

A changed record replaces all of its passages, and a passage with the same words and title keeps its embedding. A deleted one is gone at the next refresh. A source
that is taken out of the config is taken out of the index.

The index holds nothing of its own. You can delete it, and the next refresh builds it again from the
sources. What a source no longer lists does not come back.

## Leaving things out, and secrets

**Take a list of what to leave out.** If your store has folders, people, calendars or labels that
someone may want to keep from their agents, read their names from `options`. Leave those records out
of every method, `get` and `search` included. Refuse an option that you do not know with a `ValueError`: with a
misspelt `skip`, the private folder would go in. Nobody can check for you that what you skip stays out.

When someone adds a name to that list, a full list takes the records out at the next refresh. More than
a tenth at once needs `--accept-shrink`. If you list only what changed, name them in `deleted`, or
give one full list after the options changed.

**Chronicle hides secrets that look like secrets.** It replaces passwords, one-time codes, PINs, card
and bank numbers, US government ID numbers, API keys and sign-in links with `«hidden: password»` and
the like, in the index and in every direct read. Once a secret is found, it is hidden everywhere else
in that record too. A card, bank or government ID number is hidden there also when it is written with
other spaces or dashes. Numbers that someone may ask for stay readable: member, patient, customer, claim,
loyalty, order and booking numbers. An account number stays only when the text or the title says that
it is one of those. It works with patterns, so it misses some, such as a
password or an account number that nothing in its record says is one. If your store has a place for secrets, leave that place
out. If it holds one file as many records, a label in one of them doesn't count for the others: call
`mask_parts(pieces, title)` from `engine/mask.py` on all the pieces of a file before you store them. It also hides every part of a number, code or PIN that was cut into pieces.

**Keep sign-ins away from the data.** Take the path of a sign-in file in `options`. Never return
anything from it, and never read a table that holds keys or tokens.

**Open the store read-only.** For SQLite, `?mode=ro` does it. The test checks that no file changed.

## When something goes wrong

Raise an error. Do not return an empty list, because that says the store is empty. Chronicle tells
the caller which method failed and the kind of error, such as `letters: changes failed
(OperationalError)`. The message and the path go to the log only, since they can hold private data.

`health` is the place to explain. Catch the error there and return `{"ok": False, "detail": "the
letters database is not there"}`. Agents and people see `detail`, so keep paths and names out of it.

A connector that cannot be loaded is left out and logged. The others still work.

## Suggesting facts and changing things

**`propose`** returns `{"facts": [...], "next": "...", "more": False}`, with `next` and `more` as in
`changes`. Each fact names the record that it came from:

```python
{"subject": "user", "attribute": "traveling_to", "value": "Trip to Fakeville on 2026-02-01",
 "record_id": "t1", "confidence": 0.7, "quote": "Train, two nights", "valid_from": "2026-02-01"}
```

`subject`, `attribute`, `value` and `record_id` are required. `confidence` is a number from 0 to 1.
`valid_until` is allowed too. A proposed fact is not a memory. It waits in a queue that no search
looks at until someone accepts it with `connector_review`. A rejected one does not come back.

**`act`** is the only method that may change anything. Chronicle refuses an action until the config
lists it by name.

## Test it

Make a small store with made-up data, then run this in a checkout of Chronicle:

```bash
python3 scripts/check_connector.py /path/to/my_connector.py --options '{"db": "/path/to/made-up.db"}'
```

It lists every problem, or says that the connector conforms. It checks that:

- `describe` is complete and names the methods that are there, and `health` is ok and has `as_of`;
- every record is valid, has no unknown fields, and none is listed twice;
- paging comes to an end, two records at a time for the first pages and then 500, and a list of changes that is finished
  stays finished;
- `get` returns the first ten records by their id, and `None` for an unknown one;
- `search` finds a record by a word of its title, and keeps to the limit and the type;
- odd characters in a query do no harm;
- every proposed fact is valid and names a record that exists;
- no file that the options name was changed, and none was added beside it.

It cannot check what your options leave out, or that a deletion arrives. Test those yourself. If you
have no `changes`, add `--query "pottery"` with words that find a few of your records.

Below that it may give advice, one line each. A connector conforms without following it. It says when
an option you don't know is accepted, when `suggest` or `coverage` is missing or has something wrong in it, when no option
seems to leave anything out, and when a record's day is not in its text:

```
  advice: health() has no coverage: from which day on it has records, and how many are cut or have no text
```

From a test of your own, in any repository:

```python
import sys
sys.path.insert(0, "/path/to/chronicle-agent-context-and-memory")
from engine.conformance import advice, check

assert check(my_connector.connector, {"db": made_up_db}) == []
print(advice(my_connector.connector, {"db": made_up_db}))
```

## Use it

In the memory server, look at it first. This writes nothing:

```bash
python3 -m chronicle_server source try letters --connector /path/to/letters_connector.py \
  --options '{"db": "/path/to/letters.db", "skip_boxes": ["private"]}'
```

It shows the health, how many records there are of each type, and the newest three. Then put `add` in place of `try`,
and start the server again. That writes this into `sources` in `config.json`, which you can also do by hand:

```json
{"name": "letters", "connector": "/path/to/letters_connector.py",
 "options": {"db": "/path/to/letters.db", "skip_boxes": ["private"]}}
```

The next refresh reads it in. The name is lower-case letters, digits, `-` and `_`. [Connect other data](server.md#connect-other-data)
has the other settings, such as `stale_days` for a feed that stopped. A table of a SQLite database
needs no connector: the same page shows how to name its columns.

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
then, also not the agent the session was started for. A caller without access is told that the
connector does not exist.

A connector runs as part of Chronicle, with the same rights. List only files you trust.

If yours is more than one file, the other files are not on Python's path. Add the folder yourself
before you import them, and give them names that nothing else is likely to use.

## Versions

There are two numbers. `interface` is the version of this document, and `version` in `describe` is
your own: change it when your connector changes.

Chronicle loads a connector only when its `interface` is one that it knows. Today that is 1. Within
version 1:

- Chronicle may add methods, record fields and settings that you can leave out. A connector that
  conforms today keeps working.
- It will not take anything away, change what a field means, or make something required.
- A change that would break a connector gets a new number, and a note in the
  [changelog](../CHANGELOG.md) on how to move.

To use something that a later Chronicle adds, say in your own README which version it needs. Older
ones ignore a record field that they do not know. They also ignore `suggest` and `coverage`, which came after
5.17.0, so you can give both without asking for a newer version.

How the index works inside (the size of a passage, the ranking, the patterns for secrets) is not part
of the interface and can change in any release. A source that lists everything follows at the next
refresh. For one that lists only what changed, older records stay as they were until they change. To
bring all of it up to date, delete the index and refresh.
