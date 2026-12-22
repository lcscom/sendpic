"""외부 저장소 (S3 호환): Cloudflare R2 · AWS S3

- 업로드는 서버 디스크로 받고(이어 올리기·올라오는 대로 받기·바이러스 검사·썸네일 유지),
  다 올라온 뒤 저장소로 옮기고 디스크 사본은 지움 (offload)
- 받을 때는 저장소의 서명된 임시 주소(presigned URL)로 바로 내려받음 → VM 트래픽 절약 (R2 는 내보내기 요금 없음)
- 사용자 저장소 설정의 비밀 키는 서버 SECRET 에서 만든 키로 AES-GCM 암호화해 DB 에 저장
- 서버가 임의 주소로 요청하지 않도록(SSRF) 엔드포인트는 직접 받지 않고 R2 계정 ID·AWS 리전으로만 만듦
"""
import base64
import hashlib
import io
import json
import os
import re
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROVIDERS = ("r2", "aws")
_R2_ACCOUNT = re.compile(r"^[0-9a-f]{32}$")
_AWS_REGION = re.compile(r"^[a-z]{2}(-gov)?-[a-z]+-\d$")
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_KEY_ID = re.compile(r"^[A-Za-z0-9]{16,128}$")


class StoreError(Exception):
    pass


def validate(conf: dict) -> dict:
    """사용자·관리자가 넣은 값 검사 → 정리된 설정. 틀리면 StoreError(한국어 메시지)"""
    p = str(conf.get("provider") or "").strip()
    if p not in PROVIDERS:
        raise StoreError("저장소 종류는 Cloudflare R2 또는 AWS S3 예요.")
    out = {"provider": p, "bucket": str(conf.get("bucket") or "").strip(),
           "access_key": str(conf.get("access_key") or "").strip(), "secret_key": str(conf.get("secret_key") or "").strip(),
           "prefix": re.sub(r"[^A-Za-z0-9/_.-]", "", str(conf.get("prefix") or "sendpic").strip("/"))[:60] or "sendpic"}
    if p == "r2":
        acct = str(conf.get("account_id") or "").strip().lower()
        if not _R2_ACCOUNT.match(acct):
            raise StoreError("Cloudflare 계정 ID는 32자리 영문·숫자예요 (R2 개요 화면 오른쪽).")
        out["account_id"], out["region"] = acct, "auto"
    else:
        reg = str(conf.get("region") or "").strip()
        if not _AWS_REGION.match(reg):
            raise StoreError("AWS 리전 형식이 아니에요. 예: ap-northeast-2")
        out["region"] = reg
    if not _BUCKET.match(out["bucket"]) or ".." in out["bucket"]:
        raise StoreError("버킷 이름은 소문자·숫자·하이픈 3~63자예요.")
    if not _KEY_ID.match(out["access_key"]):
        raise StoreError("액세스 키 ID 형식이 아니에요.")
    if not 20 <= len(out["secret_key"]) <= 128:
        raise StoreError("비밀 액세스 키 형식이 아니에요.")
    return out


def endpoint(conf: dict):
    return f"https://{conf['account_id']}.r2.cloudflarestorage.com" if conf["provider"] == "r2" else None


def public(conf: dict) -> dict:
    """화면에 보여 줄 값 (비밀 키는 앞뒤만)"""
    if not conf:
        return None
    sk, ak = conf.get("secret_key", ""), conf.get("access_key", "")
    return {"provider": conf["provider"], "account_id": conf.get("account_id", ""), "region": conf.get("region", ""),
            "bucket": conf["bucket"], "prefix": conf.get("prefix", "sendpic"),
            "access_key_hint": ak[:4] + "…" + ak[-2:] if len(ak) > 8 else "", "secret_set": bool(sk)}


# ---------------------------------------------------------------- 설정 암호화
def _key(secret: bytes) -> bytes:
    return hashlib.sha256(b"sendpic-store-v1|" + secret).digest()


def seal(conf: dict, secret: bytes) -> str:
    n = os.urandom(12)
    ct = AESGCM(_key(secret)).encrypt(n, json.dumps(conf).encode(), b"store")
    return base64.b64encode(n + ct).decode()


def unseal(blob: str, secret: bytes) -> dict:
    raw = base64.b64decode(blob)
    return json.loads(AESGCM(_key(secret)).decrypt(raw[:12], raw[12:], b"store"))


# ---------------------------------------------------------------- 클라이언트
_clients: dict = {}
_lock = threading.Lock()


def client(conf: dict):
    import boto3
    from botocore.config import Config
    sig = hashlib.sha256(json.dumps(conf, sort_keys=True).encode()).hexdigest()
    with _lock:
        c = _clients.get(sig)
        if c is None:
            c = boto3.client("s3", endpoint_url=endpoint(conf), region_name=conf["region"],
                             aws_access_key_id=conf["access_key"], aws_secret_access_key=conf["secret_key"],
                             config=Config(signature_version="s3v4", retries={"max_attempts": 4, "mode": "standard"},
                                           connect_timeout=10, read_timeout=60))
            if len(_clients) > 200:
                _clients.clear()
            _clients[sig] = c
        return c


def object_key(conf: dict, tid: str, fid: int) -> str:
    return f"{conf.get('prefix') or 'sendpic'}/{tid}/{fid}"


def put_file(conf: dict, path, key: str, ctype="application/octet-stream"):
    from boto3.s3.transfer import TransferConfig
    client(conf).upload_file(str(path), conf["bucket"], key, ExtraArgs={"ContentType": ctype},
                             Config=TransferConfig(multipart_threshold=64 << 20, multipart_chunksize=64 << 20, max_concurrency=4))


def download_file(conf: dict, key: str, path):
    client(conf).download_file(conf["bucket"], key, str(path))


def presign(conf: dict, key: str, filename: str, inline=False, ctype=None, expires=900) -> str:
    from urllib.parse import quote
    disp = ("inline" if inline else "attachment") + f"; filename*=utf-8''{quote(filename)}"
    params = {"Bucket": conf["bucket"], "Key": key, "ResponseContentDisposition": disp, "ResponseCacheControl": "no-store"}
    if ctype:
        params["ResponseContentType"] = ctype
    return client(conf).generate_presigned_url("get_object", Params=params, ExpiresIn=expires)


def iter_object(conf: dict, key: str, piece=1 << 20):
    body = client(conf).get_object(Bucket=conf["bucket"], Key=key)["Body"]
    try:
        for chunk in body.iter_chunks(piece):
            yield chunk
    finally:
        body.close()


def read_head(conf: dict, key: str, n: int) -> bytes:
    return client(conf).get_object(Bucket=conf["bucket"], Key=key, Range=f"bytes=0-{n - 1}")["Body"].read()


def read_range(conf: dict, key: str, a: int, b: int) -> bytes:
    return client(conf).get_object(Bucket=conf["bucket"], Key=key, Range=f"bytes={a}-{b - 1}")["Body"].read()


class RangeFile(io.RawIOBase):
    """필요한 부분만 읽는 읽기 전용 파일 (ZIP 목차용). 읽는 양에 상한을 둬 조작된 파일이 메모리를 채우지 못하게 함"""
    LIMIT = 6 << 20

    def __init__(self, reader, size):
        self._rd, self._size, self._pos, self._used = reader, size, 0, 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, off, whence=0):
        self._pos = max(0, off + (0 if whence == 0 else self._pos if whence == 1 else self._size))
        return self._pos

    def readinto(self, buf):
        n = min(len(buf), self._size - self._pos)
        if n <= 0:
            return 0
        self._used += n
        if self._used > self.LIMIT:
            raise OSError("목차가 너무 큼")
        data = self._rd(self._pos, self._pos + n)
        buf[:len(data)] = data
        self._pos += len(data)
        return len(data)


def delete_keys(conf: dict, keys):
    keys = [k for k in keys if k]
    c = client(conf)
    for i in range(0, len(keys), 1000):
        c.delete_objects(Bucket=conf["bucket"], Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]], "Quiet": True})


# ---------------------------------------------------------------- DB 백업 (암호화해서 버킷에)
def _bkey(secret: bytes) -> bytes:
    return hashlib.sha256(b"sendpic-backup-v1|" + secret).digest()


def seal_backup(data: bytes, secret: bytes) -> bytes:
    import gzip
    n = os.urandom(12)
    return b"SPB1" + n + AESGCM(_bkey(secret)).encrypt(n, gzip.compress(data, 6), b"backup")


def open_backup(blob: bytes, secret: bytes) -> bytes:
    import gzip
    if blob[:4] != b"SPB1":
        raise ValueError("샌드픽 백업 파일이 아니에요")
    return gzip.decompress(AESGCM(_bkey(secret)).decrypt(blob[4:16], blob[16:], b"backup"))


def put_backup(conf: dict, path, secret: bytes, keep: int) -> int:
    """암호화한 백업을 올리고 최근 keep 개만 남김. 올린 뒤 크기를 다시 확인"""
    c, pre = client(conf), f"{conf.get('prefix') or 'sendpic'}/_backup/"
    with open(path, "rb") as fh:
        blob = seal_backup(fh.read(), secret)
    key = pre + os.path.basename(str(path)) + ".enc"
    c.put_object(Bucket=conf["bucket"], Key=key, Body=blob, ContentType="application/octet-stream")
    if c.head_object(Bucket=conf["bucket"], Key=key)["ContentLength"] != len(blob):
        raise RuntimeError("올린 백업의 크기가 달라요")
    try:                         # 목록 권한이 없는 키면 정리만 건너뜀
        have = sorted(o["Key"] for o in c.list_objects_v2(Bucket=conf["bucket"], Prefix=pre).get("Contents", []) if o["Key"].endswith(".db.enc"))
        delete_keys(conf, have[:-keep])
    except Exception as e:  # noqa
        print("offsite prune:", explain(e))
    return len(blob)


def test(conf: dict) -> dict:
    """올리기 → 읽기 → 지우기를 실제로 해 봄"""
    key = f"{conf.get('prefix') or 'sendpic'}/_check/{int(time.time())}-{os.urandom(4).hex()}"
    data = b"sendpic storage check"
    c = client(conf)
    t0 = time.time()
    try:
        c.put_object(Bucket=conf["bucket"], Key=key, Body=io.BytesIO(data), ContentType="text/plain")
        got = c.get_object(Bucket=conf["bucket"], Key=key)["Body"].read()
        c.delete_object(Bucket=conf["bucket"], Key=key)
    except Exception as e:  # noqa
        return {"ok": False, "error": explain(e)}
    if got != data:
        return {"ok": False, "error": "올린 내용과 읽은 내용이 달라요."}
    return {"ok": True, "ms": int((time.time() - t0) * 1000)}


def explain(e) -> str:
    """boto 오류 → 무엇을 고치면 되는지"""
    code = ""
    try:
        code = e.response["Error"]["Code"]
    except Exception:
        pass
    hints = {
        "InvalidAccessKeyId": "액세스 키 ID가 틀렸어요.",
        "SignatureDoesNotMatch": "비밀 액세스 키가 틀렸어요.",
        "AccessDenied": "이 키에 버킷 읽기·쓰기 권한이 없어요. R2 는 'Object Read & Write' 토큰, AWS 는 s3:PutObject·GetObject·DeleteObject 권한이 필요해요.",
        "NoSuchBucket": "버킷이 없어요. 버킷 이름(과 AWS 리전)을 확인하세요.",
        "PermanentRedirect": "버킷이 다른 리전에 있어요. AWS 리전을 버킷의 리전으로 바꾸세요.",
        "AuthorizationHeaderMalformed": "리전이 버킷과 맞지 않아요.",
    }
    if code in hints:
        return f"{hints[code]} ({code})"
    msg = str(e)
    if "Could not connect" in msg or "Connect timeout" in msg or "Name or service not known" in msg:
        return "저장소에 접속하지 못했어요. Cloudflare 계정 ID(또는 AWS 리전)와 서버의 인터넷 연결을 확인하세요."
    return (code + ": " if code else "") + msg[:200]
