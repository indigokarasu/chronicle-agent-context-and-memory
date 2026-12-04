"""
Chronicle — credentials come from the active profile, and keys stay on their host.

The Hermes review of 5.12.1 found two things this file pins:

  * `CHRONICLE_EMBED_API_KEY` and `${VAR}` references in config.yaml were read
    from bare `os.environ`. In a gateway serving several profiles that
    environment is the launch profile's, so profile B could run on profile
    A's key. They now go through `agent.secret_scope.get_secret`
    (engine/hostsecret.py), and a missing scope fails closed.
  * A Bearer key sent over `urllib` followed redirects to any host, carrying
    `Authorization` with it. engine/safe_http.py drops the header when a
    redirect leaves the origin.

Fixtures use obviously fake values.
"""

import os
import shutil
import sys
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

from _tmp_support import has_yaml_parser, temp_home

from engine import hostsecret, safe_http
from engine.config import EMBED_API_KEY_ENV, Config, expand_env_refs

LAUNCH_VALUE = "launch-profile-zz9-Plural-Zalpha7"
PROFILE_VALUE = "work-profile-key-0000"


class _UnscopedSecretError(RuntimeError):
    pass


def _fake_secret_scope(scope=None, multiplex=False):
    """A stand-in `agent.secret_scope` with the real get_secret's contract:
    a scoped value wins; no scope under multiplexing raises; otherwise the
    process environment."""
    mod = types.ModuleType("agent.secret_scope")
    calls = []

    def get_secret(name, default=None):
        calls.append(name)
        if scope is not None:
            return scope.get(name, default)
        if multiplex:
            raise _UnscopedSecretError(name)
        return os.environ.get(name, default)

    mod.get_secret = get_secret
    mod.UnscopedSecretError = _UnscopedSecretError
    mod.calls = calls
    pkg = types.ModuleType("agent")
    pkg.secret_scope = mod
    return {"agent": pkg, "agent.secret_scope": mod}, calls


class TestHostSecret(unittest.TestCase):
    def setUp(self):
        hostsecret._warned_unscoped.clear()
        env = mock.patch.dict(os.environ, {EMBED_API_KEY_ENV: LAUNCH_VALUE})
        env.start()
        self.addCleanup(env.stop)

    def test_the_profile_scope_wins_over_the_launch_environment(self):
        mods, calls = _fake_secret_scope({EMBED_API_KEY_ENV: PROFILE_VALUE})
        with mock.patch.dict(sys.modules, mods):
            self.assertEqual(hostsecret.get(EMBED_API_KEY_ENV), PROFILE_VALUE)
        self.assertEqual(calls, [EMBED_API_KEY_ENV])

    def test_a_key_the_profile_does_not_have_is_unset_not_the_launch_one(self):
        mods, _ = _fake_secret_scope({})
        with mock.patch.dict(sys.modules, mods):
            self.assertIsNone(hostsecret.get(EMBED_API_KEY_ENV))

    def test_no_scope_under_multiplexing_fails_closed(self):
        mods, _ = _fake_secret_scope(None, multiplex=True)
        with mock.patch.dict(sys.modules, mods), self.assertLogs("chronicle.hostsecret", "WARNING"):
            self.assertIsNone(hostsecret.get(EMBED_API_KEY_ENV))
            self.assertEqual(hostsecret.get_str(EMBED_API_KEY_ENV), "")

    def test_without_hermes_the_process_environment_is_the_only_store(self):
        with mock.patch.dict(sys.modules, {"agent": None, "agent.secret_scope": None}):
            self.assertEqual(hostsecret.get(EMBED_API_KEY_ENV), LAUNCH_VALUE)


class TestConfigReadsThroughTheScope(unittest.TestCase):
    def setUp(self):
        hostsecret._warned_unscoped.clear()
        env = mock.patch.dict(os.environ, {EMBED_API_KEY_ENV: LAUNCH_VALUE,
                                           "CHRONICLE_REF_TEST": LAUNCH_VALUE})
        env.start()
        self.addCleanup(env.stop)

    def test_embed_api_key_comes_from_the_profile(self):
        mods, _ = _fake_secret_scope({EMBED_API_KEY_ENV: PROFILE_VALUE})
        with mock.patch.dict(sys.modules, mods):
            cfg = Config({})
        self.assertEqual(cfg.get("embeddings.api_key"), PROFILE_VALUE)

    def test_embed_api_key_is_not_taken_from_the_launch_profile(self):
        mods, _ = _fake_secret_scope({})
        with mock.patch.dict(sys.modules, mods):
            cfg = Config({})
        self.assertNotEqual(cfg.get("embeddings.api_key"), LAUNCH_VALUE)

    def test_env_refs_expand_from_the_profile(self):
        mods, _ = _fake_secret_scope({"CHRONICLE_REF_TEST": PROFILE_VALUE})
        with mock.patch.dict(sys.modules, mods):
            out = expand_env_refs({"a": "${CHRONICLE_REF_TEST}", "b": ["x-${env:CHRONICLE_REF_TEST}"]})
        self.assertEqual(out, {"a": PROFILE_VALUE, "b": ["x-" + PROFILE_VALUE]})

    def test_a_ref_the_profile_does_not_have_stays_a_token(self):
        mods, _ = _fake_secret_scope({})
        with mock.patch.dict(sys.modules, mods):
            self.assertEqual(expand_env_refs("${CHRONICLE_REF_TEST}"), "${CHRONICLE_REF_TEST}")

    @unittest.skipUnless(has_yaml_parser(), "no YAML parser (PyYAML or ruamel.yaml) in this Python")
    def test_the_raw_yaml_path_uses_the_profile_too(self):
        """ChronicleCore._load_memory_config is the path that re-reads
        config.yaml itself; it expands refs and applies the key override."""
        from engine.core import ChronicleCore
        home = temp_home(prefix="scopedcfg_")
        try:
            (Path(home) / "config.yaml").write_text(
                "memory:\n  embeddings:\n    base_url: \"${CHRONICLE_REF_TEST}\"\n")
            mods, _ = _fake_secret_scope({"CHRONICLE_REF_TEST": "http://127.0.0.1:1",
                                          EMBED_API_KEY_ENV: PROFILE_VALUE})
            with mock.patch.dict(sys.modules, mods):
                mem = ChronicleCore._load_memory_config(home)
            self.assertEqual(mem["embeddings"]["base_url"], "http://127.0.0.1:1")
            self.assertEqual(mem["embeddings"]["api_key"], PROFILE_VALUE)
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def test_no_engine_module_reads_a_credential_from_bare_os_environ(self):
        """The rule, applied to the tree: credentials are read by name only
        through engine/hostsecret.py."""
        engine = Path(__file__).parent.parent / "engine"
        offenders = []
        for path in engine.glob("*.py"):
            if path.name == "hostsecret.py":
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                code = line.split("#", 1)[0]
                if ("os.environ.get(" in code or "os.getenv(" in code) and (
                        "KEY" in code or "CHRONICLE_EMBED" in code or "match.group" in code):
                    offenders.append("%s:%d" % (path.name, n))
        self.assertEqual(offenders, [])


class TestRedirects(unittest.TestCase):
    """The redirect handler, driven directly: the suite denies sockets, and
    `redirect_request` is the one place urllib builds the follow-up request."""

    def _follow(self, start, location, code=302, method="POST"):
        data = b"{}" if method == "POST" else None
        req = urllib.request.Request(start, data=data,
                                     headers={"Authorization": "Bearer " + PROFILE_VALUE,
                                              "Content-Type": "application/json"})
        h = safe_http._AuthStrippingRedirect()
        return h.redirect_request(req, None, code, "Found", {}, location)

    def test_a_cross_host_redirect_does_not_carry_the_key(self):
        new = self._follow("https://api.example.invalid/v1/embeddings",
                           "https://elsewhere.example.invalid/v1/embeddings")
        self.assertIsNotNone(new)
        self.assertFalse(new.has_header("Authorization"))
        self.assertNotIn(PROFILE_VALUE, repr(new.header_items()))

    def test_a_scheme_or_port_change_counts_as_another_origin(self):
        for to in ("http://api.example.invalid/v1/embeddings",
                   "https://api.example.invalid:8443/v1/embeddings"):
            with self.subTest(to=to):
                new = self._follow("https://api.example.invalid/v1/embeddings", to)
                self.assertFalse(new.has_header("Authorization"))

    def test_a_same_origin_redirect_keeps_it(self):
        for to in ("https://api.example.invalid/v2/embeddings",
                   "https://API.example.invalid:443/v2/embeddings"):
            with self.subTest(to=to):
                new = self._follow("https://api.example.invalid/v1/embeddings", to)
                self.assertEqual(new.get_header("Authorization"), "Bearer " + PROFILE_VALUE)

    def test_the_opener_uses_the_handler(self):
        handlers = [type(h) for h in safe_http._OPENER.handlers]
        self.assertIn(safe_http._AuthStrippingRedirect, handlers)
        self.assertNotIn(urllib.request.HTTPRedirectHandler, handlers)

    def test_the_clients_that_send_a_key_open_through_it(self):
        engine = Path(__file__).parent.parent / "engine"
        for name in ("extraction.py", "embeddings.py"):
            src = (engine / name).read_text()
            self.assertNotIn("urllib.request.urlopen(", src, name)
            self.assertIn("_safe_http.urlopen(", src, name)

    def test_extraction_and_embeddings_send_through_safe_http(self):
        """Every request that carries the key reaches the safe opener."""
        import io
        import json as _json

        from engine import embeddings as E
        from engine.extraction import LLMExtractor

        sent = []

        class _Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(req, timeout=None):
            sent.append((req.full_url, req.get_header("Authorization")))
            if req.full_url.endswith("/models"):
                body = {"data": [{"id": "nomic-embed-text"}]}
            elif req.full_url.endswith("/chat/completions"):
                body = {"choices": [{"message": {"content": "[]"}}]}
            else:
                body = {"data": [{"embedding": [0.1, 0.2]}]}
            return _Resp(_json.dumps(body).encode())

        base = "http://127.0.0.1:9"
        with mock.patch.object(safe_http._OPENER, "open", side_effect=fake_open):
            emb = E.OpenAICompatEmbedder(base, "m", 2, api_key=PROFILE_VALUE)
            emb._embed_raw("hello", 1)
            emb._embed_raw_batch(["hello"], 1)
            E._discover_embedding_models(base, PROFILE_VALUE)
            LLMExtractor(base, "m", api_key=PROFILE_VALUE)._chat("hi")
        self.assertEqual([u.rsplit("/", 1)[1] for u, _a in sent],
                         ["embeddings", "embeddings", "models", "completions"])
        self.assertTrue(all(a == "Bearer " + PROFILE_VALUE for _u, a in sent))


if __name__ == "__main__":
    unittest.main()
