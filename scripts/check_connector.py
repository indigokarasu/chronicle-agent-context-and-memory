#!/usr/bin/env python3
"""Check one connector file against Chronicle's connector interface (docs/connectors.md).

    python3 scripts/check_connector.py /path/to/my_connector.py --options '{"db": "/path/to/made-up.db"}'

Use made-up data: the check reads everything the connector offers. Exit 0 when it
conforms, 1 with one line per problem when it does not. Advice goes to standard error and
does not count.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.conformance import advice, check  # noqa: E402
from engine.connectors import load  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("connector", help="the connector's .py file")
    ap.add_argument("--options", default="{}", help="its options, as JSON")
    ap.add_argument("--query", help="words that find a few records, for a connector without changes()")
    a = ap.parse_args(argv)
    try:
        options = json.loads(a.options)
    except ValueError as e:
        ap.error("--options is not valid JSON: %s" % e)
    def make(o):
        return load(a.connector, o)
    problems = check(make, options, query=a.query)
    for p in problems:
        print("- " + p)
    print("%s: %s" % (Path(a.connector).name, "%d problem(s)" % len(problems) if problems else "conforms to interface 1"))
    for x in advice(make, options):
        print("  advice: " + x, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
