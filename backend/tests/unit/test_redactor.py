from __future__ import annotations

import json

import pytest

from app.safety.redactor import redact_payload, redact_text


@pytest.mark.unit
def test_redacts_nested_secrets_and_pii() -> None:
    groq_key = "gsk_" + ("a" * 40)
    google_key = "AIza" + ("b" * 35)
    database_url = "postgresql+asyncpg://supplypatch_app:super-secret@db.example.com:6543/postgres"
    original_message = f"Groq {groq_key} email alice@example.com phone +91 98765 43210"

    payload = {
        "message": original_message,
        "nested": [
            {"database_url": database_url},
            {"note": f"Google key {google_key}"},
            {"customer": {"email": "bob@example.com", "phone": "9876543210"}},
        ],
        "safe": "order ORD-2026-0001",
    }

    redacted = redact_payload(payload)
    serialized = json.dumps(redacted)

    assert groq_key not in serialized
    assert google_key not in serialized
    assert database_url not in serialized
    assert "super-secret" not in serialized
    assert "alice@example.com" not in serialized
    assert "bob@example.com" not in serialized
    assert "9876543210" not in serialized
    assert "[REDACTED_GROQ_KEY]" in serialized
    assert "[REDACTED_GOOGLE_API_KEY]" in serialized
    assert "[REDACTED_EMAIL]" in serialized
    assert "[REDACTED_PHONE]" in serialized
    assert "[REDACTED]" in serialized
    assert redacted["safe"] == "order ORD-2026-0001"
    assert payload["message"] == original_message


@pytest.mark.unit
def test_redacts_sensitive_keys_without_touching_normal_keys() -> None:
    redacted = redact_payload(
        {
            "password": "hunter2",
            "nested": {
                "api_key": "abc123",
                "token": "opaque-token",
                "incident_key": "SP-1001",
                "sku_code": "SKU-1001",
            },
        }
    )

    assert redacted["password"] == "[REDACTED]"
    assert redacted["nested"] == {
        "api_key": "[REDACTED]",
        "token": "[REDACTED]",
        "incident_key": "SP-1001",
        "sku_code": "SKU-1001",
    }


@pytest.mark.unit
def test_redact_text_masks_known_secret_formats() -> None:
    groq_key = "gsk_" + ("c" * 30)
    database_url = "postgres://user:pass@db.example.com:5432/postgres"
    jwt = "eyJ" + ("d" * 20) + "." + ("e" * 20) + "." + ("f" * 20)

    assert redact_text(f"key={groq_key}") == "key=[REDACTED_GROQ_KEY]"
    assert redact_text(f"url={database_url}") == "url=[REDACTED_DB_URL]"
    assert redact_text("contact alice@example.com") == "contact [REDACTED_EMAIL]"
    assert redact_text("phone +91 98765 43210") == "phone [REDACTED_PHONE]"
    assert redact_text(f"Authorization: Bearer {jwt}") == "Authorization: Bearer [REDACTED_JWT]"
    assert (
        redact_text("Authorization: Bearer opaque-token-1234567890")
        == "Authorization: Bearer [REDACTED_TOKEN]"
    )


@pytest.mark.unit
def test_non_secret_text_is_unchanged() -> None:
    value = "SOP-LOCK-001 raised DB_LOCK_TIMEOUT for WH-CHN-01 / SKU-1001"

    assert redact_text(value) == value
    assert redact_payload({"message": value}) == {"message": value}


@pytest.mark.unit
def test_redact_payload_handles_tuples_and_sets() -> None:
    redacted = redact_payload(
        {
            "tuple": ("alice@example.com", "safe"),
            "set": {"gsk_" + ("g" * 30)},
        }
    )

    assert redacted["tuple"] == ["[REDACTED_EMAIL]", "safe"]
    assert redacted["set"] == ["[REDACTED_GROQ_KEY]"]
