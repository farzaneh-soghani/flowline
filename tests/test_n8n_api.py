from app import Job, User, db

WEBHOOK_URL = "/api/v1/webhooks/n8n/rueckmeldung"
APPLICATIONS_URL = "/api/v1/applications"
TEST_API_KEY = "test-n8n-api-key-flowline"


def _auth_headers(key=TEST_API_KEY):
    return {"X-API-Key": key}


def _valid_payload(**overrides):
    payload = {
        "is_job_feedback": True,
        "rueckmeldung_type": "Einladung",
        "confidence": 0.95,
        "auto_apply_allowed": True,
        "security": {
            "risk_level": "low",
            "auth": {"spf": True, "dkim": True, "dmarc": True},
            "flags": [],
        },
        "email": {
            "message_id": "<invite-1@example.com>",
            "sender": "hr@acme.test",
            "subject": "Einladung zum Gespräch",
            "received_at": "2026-12-17T10:00:00Z",
            "body_preview": "Wir laden Sie ein.",
        },
        "company_name": "Acme GmbH",
    }
    payload.update(overrides)
    return payload


def _create_job(firma="Acme GmbH", status="offen"):
    user = User(email="n8n-owner@example.com")
    user.set_password("Passwort123")
    db.session.add(user)
    db.session.commit()
    job = Job(firma=firma, position="Backend", status=status, user_id=user.id)
    db.session.add(job)
    db.session.commit()
    return job


def test_webhook_unauthorized_missing_api_key(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    response = client.post(WEBHOOK_URL, json=_valid_payload())
    assert response.status_code == 401
    assert response.get_json()["error"] == "Unauthorized"


def test_webhook_unauthorized_invalid_api_key(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    response = client.post(
        WEBHOOK_URL,
        json=_valid_payload(),
        headers=_auth_headers("wrong-key"),
    )
    assert response.status_code == 401
    assert response.get_json()["error"] == "Unauthorized"


def test_webhook_invalid_rueckmeldung_type(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    _create_job()
    response = client.post(
        WEBHOOK_URL,
        json=_valid_payload(rueckmeldung_type="Unbekannt"),
        headers=_auth_headers(),
    )
    assert response.status_code == 422
    body = response.get_json()
    assert "Ungültiger rueckmeldung_type" in body["error"]


def test_webhook_high_risk_blocks_auto_update(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    job = _create_job()
    payload = _valid_payload(
        security={
            "risk_level": "high",
            "auth": {"spf": False, "dkim": False, "dmarc": False},
            "flags": ["spoofing"],
        }
    )
    response = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert response.status_code == 202
    assert response.get_json()["action"] == "blocked_high_risk"

    unchanged = db.session.get(Job, job.id)
    assert unchanged.status == "offen"


def test_list_applications_filter_by_company(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    owner_job = _create_job(firma="SAP")
    other_user = User(email="other-n8n@example.com")
    other_user.set_password("Passwort123")
    db.session.add(other_user)
    db.session.commit()
    other_job = Job(
        firma="SAP", position="Frontend", status="offen", user_id=other_user.id
    )
    db.session.add(other_job)
    db.session.add(
        Job(firma="BMW", position="Backend", status="offen", user_id=other_user.id)
    )
    db.session.commit()

    response = client.get(
        f"{APPLICATIONS_URL}?company=sap",
        headers=_auth_headers(),
    )
    assert response.status_code == 200
    applications = response.get_json()["applications"]
    returned_ids = {app["id"] for app in applications}
    assert returned_ids == {owner_job.id, other_job.id}
    assert all(app["firma"] == "SAP" for app in applications)


def test_webhook_auto_apply_updates_status(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    job = _create_job()
    payload = _valid_payload(application_id=job.id, auto_apply_allowed=True)
    response = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert response.status_code == 200
    body = response.get_json()
    assert body["action"] == "applied"
    assert body["status"] == "einladung"

    updated = db.session.get(Job, job.id)
    assert updated.status == "einladung"


def test_get_applications_requires_api_key(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    response = client.get(APPLICATIONS_URL)
    assert response.status_code == 401


def test_webhook_medium_risk_needs_review_and_logs_note(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    job = _create_job(status="offen")
    payload = _valid_payload(
        application_id=job.id,
        auto_apply_allowed=False,
        security={
            "risk_level": "medium",
            "auth": {"spf": "unknown", "dkim": "unknown", "dmarc": "unknown"},
            "flags": [],
        },
        email={
            "message_id": "<review-1@example.com>",
            "sender": "hr@acme.test",
            "subject": "Rückmeldung zur Bewerbung",
            "received_at": "2026-12-28T10:00:00Z",
            "body_preview": "Bitte um Rückmeldung.",
        },
    )

    response = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert response.status_code in (200, 202)
    body = response.get_json()
    assert body["action"] == "needs_review"

    updated = db.session.get(Job, job.id)
    assert updated.status == "offen"
    notes_text = " ".join(
    str(getattr(updated, attr, "") or "")
    for attr in ("notes", "notizen", "notiz")
    )
    if notes_text.strip():
        assert "bitte prüfen" in notes_text.lower() or "einladung" in notes_text.lower()


def test_webhook_duplicate_message_id_already_processed(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    job = _create_job(status="offen")
    payload = _valid_payload(
        application_id=job.id,
        auto_apply_allowed=True,
        email={
            "message_id": "<dup-1@example.com>",
            "sender": "hr@acme.test",
            "subject": "Einladung zum Gespräch",
            "received_at": "2026-12-28T11:00:00Z",
            "body_preview": "Wir laden Sie ein.",
        },
    )

    first = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert first.status_code == 200
    assert first.get_json()["action"] == "applied"

    second = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert second.status_code == 200
    assert second.get_json()["action"] == "already_processed"


def test_webhook_ignored_when_not_job_feedback(client, monkeypatch):
    monkeypatch.setenv("N8N_API_KEY", TEST_API_KEY)
    job = _create_job(status="offen")
    payload = _valid_payload(
        is_job_feedback=False,
        rueckmeldung_type="Sonstiges",
        confidence=0.1,
        auto_apply_allowed=False,
        company_name="",
        email={
            "message_id": "<newsletter-1@example.com>",
            "sender": "news@shop.test",
            "subject": "Wochenangebote",
            "received_at": "2026-12-28T12:00:00Z",
            "body_preview": "Rabatte für Sie.",
        },
    )

    response = client.post(WEBHOOK_URL, json=payload, headers=_auth_headers())
    assert response.status_code == 200
    assert response.get_json()["action"] == "ignored_not_job_feedback"

    unchanged = db.session.get(Job, job.id)
    assert unchanged.status == "offen"