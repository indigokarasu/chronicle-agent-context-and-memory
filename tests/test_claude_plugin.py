"""The Claude plugin (packaging/claude/, scripts/build_claude_plugin.py): the built folder is complete, is the same
code as the repository, and works as the first thing a new user starts. It needs no Claude Code."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_claude_plugin as builder  # noqa: E402

LIMIT = 5 * 1024 * 1024


@unittest.skipUnless((ROOT / ".git").exists() and shutil.which("git"), "it is built from a Git checkout")
class TestClaudePlugin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = Path(cls.tmp.name) / "chronicle"
        cls.files = builder.build(cls.out)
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

    def test_what_the_directory_does_not_accept(self):
        self.assertLess(len(self.files), 512)
        for f in self.files:
            self.assertLess((self.out / f).stat().st_size, LIMIT, f)
            self.assertFalse(f.startswith(("bin/", "hooks/")), f)
        self.assertEqual((self.out / ".claude-plugin" / "icon.png").read_bytes()[16:24], (1024).to_bytes(4, "big") * 2)
        skill = (self.out / "skills" / "shared-memory" / "SKILL.md").read_text(encoding="utf-8")
        self.assertRegex(skill, r"^---\nname: shared-memory\ndescription: .+\n---\n")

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
        for words in ("opens no network connection", "CHRONICLE_EMBED_API_KEY", "~/.chronicle", "not encrypted", "Delete your data", "python3 --version"):
            self.assertIn(words, page)
        self.assertGreaterEqual(len(re.findall(r'^- "', page, re.M)), 3)          # three prompts to try


if __name__ == "__main__":
    unittest.main()
