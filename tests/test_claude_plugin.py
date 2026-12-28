"""The Claude plugin (packaging/claude/, scripts/build_claude_plugin.py): the built folder is complete, is the same
code as the repository, and works as the first thing a new user starts. It needs no Claude Code."""

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

sys.path.insert(0, str(ROOT))

import build_claude_plugin as builder  # noqa: E402
from chronicle_server import cli, protocol  # noqa: E402

LIMIT = 5 * 1024 * 1024
SKILLS = ("connect-a-source", "shared-memory")
PROGRAM = 'python3 "${CLAUDE_PLUGIN_ROOT}/chronicle_server"'

# A made-up calendar, as a connector of its own.
CALENDAR = '''
import json
from datetime import date
from pathlib import Path

class Calendar:
    def __init__(self, options):
        unknown = set(options) - {"file", "skip"}
        if unknown:
            raise ValueError("unknown option: " + ", ".join(sorted(unknown)))
        self.file, self.skip = Path(options["file"]), options.get("skip", [])
    def _all(self):
        for n, (day, time, title, calendar) in enumerate(json.loads(self.file.read_text())):
            if calendar not in self.skip:
                words = date.fromisoformat(day).strftime("%A ") + day + ", " + time
                yield {"id": str(n), "type": "event", "title": title, "text": "when: " + words + " calendar: " + calendar, "when": day}
    def describe(self):
        return {"interface": 1, "name": "calendar", "version": "1", "title": "Calendar", "about": "Made-up events.",
                "record_types": ["event"], "supports": ["describe", "health", "get", "search", "changes"], "suggest": {"by_date": True}}
    def health(self):
        return {"ok": True, "records": len(list(self._all())), "as_of": "2031-02-01"}
    def get(self, id):
        return next((r for r in self._all() if r["id"] == id), None)
    def search(self, query, limit=20, type=None):
        return [r for r in self._all() if any(w in (r["title"] + r["text"]).lower() for w in query.lower().split())][:limit]
    def changes(self, since=None, limit=100):
        return {"records": list(self._all()), "deleted": [], "full": True, "more": False, "next": None}

def connector(options):
    return Calendar(options)
'''
EVENTS = [("2031-02-03", "10:00 AM", "Team meeting", "Work"), ("2031-02-04", "9:00 AM", "Dentist, Dr. Example", "Personal"),
          ("2031-02-11", "6:30 PM", "Pottery class", "Personal"), ("2031-02-04", "3:00 PM", "Salary talk", "Work")]


def skill(folder, name) -> str:
    return (folder / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def commands(text) -> list:
    """Every command of the memory server that a skill gives, as the arguments it is called with."""
    text = text.replace(PROGRAM, "CHRONICLE")
    blocks = [line for b in re.findall(r"^```\n(.*?)^```", text, re.M | re.S) for line in b.splitlines()]
    return [shlex.split(x)[1:] for x in dict.fromkeys(blocks + re.findall(r"`(CHRONICLE \w[^`]*)`", text)) if x.startswith("CHRONICLE ")]


@unittest.skipUnless((ROOT / ".git").exists() and shutil.which("git"), "it is built from a Git checkout")
class TestClaudePlugin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = Path(cls.tmp.name) / "chronicle"
        cls.files = builder.build(cls.out)
        cls.there = sorted(p.relative_to(cls.out).as_posix() for p in cls.out.rglob("*") if p.is_file())
        cls.manifest = json.loads((cls.out / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))

    def test_the_manifest(self):
        m = self.manifest
        self.assertEqual((m["name"], m["version"], m["author"]["name"]), ("chronicle", builder.version(), "Indigo Karasu"))
        for k in ("privacyPolicyUrl", "supportUrl", "documentationUrl", "homepage"):
            self.assertTrue(m[k].startswith("https://github.com/indigokarasu/"), k)
        for k in ("privacyPolicyUrl", "documentationUrl"):                 # the page is in this repository
            self.assertTrue((ROOT / m[k].split("/blob/main/")[1]).is_file(), k)

    def test_the_install_line(self):
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        (entry,) = market["plugins"]
        source = entry["source"]
        self.assertEqual((entry["name"], market["owner"]["name"]), (self.manifest["name"], self.manifest["author"]["name"]))
        # an https address: with "source": "github" Claude Code asks for an SSH key, which most people do not have
        self.assertEqual((source["source"], source["url"]), ("url", self.manifest["repository"] + ".git"))
        repo = self.manifest["repository"].split("https://github.com/")[1]
        release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("HEAD:refs/heads/" + source["ref"], release)          # the branch each release is put on
        line = "/plugin install %s --marketplace %s\n" % (entry["name"], repo)
        for page in (ROOT / "README.md", self.out / "README.md"):
            self.assertIn(line, page.read_text(encoding="utf-8"), page)
        self.assertNotIn(".claude-plugin/marketplace.json", self.files)      # it lists the plugin; it is not part of it

    def test_the_shared_code_is_unchanged(self):
        for f in self.files:
            if f.startswith(("engine/", "chronicle_server/")) or f in ("plugin.yaml", "LICENSE"):
                self.assertEqual((self.out / f).read_bytes(), (ROOT / f).read_bytes(), f)
        for f in ("engine/core.py", "chronicle_server/__main__.py", "README.md", "LICENSE", ".claude-plugin/icon.png",
                  "skills/shared-memory/SKILL.md"):
            self.assertIn(f, self.files)

    def test_nothing_but_tracked_files(self):
        self.assertEqual(self.there, sorted(self.files))
        own = [f[len(builder.OWN) + 1:] for f in builder.tracked(builder.OWN)]
        self.assertEqual(self.there, sorted(own + builder.tracked(*builder.SHARED)))

    def test_claude_has_the_memory_before_it_answers(self):
        """Claude Code otherwise lists the tools by name only, or not at all in the first turn, and Claude has to fetch them."""
        (server,) = self.manifest["mcpServers"].values()
        self.assertIs(server["alwaysLoad"], True)

    def test_when_to_look_is_the_same_everywhere(self):
        """Server and skill say it in the same words, so they can't contradict each other."""
        text = " ".join(skill(self.out, "shared-memory").split())
        about = re.search(r"description: (.+?) ---", text).group(1)
        for words in ("by yourself, before you answer, whenever the answer may depend on this person",
                      "their people, plans, dates, purchases, places, work", "anything said or decided before",
                      "They don't have to mention the memory"):
            self.assertIn(words, protocol.LOOK)
            self.assertIn(words, about)
            self.assertIn(words, text.replace(about, ""))

    def test_the_skills_name_only_commands_that_exist(self):
        seen = set()
        for name in SKILLS:
            for args in commands(skill(self.out, name)):
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                    a = cli.parser().parse_args(args)
                seen.add(" ".join(x for x in (a.command, getattr(a, "what", None)) if x))
        self.assertLessEqual({"client list", "source try", "source add", "source off", "source on", "refresh", "check", "use"}, seen)

    def test_connecting_a_source(self):
        """The steps of the skill, on a made-up calendar, for someone who has used the memory before."""
        home = Path(self.tmp.name) / "calendar-user"
        home.mkdir()
        file, events, folder = home / "calendar_connector.py", home / "events.json", home / ".chronicle"
        file.write_text(CALENDAR, encoding="utf-8")
        events.write_text(json.dumps(EVENTS), encoding="utf-8")
        options = json.dumps({"file": str(events), "skip": ["Work"]})
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CHRONICLE_", "HERMES_", "PYTHONPATH"))}
        env["HOME"] = env["USERPROFILE"] = str(home)

        def run(*args):
            r = subprocess.run([sys.executable, str(self.out / "chronicle_server"), *args], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

        def ask(tool, args):
            lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                     {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}]
            (server,) = self.manifest["mcpServers"].values()
            r = subprocess.run([sys.executable] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(self.out)) for a in server["args"]],
                               input="".join(json.dumps(x) + "\n" for x in lines), capture_output=True, text=True, env=env, timeout=60)
            return json.loads(r.stdout.splitlines()[1])["result"]["structuredContent"]
        self.assertEqual(run("client", "list"), "")                             # the memory is not on this computer
        ask("memory_remember", {"content": "The Lisbon launch is on 14 May"})
        self.assertTrue(run("client", "list").startswith("claude "))
        before = {p.name: p.read_bytes() for p in folder.glob("*.json")}
        steps = [c for c in commands(skill(self.out, "connect-a-source")) if "FILE" in c or c[:2] == ["refresh", "--source"]][:3]
        self.assertEqual([c[:2] for c in steps], [["source", "try"], ["source", "add"], ["refresh", "--source"]])
        fill = {"NAME": "calendar", "FILE": str(file), "JSON": options}
        look = run(*[fill.get(x, x) for x in steps[0]])
        self.assertIn("2 event", look)
        self.assertNotIn("Salary", look)
        self.assertEqual({p.name: p.read_bytes() for p in folder.glob("*.json")}, before)      # a look changes nothing
        self.assertFalse((folder / "index").exists())
        run(*[fill.get(x, x) for x in steps[1]])
        self.assertEqual(json.loads(run(*[fill.get(x, x) for x in steps[2]]))["problems"], [])

        (first, *_) = ask("memory_search", {"query": "2031-02-04"})["memories"]
        self.assertIn("Tuesday 2031-02-04, 9:00 AM", first["text"])
        self.assertIn("14 May", ask("memory_search", {"query": "Lisbon launch"})["memories"][0]["text"])
        self.assertEqual(ask("memory_status", {})["may_read"]["sources"], ["calendar"])
        self.assertFalse((folder / "logs").exists())                            # the listing says that it writes none
        run("source", "off", "calendar")
        run("refresh")
        self.assertEqual(ask("memory_search", {"query": "2031-02-04"})["memories"], [])
        self.assertNotIn(b"Dentist", (folder / "index" / "index.db").read_bytes())

    def test_what_the_directory_does_not_accept(self):
        self.assertLess(len(self.files), 512)
        for f in self.files:
            self.assertLess((self.out / f).stat().st_size, LIMIT, f)
            self.assertFalse(f.startswith(("bin/", "hooks/")), f)
        self.assertEqual((self.out / ".claude-plugin" / "icon.png").read_bytes()[16:24], (1024).to_bytes(4, "big") * 2)
        self.assertEqual(sorted(p.name for p in (self.out / "skills").iterdir()), sorted(SKILLS))
        for name in SKILLS:
            about = re.match(r"---\nname: %s\ndescription: (.+)\n---\n" % name, skill(self.out, name)).group(1)
            self.assertLess(len(about), 1024, name)              # what the skill format allows
            self.assertNotIn(": ", about, name)                  # YAML would read it as a key

    def test_it_refuses_a_folder_with_something_in_it(self):
        with self.assertRaises(SystemExit):
            builder.build(self.out)

    def test_it_works_right_after_it_is_installed(self):
        (server,) = self.manifest["mcpServers"].values()
        self.assertEqual(server["command"], "python3")
        cmd = [sys.executable] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(self.out)) for a in server["args"]]
        user, project = Path(self.tmp.name) / "user", Path(self.tmp.name) / "project"
        project.mkdir()
        (project / "engine.py").write_text("raise SystemExit('a file of the project was loaded')\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CHRONICLE_", "HERMES_", "PYTHONPATH"))}
        env["HOME"] = env["USERPROFILE"] = str(user)

        def talk(*calls):
            lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}]
            lines += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call", "params": {"name": n, "arguments": a}}
                      for i, (n, a) in enumerate(calls)]
            r = subprocess.run(cmd, input="".join(json.dumps(x) + "\n" for x in lines), capture_output=True, text=True, env=env,
                               cwd=str(project), timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return [json.loads(x)["result"] for x in r.stdout.splitlines()]
        first = talk(("memory_remember", {"content": "The Lisbon launch is on 14 May"}))
        self.assertIn("only when they ask", first[0]["instructions"])
        self.assertEqual(first[0]["serverInfo"]["version"], builder.version())
        again = talk(("memory_search", {"query": "Lisbon launch"}))
        self.assertIn("14 May", again[1]["content"][0]["text"])
        kept = sorted(p.name for p in (user / ".chronicle").iterdir())
        self.assertEqual([k for k in kept if not k.startswith("chronicle.db")], ["clients.json", "clients.lock", "config.json"])      # and no log
        self.assertFalse((project / "__pycache__").exists())

    def test_the_listing_page_says_what_it_does(self):
        page = (self.out / "README.md").read_text(encoding="utf-8")
        for words in ("Connect my messages", "Full Disk Access", "`index/`", "opens no network connection", "CHRONICLE_EMBED_API_KEY", "~/.chronicle", "not encrypted", "Delete your data", "python3 --version"):
            self.assertIn(words, page)
        self.assertGreaterEqual(len(re.findall(r'^- "', page, re.M)), 3)          # three prompts to try


if __name__ == "__main__":
    unittest.main()
