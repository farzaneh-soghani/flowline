import os
import secrets
from cryptography.fernet import Fernet, InvalidToken


def generate_inbound_token() -> str:
    """Erzeugt ein eindeutiges, nicht erratbares Token fuer Forwarding."""
    return secrets.token_urlsafe(24)


def _get_fernet() -> Fernet:
    """Laedt den Fernet-Schluessel aus der Umgebungsvariable TOKEN_ENCRYPTION_KEY."""
    key = os.getenv("TOKEN_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "TOKEN_ENCRYPTION_KEY ist nicht gesetzt. "
            "Token-Verschluesselung ist ohne Schluessel deaktiviert."
        )
    return Fernet(key.encode("utf-8"))


def encrypt_token(plain_token: str) -> str:
    """Verschluesselt ein Token (z. B. OAuth Refresh-Token) fuer die DB."""
    if not plain_token:
        raise ValueError("plain_token darf nicht leer sein.")
    return _get_fernet().encrypt(plain_token.encode("utf-8")).decode("utf-8")


def decrypt_token(encrypted_token: str) -> str:
    """Entschluesselt ein zuvor mit Fernet verschluesseltes Token."""
    if not encrypted_token:
        raise ValueError("encrypted_token darf nicht leer sein.")
    try:
        return _get_fernet().decrypt(encrypted_token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Ungueltiges oder beschaedigtes verschluesseltes Token.") from exc