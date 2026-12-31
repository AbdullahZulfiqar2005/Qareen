"""Authenticated AES-256-GCM + scrypt encrypted backup/restore vault for Qareen."""

import base64
import hashlib
import json
import os
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VAULT_FORMAT = "qareen-vault"
VAULT_VERSION = 1
VAULT_AAD = b"qareen-vault-v1"
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
MAX_PLAIN_BYTES = 32 * 1024 * 1024  # 32 MiB decompression cap (zip-bomb defense)


def _derive_key(passphrase: str, salt: bytes, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P) -> bytes:
    if not isinstance(passphrase, str) or len(passphrase) < 8:
        raise ValueError("Vault passphrase must be at least 8 characters")
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=64 * 1024 * 1024,
        dklen=32,
    )


def encrypt_payload(payload: dict, passphrase: str) -> dict:
    """Compress and encrypt a JSON-serializable dict with scrypt + AES-256-GCM."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_key(passphrase, salt)
    compressed = zlib.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"), level=6)
    ciphertext = AESGCM(key).encrypt(nonce, compressed, VAULT_AAD)
    return {
        "format": VAULT_FORMAT,
        "version": VAULT_VERSION,
        "kdf": {
            "alg": "scrypt",
            "n": SCRYPT_N,
            "r": SCRYPT_R,
            "p": SCRYPT_P,
            "salt_b64": base64.b64encode(salt).decode("ascii"),
        },
        "cipher": "AES-256-GCM",
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_payload(vault: dict, passphrase: str) -> dict:
    """Verify envelope, authenticate GCM tag, and safely decompress payload."""
    if not isinstance(vault, dict) or vault.get("format") != VAULT_FORMAT:
        raise ValueError("Invalid vault format")
    if vault.get("version") != VAULT_VERSION or vault.get("cipher") != "AES-256-GCM":
        raise ValueError("Unsupported vault version or cipher")
    kdf = vault.get("kdf") or {}
    if kdf.get("alg") != "scrypt":
        raise ValueError("Unsupported KDF")
    n, r, p = int(kdf.get("n", 0)), int(kdf.get("r", 0)), int(kdf.get("p", 0))
    if not (2**14 <= n <= 2**17 and 1 <= r <= 16 and 1 <= p <= 4):
        raise ValueError("Unsupported KDF parameters")
    try:
        salt = base64.b64decode(kdf["salt_b64"], validate=True)
        nonce = base64.b64decode(vault["nonce_b64"], validate=True)
        ciphertext = base64.b64decode(vault["ciphertext_b64"], validate=True)
    except Exception as error:
        raise ValueError("Corrupted base64 fields in vault") from error
    if len(salt) != 16 or len(nonce) != 12 or len(ciphertext) < 16:
        raise ValueError("Invalid vault field lengths")
    key = _derive_key(passphrase, salt, n=n, r=r, p=p)
    try:
        compressed = AESGCM(key).decrypt(nonce, ciphertext, VAULT_AAD)
    except InvalidTag as error:
        raise ValueError("Vault decryption failed: wrong passphrase or tampered data") from error
    decomp = zlib.decompressobj()
    plain = decomp.decompress(compressed, MAX_PLAIN_BYTES + 1)
    if len(plain) > MAX_PLAIN_BYTES or not decomp.eof:
        raise ValueError("Vault payload exceeds maximum safe size")
    data = json.loads(plain.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid decrypted vault payload")
    return data


def export_vault(store, passphrase: str) -> dict:
    events = []
    offset = 0
    while True:
        page = store.events(500, offset)["events"]
        events.extend(page)
        offset += 500
        if len(page) < 500 or offset >= 100000:
            break
    outcomes = store.list_outcomes(limit=200)["outcomes"]
    return encrypt_payload({"events": events, "outcomes": outcomes}, passphrase)


def restore_vault(store, vault: dict, passphrase: str) -> dict:
    payload = decrypt_payload(vault, passphrase)
    events = payload.get("events", [])
    if not isinstance(events, list):
        raise ValueError("Vault events must be a list")
    restored = 0
    duplicates = 0
    id_map = {}
    for ev in reversed(events):
        if not isinstance(ev, dict):
            continue
        old_id = ev.get("id")
        res = store.ingest(
            {
                "event_type": ev.get("event_type", "system"),
                "source_event_id": ev.get("source_event_id") or f"vault-{old_id}",
                "account_id": ev.get("account_id", ""),
                "conversation_id": ev.get("conversation_id", ""),
                "actor_id": ev.get("actor_id", ""),
                "app": ev.get("app", ""),
                "action": ev.get("action", "observed"),
                "direction": ev.get("direction", "unknown"),
                "content": ev.get("content", ""),
                "occurred_at": ev.get("timestamp"),
                "metadata": ev.get("metadata", {}),
            }
        )
        if res.get("id"):
            if old_id is not None:
                id_map[old_id] = res["id"]
            if res.get("duplicate"):
                duplicates += 1
            else:
                restored += 1
    restored_outcomes = 0
    for out in payload.get("outcomes", []):
        if not isinstance(out, dict):
            continue
        mapped_eid = id_map.get(out.get("event_id"))
        if mapped_eid:
            try:
                store.record_outcome(mapped_eid, out["status"], out["resolution_note"])
                restored_outcomes += 1
            except ValueError:
                pass
    return {
        "restored_events": restored,
        "duplicate_events": duplicates,
        "restored_outcomes": restored_outcomes,
    }
