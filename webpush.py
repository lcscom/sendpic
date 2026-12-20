"""Web Push (RFC 8030) 보내기 — VAPID(RFC 8292) 서명 + aes128gcm 본문 암호화(RFC 8291).
외부 라이브러리 없이 cryptography 만 사용. 푸시 서버는 알려진 곳(FCM·Mozilla·Apple·Windows)만 허용(SSRF 방지)."""
import base64
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "push.services.mozilla.com",
              "web.push.apple.com", "notify.windows.com")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def endpoint_ok(url: str) -> bool:
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    h = (p.hostname or "").lower()
    return p.scheme == "https" and not p.port and any(h == d or h.endswith("." + d) for d in PUSH_HOSTS)


def new_vapid() -> dict:
    k = ec.generate_private_key(ec.SECP256R1())
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return {"private": priv.decode(), "public": b64u(_raw_pub(k.public_key()))}


def _raw_pub(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _hmac(key: bytes, data: bytes) -> bytes:
    h = hmac.HMAC(key, hashes.SHA256()); h.update(data); return h.finalize()


def vapid_header(vapid: dict, endpoint: str, subject: str) -> str:
    p = urlsplit(endpoint)
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps({"aud": f"{p.scheme}://{p.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": subject},
                           separators=(",", ":")).encode())
    key = serialization.load_pem_private_key(vapid["private"].encode(), None)
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{sig}, k={vapid['public']}"


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes = None, as_key=None) -> bytes:
    """RFC 8291 aes128gcm — 레코드 1개(4096 바이트 이하)"""
    ua_pub_raw = unb64u(p256dh)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_raw)
    as_key = as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub_raw = _raw_pub(as_key.public_key())
    shared = as_key.exchange(ec.ECDH(), ua_pub)
    prk_key = _hmac(unb64u(auth), shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_pub_raw + as_pub_raw + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    if len(payload) > 3900:
        raise ValueError("payload too large")
    ct = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!IB", 4096, len(as_pub_raw)) + as_pub_raw + ct


def send(sub: dict, data: dict, vapid: dict, subject: str, ttl: int = 3600, timeout: float = 10.0) -> int:
    """보내고 HTTP 상태 코드를 돌려줌 (404·410 이면 구독이 끝난 것). 네트워크 오류는 0"""
    if not endpoint_ok(sub["endpoint"]):
        return 400
    body = encrypt(json.dumps(data, ensure_ascii=False).encode(), sub["p256dh"], sub["auth"])
    rq = urllib.request.Request(sub["endpoint"], data=body, method="POST", headers={
        "Authorization": vapid_header(vapid, sub["endpoint"], subject),
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "TTL": str(ttl), "Urgency": "high", "Topic": data.get("tag", "")[:32] or "sendpic"})
    try:
        with urllib.request.urlopen(rq, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0
