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
    _create_job(firma="SAP")
    other_user = User(email="other-n8n@example.com")
    other_user.set_password("Passwort123")
    db.session.add(other_user)
    db.session.commit()
    db.session.add(
        Job(firma="BMW", position="Frontend", status="offen", user_id=other_user.id)
    )
    db.session.commit()

    response = client.get(
        f"{APPLICATIONS_URL}?company=sap",
        headers=_auth_headers(),
    )
    assert response.status_code == 200
    applications = response.get_json()["applications"]
    assert len(applications) == 1
    assert applications[0]["firma"] == "SAP"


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
