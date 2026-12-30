# -*- coding: utf-8 -*-
"""Integrationstests fuer die Route /settings/email (Opt-in, Token-Rotation, OAuth)."""

from datetime import datetime, timezone
import pytest

from app import app, db, User, UserEmailSettings
from email_security import encrypt_token

from cryptography.fernet import Fernet


@pytest.fixture
def client():
    """Stellt einen isolierten Flask-Testclient mit In-Memory-SQLite bereit."""
    app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
        WTF_CSRF_ENABLED=False,
        TOKEN_ENCRYPTION_KEY="test-key-for-email-settings-tests",
    )
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.session.remove()
        db.drop_all()


@pytest.fixture
def auth_user(client):
    """Legt einen Testbenutzer an und meldet ihn in der Session an."""
    user = User(email="tester@example.com")
    if hasattr(user, "set_password"):
        user.set_password("SecretPass123!")
    elif hasattr(user, "password_hash"):
        from werkzeug.security import generate_password_hash
        user.password_hash = generate_password_hash("SecretPass123!")

    db.session.add(user)
    db.session.commit()

    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True

    return user


def test_disconnect_oauth_clears_provider_and_encrypted_token(
    client, monkeypatch
):
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())


def test_email_settings_requires_login(client):
    """Nicht angemeldete Nutzer werden auf /login umgeleitet."""
    response = client.get("/settings/email", follow_redirects=False)
    assert response.status_code in (301, 302)
    assert "/login" in response.headers.get("Location", "")


def test_email_settings_get_creates_default_record(client, auth_user):
    """Beim ersten Aufruf wird ein UserEmailSettings-Datensatz angelegt."""
    response = client.get("/settings/email")
    assert response.status_code == 200

    settings = UserEmailSettings.query.filter_by(user_id=auth_user.id).first()
    assert settings is not None
    assert settings.email_sync_enabled is False
    assert settings.consent_given_at is None


def test_opt_in_enable_and_revoke_updates_consent_timestamp(client, auth_user):
    """Aktivieren des DSGVO-Opt-ins setzt consent_given_at, Deaktivieren loescht es."""
    # Opt-in aktivieren
    res_enable = client.post(
        "/settings/email",
        data={"action": "save", "email_sync_enabled": "on"},
        follow_redirects=True,
    )
    assert res_enable.status_code == 200

    settings = UserEmailSettings.query.filter_by(user_id=auth_user.id).first()
    assert settings.email_sync_enabled is True
    assert settings.consent_given_at is not None

    # Opt-in wieder widerrufen
    res_disable = client.post(
        "/settings/email",
        data={"action": "save"},
        follow_redirects=True,
    )
    assert res_disable.status_code == 200

    db.session.refresh(settings)
    assert settings.email_sync_enabled is False
    assert settings.consent_given_at is None


def test_rotate_token_generates_new_token_and_enables_forwarding(client, auth_user):
    """Token-Rotation erzeugt ein neues Token und aktiviert forwarding_enabled."""
    res_first = client.post(
        "/settings/email",
        data={"action": "rotate_token"},
        follow_redirects=True,
    )
    assert res_first.status_code == 200

    settings = UserEmailSettings.query.filter_by(user_id=auth_user.id).first()
    first_token = settings.inbound_token
    assert first_token
    assert settings.forwarding_enabled is True

    # Erneute Rotation muss das Token ersetzen
    res_second = client.post(
        "/settings/email",
        data={"action": "rotate_token"},
        follow_redirects=True,
    )
    assert res_second.status_code == 200

    db.session.refresh(settings)
    assert settings.inbound_token
    assert settings.inbound_token != first_token
    assert settings.forwarding_enabled is True


def test_disconnect_oauth_clears_provider_and_encrypted_token(client, auth_user):
    """Trennen der Google-Verbindung entfernt OAuth-Felder und verschluesseltes Token."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    settings = UserEmailSettings(
        user_id=auth_user.id,
        oauth_provider="google",
        google_email="applicant@gmail.com",
        encrypted_refresh_token=encrypt_token("sample-refresh-token"),
        oauth_connected_at=now,
    )
    db.session.add(settings)
    db.session.commit()

    response = client.post(
        "/settings/email",
        data={"action": "disconnect_oauth"},
        follow_redirects=True,
    )
    assert response.status_code == 200

    db.session.refresh(settings)
    assert settings.oauth_provider is None
    assert settings.google_email is None
    assert settings.encrypted_refresh_token is None
    assert settings.token_expires_at is None
    assert settings.oauth_connected_at is None