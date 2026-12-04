"""
Chronicle — reading pointers back out of masked text, without looking them up.

Masking leaves `«redacted:env:NAME»` or `«redacted:<handle>»`. This module
says which kind of reference each is. Since 5.12.2 it looks none of them up:
the Hermes review of 5.12.1 found it reading the default profile's `.env`
from inside another profile and passing handles to the private vault
modules. These tests pin that it no longer touches either.

Fixtures use obviously fake values.
"""

import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from _tmp_support import temp_home

from engine import credentials as C
from engine import secrets as S

VAULT_ID = "vault_ab12cd34ef56"


class TestFindingPointers(unittest.TestCase):
    def test_it_reads_them_out_of_what_masking_wrote(self):
        said = C.redact("the Zoom login is %s password: zz9-Plural-Zalpha7" % VAULT_ID)
        self.assertEqual(S.pointers_in(said), [VAULT_ID])

    def test_several_in_one_text_and_no_duplicates(self):
        text = ("A=«redacted:env:FOO_KEY» B=«redacted:vault_ab12cd34ef56» "
                "C=«redacted:env:FOO_KEY»")
        self.assertEqual(S.pointers_in(text), ["env:FOO_KEY", VAULT_ID])

    def test_a_bare_sentinel_carries_none(self):
        self.assertEqual(S.pointers_in("password: " + C.REDACTED), [])

    def test_the_forms(self):
        """`env:` and the vendor ellipsis are decided here. A vault HANDLE is
        not one shape -- `vault_…` local, `bw:…`, `op:…` route across backends
        -- so anything else is a CANDIDATE handle and only the host's router
        says whether a backend owns it. Guessing the grammar here is how the
        first version of this module ended up local-only."""
        self.assertEqual(S.form_of("env:OPENROUTER_API_KEY"), S.ENV)
        self.assertEqual(S.form_of("ghp_…"), S.PREFIX)
        self.assertEqual(S.form_of(""), S.UNKNOWN)
        for handle in (VAULT_ID, "bw:abc123", "op:Private/Zorblax"):
            with self.subTest(handle=handle):
                self.assertEqual(S.form_of(handle), S.VAULT)

    def test_a_candidate_handle_no_backend_owns_does_not_resolve(self):
        self.assertFalse(S.resolve("something else")["resolves"])


class TestNothingIsLookedUp(unittest.TestCase):
    """The review's two blocking points, as tests."""

    def test_no_env_file_is_read(self):
        """A profile home with a `.env`, and the default home's `.env` two
        levels up. Neither may be opened."""
        import builtins
        from unittest import mock
        root = temp_home(prefix="envread_")
        try:
            prof = Path(root) / "profiles" / "work"
            prof.mkdir(parents=True)
            (Path(root) / ".env").write_text("DEFAULT_ONLY_KEY=zz9-Plural-Zalpha7\n")
            (prof / ".env").write_text("WORK_KEY=zz9-Plural-Zalpha7\n")
            real_open = builtins.open
            opened = []

            def spy(file, *a, **k):
                opened.append(str(file))
                return real_open(file, *a, **k)

            with mock.patch.dict("os.environ", {"HERMES_HOME": str(prof)}), \
                    mock.patch("builtins.open", spy), \
                    mock.patch("pathlib.Path.read_text", side_effect=AssertionError("read")):
                for ptr in ("env:DEFAULT_ONLY_KEY", "env:WORK_KEY"):
                    S.resolve(ptr)
                    S.describe(ptr)
                S.audit(["«redacted:env:DEFAULT_ONLY_KEY»"])
            self.assertEqual([f for f in opened if f.endswith(".env")], [])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_no_vault_module_is_imported(self):
        """`agent.vault_backends` / `agent.vault_store` are private to the
        host. A poisoned stand-in proves the resolver never reaches for them."""
        import sys as _sys
        from unittest import mock

        class _Poison:
            def __getattr__(self, name):
                raise AssertionError("vault module touched: " + name)

        with mock.patch.dict(_sys.modules, {"agent.vault_backends": _Poison(),
                                            "agent.vault_store": _Poison()}):
            for ptr in (VAULT_ID, "bw:abc123", "op:Private/Zorblax"):
                r = S.resolve(ptr)
                self.assertFalse(r["resolves"])
                self.assertEqual(r["reason"], "unavailable")
                self.assertIn("browser_vault", r["detail"])
                S.describe(ptr)

    def test_the_source_imports_neither(self):
        src = (Path(__file__).parent.parent / "engine" / "secrets.py").read_text()
        code = "\n".join(line for line in src.splitlines()
                          if not line.lstrip().startswith("#"))
        body = code.split('"""', 2)[2]        # skip the module docstring
        for forbidden in ("vault_backends", "vault_store", "load_env_file",
                          "os.environ", ".env\"", "getenv", "get_secret"):
            self.assertNotIn(forbidden, body)

    def test_a_set_env_var_is_not_reported(self):
        """Whether a key is set is exactly what the review said the model
        should not learn this way."""
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"CHRONICLE_FAKE_KEY_FOR_TEST": "sk-or-v1-abcdef0123456789"}):
            r = S.resolve("env:CHRONICLE_FAKE_KEY_FOR_TEST")
        self.assertFalse(r["resolves"])
        self.assertEqual(r["reason"], "unavailable")
        self.assertEqual(r["name"], "CHRONICLE_FAKE_KEY_FOR_TEST")
        self.assertNotIn("abcdef0123456789", repr(r))


class TestForms(unittest.TestCase):
    def test_a_vendor_prefix_is_not_a_reference(self):
        r = S.resolve("ghp_…")
        self.assertFalse(r["resolves"])
        self.assertIn("KIND", r["reason"])

    def test_empty_is_unknown(self):
        r = S.resolve("")
        self.assertEqual(r["form"], S.UNKNOWN)
        self.assertNotEqual(r["reason"], "unavailable")


class TestAudit(unittest.TestCase):
    def test_lookups_it_cannot_make_are_undecidable_not_dangling(self):
        a = S.audit(["a «redacted:%s»" % VAULT_ID,
                     "b «redacted:env:FOO_KEY»",
                     "c " + C.REDACTED])
        self.assertEqual(a["pointers"], 2)
        self.assertEqual(a["resolved"], [])
        self.assertEqual(a["dangling"], [])
        self.assertEqual(a["undecidable"], [VAULT_ID, "env:FOO_KEY"])

    def test_it_runs_over_what_masking_actually_produces(self):
        """End to end: mask real text, then audit the masked text."""
        said = C.redact("the Zoom login is %s password: zz9-Plural-Zalpha7" % VAULT_ID)
        self.assertNotIn("Plural-Zalpha7", said)
        self.assertEqual(S.audit([said])["undecidable"], [VAULT_ID])


class TestTheTool(unittest.TestCase):
    """The integration: an agent that meets a masked value in memory can ask
    what it points at, instead of asking the user to type the secret again."""

    def setUp(self):
        from engine.core import ChronicleCore
        self.home = temp_home(prefix="ptrtool_")
        self.core = ChronicleCore(self.home, {"embeddings": {"model": "hashing"}})

    def tearDown(self):
        from engine.core import ChronicleCore
        ChronicleCore._instances.pop(self.core.store.db_path, None)
        shutil.rmtree(self.home, ignore_errors=True)

    def call(self, **args):
        import json
        return json.loads(self.core.tools.dispatch("default", "chronicle_resolve_pointer", args))

    def test_it_is_registered(self):
        names = [t["function"]["name"] if "function" in t else t.get("name")
                 for t in self.core.tools.schemas()]
        self.assertIn("chronicle_resolve_pointer",
                      [n for n in names if n] + ["chronicle_" + (n or "") for n in names])

    def test_an_env_pointer_names_the_variable_and_checks_nothing(self):
        r = self.call(pointer="env:PATH")["pointers"][0]
        self.assertEqual(r["name"], "PATH")
        self.assertFalse(r["resolves"])
        self.assertEqual(r["reason"], "unavailable")

    def test_a_vault_handle_points_at_browser_vault(self):
        r = self.call(pointer=VAULT_ID)["pointers"][0]
        self.assertIn("browser_vault", r["described"])
        for leaked in ("label", "identifier", "origin", "has_otp", "backend"):
            self.assertNotIn(leaked, r)

    def test_it_reads_pointers_out_of_masked_text(self):
        said = C.redact("OPENROUTER_API_KEY=sk-or-v1-abcdef0123456789abcdef0123456789")
        r = self.call(text=said)
        self.assertEqual(r["pointers"][0]["pointer"], "env:OPENROUTER_API_KEY")

    def test_the_tool_result_never_carries_a_value(self):
        """A tool result is written to the session DB, which is exactly what
        the host's value accessors forbid."""
        import os
        os.environ["CHRONICLE_TOOL_SECRET_TEST"] = "zz9-Plural-Zalpha7"
        try:
            blob = repr(self.call(pointer="env:CHRONICLE_TOOL_SECRET_TEST"))
            self.assertNotIn("Plural-Zalpha7", blob)
        finally:
            del os.environ["CHRONICLE_TOOL_SECRET_TEST"]

    def test_nothing_to_resolve_is_an_error_not_a_silent_empty(self):
        self.assertIn("error", self.call(text="no pointers here"))


if __name__ == "__main__":
    unittest.main()
