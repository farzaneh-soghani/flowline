"""n8n-Integrations-API (Blueprint unter /api/v1)."""

import hashlib
import hmac
import os
from datetime import datetime

from flask import Blueprint, current_app, jsonify, request

n8n_bp = Blueprint("n8n_api", __name__)

RUECKMELDUNG_TYPES = (
    "Einladung",
    "Absage",
    "Eingangsbestätigung",
    "Sonstiges",
)

# Mapping auf die in Job.status verwendeten Werte (siehe templates/edit.html).
RUECKMELDUNG_STATUS_MAP = {
    "Einladung": "einladung",
    "Absage": "absage",
    "Eingangsbestätigung": "offen",
    "Sonstiges": None,
}

ALLOWED_JOB_STATUSES = frozenset({"offen", "einladung", "zusage", "absage"})
ALLOWED_PATCH_FIELDS = frozenset({"status", "notes"})
CONFIDENCE_AUTO_APPLY_MIN = 0.7
API_KEY_HEADERS = ("X-API-Key", "X-Webhook-Secret")


def _unauthorized():
    return jsonify({"error": "Unauthorized"}), 401


def _api_key_matches(provided, expected):
    if not expected or not provided:
        return False
    provided_digest = hashlib.sha256(provided.encode("utf-8")).digest()
    expected_digest = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(provided_digest, expected_digest)


@n8n_bp.before_request
def require_n8n_api_key():
    """Prüft X-API-Key bzw. X-Webhook-Secret gegen N8N_API_KEY."""
    expected = os.getenv("N8N_API_KEY") or ""
    provided = ""
    for header in API_KEY_HEADERS:
        provided = request.headers.get(header, "").strip()
        if provided:
            break
    if not _api_key_matches(provided, expected):
        return _unauthorized()
    return None


def _get_db():
    """Liefert die SQLAlchemy-Instanz der aktuellen Flask-App (mit Fallback)."""
    ext = current_app.extensions.get("sqlalchemy")
    if ext is not None:
        if hasattr(ext, "session"):
            return ext
        db_obj = getattr(ext, "db", None)
        if db_obj is not None:
            return db_obj
    from app import db
    return db


def _get_models():
    """Liefert (db, Job, ProcessedN8nMessage) gebunden an die aktive App."""
    db = _get_db()
    from app import Job, ProcessedN8nMessage
    return db, Job, ProcessedN8nMessage


def _job_to_dict(job):
    return {
        "id": job.id,
        "firma": job.firma,
        "company": job.firma,
        "position": job.position,
        "status": job.status,
        "datum": job.datum,
        "follow_up_datum": job.follow_up_datum,
        "nachgefasst": bool(job.nachgefasst),
        "notes": job.notes or "",
        "user_id": job.user_id,
    }


def _append_note(job, text):
    stamp = datetime.now().strftime("%d.%m.%Y | %H:%M")
    block = f"📅 {stamp}\n{text.strip()}"
    separator = "\n────────────────────\n\n"
    existing = (job.notes or "").strip()
    job.notes = f"{existing}{separator}{block}" if existing else block


def _find_job(payload):
    """Sucht eine passende Bewerbung mit sicheren Fallbacks (ID, Firma, E-Mail-Domain, Text)."""
    db, Job, _ = _get_models()

    user_id = payload.get("user_id")

    def _base_query():
        query = db.session.query(Job)
        if user_id is not None and user_id != "":
            try:
                query = query.filter(Job.user_id == int(user_id))
            except (TypeError, ValueError):
                pass
        return query

    application_id = payload.get("application_id")
    if application_id is not None and application_id != "":
        try:
            return _base_query().filter(Job.id == int(application_id)).first()
        except (TypeError, ValueError):
            return None

    company_name = (payload.get("company_name") or "").strip()
    if company_name:
        job = (
            _base_query()
            .filter(Job.firma.ilike(company_name))
            .order_by(Job.id.desc())
            .first()
        )
        if job is not None:
            return job

        if len(company_name) >= 4:
            job = (
                _base_query()
                .filter(Job.firma.ilike(f"%{company_name}%"))
                .order_by(Job.id.desc())
                .first()
            )
            if job is not None:
                return job

    email_data = payload.get("email") if isinstance(payload.get("email"), dict) else {}
    sender = (email_data.get("sender") or "").strip().lower()
    if "@" in sender:
        domain = sender.rsplit("@", 1)[1].strip().rstrip(">")
        generic_domains = {
            "gmail.com",
            "googlemail.com",
            "outlook.com",
            "hotmail.com",
            "yahoo.com",
            "web.de",
            "gmx.de",
            "beispiel.de",
            "example.com",
            "example.org",
        }
        if domain and domain not in generic_domains:
            domain_stem = domain.split(".", 1)[0]
            if len(domain_stem) >= 4:
                job = (
                    _base_query()
                    .filter(Job.firma.ilike(f"%{domain_stem}%"))
                    .order_by(Job.id.desc())
                    .first()
                )
                if job is not None:
                    return job

    # Sicherer Fallback: Firmenname aus Betreff oder Vorschau gegen Job.firma prüfen.
    search_text = f"{email_data.get('subject') or ''} {email_data.get('body_preview') or ''}".strip()
    if search_text:
        candidates = (
            _base_query()
            .order_by(Job.id.desc())
            .limit(200)
            .all()
        )
        search_lower = search_text.lower()
        for job in candidates:
            firma = (job.firma or "").strip().lower()
            if len(firma) >= 4 and firma in search_lower:
                return job

    return None


def _get_processed(message_id):
    db, _, ProcessedN8nMessage = _get_models()

    if not message_id:
        return None
    return (
        db.session.query(ProcessedN8nMessage).filter_by(message_id=message_id).first()
    )


def _store_processed(message_id, job_id, action):
    db, _, ProcessedN8nMessage = _get_models()

    if not message_id:
        return
    if _get_processed(message_id) is not None:
        return
    db.session.add(
        ProcessedN8nMessage(message_id=message_id, job_id=job_id, action=action)
    )


def _parse_confidence(value):
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@n8n_bp.route("/applications", methods=["GET"])
def list_applications():
    """Listet Bewerbungen als JSON; optional ?company= (case-insensitive)."""
    db, Job, _ = _get_models()

    company = (request.args.get("company") or "").strip()
    query = db.session.query(Job)
    if company:
        query = query.filter(Job.firma.ilike(f"%{company}%"))
    jobs = query.order_by(Job.id.desc()).all()
    return jsonify({"applications": [_job_to_dict(job) for job in jobs]}), 200


@n8n_bp.route("/applications/<int:app_id>", methods=["PATCH"])
def patch_application(app_id):
    """Aktualisiert erlaubte Felder (status, notes) partiell."""
    db, Job, _ = _get_models()

    job = db.session.get(Job, app_id)
    if job is None:
        return jsonify({"error": "Bewerbung nicht gefunden"}), 404

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON-Objekt erwartet"}), 422

    unknown = set(payload.keys()) - ALLOWED_PATCH_FIELDS
    updates = {key: payload[key] for key in ALLOWED_PATCH_FIELDS if key in payload}
    if unknown or not updates:
        return jsonify({
            "error": "Keine gültigen Felder",
            "allowed": sorted(ALLOWED_PATCH_FIELDS),
        }), 422

    if "status" in updates:
        status = str(updates["status"]).strip().lower()
        if status not in ALLOWED_JOB_STATUSES:
            return jsonify({
                "error": "Ungültiger Status",
                "allowed": sorted(ALLOWED_JOB_STATUSES),
            }), 422
        job.status = status

    if "notes" in updates:
        if updates["notes"] is None:
            job.notes = ""
        else:
            job.notes = str(updates["notes"])

    db.session.commit()
    return jsonify({"application": _job_to_dict(job)}), 200


@n8n_bp.route("/webhooks/n8n/rueckmeldung", methods=["POST"])
def webhook_rueckmeldung():
    """Verarbeitet klassifizierte Rückmeldungs-E-Mails aus n8n."""
    db = _get_db()

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "JSON-Objekt erwartet"}), 422

    rueckmeldung_type = payload.get("rueckmeldung_type")
    if rueckmeldung_type not in RUECKMELDUNG_TYPES:
        return jsonify({
            "error": "Ungültiger rueckmeldung_type",
            "allowed": list(RUECKMELDUNG_TYPES),
        }), 422

    confidence = _parse_confidence(payload.get("confidence"))
    if confidence is None or confidence < 0 or confidence > 1:
        return jsonify({"error": "confidence muss eine Zahl zwischen 0 und 1 sein"}), 422

    email_data = payload.get("email") if isinstance(payload.get("email"), dict) else {}
    message_id = (email_data.get("message_id") or "").strip()

    existing = _get_processed(message_id)
    if existing is not None:
        return jsonify({
            "action": "already_processed",
            "previous_action": existing.action,
            "application_id": existing.job_id,
        }), 200

    security = payload.get("security") if isinstance(payload.get("security"), dict) else {}
    risk_level = str(security.get("risk_level") or "low").strip().lower()

    if risk_level == "high":
        _store_processed(message_id, None, "blocked_high_risk")
        db.session.commit()
        return jsonify({
            "action": "blocked_high_risk",
            "reason": "security.risk_level ist high",
        }), 202

    if payload.get("is_job_feedback") is False:
        _store_processed(message_id, None, "ignored_not_job_feedback")
        db.session.commit()
        return jsonify({"action": "ignored_not_job_feedback"}), 200

    job = _find_job(payload)
    if job is None:
        return jsonify({"error": "Keine passende Bewerbung gefunden"}), 404

    auto_apply_allowed = bool(payload.get("auto_apply_allowed"))
    needs_review = (
        not auto_apply_allowed
        or confidence < CONFIDENCE_AUTO_APPLY_MIN
        or risk_level == "medium"
    )

    subject = (email_data.get("subject") or "").strip()
    sender = (email_data.get("sender") or "").strip()
    preview = (email_data.get("body_preview") or "").strip()

    if needs_review:
        lines = [
            f"Bitte prüfen: {rueckmeldung_type} (Status nicht automatisch geändert)",
        ]
        if sender:
            lines.append(f"Von: {sender}")
        if subject:
            lines.append(f"Betreff: {subject}")
        _append_note(job, "\n".join(lines))
        _store_processed(message_id, job.id, "needs_review")
        db.session.commit()
        return jsonify({
            "action": "needs_review",
            "application_id": job.id,
            "status": job.status,
        }), 202

    mapped_status = RUECKMELDUNG_STATUS_MAP[rueckmeldung_type]
    if mapped_status:
        job.status = mapped_status

    lines = [
        f"{rueckmeldung_type} erhalten (automatisch übernommen)",
    ]
    if sender:
        lines.append(f"Von: {sender}")
    if subject:
        lines.append(f"Betreff: {subject}")
    if preview:
        lines.append(f"„{preview}“")
    _append_note(job, "\n".join(lines))

    event = payload.get("event") if isinstance(payload.get("event"), dict) else None
    if rueckmeldung_type == "Einladung" and event and event.get("start_at"):
        # TODO: Es existiert kein Event-/Kalender-Modell. Termin nur in Notizen vermerken,
        # ohne das Job-Schema zu erweitern.
        title = (event.get("title") or "Termin").strip()
        start_at = (event.get("start_at") or "").strip()
        end_at = (event.get("end_at") or "").strip()
        location = (event.get("location_or_link") or "").strip()
        event_lines = [f"Termin: {title}"]
        if end_at:
            event_lines.append(f"Zeit: {start_at} bis {end_at}")
        else:
            event_lines.append(f"Start: {start_at}")
        if location:
            event_lines.append(f"Ort / Link: {location}")
        _append_note(job, "\n".join(event_lines))

    _store_processed(message_id, job.id, "applied")
    db.session.commit()
    return jsonify({
        "action": "applied",
        "application_id": job.id,
        "status": job.status,
    }), 200

    _store_processed(message_id, job.id, "applied")
    db.session.commit()
    return jsonify({
        "action": "applied",
        "application_id": job.id,
        "status": job.status,
    }), 200