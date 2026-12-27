"""A made-up connector for the connector tests: three people and two trips, in a JSON file.

It is also the smallest complete example of the interface (docs/connectors.md)."""
import json
from datetime import date, timedelta


class Demo:
    def __init__(self, options):
        self.path = options["data"]

    def _rows(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def describe(self):
        return {"interface": 1, "name": "demo", "version": "1.0", "title": "Demo people",
                "about": "Made-up people and trips.", "record_types": ["person", "trip"],
                "supports": ["describe", "health", "get", "search", "changes", "propose", "act"],
                "actions": [{"name": "rename", "description": "Rename a record.", "args": {"id": "which", "to": "new name"}}]}

    def health(self):
        rows = self._rows()
        return {"ok": True, "records": len(rows), "as_of": max(r["at"] for r in rows)}

    @staticmethod
    def _record(r):
        return {"id": r["id"], "type": r["type"], "title": r["title"], "text": r["text"], "updated": r["at"],
                "link": "https://example.com/" + r["id"], "source_ref": "demo.json"}

    def get(self, id):
        return next((self._record(r) for r in self._rows() if r["id"] == id), None)

    def search(self, query, limit=20, type=None):
        words = query.lower().split()
        hits = [(sum(w in (r["title"] + " " + r["text"]).lower() for w in words), r) for r in self._rows()
                if not type or r["type"] == type]
        return [self._record(r) for n, r in sorted(hits, key=lambda x: -x[0]) if n][:limit]

    def changes(self, since=None, limit=100):
        rows = sorted((r for r in self._rows() if not since or (r["at"] + " " + r["id"]) > since),
                      key=lambda r: r["at"] + " " + r["id"])
        page = rows[:limit]
        return {"records": [self._record(r) for r in page], "deleted": [],
                "next": page[-1]["at"] + " " + page[-1]["id"] if page else since, "more": len(rows) > limit}

    def propose(self, since=None, limit=100):
        r = self.changes(since, limit)
        return {"facts": [{"subject": "user", "attribute": "traveling_to", "value": "%s on %s" % (x["title"], x["updated"]),
                           "record_id": x["id"],
                           "confidence": 0.7, "quote": x["text"], "valid_from": x["updated"]}
                          for x in r["records"] if x["type"] == "trip"], "next": r["next"], "more": r["more"]}

    def act(self, action, args):
        rows = self._rows()
        newest = date.fromisoformat(max(r["at"] for r in rows))
        for r in rows:
            if r["id"] == args["id"]:          # with a later date, so that changes() lists it again
                r.update(title=args["to"], at=str(newest + timedelta(days=1)))
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        return {"renamed": args["id"]}


ROWS = [
    {"id": "p1", "type": "person", "title": "Pat Testley", "text": "Potter in Exampleton. Door code: 4821", "at": "2026-01-01"},
    {"id": "p2", "type": "person", "title": "Robin Samplewood", "text": "Pat's cousin, keeps bees", "at": "2026-01-02"},
    {"id": "p3", "type": "person", "title": "Kim Mockford", "text": "Runs the Fakeville library", "at": "2026-01-02"},
    {"id": "t1", "type": "trip", "title": "Trip to Fakeville", "text": "Train, two nights", "at": "2026-02-01"},
    {"id": "t2", "type": "trip", "title": "Trip to Exampleton", "text": "Pottery fair", "at": "2026-02-03"},
]


def connector(options):
    return Demo(options)
