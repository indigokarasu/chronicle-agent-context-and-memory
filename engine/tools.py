"""
Chronicle — Tool surface (§23, exposed via get_tool_schemas/handle_tool_call).

A single dispatcher over ChronicleCore. Tool names are accepted with or without
the `chronicle_` prefix. Every write goes through the atomic append path; every
read is ACL-filtered for the active principal (§15).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from . import access
from .config import INFERENCE_TRUST
from .connectors import connector_tools
from . import speaker as _spk
from .reducer import _normalize_value as _norm_fact_value


class Tools:
    def __init__(self, core):
        self.core = core

    # -- registry ----------------------------------------------------------

    def schemas(self):
        def s(name, desc, props=None, required=None):
            return {"name": f"chronicle_{name}", "description": desc,
                    "parameters": {"type": "object", "properties": props or {}, "required": required or []}}
        text = {"type": "string"}
        out = [
            s("db_query", "Query a registered external SQLite database (SELECT-only).",
              {"db": text, "sql": text}, ["db", "sql"]),
            s("remember", "Store a fact/note/episode/reference/procedure in memory.",
              {"kind": {"type": "string", "enum": ["fact", "episode", "note", "reference", "procedure"]},
               "content": text, "entity": text, "attribute": text,
               "salience": {"type": "string", "enum": ["pinned", "high", "normal", "incidental"]}},
              ["content"]),
            s("search", "Search everything Chronicle holds in one call: beliefs, what was said in past conversations, and every connected source (each result carries a [source] label). Pure tool output is left out unless include_tool_output is true.", {"query": text, "limit": {"type": "integer"}, "include_tool_output": {"type": "boolean"}}, ["query"]),
            s("answer", "Answer a question from memory (read-and-answer, abstains if unknown).", {"query": text}, ["query"]),
            s("ask_about", "Everything known about a person or thing, by name or id: its facts, plus the records that involve it by an exact email address, phone number or id (recent messages, emails, calendar events), newest first. A name shared by several entities returns each as a choice.", {"entity": text}, ["entity"]),
            s("timeline", "Recent episodes in time order.", {}),
            s("history", "Supersession history of a belief.", {"belief_id": text}, ["belief_id"]),
            s("get_context", "Assemble relevant context for a hint.", {"hint": text}, ["hint"]),
            s("explain", "Explain a derived belief (premises + rule).", {"belief_id": text}, ["belief_id"]),
            s("resolve_pointer", "What a masked value in memory points at. Pass a pointer "
                                 "(`env:OPENROUTER_API_KEY`, a vault handle) or any `text` that "
                                 "contains one. Says what kind of reference it is: an environment "
                                 "variable name, or a saved-login handle to look up with the "
                                 "browser_vault tool. It looks nothing up and never returns a "
                                 "secret. Use it instead of asking the user to repeat a credential.",
              {"pointer": text, "text": text}),
            s("list_directives", "List active always/never directives.", {}),
            s("list_contradictions", "List open contradictions.", {}),
            s("correct", "Correct a belief (supersede or retract).", {"belief_id": text, "new_value": text, "reason": text}, ["belief_id"]),
            s("forget", "Retract a belief.", {"belief_id": text, "reason": text}, ["belief_id"]),
            s("withdraw_consent", "Withdraw consent → unlearn a belief.", {"belief_id": text}, ["belief_id"]),
            s("verify", "Queue verification of a belief against its source.", {"belief_id": text}, ["belief_id"]),
            s("grant_read", "Grant a principal read access to a belief.", {"belief_id": text, "principal": text}, ["belief_id", "principal"]),
            s("revoke_read", "Revoke a principal's read access.", {"belief_id": text, "principal": text}, ["belief_id", "principal"]),
            s("set_acl", "Set a belief's read ACL (e.g. private).", {"belief_id": text, "visibility": text}, ["belief_id"]),
            s("set_agent_privacy", "Mark an agent private/shared.", {"agent": text, "private": {"type": "boolean"}}, ["agent"]),
            s("list_principals", "List principals (agents/users).", {}),
            s("list_derivation_rules", "List derivation rules.", {}),
            s("set_rule_enabled", "Enable/disable a derivation rule.", {"rule_id": text, "enabled": {"type": "boolean"}}, ["rule_id", "enabled"]),
            s("list_capabilities", "List federated capability providers.", {}),
            s("list_link_candidates", "List external rows that look like a known entity and are "
                                      "waiting for an identity decision.", {"limit": {"type": "integer"}}),
            s("review_link_candidate", "Adjudicate a link candidate: 'link' binds the entity to the "
                                       "external row, 'reject' dismisses it.",
              {"candidate_id": text, "decision": {"type": "string", "enum": ["link", "reject"]}},
              ["candidate_id", "decision"]),
            s("list_identity_candidates", "List possible entity splits/merges waiting for an "
                                          "identity decision. Evidence only — nothing here has "
                                          "changed an entity.",
              {"status": text, "kind": {"type": "string", "enum": ["split", "merge"]},
               "limit": {"type": "integer"}}),
            s("embedding_status", "Report the active embedder: real local model (with a live test "
                                  "embed) vs offline hashing fallback.", {}),
            s("diagnostics", "Retrieve comprehensive system diagnostics including database event counts, "
                             "active beliefs, vector index state, pending curation jobs, and embedding health.", {}),
            s("plan_context", "Bundle facts + procedures + reflections for a goal.", {"goal": text}, ["goal"]),
            s("reflect", "Record a reflection lesson.", {"situation": text, "action": text, "outcome": text, "lesson": text}, ["situation", "lesson"]),
            s("remember_goal", "Add a standing goal.", {"goal": text}, ["goal"]),
            s("active_goals", "List active goals.", {}),
            s("what_user_knows", "What the user has been told about a topic.", {"topic": text}, ["topic"]),
            s("note_informed", "Record that the user was told something.", {"proposition": text}, ["proposition"]),
            s("unmerge", "Reverse an entity merge.", {"entity_id": text}, ["entity_id"]),
        ]
        hub = getattr(self.core, "connectors", None)
        if hub is not None and hub.items:       # no connector configured: the tool list is unchanged
            out += [s(name, desc, props, req) for name, desc, props, req, _ro in connector_tools(hub)]
        return out

    # -- dispatch ----------------------------------------------------------

    def dispatch(self, principal: str, name: str, args: dict[str, Any]) -> str:
        name = name.removeprefix("chronicle_")
        fn = getattr(self, f"_t_{name}", None)
        if fn is None:
            return json.dumps({"error": f"unknown tool: {name}"})
        try:
            return json.dumps(fn(principal, args), default=str)
        except Exception as e:
            return json.dumps({"error": str(e)})

    def _may(self, principal):
        """May this principal use a connector, by its read_acl.

        A connector comes from the config and belongs to no agent. So "owner_only" means the agents its
        `allow` names and nobody else, also not the agent this session was started for."""
        hub, retrieval = self.core.connectors, self.core.retrieval

        def may(name):
            acl = hub.items[name].read_acl
            rule = access.parse_acl(acl)
            if rule["mode"] != "user_agents":
                return principal in rule["allow"] and principal not in rule["deny"]
            return access.can_read(acl, retrieval.active_principal, principal)
        return may

    def _t_connector_read(self, principal, a):
        hub, a = self.core.connectors, dict(a)
        name = a.pop("connector", None)
        if not name:
            return {"connectors": hub.list(self._may(principal))}
        return hub.read(self._may(principal), name, a.pop("method", None) or "search", **a)

    def _t_connector_review(self, principal, a):
        hub, may = self.core.connectors, self._may(principal)
        if a.get("collect"):
            return hub.collect(may, a["collect"])
        if a.get("proposal_id"):
            return hub.review(may, principal, a["proposal_id"], a.get("decision"))
        return {"proposals": hub.proposals(may, a.get("limit", 20))}

    def _t_connector_act(self, principal, a):
        return self.core.connectors.act(self._may(principal), a["connector"], a["action"], a.get("args"))

    def _t_resolve_pointer(self, principal, a):
        """A masked value leaves `«redacted:env:NAME»` or `«redacted:<handle>»`
        behind; this says which kind of reference that is.

        It reads no `.env` file, no vault module and no environment variable
        (engine/secrets.py). An agent that needs the value of an env-named
        credential gets it from the host; one that needs a saved login uses
        the host's `browser_vault` tool, which registers it for redaction
        first. Asking the user to type the secret again, which is what a bare
        marker invites, puts it in the transcript twice."""
        from . import secrets as _secrets

        pointer = (a.get("pointer") or "").strip()
        if pointer:
            found = [pointer]
        else:
            found = _secrets.pointers_in(a.get("text") or "")
            if not found:
                return {"error": "pass a pointer, or text containing one"}
        out = [dict(_secrets.resolve(p), described=_secrets.describe(p)) for p in found[:20]]
        return {"pointers": out,
                "unresolved": [r["pointer"] for r in out if not r["resolves"]]}

    def _emit(self, type_, payload, principal, **kw):
        return self.core.capture.append(type_, payload, owner=kw.pop("owner", principal),
                                        actor=kw.pop("actor", "agent"), **kw)

    # writes
    def _t_remember(self, principal, a):
        kind = a.get("kind", "note")
        content = a.get("content", "")
        if not content:
            return {"error": "content required"}
        if kind == "fact":
            key = {"entity_id": a.get("entity", "user"),
                   "predicate_canonical": a.get("attribute", "note"),
                   "attribute": a.get("attribute", "note"), "qualifiers_hash": "", "qualifiers": {},
                   "owner": principal, "domain": "user"}
        elif kind == "note":
            key = {"note_type": "belief", "subject": a.get("entity", "general")}
        elif kind == "episode":
            key = {"title": content[:48]}
        elif kind == "reference":
            key = {"topic": a.get("entity", content[:40])}
        else:
            key = {"name": a.get("entity", content[:40])}

        if kind == "fact":
            # Subject hygiene invariant (§15.8, issue #5): a caller-supplied
            # entity/attribute is the one runtime path that can smuggle a
            # composite key straight in -- reject before anything is emitted.
            try:
                access.validate_subject_grounding(key["entity_id"], key["attribute"])
            except ValueError as e:
                return {"error": str(e)}

        # Pre-flight conflict check (facts only, §8.5 domain contradiction policy): look
        # for the active belief this remember is about to collide with, using the exact
        # same lookup + NOOP-dedup normalization the reducer itself uses (_find_existing /
        # _normalize_value in reducer.py), so what we report here matches what the reducer
        # is about to do. domain is forced to 'user' below for every fact written through
        # this tool -- that's what routes it into DOMAIN_POLICY['user'] = 'flag_for_review'
        # instead of the 'general' default (whose conflict handler silently drops the new
        # value and only refreshes last_seen_at on the old one).
        conflicting_belief_id = None
        if kind == "fact":
            existing = self.core.store.query_beliefs(
                "facts",
                "entity_id=? AND predicate_canonical=? AND qualifiers_hash=? AND owner=? "
                "AND domain='user' AND status='active'",
                (key["entity_id"], key["predicate_canonical"], key["qualifiers_hash"], principal),
                limit=1)
            if existing and _norm_fact_value(existing[0]["value"]) != _norm_fact_value(content):
                conflicting_belief_id = existing[0]["belief_id"]

        # For facts, source_event must be unique per call -- the shared literal "tool" made
        # compute_belief_id(kind, key, [source_event]) collapse every conflicting remember
        # for the same key onto the SAME belief_id, so the "new" belief overwrote the
        # "existing" one in place instead of superseding it as a distinct row (destroying
        # the losing value and self-linking the contradiction to its own replacement).
        # Notes and episodes are keyed by their own text: N identical remembers still land
        # on one belief_id / one search hit, while two different notes about one subject
        # are two notes. With the shared literal the id came from the subject alone, so a
        # second note about a subject replaced the first with no trace in search. A
        # procedure or reference is named: saving that name again is an update of it.
        if kind == "fact":
            source_event = f"tool_remember_{uuid.uuid4().hex}"
        elif kind in ("note", "episode"):
            source_event = "tool_" + hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:32]
        else:
            source_event = "tool"
        payload = {"kind": kind, "key": key, "body": content,
                  "source_event": source_event, "source_type": "agent_tool_remember",
                  "salience": a.get("salience", "normal")}
        if kind == "fact":
            payload["domain"] = "user"
        eid = self._emit("asserted", payload, principal, actor="agent", trust_level=INFERENCE_TRUST)

        if conflicting_belief_id:
            return {"status": "conflict_recorded", "event": eid,
                    "conflicts_with": conflicting_belief_id,
                    "message": f"This conflicts with an existing belief ({conflicting_belief_id}); "
                               f"both are recorded and linked via a contradiction for review."}
        return {"status": "stored", "event": eid}

    def _t_correct(self, principal, a):
        self._emit("corrected", {"belief_id": a["belief_id"], "new_body": a.get("new_value"),
                                 "reason": a.get("reason", "agent_correct")}, principal, actor="agent")
        return {"status": "corrected"}

    def _t_forget(self, principal, a):
        self._emit("retracted", {"belief_id": a["belief_id"], "reason": a.get("reason", "agent_forget")},
                   principal, actor="agent")
        return {"status": "retracted"}

    def _t_withdraw_consent(self, principal, a):
        self.core.forgetting.unlearn(a["belief_id"], "consent_withdrawn")
        return {"status": "unlearned"}

    def _t_verify(self, principal, a):
        self.core.store.enqueue_curation("verify", {"belief_id": a["belief_id"]})
        return {"status": "queued"}

    def _t_grant_read(self, principal, a):
        self._emit("grant", {"belief_id": a["belief_id"], "principal": a["principal"]}, principal)
        return {"status": "granted"}

    def _t_revoke_read(self, principal, a):
        self._emit("revoke", {"belief_id": a["belief_id"], "principal": a["principal"]}, principal)
        return {"status": "revoked"}

    def _t_set_acl(self, principal, a):
        # (A1) A belief this principal cannot READ answers "not_found" -- the
        # same shape a missing one gets. Without the check this tool was both
        # an existence oracle over other principals' ids AND a widen: the
        # non-"private" branch below resets read_acl to the default, which
        # would have un-privated somebody else's owner_only belief.
        found = self.core.store.find_belief(a["belief_id"])
        if not found or not access.can_read(found[1].get("read_acl"), found[1].get("owner"), principal):
            return {"error": "not_found"}
        acl = access.make_private(principal) if a.get("visibility") == "private" else access.DEFAULT_ACL
        self.core.store.update_belief(found[0], a["belief_id"], read_acl=acl)
        return {"status": "acl_set", "read_acl": acl}

    def _t_set_agent_privacy(self, principal, a):
        self.core.set_agent_privacy(a["agent"], a.get("private", True))
        return {"status": "set"}

    def _t_unmerge(self, principal, a):
        self._emit("unmerged", {"from_entity": a["entity_id"]}, principal, actor="curator")
        return {"status": "unmerged"}

    def _t_set_rule_enabled(self, principal, a):
        self.core.store.set_rule_enabled(a["rule_id"], bool(a.get("enabled", True)))
        return {"status": "ok"}

    def _t_reflect(self, principal, a):
        # (A1b) The calling principal OWNS the reflection it records. Without
        # this the row landed unattributed and read as legacy -- and a legacy
        # row is the one shape the read gate has to be lenient about.
        rid = self.core.reasoning.reflect(a.get("situation", ""), a.get("action", ""),
                                          a.get("outcome", ""), a.get("lesson", ""),
                                          a.get("applicability", ""), principal=principal)
        return {"status": "reflected", "id": rid}

    def _t_remember_goal(self, principal, a):
        # (A1b) Same: the goal belongs to whoever asked for it.
        return {"status": "ok",
                "id": self.core.reasoning.remember_goal(a["goal"], principal=principal)}

    def _t_note_informed(self, principal, a):
        self._emit("informed", {"proposition": a["proposition"], "importance": a.get("importance", 0.5)},
                   principal, actor="agent")
        return {"status": "noted"}

    # reads
    def _t_search(self, principal, a):
        """Both tiers, as the schema says: `results` (beliefs) and `said` (what
        was said, from the transcript, with its session and date, plus rows
        from connected sources). Beliefs alone missed most of what a user tells
        the agent -- on the production store the transcript is most of the
        memory about them.

        `said` holds what the user and the agent said. A file read or a command's
        output is neither, so pure tool output is dropped (and tool rows are cut
        out of a mixed transcript) unless `include_tool_output` is set. Repeats
        of the same text collapse to one entry. The pool is drawn larger than
        `limit` so the list still fills after those removals."""
        query = a.get("query", "")
        try:
            limit = max(1, min(50, int(a.get("limit", 10) or 10)))
        except (TypeError, ValueError):
            limit = 10
        include_tools = bool(a.get("include_tool_output", False))
        r = self.core.retrieval
        said, seen = [], set()
        pool = r.retrieve_raw(query, limit=min(50, limit * 3), principal=principal,
                              include_folder_cards=True)
        for row in pool:
            if len(said) >= limit:
                break
            eid = row.get("event_id") or ""
            # "folder:" (§F10d, include_folder_cards=True above) names an
            # aggregate card, not a captured event, same as "session:"/"proj:".
            ev = self.core.store.get_event(eid) if eid and not eid.startswith(
                ("session:", "proj:", "folder:")) else None
            text = row.get("excerpt") or ""
            if ev is not None and not include_tools:
                raw = ev.get("payload")
                try:
                    payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except ValueError:
                    payload = {}
                if not payload.get("excerpt"):
                    payload = dict(payload, excerpt=text)
                kept = _spk.reader_text(payload, actor=ev.get("actor") or "", drop_tools=True)
                if not kept.strip():
                    continue
                text = kept
            key = " ".join(text.split())[:300]
            if key in seen:
                continue
            seen.add(key)
            if len(text) > 1500:             # ten of them stay a readable tool result
                text = text[:1500].rsplit(" ", 1)[0] + " …"
            said.append({"excerpt": text, "event_id": eid,
                         "session_id": (ev or {}).get("session_id") or (eid.split(":", 1)[1] if eid.startswith("session:") else ""),
                         "when": ((ev or {}).get("occurred_at") or "")[:16]})
        return {"results": r.search(query, limit=limit, principal=principal), "said": said}

    def _t_answer(self, principal, a):
        return self.core.retrieval.answer(a.get("query", ""), principal=principal,
                                          purpose=a.get("purpose", "*"))

    def _t_ask_about(self, principal, a):
        return {"facts": self.core.retrieval.ask_about(a["entity"], principal=principal)}

    def _t_timeline(self, principal, a):
        return {"timeline": self.core.retrieval.timeline(principal=principal)}

    def _t_history(self, principal, a):
        return {"history": self.core.retrieval.history(a["belief_id"], principal=principal)}

    def _t_get_context(self, principal, a):
        # E12: the packing decision travels with the context it produced (route
        # + precision flag), so a caller/eval can attribute an answer to the
        # budget it was actually given rather than the one it asked for.
        ctx = self.core.retrieval.get_context(a["hint"], principal=principal,
                                              epistemic=self.core.epistemic)
        return {"context": ctx, "debug": dict(self.core.retrieval.last_context_debug)}

    def _t_explain(self, principal, a):
        return self.core.derivation.explain(a["belief_id"], principal)

    def _t_list_directives(self, principal, a):
        # The engine owns the query AND the ACL filter (retrieval.directive_rows);
        # a tool may only ask for what the choke point already narrowed to this
        # principal, never re-issue the store read itself and widen it (A1).
        ds = self.core.retrieval.directive_rows(principal, 50)
        return {"directives": [{"belief_id": d["belief_id"], "body": d.get("body")} for d in ds]}

    def _t_list_contradictions(self, principal, a):
        return {"contradictions": self.core.retrieval.open_contradictions(50, principal)}

    def _t_list_link_candidates(self, principal, a):
        """The federation review queue, filtered to entities this principal may read (§15)."""
        out = []
        for c in self.core.store.get_link_candidates(limit=int(a.get("limit") or 50)):
            ent = self.core.store.get_belief("entities", c.get("entity_id") or "")
            if not ent or not access.can_read(ent.get("read_acl"), ent.get("owner"), principal):
                continue
            out.append({"candidate_id": c["id"], "entity_id": c["entity_id"],
                        "entity_name": ent.get("name"), "provider": c.get("provider"),
                        "external_ref": c["external_ref"], "reason": c.get("candidate_reason"),
                        "score": c.get("score"), "created_at": c.get("created_at")})
        return {"link_candidates": out}

    def _t_list_identity_candidates(self, principal, a):
        """The identity adjudication queue (§E7), filtered to entities this
        principal may read (§15).

        Read-only by construction: there is no companion `_t_apply_*`. A split or
        merge candidate is a QUESTION about identity, and this codebase answers
        none of them automatically."""
        return {"identity_candidates": self.core.identity_candidates(
            principal, status=a.get("status", "pending"), kind=a.get("kind") or "",
            limit=int(a.get("limit") or 50))}

    def _t_review_link_candidate(self, principal, a):
        """Adjudicate one candidate — the only way an external row becomes a link.

        The sweep can propose; only this can decide, and the decision goes through
        the event log like every other write, so it is replayable and auditable."""
        decision = str(a.get("decision") or "").strip()
        if decision not in ("link", "reject"):
            return {"error": "decision must be 'link' or 'reject'"}
        cid = a.get("candidate_id") or ""
        cand = self.core.store.get_link_candidate(cid)
        ent = self.core.store.get_belief("entities", (cand or {}).get("entity_id") or "")
        if not cand or not ent or not access.can_read(ent.get("read_acl"), ent.get("owner"), principal):
            return {"error": "unknown link candidate"}
        event_id = None
        if decision == "link":
            event_id = self._emit("federated", {
                "source_type": "federation", "kind": "link_adjudicated", "decision": "link",
                "entity_id": cand["entity_id"], "provider": cand.get("provider"),
                "external_id": cand["external_ref"], "candidate_id": cid,
                "adjudicated_by": principal}, principal)
        self.core.store.resolve_link_candidate(cid, decision)
        return {"candidate_id": cid, "decision": decision, "entity_id": cand["entity_id"],
                "event_id": event_id}

    def _t_list_principals(self, principal, a):
        return {"principals": self.core.store.all_principals()}

    def _t_list_derivation_rules(self, principal, a):
        return {"rules": self.core.store.get_derivation_rules(enabled_only=False)}

    def _t_list_capabilities(self, principal, a):
        return {"capabilities": self.core.federation.list_capabilities() if self.core.federation else []}

    def _t_embedding_status(self, principal, a):
        return self.core.embedding_status()

    def _t_diagnostics(self, principal, a):
        return self.core.diagnostics()

    def _t_db_query(self, principal, a):
        """Query a registered external SQLite database (SELECT-only).

        Hard rules:
        - Only registered databases (federation.local_dbs) are accessible.
        - Only SELECT statements allowed (rejects INSERT/UPDATE/DELETE/PRAGMA/ATTACH).
        - Single statement only (no multi-statement).
        - Row count capped at 50.
        - Read-only connection enforced.
        """
        import re
        import sqlite3

        db_name = a.get("db", "").strip()
        sql_query = a.get("sql", "").strip()

        if not db_name:
            return {"error": "db name required"}
        if not sql_query:
            return {"error": "sql query required"}

        # Get registered databases from config
        local_dbs = self.core.cfg.get("federation.local_dbs") or []
        db_config = next((d for d in local_dbs if d.get("name") == db_name), None)
        if not db_config:
            return {"error": f"database '{db_name}' not registered"}

        # Parse and validate SQL: single SELECT statement only
        sql_upper = sql_query.upper().strip()

        # Check for forbidden keywords by TOKEN, not substring: a space-delimited
        # " PRAGMA " check misses SQLite's pragma virtual-table functions
        # (pragma_table_info(...), pragma_database_list — no space after
        # "pragma", so " PRAGMA " never matches, and they read PRAGMA-equivalent
        # schema/state without ever using the PRAGMA statement keyword). Extract
        # every identifier-shaped token and reject an exact forbidden keyword OR
        # any identifier starting with "pragma_" (SQLite's whole family of
        # pragma_* table-valued functions), so both spellings are caught. This
        # runs BEFORE the "starts with SELECT" check so e.g. a bare "INSERT ..."
        # still reports the specific operation, not the generic message.
        forbidden = {"INSERT", "UPDATE", "DELETE", "PRAGMA", "ATTACH", "DETACH", "ALTER", "DROP"}
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", sql_query):
            tok_upper = tok.upper()
            if tok_upper in forbidden or tok_upper.startswith("PRAGMA_"):
                return {"error": f"operation '{tok}' not allowed (SELECT-only)"}

        # Ensure starts with SELECT
        if not sql_upper.startswith("SELECT"):
            return {"error": "only SELECT queries allowed"}

        # Check for multiple statements (semicolon not in string literal)
        in_string = False
        quote_char = None
        stmt_count = 0
        for i, c in enumerate(sql_query):
            if c in ('"', "'") and (i == 0 or sql_query[i-1] != "\\"):
                if not in_string:
                    in_string = True
                    quote_char = c
                elif c == quote_char:
                    in_string = False
            elif c == ";" and not in_string:
                stmt_count += 1
        if stmt_count > 0:
            # Allow trailing semicolon but reject multiple statements
            if not sql_query.rstrip().endswith(";") or stmt_count > 1:
                return {"error": "multiple statements not allowed"}

        # Open read-only connection and execute
        try:
            db_path = db_config.get("path")
            if not db_path:
                return {"error": f"database '{db_name}' has no path configured"}

            # Expand home directory
            from pathlib import Path
            db_path = str(Path(db_path).expanduser())

            # Open read-only: URI with mode=ro
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                cursor = conn.cursor()
                cursor.execute(sql_query)
                rows = cursor.fetchmany(50)  # Cap at 50 rows
                result_rows = [dict(r) for r in rows]
                return {
                    "provenance": {"db": db_name, "path": db_path, "read_only": True},
                    "rows": result_rows,
                    "count": len(result_rows),
                    "limited": cursor.rowcount > 50 if cursor.rowcount >= 0 else False
                }
            finally:
                conn.close()
        except sqlite3.Error as e:
            return {"error": f"query failed: {e!s}"}
        except Exception as e:
            return {"error": f"unexpected error: {e!s}"}

    def _t_plan_context(self, principal, a):
        return self.core.reasoning.plan_context(a["goal"], principal=principal)

    def _t_active_goals(self, principal, a):
        return {"goals": self.core.reasoning.active_goals(principal)}

    def _t_what_user_knows(self, principal, a):
        return {"knows": self.core.epistemic.what_user_knows(a["topic"], principal)}
