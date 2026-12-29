import pytest
from cryptography.fernet import Fernet

from email_security import (
    decrypt_token,
    encrypt_token,
    generate_inbound_token,
)


def test_inbound_token_is_unique_and_non_empty():
    """Prueft, dass Forwarding-Tokens eindeutig und nicht leer sind."""
    token_a = generate_inbound_token()
    token_b = generate_inbound_token()

    assert token_a
    assert token_b
    assert token_a != token_b


def test_encrypt_decrypt_roundtrip(monkeypatch):
    """Prueft Ver- und Entschluesselung eines Tokens mit Fernet."""
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)

    secret = "refresh-token-sample-123"
    encrypted = encrypt_token(secret)

    assert encrypted != secret
    assert decrypt_token(encrypted) == secret


def test_missing_encryption_key_raises(monkeypatch):
    """Prueft, dass ein fehlender Schluessel einen RuntimeError ausloest."""
    monkeypatch.delenv("TOKEN_ENCRYPTION_KEY", raising=False)

    with pytest.raises(RuntimeError):
        encrypt_token("refresh-token-sample-123")


def test_decrypt_invalid_token_raises(monkeypatch):
    """Prueft, dass ungueltige oder manipulierte Tokens abgelehnt werden."""
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)

    with pytest.raises(ValueError):
        decrypt_token("invalid-token")


def test_empty_token_raises(monkeypatch):
    """Prueft, dass leere Eingaben bei Ver- und Entschluesselung fehlschlagen."""
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", key)

    with pytest.raises(ValueError):
        encrypt_token("")

    with pytest.raises(ValueError):
        decrypt_token("")