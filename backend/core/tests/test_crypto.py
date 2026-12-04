"""Phase 15 D2: `core.crypto` -- Fernet under FRIDAY_CREDENTIAL_KEY, a
previous key during rotation, closed exceptions without the value."""

import pytest
from cryptography.fernet import Fernet

from core import crypto


@pytest.fixture
def keys(settings):
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    return settings, old, new


def test_round_trip_and_missing_or_bad_key(keys):
    settings, old, _ = keys
    settings.FRIDAY_CREDENTIAL_KEY = ""
    assert crypto.key_configured() is False
    with pytest.raises(crypto.CredentialKeyMissing):
        crypto.encrypt("x")
    settings.FRIDAY_CREDENTIAL_KEY = "not-a-key"
    assert crypto.key_configured() is False
    settings.FRIDAY_CREDENTIAL_KEY = old
    token = crypto.encrypt("değer")
    assert "değer" not in token and crypto.decrypt(token) == "değer"


def test_rotation_with_the_previous_key(keys):
    settings, old, new = keys
    settings.FRIDAY_CREDENTIAL_KEY = old
    token = crypto.encrypt("secret-value")
    settings.FRIDAY_CREDENTIAL_KEY = new
    with pytest.raises(crypto.Undecryptable) as exc:
        crypto.decrypt(token)
    assert "secret-value" not in str(exc.value) and token not in str(exc.value)
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = old
    assert crypto.decrypt(token) == "secret-value"
    rotated = crypto.rotate(token)
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    assert crypto.decrypt(rotated) == "secret-value"
