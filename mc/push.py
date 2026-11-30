"""Web Push to the director's phone, with nothing but the `cryptography` package (requirements.txt).

The page, added to an iPhone's Home Screen, subscribes through its service worker; the browser hands back an endpoint
on its push service (Apple's for Safari) and two keys. To notify, Spider Lab encrypts the message for that browser
(RFC 8291, aes128gcm: the push service relays it but can't read it) and signs a short-lived token with its own key
(VAPID, RFC 8292), so the push service knows the message is from the server the page subscribed with. The key pair is
Spider Lab's own, made on first use under <home>/push/, never an account's credential and never shown.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECORD_SIZE = 4096


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str | bytes) -> bytes:
    s = s.encode() if isinstance(s, str) else s
    return base64.urlsafe_b64decode(s + b"=" * (-len(s) % 4))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)


def _raw_public(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def private_from_raw(raw: bytes):
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def _keys(secret: bytes, salt: bytes, shared: bytes, ua_public: bytes, as_public: bytes) -> tuple[bytes, bytes]:
    ikm = _hkdf(secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    return _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16), _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)


def encrypt(payload: bytes, ua_public: bytes, auth_secret: bytes, as_private=None, salt: bytes | None = None) -> bytes:
    """The message body for one browser (RFC 8291): a header (salt, record size, our ephemeral public key) and a single
    AES-128-GCM record. `as_private` and `salt` are fresh each time; tests pass the RFC's to check its vector."""
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public, salt = _raw_public(as_private), salt or os.urandom(16)
    shared = as_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    cek, nonce = _keys(auth_secret, salt, shared, ua_public, as_public)
    if len(payload) > RECORD_SIZE - 17 - 86:
        raise ValueError("a push message is at most about 4 KB")
    return salt + struct.pack("!I", RECORD_SIZE) + bytes([len(as_public)]) + as_public + AESGCM(cek).encrypt(nonce, payload + b"\x02", None)


def decrypt(body: bytes, ua_private, auth_secret: bytes) -> bytes:
    """What a browser does with the body (tests use it to check messages end to end)."""
    salt, idlen = body[:16], body[20]
    as_public, record = body[21:21 + idlen], body[21 + idlen:]
    shared = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    cek, nonce = _keys(auth_secret, salt, shared, _raw_public(ua_private), as_public)
    plain = AESGCM(cek).decrypt(nonce, record, None)
    return plain[:plain.rstrip(b"\x00").rindex(b"\x02")]


class Vapid:
    """Spider Lab's own signing key for push (VAPID), kept at <home>/push/vapid.pem and made on first use."""

    def __init__(self, home: Path, subject: str = "mailto:notifications@example.com"):
        self.path, self.subject = Path(home) / "push" / "vapid.pem", subject
        if self.path.exists():
            self.key = serialization.load_pem_private_key(self.path.read_bytes(), None)
        else:
            self.key = ec.generate_private_key(ec.SECP256R1())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)

    @property
    def public_key(self) -> str:
        """What the page passes as applicationServerKey when it subscribes."""
        return b64u(_raw_public(self.key))

    def header(self, endpoint: str, hours: int = 12) -> str:
        u = urllib.parse.urlsplit(endpoint)
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + hours * 3600, "sub": self.subject},
                                 separators=(",", ":")).encode())
        r, s = decode_dss_signature(self.key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
        return f"vapid t={head}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={self.public_key}"


LAST_ERROR: dict[str, str] = {}  # push service host -> why the last send couldn't reach it (the Notifications panel)


def send(sub: dict, message: dict, vapid: Vapid, ttl: int = 86400, urgency: str = "normal", topic: str | None = None) -> int:
    """POST one message to one subscription. Returns the push service's HTTP status: 201 sent, 404/410 the subscription
    is gone (the phone unsubscribed or reinstalled), anything else a failure to report."""
    body = encrypt(json.dumps(message, separators=(",", ":")).encode(), unb64u(sub["keys"]["p256dh"]), unb64u(sub["keys"]["auth"]))
    headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(ttl),
               "Urgency": urgency, "Authorization": vapid.header(sub["endpoint"])}
    if topic:
        headers["Topic"] = topic[:32]
    req = urllib.request.Request(sub["endpoint"], data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        try:  # Apple and Google say why in the body ({"reason": "BadJwtToken"} and the like)
            LAST_ERROR[urllib.parse.urlsplit(sub["endpoint"]).netloc] = e.read(300).decode("utf-8", "replace").strip()
        except Exception:  # noqa: BLE001
            pass
        return e.code
    except (urllib.error.URLError, OSError) as e:
        LAST_ERROR[urllib.parse.urlsplit(sub["endpoint"]).netloc] = f"{type(e).__name__}: {getattr(e, 'reason', e)}"[:300]
        return 0
