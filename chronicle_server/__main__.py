"""`python3 -m chronicle_server ...` from the checkout, or `python3 /path/to/chronicle_server ...` from anywhere."""
import os
import sys

if __package__ in (None, ""):                 # started by path: this folder is sys.path[0], its parent is not there
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != here]
    sys.path.insert(0, os.path.dirname(here))

from chronicle_server.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
