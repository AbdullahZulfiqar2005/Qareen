import base64

import pytest

from qareen_core.crypto import decrypt_payload, encrypt_payload, export_vault, restore_vault
from qareen_core.store import Store


def test_vault_roundtrip_and_idempotent_restore(tmp_path):
    src = Store(tmp_path / "src.db")
    eid = src.ingest(
        {
            "event_type": "error",
            "source_event_id": "err-1",
            "app": "nginx",
            "content": "502 Bad Gateway upstream closed",
        }
    )["id"]
    src.record_outcome(eid, "resolved", "Increased upstream keepalive timeout")

    vault = export_vault(src, "correct-horse-battery-staple")
    assert vault["format"] == "qareen-vault"
    assert vault["cipher"] == "AES-256-GCM"
    # Plaintext must never appear in the ciphertext envelope
    assert "502 Bad Gateway" not in str(vault)
    src.close()

    dst = Store(tmp_path / "dst.db")
    summary = restore_vault(dst, vault, "correct-horse-battery-staple")
    assert summary["restored_events"] == 1
    assert summary["restored_outcomes"] == 1
    assert dst.events()["total"] == 1
    assert len(dst.list_outcomes()["outcomes"]) == 1

    # Second restore is idempotent (deduplicated)
    again = restore_vault(dst, vault, "correct-horse-battery-staple")
    assert again["restored_events"] == 0
    assert again["duplicate_events"] == 1
    dst.close()


def test_vault_rejects_wrong_passphrase_and_tampering():
    vault = encrypt_payload({"events": [{"content": "secret"}]}, "my-strong-passphrase")

    with pytest.raises(ValueError, match="decryption failed"):
        decrypt_payload(vault, "wrong-passphrase-123")

    # Flip one bit in the ciphertext -> GCM authentication tag MUST fail
    raw = bytearray(base64.b64decode(vault["ciphertext_b64"]))
    raw[0] ^= 0x01
    tampered = dict(vault, ciphertext_b64=base64.b64encode(bytes(raw)).decode("ascii"))
    with pytest.raises(ValueError, match="decryption failed"):
        decrypt_payload(tampered, "my-strong-passphrase")


def test_vault_rejects_short_passphrase():
    with pytest.raises(ValueError, match="at least 8 characters"):
        encrypt_payload({"events": []}, "short")
