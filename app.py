import os
import io
import hmac
from dotenv import load_dotenv
from datetime import timedelta, datetime, timezone
import requests
from email_security import generate_inbound_token
from sqlalchemy.exc import IntegrityError

# Lade Umgebungsvariablen aus der .env-Datei
load_dotenv()

from flask import (
    Flask,
    jsonify,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    send_file,
    session,
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    login_required,
    logout_user,
    current_user,
)
from werkzeug.security import generate_password_hash, check_password_hash
from itsdangerous import URLSafeTimedSerializer
from flask_babel import Babel, gettext as _

# Imports für die PDF-Generierung
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors

# Initialisierung der Flask-Anwendung
app = Flask(__name__)

# Unterstützte Sprachen (Localization / i18n - Definition der verfügbaren Sprachen und Länderkürzel für Flaggen
LANGUAGES = {
    'de': {'name': 'Deutsch', 'flag': 'de'},
    'en': {'name': 'English', 'flag': 'gb'},
    'fa': {'name': 'فارسی', 'flag': 'ir'},
    'ru': {'name': 'Русский', 'flag': 'ru'},
    'pl': {'name': 'Polski', 'flag': 'pl'},
    'uk': {'name': 'Українська', 'flag': 'ua'},
    'es': {'name': 'Español', 'flag': 'es'},
    'fr': {'name': 'Français', 'flag': 'fr'},
    'zh': {'name': '中文', 'flag': 'cn'},
    'ja': {'name': '日本語', 'flag': 'jp'},
    'tr': {'name': 'Türkçe', 'flag': 'tr'},
    'ar': {'name': 'العربية', 'flag': 'sa'}
}

@app.context_processor
def inject_languages():
    """:ark:
    Context Processor zur Bereitstellung der Sprachen in allen Templates.
    - Macht das 'LANGUAGES'-Dictionary global in Jinja2-Vorlagen verfügbar
    """
    return dict(languages=LANGUAGES)

# Sicherer Secret-Key für Session-Management und Tokens (wird aus .env geladen oder zufällig generiert)
app.secret_key = os.getenv("SECRET_KEY") or os.urandom(24)

# Datenbank-URL Konfiguration (Unterstützung für PostgreSQL auf Render und SQLite lokal)
db_url = os.getenv("DATABASE_URL", "sqlite:///flowline.db")
if db_url.startswith("postgres://"):  # pragma: no cover
    db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif db_url.startswith("postgresql://") and "+psycopg" not in db_url:  # pragma: no cover
    db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)

# Setzt die Datenbank-URI und deaktiviert das Modification-Tracking von SQLAlchemy
app.config["SQLALCHEMY_DATABASE_URI"] = db_url
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# Verbindungseinstellungen zur Vermeidung von 'AdminShutdown'-Fehlern auf Render hinzufügen
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "pool_recycle": 300,
}

# Nur noch die Absender-E-Mail aus der Umgebung laden
MAIL_USERNAME = os.getenv("MAIL_USERNAME")

# Initialisierung der Datenbank-Erweiterung für die Anwendung (Flask-Mail entfernt)
db = SQLAlchemy(app)

# --- LOGIN MANAGER ---
# Initialisiert den Login-Manager und bindet ihn an die Flask-Anwendung
login_manager = LoginManager()
login_manager.init_app(app)

# Definiert die Route für die Login-Seite, falls der Zugriff auf geschützte Seiten verweigert wird
login_manager.login_view = "login"

# Deaktiviert die Standard-Flash-Nachricht bei nicht autorisiertem Zugriff
login_manager.login_message = None#

# --- HELPER FUNCTIONS FOR PASSWORD RESET ---
def generate_reset_token(user):
    """:ark:
    Generiert ein sicheres, zeitlich begrenztes Token für die Passwortwiederherstellung.
    - Nutzt URLSafeTimedSerializer basierend auf dem Secret-Key der Anwendung
    - Verknüpft E-Mail und aktuellen Passwort-Hash mit einem eindeutigen Salt
    """
    serializer = URLSafeTimedSerializer(app.secret_key)
    return serializer.dumps(
        {"email": user.email, "hash": user.password_hash}, salt="password-reset-salt"
    )

# Überprüft das Token und validiert den Benutzer für die Passwortzurücksetzung
def verify_reset_token(token, expiration=3600):
    """:ark:
    Überprüft die Gültigkeit des Tokens und verifiziert den Benutzer.
    - Dekodiert das Token und prüft das Ablaufdatum (Standard: 3600 Sekunden / 1 Stunde)
    - Validiert, ob der Benutzer existiert und sich das Passwort seit der Anforderung nicht geändert hat
    - Gibt das Benutzerobjekt bei Erfolg oder 'None' im Fehlerfall zurück
    """
    serializer = URLSafeTimedSerializer(app.secret_key)
    try:
        # Dekodiert das Token und prüft das Ablaufdatum (Standard: 3600 Sekunden / 1 Stunde)
        data = serializer.loads(token, salt="password-reset-salt", max_age=expiration)
        email = data.get("email")
        token_hash = data.get("hash")

        user = User.query.filter_by(email=email).first()
        # Gibt None zurück, wenn der Benutzer nicht existiert oder sich das Passwort zwischenzeitlich geändert hat
        if not user or user.password_hash != token_hash:
            return None

        return user
    except Exception:
        # Fängt Fehler ab (z. B. abgelaufenes oder manipuliertes Token) und gibt None zurück
        return None

# --- BABEL LOCALE SELECTOR ---
def get_locale():
    """:ark:
    Bestimmt die aktuelle Sprache für die Lokalisierung (i18n) der Anwendung.
    - Prüft zuerst, ob eine Sprache in der Benutzersitzung (Session) gespeichert ist
    - Fällt andernfalls auf die beste Übereinstimmung der Browsersprachen zurück
    - Nutzt 'de' (Deutsch) als Standardsprache, falls keine Übereinstimmung gefunden wird
    """
    # Überprüft, ob der Benutzer bereits eine Sprache in der Session ausgewählt hat
    if "lang" in session:
        return session["lang"]
    # Ermittelt die beste Übereinstimmung aus den akzeptierten Browsersprachen oder fällt auf 'de' (Deutsch) zurück
    return (
        request.accept_languages.best_match(
            ["de", "en", "fa", "ar", "tr", "ru", "pl", "uk", "es", "fr", "zh", "ja"]
        )
        or "de"
    )

# Initialisierung von Flask-Babel mit der benutzerdefinierten Funktion zur Sprachauswahl
babel = Babel(app, locale_selector=get_locale)

# --- HILFSFUNKTION: INBOUND-TOKEN AUS HEADER LESEN ---
def _extract_inbound_token() -> str:
    """Liest das Inbound-Token bevorzugt aus X-Inbound-Token oder Bearer-Header."""
    token = (request.headers.get("X-Inbound-Token") or "").strip()
    if token:
        return token

    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""

# --- DATENBANK-MODELLE ---
class User(UserMixin, db.Model):
    """:ark:
    Datenbankmodell für Benutzer (User).
    - Verwaltet Authentifizierung, E-Mail-Adressen und sichere Passwort-Hashes
    - Stellt eine 1:n-Beziehung zu den jeweiligen Job-Einträgen des Benutzers her
    """
    # Eindeutige ID für jeden Benutzer (Primärschlüssel)
    id = db.Column(db.Integer, primary_key=True)

    # E-Mail-Adresse des Benutzers (muss eindeutig sein und darf nicht leer sein)
    email = db.Column(db.String(120), unique=True, nullable=False)

    # Gespeicherter Passwort-Hash (sichere Speicherung statt Klartext)
    password_hash = db.Column(db.String(200), nullable=False)

    # Verknüpfung zu den Stellenbewerbungen (Eins-zu-viele-Beziehung)
    jobs = db.relationship("Job", backref="owner", lazy=True)

    # 1:1-Verknuepfung zu den E-Mail- und Sync-Einstellungen des Benutzers
    email_settings = db.relationship(
        "UserEmailSettings",
        backref="user",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def set_password(self, password):
        """:ark:
        Generiert und speichert einen sicheren Passwort-Hash.
        - Verwendet die moderne und sichere 'scrypt'-Methode zum Hashen
        """
        # Generiert einen sicheren Passwort-Hash mit der scrypt-Methode
        self.password_hash = generate_password_hash(password, method="scrypt")

    def check_password(self, password):
        """:ark:
        Überprüft die Gültigkeit des eingegebenen Passworts.
        - Vergleicht den Hash des Eingabewerts mit dem in der Datenbank gespeicherten Hash
        """
        # Überprüft, ob das eingegebene Passwort mit dem gespeicherten Hash übereinstimmt
        return check_password_hash(self.password_hash, password)


# --- JOB MODEL ---
class Job(db.Model):
    """:ark:
    Datenbankmodell für Stellenbewerbungen (Job).
    - Speichert alle Details zu einer Bewerbung (Unternehmen, Position, Status, Daten und Notizen)
    - Stellt über den Fremdschlüssel 'user_id' die Zuordnung zum jeweiligen Benutzer sicher
    """
    # Eindeutige ID für jeden Bewerbungseintrag (Primärschlüssel)
    id = db.Column(db.Integer, primary_key=True)

    # Name des Unternehmens und die angestrebte Position (Pflichtfelder)
    firma = db.Column(db.String(100), nullable=False)
    position = db.Column(db.String(100), nullable=False)

    # Aktueller Status der Bewerbung (z. B. "Eingereicht", "Absage", "Zusage")
    status = db.Column(db.String(50), nullable=False)

    # Bewerbungsdatum (Standardmäßig das aktuelle Datum im Format YYYY-MM-DD)
    datum = db.Column(
        db.String(20), default=lambda: datetime.now().strftime("%Y-%m-%d")
    )

    # Optionales Datum für eine Nachverfolgung (Follow-up)
    follow_up_datum = db.Column(db.String(20), nullable=True)

    # Status, ob bereits nachgefasst wurde (Standard: False)
    nachgefasst = db.Column(db.Boolean, default=False)

    # Zusätzliche Notizen zur Bewerbung
    notes = db.Column(db.Text, default="")

    # Fremdschlüssel zur Verknüpfung des Eintrags mit dem entsprechenden Benutzer
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)


# --- n8n-Webhook-Protokoll / Deduplizierungs-Modell ---
class ProcessedN8nMessage(db.Model):
    """Idempotenz-Protokoll für n8n-Webhooks (neue Tabelle, keine Änderung an Job)."""

    __tablename__ = "processed_n8n_message"

    id = db.Column(db.Integer, primary_key=True)
    message_id = db.Column(db.String(255), unique=True, nullable=False, index=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=True)
    action = db.Column(db.String(80), nullable=False)


# n8n-API unter /api/v1 (Blueprint; Import nach den Modellen wegen zyklischer Abhängigkeit)
from api_n8n import n8n_bp  # noqa: E402

app.register_blueprint(n8n_bp, url_prefix="/api/v1")


# --- E-Mail-Einstellungen-Modell (Opt-in, Forwarding & OAuth) ---
class UserEmailSettings(db.Model):
    """Einstellungen fuer Opt-in, Forwarding und OAuth-Sync pro Benutzer."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )

    # Explizites Opt-in (DSGVO)
    email_sync_enabled = db.Column(db.Boolean, default=False, nullable=False)
    consent_given_at = db.Column(db.DateTime, nullable=True)

    # Kanal 1: Dedicated Forwarding
    forwarding_enabled = db.Column(db.Boolean, default=False, nullable=False)
    inbound_token = db.Column(db.String(64), unique=True, nullable=True, index=True)

    # Kanal 2: OAuth 2.0
    oauth_provider = db.Column(db.String(32), nullable=True)
    google_email = db.Column(db.String(120), nullable=True)
    encrypted_refresh_token = db.Column(db.Text, nullable=True)
    token_expires_at = db.Column(db.DateTime, nullable=True)
    oauth_connected_at = db.Column(db.DateTime, nullable=True)

    # Synchronisationsstatus
    last_synced_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now(), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        server_default=db.func.now(),
        onupdate=db.func.now(),
        nullable=False,
    )


# --- USER LOADER & DATENBANK-INITIALISIERUNG ---
@login_manager.user_loader
def load_user(user_id):
    """:ark:
    Lädt ein Benutzerobjekt anhand seiner ID aus der Datenbank.
    - Dient Flask-Login als Callback zur Wiederherstellung der Benutzersitzung bei Folgeanfragen
    - Gibt das entsprechende Benutzerobjekt oder 'None' zurück
    """
    # Lädt den Benutzer anhand der gespeicherten Session-ID aus der Datenbank
    return db.session.get(User, int(user_id))


# Erstellt alle noch nicht existierenden Datenbank-Tabellen beim Start.
with app.app_context():
    try:
        db.create_all()
    except Exception as e:  # pragma: no cover
        print(f"Fehler beim Erstellen der Tabellen: {e}")


# --- JINJA FILTER FÜR DEUTSCHES DATUMSFORMAT ---
@app.template_filter("german_date")
def german_date_filter(date_str):
    """:ark:
    Benutzerdefinierter Jinja-Template-Filter zur Formatierung von Datumsangaben.
    - Konvertiert ein ISO-Datum (YYYY-MM-DD) in das traditionelle Format (DD.MM.YYYY)
    - Gibt bei fehlenden Werten einen mehrsprachigen Platzhalter ('k.A.') zurück
    - Fängt Formatierungsfehler ab und gibt im Fehlerfall den Originalstring aus
    """
    # Gibt 'k.A.' (keine Angabe) zurück, wenn kein Datum angegeben ist (unterstützt Mehrsprachigkeit)
    if not date_str:
        return _("k.A.")

    try:
        # Konvertiert den String vom ISO-Format (YYYY-MM-DD) in ein Datetime-Objekt
        dt = datetime.strptime(str(date_str), "%Y-%m-%d")
        # Formatiert das Datum in das deutsche Format (DD.MM.YYYY)
        return dt.strftime("%d.%m.%Y")
    except ValueError:
        # Falls das Format nicht übereinstimmt, wird der ursprüngliche String zurückgegeben
        return str(date_str)

# --- AUTHENTIFIZIERUNG: REGISTRIERUNG ---
@app.route("/register", methods=["GET", "POST"])
def register():
    """:ark:
    Route für die Benutzerregistrierung.
    - Verarbeitet Formulardaten (POST): E-Mail-Bereinigung, Validierung (Pflichtfelder, Passwortlänge, Duplikatsprüfung)
    - Speichert den neuen Benutzer sicher mit gehashtem Passwort in der Datenbank
    - Zeigt das Registrierungsformular an (GET)
    """
    # Verarbeitet die Formulareingaben beim Absenden (POST-Anfrage)
    if request.method == "POST":
        # Erfasst E-Mail und Passwort aus dem Formular (E-Mail wird bereinigt und klein geschrieben)
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        # Validierung: Prüft, ob Pflichtfelder ausgefüllt sind
        if not email or not password:
            flash(_("❌ Bitte E-Mail und Passwort eingeben!"))
            return redirect(url_for("register"))

        # Validierung: Prüft die Mindestlänge des Passworts (mind. 8 Zeichen)
        if len(password) < 8:
            flash(_("❌ Das Passwort muss mindestens 8 Zeichen lang sein!"))
            return redirect(url_for("register"))

        # Validierung: Prüft, ob die E-Mail-Adresse bereits in der Datenbank existiert
        if User.query.filter_by(email=email).first():
            flash(_("❌ Diese E-Mail-Adresse ist bereits registriert!"))
            return redirect(url_for("register"))

        # Erstellt den neuen Benutzer und speichert ihn in der Datenbank
        try:
            new_user = User(email=email)
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.commit()
            return redirect(url_for("login"))
        except Exception:
            # Roolback bei Datenbankfehlern zur Vermeidung von Fehlzuständen
            db.session.rollback()
            flash(_("❌ Registrierung fehlgeschlagen."))
            return redirect(url_for("register"))

    # Zeigt das Registrierungsformular bei einer GET-Anfrage an
    return render_template("register.html")


# --- AUTHENTIFIZIERUNG: LOGIN ---
@app.route("/login", methods=["GET", "POST"])
def login():
    """:ark:
    Route für die Benutzeranmeldung.
    - Verarbeitet die Anmeldedaten (POST): E-Mail-Abfrage und Passwortprüfung
    - Startet bei erfolgreicher Authentifizierung die Benutzersitzung (Login-Manager)
    - Leitet zur Startseite weiter oder gibt bei Fehlern eine entsprechende Meldung aus
    - Zeigt das Login-Formular an (GET)
    """
    # Verarbeitet die Anmeldedaten beim Absenden des Formulars (POST-Anfrage)
    if request.method == "POST":
        # Liest E-Mail und Passwort aus dem Formular aus
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        # Sucht den Benutzer anhand der E-Mail-Adresse in der Datenbank
        user = User.query.filter_by(email=email).first()

        # Überprüft, ob der Benutzer existiert und das Passwort korrekt ist
        if user and user.check_password(password):
            # Meldet den Benutzer an und startet die Sitzung (Session)
            login_user(user)
            return redirect(url_for("index"))
        else:
            # Zeigt eine Fehlermeldung bei falschen Anmeldedaten an
            flash(_("❌ Ungültige E-Mail-Adresse oder Passwort!"))

    # Zeigt das Anmeldeformular bei einer GET-Anfrage an
    return render_template("login.html")


# --- AUTHENTIFIZIERUNG: LOGOUT ---
@app.route("/logout")
@login_required
def logout():
    """:ark:
    Route für die Benutzerabmeldung.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Beendet die Benutzersitzung (Session) über Flask-Login
    - Leitet den Benutzer zur Anmeldeseite weiter
    """
    # Meldet den aktuell angemeldeten Benutzer ab und beendet die Sitzung
    logout_user()

    # Leitet den Benutzer nach dem Logout zur Login-Seite weiter
    return redirect(url_for("login"))


# --- EINSTELLUNGEN: E-MAIL & AUTOMATISIERUNG ---
@app.route("/settings/email", methods=["GET", "POST"])
@login_required
def email_settings():
    """
    Route für die E-Mail-Einstellungen des angemeldeten Benutzers.
    - Verwaltet das DSGVO-Opt-in inkl. Zeitstempel (consent_given_at)
    - Erzeugt oder rotiert das Forwarding-Token (generate_inbound_token)
    - Zeigt den OAuth-Status an und erlaubt das Trennen der Google-Verbindung
    """
    settings = UserEmailSettings.query.filter_by(user_id=current_user.id).first()
    if settings is None:
        settings = UserEmailSettings(user_id=current_user.id)
        db.session.add(settings)
        db.session.commit()

    if request.method == "POST":
        action = request.form.get("action", "save")

        if action == "rotate_token":
            # Altes Token wird durch ein neues, nicht erratbares Token ersetzt
            settings.inbound_token = generate_inbound_token()
            settings.forwarding_enabled = True
            db.session.commit()
            flash("Neues Forwarding-Token wurde erstellt.", "success")
            return redirect(url_for("email_settings"))

        if action == "disconnect_oauth":
            # OAuth-Verbindung und verschluesseltes Refresh-Token entfernen (DSGVO)
            settings.oauth_provider = None
            settings.google_email = None
            settings.encrypted_refresh_token = None
            settings.token_expires_at = None
            settings.oauth_connected_at = None
            db.session.commit()
            flash("Google-Verbindung wurde getrennt.", "info")
            return redirect(url_for("email_settings"))

        # Opt-in und Forwarding regulär speichern
        sync_enabled = request.form.get("email_sync_enabled") == "on"
        forwarding_enabled = request.form.get("forwarding_enabled") == "on"

        if sync_enabled and not settings.email_sync_enabled:
            settings.consent_given_at = datetime.now(timezone.utc)
        elif not sync_enabled:
            settings.consent_given_at = None

        settings.email_sync_enabled = sync_enabled
        settings.forwarding_enabled = forwarding_enabled

        if forwarding_enabled and not settings.inbound_token:
            settings.inbound_token = generate_inbound_token()

        db.session.commit()
        flash("E-Mail-Einstellungen wurden gespeichert.", "success")
        return redirect(url_for("email_settings"))

    return render_template("email_settings.html", settings=settings)


# --- INBOUND-WEBHOOK: E-MAIL-WEITERLEITUNG (FORWARDING) ---
@app.post("/api/inbound/forwarding")
def inbound_forwarding_webhook():
    """
    Verarbeitet eingehende weitergeleitete E-Mails multi-user-faehig.

    - Authentifiziert den Benutzer ueber inbound_token (kein Token im Query-String)
    - Prueft DSGVO-Opt-in (email_sync_enabled) und forwarding_enabled
    - Validiert den Payload vor der Feldextraktion
    - Verhindert doppelte Verarbeitung ueber message_id (inkl. Race-Condition-Schutz)
    - Legt einen neuen Job-Eintrag mit status="needs_review" zur Pruefung an
    """
    token = _extract_inbound_token()
    if not token:
        return jsonify({"error": "missing_token"}), 401

    settings = UserEmailSettings.query.filter_by(inbound_token=token).first()
    if settings is None or not settings.inbound_token:
        return jsonify({"error": "invalid_token"}), 401

    if not hmac.compare_digest(settings.inbound_token, token):
        return jsonify({"error": "invalid_token"}), 401

    if not settings.email_sync_enabled:
        return jsonify({"error": "consent_required"}), 403

    if not settings.forwarding_enabled:
        return jsonify({"error": "forwarding_disabled"}), 403

    payload = request.get_json(silent=True) or {}
    # Leeren Payload frueh abfangen, bevor Felder extrahiert werden
    if not payload:
        return jsonify({"error": "empty_payload"}), 400

    message_id = (payload.get("message_id") or "").strip() or None
    firma = (
        payload.get("firma")
        or payload.get("from")
        or payload.get("sender")
        or "Unbekannt"
    ).strip()[:100]
    position = (
        payload.get("position")
        or payload.get("subject")
        or "Eingehende E-Mail"
    ).strip()[:100]
    body_text = (payload.get("text") or payload.get("body") or "").strip()

    # Idempotenz: bereits verarbeitete Nachricht vor dem Anlegen eines Jobs abfangen
    if message_id and "ProcessedN8nMessage" in globals():
        existing = ProcessedN8nMessage.query.filter_by(message_id=message_id).first()
        if existing is not None:
            return jsonify({"status": "duplicate", "message_id": message_id}), 200

    note_parts = ["Quelle: Inbound Forwarding (zur Pruefung vorgemerkt)"]
    if message_id:
        note_parts.append(f"Message-ID: {message_id}")
    if body_text:
        note_parts.append(body_text[:1500])

    draft_job = Job(
        user_id=settings.user_id,
        firma=firma or "Unbekannt",
        position=position or "Eingehende E-Mail",
        status="needs_review",
        datum=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        notes="\n".join(note_parts),
    )
    db.session.add(draft_job)
    # Primaerschluessel vor dem Commit beziehen, damit job_id im Tracking verfuegbar ist
    db.session.flush()

    if message_id and "ProcessedN8nMessage" in globals():
        db.session.add(
            ProcessedN8nMessage(
                message_id=message_id,
                job_id=draft_job.id,
                action="forwarding_needs_review",
            )
        )

    settings.last_synced_at = datetime.now(timezone.utc).replace(tzinfo=None)

    try:
        db.session.commit()
    except IntegrityError:
        # Schutz bei gleichzeitigen Anfragen mit derselben message_id (Race Condition)
        db.session.rollback()
        if message_id:
            return jsonify({"status": "duplicate", "message_id": message_id}), 200
        return jsonify({"error": "conflict"}), 409

    return jsonify(
        {
            "status": "queued_for_review",
            "job_id": draft_job.id,
            "review_status": "needs_review",
        }
    ), 202


# --- KONTO: KONTO LÖSCHEN ---
@app.route('/delete-account', methods=['POST'])
@login_required
def delete_account():
    """:ark:
    Route zum Löschen des aktuellen Benutzerkontos.
    - Löscht zugehörige n8n-Protokolle und Bewerbungen des Benutzers
    - Löscht den Benutzerdatensatz aus der Datenbank
    - Beendet die aktive Sitzung (Logout)
    - Zeigt eine Erfolgsmeldung an und leitet zur Startseite weiter
    """
    user = db.session.get(User, current_user.id)
    if user is None:
        logout_user()
        return redirect(url_for('index'))

    try:
        job_ids = [job.id for job in Job.query.filter_by(user_id=user.id).all()]
        if job_ids:
            ProcessedN8nMessage.query.filter(
                ProcessedN8nMessage.job_id.in_(job_ids)
            ).update({"job_id": None}, synchronize_session=False)
            Job.query.filter_by(user_id=user.id).delete(synchronize_session=False)

        db.session.delete(user)
        db.session.commit()
    except Exception:
        db.session.rollback()
        flash(_('❌ Konto konnte nicht gelöscht werden.'), 'error')
        return redirect(url_for('index'))

    logout_user()
    flash(_('Dein Konto wurde erfolgreich gelöscht.'), 'success')
    return redirect(url_for('index'))


# --- PASSWORT-WIEDERHERSTELLUNG: ANFRAGE ---
@app.route("/reset_password_request", methods=["GET", "POST"])
def reset_password_request():
    """:ark:
    Route für die Passwortwiederherstellung (Anforderungsphase).
    - Verarbeitet das Formular (POST): Überprüft die E-Mail-Adresse, generiert ein sicheres Token und versendet die Wiederherstellungs-E-Mail über die Brevo API.
    """
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = User.query.filter_by(email=email).first()

        if user:
            token = generate_reset_token(user)
            reset_url = url_for("reset_password", token=token, _external=True)

            subject_text = _("Passwort zurücksetzen - FlowLine")
            body_text = _(
                "Hallo,\n\n"
                "Sie haben eine Anfrage zum Zurücksetzen Ihres Passworts für FlowLine gestellt.\n"
                "Klicken Sie auf den folgenden Link, um ein neues Passwort zu vergeben:\n\n"
                "%(url)s\n\n"
                "Dieser Link ist 1 Stunde lang gültig.\n"
                "Wenn Sie diese Anfrage nicht gestellt haben, "
                "können Sie diese E-Mail einfach ignorieren.\n\n"
                "Viele Grüße\n"
                "Ihr FlowLine Team"
            ) % {"url": reset_url}

            # --- VERSAND ÜBER BREVO API (HTTP/HTTPS - Port 443) ---
            api_key = os.getenv("BREVO_API_KEY")
            sender_email = os.getenv("MAIL_USERNAME", "flowline.support@gmail.com")

            url = "https://api.brevo.com/v3/smtp/email"
            headers = {
                "accept": "application/json",
                "api-key": api_key,
                "content-type": "application/json"
            }
            payload = {
                "sender": {"name": "FlowLine Support", "email": sender_email},
                "to": [{"email": user.email}],
                "subject": subject_text,
                "textContent": body_text
            }

            try:
                response = requests.post(url, json=payload, headers=headers, timeout=15)
                if response.status_code in [200, 201, 202]:
                    flash(
                        _(
                            "Ein Link zum Zurücksetzen des Passworts wurde an Ihre E-Mail gesendet."
                        )
                    )
                else:
                    print(f"Brevo API Fehler: {response.text}")
                    flash(
                        _(
                            "❌ Fehler beim Senden der E-Mail. Bitte versuchen Sie es später erneut."
                        )
                    )
            except Exception as e:
                print(f"Fehler beim API-Aufruf: {e}")
                flash(
                    _(
                        "❌ Fehler beim Senden der E-Mail. Bitte versuchen Sie es später erneut."
                    )
                )

            return redirect(url_for("login"))
        else:
            flash(_("Falls die E-Mail-Adresse registriert ist, wurde ein Link gesendet."))

    return render_template("reset_request.html")


# --- PASSWORT-WIEDERHERSTELLUNG: PASSWORT ÄNDERN ---
@app.route("/reset_password/<token>", methods=["GET", "POST"])
def reset_password(token):
    """:ark:
    Route zur Vergabe eines neuen Passworts über ein Wiederherstellungs-Token.
    - Überprüft die Gültigkeit des Tokens und leitet bei ungültigen/abgelaufenen Tokens zur Anforderung weiter
    - Verarbeitet das Formular (POST): Validiert die Passwort-Mindestlänge und speichert das neue Passwort sicher als Hash
    - Zeigt das Formular zur Passworteingabe an (GET)
    """
    # Überprüft die Gültigkeit und das Ablaufdatum des gesendeten Tokens
    user = verify_reset_token(token)
    if not user:
        flash(_("❌ Der Link ist ungültig, abgelaufen oder wurde bereits verwendet."))
        return redirect(url_for("reset_password_request"))

    # Verarbeitet das Formular zur Passworteingabe (POST-Anfrage)
    if request.method == "POST":
        password = request.form.get("password", "")

        # Validierung: Prüft die Mindestlänge des neuen Passworts (mind. 8 Zeichen)
        if len(password) < 8:
            flash(_("❌ Das Passwort muss mindestens 8 Zeichen lang sein!"))
            return redirect(url_for("reset_password", token=token))

        # Speichert das neue Passwort sicher als Hash in der Datenbank
        try:
            user.set_password(password)
            db.session.commit()
            flash(
                _("✅ Passwort erfolgreich geändert! Sie können sich jetzt einloggen.")
            )
            return redirect(url_for("login"))
        except Exception:
            # Rollback bei Fehlern während des Speichervorgangs
            db.session.rollback()
            flash(_("❌ Fehler beim Speichern des Passworts."))

    # Zeigt das Formular zur Vergabe des neuen Passworts an
    return render_template("reset_password.html", token=token)


# --- HAUPTSEITE UND JOB-VERWALTUNG ---
@app.route("/", methods=["GET", "POST"])
@login_required
def index():
    """:ark:
    Zentrale Route für die Startseite und Job-Verwaltung (Dashboard).
    - Erfordert eine aktive Anmeldung (@login_required)
    - Verarbeitet das Hinzufügen neuer Bewerbungen mit Validierung und Standard-Follow-up (POST)
    - Ermöglicht das Durchsuchen und Filtern von Bewerbungen nach Unternehmen, Position oder Status (GET)
    - Prüft auf fällige Nachfassaktionen (Erinnerungen) und generiert entsprechende Benachrichtigungen
    - Übergibt alle relevanten Daten an die Hauptvorlage (index.html)
    """
    # Standardmäßiges Follow-up-Datum auf 14 Tage ab heute festlegen
    default_follow_up = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")

    # Verarbeitet das Hinzufügen einer neuen Bewerbung (POST-Anfrage)
    if request.method == "POST":
        firma = request.form.get("firma", "").strip()
        position = request.form.get("position", "").strip()
        status = request.form.get("status", "offen").strip()
        custom_follow_up = request.form.get("follow_up_datum", "").strip()

        # Falls kein individuelles Datum angegeben wurde, Standardwert nutzen
        if not custom_follow_up:
            custom_follow_up = default_follow_up

        # Validierung der Pflichtfelder (Firma und Position)
        if not firma or not position:
            flash(_("❌ Firma und Position sind Pflichtfelder!"))
            return redirect(url_for("index"))

        # Neuen Job-Eintrag für den aktuellen Benutzer in der Datenbank speichern
        try:
            new_job = Job(
                firma=firma,
                position=position,
                status=status,
                follow_up_datum=custom_follow_up,
                user_id=current_user.id,
                nachgefasst=False,
            )
            db.session.add(new_job)
            db.session.commit()
        except Exception:
            db.session.rollback()
            flash(_("❌ Fehler beim Speichern!"))

        return redirect(url_for("index"))

    # Erfasst den Suchbegriff aus den URL-Parametern (GET-Anfrage)
    search_query = request.args.get("q", "").strip()

    # Filtert die Bewerbungen des aktuell angemeldeten Benutzers
    query = Job.query.filter_by(user_id=current_user.id)
    if search_query:
        query = query.filter(
            (Job.firma.ilike(f"%{search_query}%"))
            | (Job.position.ilike(f"%{search_query}%"))
            | (Job.status.ilike(f"%{search_query}%"))
        )
    jobs = query.all()

    # Prüfung auf fällige Nachfassaktionen (Erinnerungen)
    heute = datetime.now().strftime("%Y-%m-%d")
    erinnerungen_anzahl = 0
    active_statuses = ["offen", "einladung"]

    for job in jobs:
        if (
            job.follow_up_datum
            and job.follow_up_datum <= heute
            and job.status.lower() in active_statuses
            and not job.nachgefasst
        ):

            job.is_due = True
            erinnerungen_anzahl += 1
        else:
            job.is_due = False

    # Benachrichtigung ausgeben, falls fällige Erinnerungen vorliegen
    if erinnerungen_anzahl > 0 and not search_query:
        flash(
            _(
                "Achtung: Bei %(num)d Bewerbung(en) ist ein Nachfassen oder Termin fällig!"
            )
            % {"num": erinnerungen_anzahl}
        )

    return render_template(
        "index.html",
        jobs=jobs,
        user=current_user,
        search_query=search_query,
        default_follow_up=default_follow_up,
    )


# --- JOB-VERWALTUNG: NACHGEFASST-STATUS UMSCHALTEN ---
@app.route("/toggle_nachgefasst/<int:job_id>")
@login_required
def toggle_nachgefasst(job_id):
    """:ark:
    Route zum Umschalten des Nachfass-Status ('nachgefasst') einer Bewerbung.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Validiert, ob der Job existiert und dem aktuell angemeldeten Benutzer gehört (sonst 404)
    - Kehrt den Boolean-Wert des Status um und speichert die Änderung in der Datenbank
    - Leitet den Benutzer nahtlos zur vorherigen Seite (Referrer) oder zur Startseite zurück
    """
    # Sucht den Job anhand der ID und stellt sicher, dass er dem aktuellen Benutzer gehört (404 falls nicht)
    job = Job.query.filter_by(id=job_id, user_id=current_user.id).first_or_404()

    # Kehrt den aktuellen Status der Nachverfolgung um (True -> False / False -> True)
    job.nachgefasst = not job.nachgefasst

    # Speichert die Änderung in der Datenbank
    db.session.commit()

    # Leitet den Benutzer zur vorherigen Seite oder zur Hauptseite zurück
    return redirect(request.referrer or url_for("index"))


# --- GLOBAL CONTEXT PROCESSOR FÜR TEMPLATES ---
@app.context_processor
def inject_global_vars():
    """:ark:
    Globaler Context Processor für Flask-Templates (Jinja).
    - Ermittelt die aktuell aktive Sprache über die Funktion 'get_locale()'
    - Stellt 'current_lang' sowie die Übersetzungsfunktion '_' automatisch in allen HTML-Templates zur Verfügung
    """
    # Ermittelt die aktuell gewählte Sprache für die Benutzeroberfläche
    lang = get_locale()

    # Stellt 'current_lang' und die Übersetzungsfunktion '_' global in allen Jinja-Templates zur Verfügung
    return dict(current_lang=lang, _=_)


# --- SPRACHSTEUERUNG UND LOKALISIERUNG ---
@app.route("/set_language/<lang>")
def set_language(lang):
    """:ark:
    Route zur manuellen Umschaltung der Anwendungssprache (Lokalisierung).
    - Prüft, ob der angeforderte Sprachcode in der Liste der unterstützten Sprachen enthalten ist
    - Speichert die gültige Sprachauswahl dauerhaft in der Benutzersitzung (Session)
    - Leitet den Benutzer nahtlos zur vorherigen Ansicht (Referrer) oder zur Startseite zurück
    """
    # Überprüft, ob die angeforderte Sprache unterstützt wird
    if lang in ["de", "en", "fa", "ru", "pl", "uk", "es", "fr", "ja", "zh", "tr", "ar"]:
        # Speichert die gewählte Sprache in der aktuellen Sitzung (Session)
        session["lang"] = lang

    # Leitet den Benutzer zurück zur vorherigen Seite oder zur Hauptseite
    return redirect(request.referrer or url_for("index"))


# --- PDF-EXPORT VERWALTUNG ---
@app.route("/export_pdf")
@login_required
def export_pdf():
    """:ark:
    Route zum Exportieren der Bewerbungsübersicht als PDF-Dokument.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Filtert alle Bewerbungen des aktuellen Benutzers aus der Datenbank
    - Generiert ein tabellarisches PDF-Dokument mit ReportLab (In-Memory-Stream)
    - Formatiert Datumsangaben und Tabellen-Styling für eine professionelle Optik
    - Sendet das erzeugte PDF als Datei-Download an den Benutzer
    """
    # Ruft alle Bewerbungen des aktuell angemeldeten Benutzers ab
    jobs = Job.query.filter_by(user_id=current_user.id).all()

    # Erstellt einen In-Memory Byte-Stream für das PDF
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    elements = []

    # Formatierung des Seitentitels definieren
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleStyle", parent=styles["Heading1"], fontSize=18, spaceAfter=20
    )
    
    # Formatierung der Tabellenzellen definieren
    cell_style = ParagraphStyle(
        "CellStyle",
        parent=styles["Normal"],
        fontSize=9,
        leading=11,
    )

    # Formatierung der Kopfzeile der Tabelle definieren
    header_style = ParagraphStyle(
        "HeaderStyle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        textColor=colors.whitesmoke,
    )

    # Titel mit der E-Mail-Adresse des Benutzers zum PDF hinzufügen
    elements.append(
        Paragraph(f"{_('Bewerbungsübersicht')} - {current_user.email}", title_style)
    )
    elements.append(Spacer(1, 10))

    # Kopfzeile der Tabelle festlegen (Spalten: Firma, Position, Datum, Erinnerung, Status)
    data = [[
        Paragraph(_("Firma"), header_style),
        Paragraph(_("Position"), header_style),
        Paragraph(_("Datum"), header_style),
        Paragraph(_("Erinnerung"), header_style),
        Paragraph(_("Status"), header_style)
    ]]

    for j in jobs:
        # Erstellungsdatum im deutschen Format (TT.MM.JJJJ) formatieren
        datum_formatted = (
            datetime.strptime(j.datum, "%Y-%m-%d").strftime("%d.%m.%Y")
            if j.datum
            else "-"
        )

        # Bedingung: Bei den Status 'Zusage' oder 'Absage' wird kein Erinnungsdatum benötigt (-)
        status_lower = j.status.lower() if j.status else ""
        if status_lower in ["zusage", "absage"]:
            follow_up_formatted = "-"
        else:
            follow_up_formatted = (
                datetime.strptime(j.follow_up_datum[:10], "%Y-%m-%d").strftime("%d.%m.%Y")
                if j.follow_up_datum
                else "-"
            )

        # Tabellenzeile hinzufügen (Paragraphs ermöglichen Zeilenumbrüche in langen Texten)
        data.append(
            [
                Paragraph(j.firma or "", cell_style),
                Paragraph(j.position or "", cell_style),
                Paragraph(datum_formatted, cell_style),
                Paragraph(follow_up_formatted, cell_style),
                Paragraph(j.status.capitalize() if j.status else "", cell_style),
            ]
        )

    # Erstellung der Tabelle mit Spaltenbreiten und Styling
    pdf_table = Table(data, colWidths=[110, 130, 80, 90, 80])
    pdf_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#029cc7")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                (
                    "ROWBACKGROUNDS",
                    (0, 1),
                    (-1, -1),
                    [colors.white, colors.HexColor("#f8f9fa")],
                ),
            ]
        )
    )

    elements.append(pdf_table)
    # PDF-Dokument ausführen und generieren
    doc.build(elements)

    # Stream-Zeiger an den Anfang zurücksetzen
    buffer.seek(0)

    # PDF-Datei als Download an den Benutzer senden
    return send_file(
        buffer,
        as_attachment=True,
        download_name=f"Bewerbungen_{datetime.now().strftime('%Y%m%d')}.pdf",
        mimetype="application/pdf",
    )


# --- STATISTIKEN ZU DEN BEWERBUNGEN ---
@app.route("/stats")
@login_required
def stats():
    """:ark:
    Route zur Anzeige statistischer Auswertungen der Bewerbungsaktivitäten.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Ermittelt die Gesamtzahl der Bewerbungen sowie den Status-Anteil der 'offenen' Bewerbungen
    - Berechnet prozentuale Kennzahlen zur besseren Übersicht (unter Berücksichtigung von Division-durch-Null-Szenarien)
    - Übergibt die berechneten Daten an das Template 'stats.html' zur Visualisierung
    """
    # Ruft alle Bewerbungen des aktuell angemeldeten Benutzers ab
    jobs = Job.query.filter_by(user_id=current_user.id).all()

    # Berechnet die Gesamtzahl der Bewerbungen
    total = len(jobs)

    # Ermittelt die Anzahl der offenen Bewerbungen
    offen = sum(1 for j in jobs if (j.status or "").strip().lower() == "offen")

    # Berechnet den prozentualen Anteil der offenen Bewerbungen (Vermeidung von Division durch Null)
    offen_prozent = round((offen / total * 100), 1) if total > 0 else 0

    # Übergibt die berechneten statistischen Werte an das Template 'stats.html'
    return render_template(
        "stats.html", total=total, offen=offen, offen_prozent=offen_prozent
    )


# --- JOB-VERWALTUNG: BEWERBUNG LÖSCHEN ---
@app.route("/delete/<int:id>")
@login_required
def delete_job(id):
    """:ark:
    Route zum Löschen eines bestehenden Bewerbungseintrags.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Validiert den Zugriff auf den spezifischen Job-Eintrag (Besitzprüfung durch 'user_id', sonst 404)
    - Führt die Löschoperation in der Datenbank durch und bietet Fehlerbehandlung mittels Rollback
    - Gibt eine Bestätigungs- oder Fehlermeldung via Flash-Nachricht aus
    - Leitet den Benutzer nach Abschluss zur Hauptseite zurück
    """
    # Sucht die Bewerbung anhand der ID und prüft, ob sie dem aktuellen Benutzer gehört (404 falls nicht)
    job = Job.query.filter_by(id=id, user_id=current_user.id).first_or_404()

    # Löscht den Eintrag aus der Datenbank
    try:
        db.session.delete(job)
        db.session.commit()
        flash(_("🗑️ Bewerbung gelöscht!"))
    except Exception:
        # Rollback bei Datenbankfehlern
        db.session.rollback()
        flash(_("❌ Fehler beim Löschen!"))

    # Leitet den Benutzer zurück zur Hauptseite
    return redirect(url_for("index"))


# --- JOB-VERWALTUNG: BEWERBUNG BEARBEITEN ---
@app.route("/edit/<int:id>", methods=["GET", "POST"])
@login_required
def edit_job(id):
    """:ark:
    Route zum Bearbeiten eines bestehenden Bewerbungseintrags.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Validiert den Zugriff auf den Job-Eintrag (Besitzprüfung über 'user_id', sonst 404)
    - Verarbeitet Formulardaten (POST): Validierung der Pflichtfelder und Aktualisierung in der Datenbank
    - Bietet Fehlerbehandlung mit Rollback bei Datenbankfehlern
    - Zeigt das Formular mit den aktuellen Job-Daten an (GET)
    """
    # Sucht die Bewerbung anhand der ID und prüft, ob sie dem aktuellen Benutzer gehört (404 falls nicht)
    job = Job.query.filter_by(id=id, user_id=current_user.id).first_or_404()

    # Verarbeitet die geänderten Daten beim Absenden des Formulars (POST-Anfrage)
    if request.method == "POST":
        firma = request.form.get("firma", "").strip()
        position = request.form.get("position", "").strip()
        status = request.form.get("status", "").strip()
        follow_up = request.form.get("follow_up_datum", "").strip()

        # Validierung: Prüft, ob Pflichtfelder ausgefüllt sind
        if not firma or not position:
            flash(_("❌ Pflichtfelder ausfüllen!"))
            return redirect(url_for("edit_job", id=id))

        # Aktualisiert die Job-Daten in der Datenbank
        try:
            job.firma = firma
            job.position = position
            job.status = status
            job.follow_up_datum = follow_up
            db.session.commit()
            return redirect(url_for("index"))
        except Exception:
            # Rollback bei Datenbankfehlern
            db.session.rollback()
            flash(_("❌ Fehler beim Aktualisieren!"))

    # Zeigt das Bearbeitungsformular bei einer GET-Anfrage an
    return render_template("edit.html", job=job)


# --- JOB-VERWALTUNG: NOTIZEN BEARBEITEN ---
@app.route("/notes/<int:id>", methods=["GET", "POST"])
@login_required
def notes(id):
    """:ark:
    Route zum Anzeigen und Bearbeiten von Notizen zu einer spezifischen Bewerbung.
    - Erfordert eine aktive Anmeldung (@login_required)
    - Validiert den Zugriff auf den Job-Eintrag (Besitzprüfung über 'user_id', sonst 404)
    - Verarbeitet das Formular (POST): Speichert die aktualisierten Notizen in der Datenbank mit Rollback-Fehlerbehandlung
    - Zeigt das Notizen-Formular mit den aktuellen Inhalten an (GET)
    """
    # Sucht die Bewerbung anhand der ID und stellt sicher, dass sie dem aktuellen Benutzer gehört (404 falls nicht)
    job = Job.query.filter_by(id=id, user_id=current_user.id).first_or_404()

    # Speichert die eingegebenen Notizen beim Absenden des Formulars (POST-Anfrage)
    if request.method == "POST":
        try:
            job.notes = request.form.get("notes", "").strip()
            db.session.commit()
            return redirect(url_for("index"))
        except Exception:
            # Rollback bei Datenbankfehlern
            db.session.rollback()
            flash(_("❌ Fehler beim Speichern!"))

    # Zeigt das Notizen-Formular bei einer GET-Anfrage an
    return render_template("notes.html", job=job)


# --- RECHTLICHE HINWEISE: IMPRESSUM ---
@app.route("/impressum")
def impressum():
    """:ark:
    Route zur Anzeige der Impressums-Seite (rechtliche Pflichtangaben).
    - Öffentlich zugängliche Ansicht ohne Authentifizierungspflicht
    - Rendert und liefert das Template 'impressum.html' aus
    """
    # Zeigt die Impressums-Seite (rechtliche Informationen) an
    return render_template("impressum.html")


# --- RECHTLICHE HINWEISE: DATENSCHUTZERKLÄRUNG ---
@app.route("/datenschutz")
def datenschutz():
    """:ark:
    Route zur Anzeige der Datenschutzerklärung (DSGVO-konforme Pflichtangaben).
    - Öffentlich zugängliche Ansicht ohne Authentifizierungspflicht
    - Rendert und liefert das Template 'datenschutzerklaerung.html' aus
    """
    # Zeigt die Datenschutzerklärung (DSGVO-Hinweise) an
    return render_template("datenschutzerklaerung.html")


# --- ANWENDUNGSSTART (ENTRY POINT) ---
if __name__ == "__main__":
    """:ark:
    Einstiegspunkt (Entry Point) zum Starten der Flask-Anwendung.
    - Startet den lokalen Flask-Entwicklungsserver im Debug-Modus
    - Ermöglicht automatisches Neuladen (Auto-Reloading) bei Codeänderungen und detaillierte Fehlerausgabe im Browser
    - Ist von der Testabdeckung ausgeschlossen (# pragma: no cover)
    """
    port = int(os.environ.get("PORT", 5000))
    debug_enabled = os.environ.get("FLASK_DEBUG", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    app.run(host="0.0.0.0", port=port, debug=debug_enabled)  # pragma: no cover
