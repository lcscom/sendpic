"""받기 알림(웹 푸시): 구독 검증, 암호화(RFC 8291) 왕복, VAPID 서명, 받으면 알림, 끝난 구독 정리, 압축"""
import base64
import gzip
import json
import struct

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import webpush as W
from test_api import make, upload_all

EP = "https://fcm.googleapis.com/fcm/send/abc123"


class Browser:
    """브라우저 쪽 푸시 구독 흉내: 키를 만들고, 받은 본문을 풀어 봄"""
    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.pub = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    def sub(self, ep=EP):
        return {"endpoint": ep, "keys": {"p256dh": W.b64u(self.pub), "auth": W.b64u(self.auth)}}

    def decrypt(self, body: bytes) -> dict:
        salt, rs, idlen = body[:16], *struct.unpack("!IB", body[16:21])
        as_pub = body[21:21 + idlen]
        ct = body[21 + idlen:]
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        prk_key = W._hmac(self.auth, shared)
        ikm = W._hmac(prk_key, b"WebPush: info\x00" + self.pub + as_pub + b"\x01")
        prk = W._hmac(salt, ikm)
        cek = W._hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = W._hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        pt = AESGCM(cek).decrypt(nonce, ct, None)
        assert rs == 4096 and pt.endswith(b"\x02")
        return json.loads(pt[:-1])


def verify_vapid(header: str, public_b64: str, endpoint: str):
    t = header.split("t=")[1].split(",")[0]
    k = header.split("k=")[1]
    assert k == public_b64
    h, b, sig = t.split(".")
    claims = json.loads(W.unb64u(b))
    assert claims["aud"] == "https://fcm.googleapis.com" and claims["sub"].startswith(("mailto:", "https://"))
    raw = W.unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), W.unb64u(public_b64))
    pub.verify(der, f"{h}.{b}".encode(), ec.ECDSA(hashes.SHA256()))   # 서명이 틀리면 예외


def test_encrypt_roundtrip_and_vapid():
    br, v = Browser(), W.new_vapid()
    body = W.encrypt(json.dumps({"hello": "세계"}).encode(), W.b64u(br.pub), W.b64u(br.auth))
    assert br.decrypt(body) == {"hello": "세계"}
    verify_vapid(W.vapid_header(v, EP, "mailto:a@b.c"), v["public"], EP)


@pytest.mark.parametrize("ep,ok", [
    (EP, True), ("https://updates.push.services.mozilla.com/wpush/v2/x", True), ("https://web.push.apple.com/Q", True),
    ("https://wns2-bl2p.notify.windows.com/w/?token=x", True),
    ("http://fcm.googleapis.com/x", False), ("https://evil.com/fcm.googleapis.com", False),
    ("https://fcm.googleapis.com.evil.com/x", False), ("https://127.0.0.1/x", False), ("https://fcm.googleapis.com:8443/x", False),
])
def test_endpoint_allowlist(ep, ok):
    assert W.endpoint_ok(ep) is ok


def test_subscribe_validation(user, anon, mod):
    br = Browser()
    assert anon.post("/api/push/subscribe", json=br.sub()).status_code == 401
    assert user.post("/api/push/subscribe", json=br.sub("https://evil.example/push")).status_code == 400
    bad = br.sub(); bad["keys"]["auth"] = "xx"
    assert user.post("/api/push/subscribe", json=bad).status_code == 400
    assert user.post("/api/push/subscribe", json=br.sub(), headers={"Accept-Language": "ja"}).json() == {"ok": True}
    row = mod.q("SELECT * FROM push_subs WHERE endpoint=?", (EP,), one=True)
    assert row and row["lang"] == "ja"
    # 화면 설정에 공개 키가 들어감
    assert mod.vapid()["public"] in anon.get("/").text
    user.post("/api/push/unsubscribe", json={"endpoint": EP})
    assert not mod.q("SELECT * FROM push_subs WHERE endpoint=?", (EP,), one=True)


def test_push_on_download(user, anon, mod, monkeypatch):
    sent = []

    class Resp:
        def __init__(self, code): self.status = code
        def __enter__(self): return self
        def __exit__(self, *a): return False

    codes = iter([201, 410])

    def fake_urlopen(rq, timeout=0):
        sent.append(rq)
        code = next(codes)
        if code >= 400:
            raise W.urllib.error.HTTPError(rq.full_url, code, "gone", {}, None)
        return Resp(code)
    monkeypatch.setattr(W.urllib.request, "urlopen", fake_urlopen)
    mod._push_last.clear()

    br = Browser()
    user.post("/api/push/subscribe", json=br.sub(), headers={"Accept-Language": "en"})
    data = b"hello push"
    t = make(user, [{"name": "a.txt", "size": len(data)}])
    upload_all(user, t, [data])
    fid = t["files"][0]["id"]
    assert anon.get(f"/d/{t['id']}/{fid}", headers={"User-Agent": "Mozilla/5.0 (iPhone)"}).content == data

    assert len(sent) == 1
    rq = sent[0]
    assert rq.full_url == EP and rq.get_header("Content-encoding") == "aes128gcm" and rq.get_header("Ttl")
    verify_vapid(rq.get_header("Authorization"), mod.vapid()["public"], EP)
    msg = br.decrypt(rq.data)
    assert msg == {"title": "SendPic", "body": "iPhone finished downloading a.txt", "tag": t["id"], "url": "/?tab=mine"}

    # 같은 전송을 곧바로 또 받으면 알림은 묶여서 안 감 (20초 간격)
    anon.get(f"/d/{t['id']}/{fid}")
    assert len(sent) == 1
    # 다른 전송: 푸시 서버가 410(구독 끝남) → 구독 삭제
    t2 = make(user, [{"name": "b.txt", "size": 1}])
    upload_all(user, t2, [b"x"])
    anon.get(f"/d/{t2['id']}/{t2['files'][0]['id']}")
    assert len(sent) == 2
    assert not mod.q("SELECT * FROM push_subs WHERE endpoint=?", (EP,), one=True)


def test_event_label_translated(mod):
    assert mod.ev_what("en", "zip", "ZIP 3개 (골라 받기)") == "3 selected (ZIP)"
    assert mod.ev_what("ja", "zip", "ZIP 4개") == "すべて4件（ZIP）"
    assert mod.ev_what("ko", "zip", "ZIP 4개") == "전체 4개 (ZIP)"
    assert mod.ev_what("es", "file", "foto.jpg") == "foto.jpg"


def test_gzip_pages_not_downloads(user, anon):
    r = anon.get("/static/app.js", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    r = anon.get("/", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and "SendPic" in r.text
    data = b"a" * 50_000          # 잘 압축되는 내용이라도 내려받기는 압축하지 않음 (Range 이어받기 유지)
    t = make(user, [{"name": "a.txt", "size": len(data)}])
    upload_all(user, t, [data])
    r = anon.get(f"/d/{t['id']}/{t['files'][0]['id']}", headers={"Accept-Encoding": "gzip", "Range": "bytes=100-199"})
    assert r.status_code == 206 and "content-encoding" not in r.headers and r.content == data[100:200]


def test_my_thumbs_owner_only(user, anon, mod):
    """내 전송 목록 썸네일: 받기 횟수가 정해진 전송도 보낸 사람은 볼 수 있고, 남은 못 봄"""
    import io as _io
    from PIL import Image
    b = _io.BytesIO(); Image.new("RGB", (300, 200), "#4a6").save(b, "PNG"); img = b.getvalue()
    t = make(user, [{"name": "a.png", "size": len(img)}, {"name": "b.txt", "size": 2}], max_downloads=1)
    upload_all(user, t, [img, b"hi"])
    it = next(x for x in user.get("/api/my").json()["items"] if x["id"] == t["id"])
    assert it["thumbs"] == [t["files"][0]["id"]]
    url = f"/t/{t['id']}/{it['thumbs'][0]}?s=240"
    r = user.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert anon.get(url).status_code == 403
