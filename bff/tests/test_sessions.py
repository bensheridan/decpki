"""Tests for Feature 007: session list, revocation, and jti blocklist."""
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("SESSION_SECRET", "testsecret-32-bytes-minimum-xxxx")
os.environ.setdefault("BUNDLE_PATH", "/tmp/nonexistent-bundle-for-tests.cbor")

from session import SqliteSessionStore


# ── SqliteSessionStore unit tests ─────────────────────────────────────────────

class TestSqliteSessionStore:
    def setup_method(self):
        self.store = SqliteSessionStore(path=":memory:")

    def teardown_method(self):
        self.store.close()

    def test_issue_refresh_token_appears_in_list_sessions(self):
        token, _ = self.store.issue_refresh_token("did:test:1")
        sessions = self.store.list_sessions("did:test:1")
        assert any(s["session_id"] == token[:16] for s in sessions)

    def test_revoke_refresh_token_removes_from_list_sessions(self):
        token, _ = self.store.issue_refresh_token("did:test:1")
        self.store.revoke_refresh_token(token)
        sessions = self.store.list_sessions("did:test:1")
        assert all(s["session_id"] != token[:16] for s in sessions)

    def test_is_jti_revoked_returns_false_for_unknown(self):
        assert self.store.is_jti_revoked("nonexistent-jti") is False

    def test_is_jti_revoked_returns_true_after_revocation(self):
        token, _ = self.store.issue_refresh_token("did:test:1")
        session_token, _ = self.store.issue_session_token("did:test:1", refresh_token_hex=token)
        from jose import jwt
        payload = jwt.decode(session_token, os.environ["SESSION_SECRET"], algorithms=["HS256"])
        session_id = token[:16]
        self.store.revoke_session(session_id, "did:test:1")
        assert self.store.is_jti_revoked(payload["jti"])

    def test_list_sessions_returns_active_entries(self):
        token, _ = self.store.issue_refresh_token("did:test:2")
        self.store.issue_session_token("did:test:2", refresh_token_hex=token)
        sessions = self.store.list_sessions("did:test:2")
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == token[:16]
        assert sessions[0]["did"] == "did:test:2"

    def test_list_sessions_skips_expired_entries(self):
        token, _ = self.store.issue_refresh_token("did:test:3")
        # Force-expire the row directly in SQLite
        self.store._conn.execute(
            "UPDATE refresh_tokens SET expires_at = ? WHERE token_hex = ?",
            (int(time.time()) - 1, token),
        )
        self.store._conn.commit()
        sessions = self.store.list_sessions("did:test:3")
        assert sessions == []

    def test_list_sessions_returns_empty_for_unknown_did(self):
        assert self.store.list_sessions("did:unknown") == []

    def test_revoke_session_returns_false_for_unknown(self):
        found, token_hex = self.store.revoke_session("0000000000000000", "did:test:1")
        assert found is False
        assert token_hex is None

    def test_revoke_session_idempotent_second_call(self):
        token, _ = self.store.issue_refresh_token("did:test:4")
        session_id = token[:16]
        found1, _ = self.store.revoke_session(session_id, "did:test:4")
        found2, _ = self.store.revoke_session(session_id, "did:test:4")
        assert found1 is True
        assert found2 is False

    def test_revoke_session_scoped_to_own_did(self):
        token, _ = self.store.issue_refresh_token("did:test:victim")
        found, _ = self.store.revoke_session(token[:16], "did:test:attacker")
        assert found is False
        # Victim's session is untouched
        assert self.store.consume_refresh_token(token) is not None

    def test_issue_session_token_updates_last_jti(self):
        token, _ = self.store.issue_refresh_token("did:test:5")
        entry_before = self.store.consume_refresh_token(token)
        assert entry_before["last_jti"] == ""
        self.store.issue_session_token("did:test:5", refresh_token_hex=token)
        entry_after = self.store.consume_refresh_token(token)
        assert entry_after["last_jti"] != ""

    def test_multiple_sessions_for_same_did(self):
        self.store.issue_refresh_token("did:test:6")
        self.store.issue_refresh_token("did:test:6")
        sessions = self.store.list_sessions("did:test:6")
        assert len(sessions) == 2


# ── Integration tests via FastAPI TestClient ──────────────────────────────────

@pytest.fixture()
def client_with_session():
    """Return (client, session_token, refresh_token, did) for a fresh in-memory store."""
    from main import app
    import main as main_module

    did = "did:local:test-sessions-007"

    with TestClient(app) as c:
        # lifespan has run — now inject a fresh in-memory store and populate it
        store = SqliteSessionStore(path=":memory:")
        main_module._session_store = store

        refresh_token, _ = store.issue_refresh_token(did)
        session_token, _ = store.issue_session_token(did, refresh_token_hex=refresh_token)

        yield c, session_token, refresh_token, did

        store.close()


class TestSessionsEndpoint:
    def test_post_sessions_requires_auth(self, client_with_session):
        client, _, refresh_token, _ = client_with_session
        r = client.post(
            "/api/sessions",
            json={"refresh_token": refresh_token},
        )
        assert r.status_code == 401

    def test_post_sessions_returns_list(self, client_with_session):
        client, session_token, refresh_token, did = client_with_session
        r = client.post(
            "/api/sessions",
            json={"refresh_token": refresh_token},
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert r.status_code == 200
        body = r.json()
        assert "sessions" in body
        assert len(body["sessions"]) == 1
        assert body["sessions"][0]["did"] == did
        assert body["sessions"][0]["is_current"] is True

    def test_delete_session_returns_ok(self, client_with_session):
        client, session_token, refresh_token, did = client_with_session
        session_id = refresh_token[:16]
        r = client.delete(
            f"/api/sessions/{session_id}",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["self_revoked"] is True

    def test_delete_session_not_found(self, client_with_session):
        client, session_token, _, _ = client_with_session
        r = client.delete(
            "/api/sessions/0000000000000000",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert r.status_code == 404

    def test_revoked_session_token_rejected_on_api_me(self, client_with_session):
        client, session_token, refresh_token, _ = client_with_session
        session_id = refresh_token[:16]
        client.delete(
            f"/api/sessions/{session_id}",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        r = client.get("/api/me", headers={"Authorization": f"Bearer {session_token}"})
        assert r.status_code == 401
        assert "revoked" in r.json()["detail"].lower()

    def test_revoked_session_token_rejected_on_login_verify(self, client_with_session):
        client, session_token, refresh_token, _ = client_with_session
        session_id = refresh_token[:16]
        client.delete(
            f"/api/sessions/{session_id}",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        r2 = client.get("/login/verify", headers={"Authorization": f"Bearer {session_token}"})
        assert r2.status_code == 401
        assert "revoked" in r2.json()["detail"].lower()

    def test_delete_other_users_session_returns_404(self, client_with_session):
        client, session_token, _, _ = client_with_session
        import main as main_module
        victim_refresh, _ = main_module._session_store.issue_refresh_token("did:local:victim")
        r = client.delete(
            f"/api/sessions/{victim_refresh[:16]}",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        assert r.status_code == 404
        # Victim's session must be untouched
        assert main_module._session_store.consume_refresh_token(victim_refresh) is not None
