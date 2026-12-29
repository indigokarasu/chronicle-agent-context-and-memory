# What can be connected

Each connector is one Python file that only reads. It needs nothing but Python 3.9. The options stand at the top
of each file.

## From chronicle-connectors

For what is on the user's own computer. One download holds all seven:

```bash
git clone https://github.com/indigokarasu/chronicle-connectors ~/chronicle-connectors
```

The files are in `~/chronicle-connectors/connectors/`. Keep the folder: Chronicle reads through it from then on.

| Source | File | What it reads | One record is | What can stay out |
|---|---|---|---|---|
| Messages | `messages_connector.py` | Apple Messages on a Mac: iMessage, SMS, RCS | one chat on one day | people, groups, unknown senders |
| Mail | `mail_connector.py` | Apple Mail on a Mac, every account in it, and mail files on any computer: an unpacked Google Takeout download, Thunderbird | one mail | people, domains, folders, accounts |
| Calls | `calls_connector.py` | the call history that an iPhone shares with a Mac: who, when, how long | one call | people, callers not in the contacts |
| Voicemails | `voicemails_connector.py` | the Phone app on a Mac (macOS 26 or newer), with Apple's transcripts | one voicemail | people |
| WhatsApp | `whatsapp_connector.py` | WhatsApp for Mac, as far back as the phone sent it, and chats that a phone exported | one chat on one day | people, groups |
| Google Keep | `keep_connector.py` | a Keep download from takeout.google.com, or a local copy | one note | labels, archived notes |
| AI chats | `ai_chats_connector.py` | Claude Code on this computer, and the downloads that Claude and ChatGPT offer under Settings | one conversation | words in the title, project folders |

All of them can leave out everything before a day.

Messages, calls and voicemails work on a Mac only. Mail and WhatsApp work on any computer when there are files to read.
Keep and AI chats work anywhere. On a Mac, messages, the Mail app, calls and voicemails need Full Disk Access. Names come
from the Mac's contacts, which need it too.

## From projects that keep their own data

Each of these reads what its own project made. It is of use only to someone who uses that project, except
Sands, which reads calendars that are there already.

| Source | Project | File | What it reads |
|---|---|---|---|
| Calendar | [Sands](https://github.com/indigokarasu/sands) | `scripts/sands_connector.py` | the Calendar app on a Mac with every account in it, a file of Google Calendar events, or a SQLite table of events |
| People | [Weave](https://github.com/indigokarasu/weave) | `scripts/weave_connector.py` | Weave's database of people and how they know each other |
| Places and taste | [Taste](https://github.com/indigokarasu/taste) | `scripts/taste_connector.py` | Taste's files: places, orders, purchases, preferences |
| Spending | [Styx](https://github.com/indigokarasu/styx) | `scripts/styx_connector.py` | Styx's databases of payments, shops and receipts. Never sign-ins or account numbers |
| Drive files | [Bower](https://github.com/indigokarasu/bower) | `scripts/bower_connector.py` | the list and the text of Google Drive files that Bower keeps |

If the user has the project already, use the connector file in their copy. For a calendar without Sands:

```bash
git clone https://github.com/indigokarasu/sands ~/chronicle-sands
```

Sands can also read Google Calendar live with a sign-in file. Don't set that up here: it needs a sign-in.

## What has no connector

- Claude and ChatGPT chats as they happen. Only their downloads.
- Google Keep and Gmail live, Outlook, Slack, Notion, Apple Notes, Reminders and Photos.
- An iPhone or an Android phone itself. Only what it shares with a Mac.

Any table of a SQLite database can be connected without a connector, and anyone can write a connector:
[the guide](https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md). If something
isn't on this page, say so. Don't write a connector or fetch one from elsewhere unless the user asks.
