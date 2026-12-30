# -*- coding: utf-8 -*-
"""Tests fuer den Multi-User-Forwarding-Webhook (/api/inbound/forwarding)."""

from datetime import datetime, timezone
import pytest

from app import app, db, User, UserEmailSettings, Job


@pytest.fixture
def client():
    """Stellt einen isolierten Flask-Testclient mit In-Memory-SQLite bereit."""
    app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        WTF_CSRF_ENABLED=False,
    )
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


def _create_user_with_settings(
    email: str,
    token: str = "valid-token-123",
    consent: bool = True,
    forwarding: bool = True,
) -> tuple[User, UserEmailSettings]:
    """Legt einen Benutzer samt UserEmailSettings-Eintrag an."""
    user = User(email=email)
    if hasattr(user, "set_password"):
        user.set_password("SecretPass123!")
    elif hasattr(user, "password_hash"):
        from werkzeug.security import generate_password_hash
        user.password_hash = generate_password_hash("SecretPass123!")

    db.session.add(user)
    db.session.flush()

    settings = UserEmailSettings(
        user_id=user.id,
        email_sync_enabled=consent,
        consent_given_at=datetime.now(timezone.utc).replace(tzinfo=None) if consent else None,
        forwarding_enabled=forwarding,
        inbound_token=token,
    )
    db.session.add(settings)
    db.session.commit()
    return user, settings


def test_forwarding_rejects_missing_or_invalid_token(client):
    """Fehlende oder ungueltige Tokens werden mit 401 abgelehnt."""
    res_missing = client.post("/api/inbound/forwarding", json={"subject": "Test"})
    assert res_missing.status_code == 401

    res_invalid = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "wrong-token"},
        json={"subject": "Test"},
    )
    assert res_invalid.status_code == 401


def test_forwarding_requires_dsgvo_opt_in_and_forwarding_enabled(client):
    """Ohne Opt-in oder aktives Forwarding wird die Anfrage mit 403 blockiert."""
    _create_user_with_settings("no-consent@example.com", token="tok-1", consent=False, forwarding=True)
    res_no_consent = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "tok-1"},
        json={"subject": "Einladung"},
    )
    assert res_no_consent.status_code == 403

    _create_user_with_settings("no-fwd@example.com", token="tok-2", consent=True, forwarding=False)
    res_no_fwd = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "tok-2"},
        json={"subject": "Einladung"},
    )
    assert res_no_fwd.status_code == 403


def test_forwarding_creates_needs_review_job_for_owner(client):
    """Gueltige Weiterleitung legt einen Job mit status='needs_review' beim richtigen User an."""
    user, settings = _create_user_with_settings("owner@example.com", token="tok-valid")

    response = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "tok-valid"},
        json={
            "message_id": "msg-1001",
            "firma": "Beispiel GmbH",
            "position": "Junior Full-Stack Developer",
            "text": "Vielen Dank fuer Ihre Bewerbung.",
        },
    )
    assert response.status_code == 202
    data = response.get_json()
    assert data["review_status"] == "needs_review"

    job = Job.query.filter_by(user_id=user.id).first()
    assert job is not None
    assert job.firma == "Beispiel GmbH"
    assert job.position == "Junior Full-Stack Developer"
    assert job.status == "needs_review"

    db.session.refresh(settings)
    assert settings.last_synced_at is not None


def test_forwarding_duplicate_message_id_is_idempotent(client):
    """Doppelte message_id liefert 200 (duplicate) und legt keinen zweiten Job an."""
    user, _ = _create_user_with_settings("dup@example.com", token="tok-dup")
    payload = {
        "message_id": "msg-dup-1",
        "firma": "Beispiel GmbH",
        "position": "Backend Developer",
        "text": "Eingangsbestaetigung",
    }

    first = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "tok-dup"},
        json=payload,
    )
    assert first.status_code == 202

    second = client.post(
        "/api/inbound/forwarding",
        headers={"X-Inbound-Token": "tok-dup"},
        json=payload,
    )
    assert second.status_code == 200
    assert second.get_json()["status"] == "duplicate"

    jobs = Job.query.filter_by(user_id=user.id).all()
    assert len(jobs) == 1