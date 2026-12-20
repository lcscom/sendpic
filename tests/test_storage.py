"""외부 저장소(S3 호환): moto 로 S3 흉내. 사용자 자기 저장소·관리자 공용 저장소"""
import asyncio
import io
import time
import zipfile

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")
from PIL import Image  # noqa: E402

from test_api import make, upload_all  # noqa: E402

AK, SK, REGION = "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "ap-northeast-2"


def conf(bucket):
    return {"provider": "aws", "region": REGION, "bucket": bucket, "access_key": AK, "secret_key": SK}


@pytest.fixture()
def s3(mod):
    with moto.mock_aws():
        c = boto3.client("s3", region_name=REGION, aws_access_key_id=AK, aws_secret_access_key=SK)
        for b in ("my-bucket", "admin-bucket"):
            c.create_bucket(Bucket=b, CreateBucketConfiguration={"LocationConstraint": REGION})
        mod.storage._clients.clear()
        yield c
        mod.q("UPDATE stores SET active=0")
        mod._store_cache.clear()


def other_user(mod, anon, kid="kakao-other"):
    mod.q("INSERT OR IGNORE INTO users(kakao_id,nickname,image,created,last_login) VALUES(?,?,?,?,?)", (kid, "다른 사람", "", 1, 1))
    anon.cookies.set("sp_sess", mod.make_cookie(kid, 3600))
    return anon


def _png():
    b = io.BytesIO(); Image.new("RGB", (900, 600), "#49d").save(b, "PNG"); return b.getvalue()


def test_validation(user, s3):
    bad = [({"provider": "ftp"}, "R2 또는 AWS"), ({**conf("my-bucket"), "provider": "r2", "account_id": "nothex"}, "계정 ID"),
           ({**conf("my-bucket"), "region": "seoul"}, "리전"), ({**conf("Bad_Bucket")}, "버킷"),
           ({**conf("my-bucket"), "access_key": "x"}, "액세스 키")]
    for body, word in bad:
        r = user.put("/api/storage", json=body)
        assert r.status_code == 400 and word in r.json()["detail"], (body, r.text)
    # 연결이 안 되면 저장하지 않음
    r = user.put("/api/storage", json=conf("no-such-bucket"))
    assert r.status_code == 400 and "연결하지 못해" in r.json()["detail"]
    assert user.get("/api/storage").json()["active"] is False


def test_my_store_offload_and_download(user, anon, mod, s3):
    r = user.put("/api/storage", json=conf("my-bucket"))
    assert r.status_code == 200 and r.json()["ok"], r.text
    st = user.get("/api/storage").json()
    assert st["active"] and st["conf"]["bucket"] == "my-bucket" and "secret_key" not in st["conf"] and st["conf"]["secret_set"]

    data, img = b"hello remote " * 5000, _png()
    t = make(user, [{"name": "doc.txt", "size": len(data)}, {"name": "pic.png", "size": len(img)}])
    upload_all(user, t, [data, img])
    tid, fid, pid = t["id"], t["files"][0]["id"], t["files"][1]["id"]
    assert asyncio.run(mod.offload_once()) == 2
    row = mod.q("SELECT rstate, rkey FROM files WHERE id=?", (fid,), one=True)
    assert row["rstate"] == "up" and row["rkey"] == f"sendpic/{tid}/{fid}"
    assert not mod.fpath(fid).exists()                                   # 서버 사본 삭제
    assert s3.get_object(Bucket="my-bucket", Key=row["rkey"])["Body"].read() == data

    r = anon.get(f"/d/{tid}/{fid}", follow_redirects=False)              # 받기 = 서명된 임시 주소로
    loc = r.headers["location"]
    assert r.status_code == 302 and "my-bucket" in loc and "X-Amz-Signature" in loc and "attachment" in loc
    assert anon.get(f"/d/{tid}/{fid}?proxy=1").content == data            # JS 에서 받을 땐 서버가 대신 읽어 줌
    z = zipfile.ZipFile(io.BytesIO(anon.get(f"/d/{tid}/all.zip").content))
    assert z.read("doc.txt") == data and z.read("pic.png") == img
    assert anon.get(f"/t/{tid}/{pid}?s=480").status_code == 200           # 썸네일은 옮기기 전에 만들어 둠
    mod.thumb_path(pid, 1600).unlink()                                    # 없으면 저장소에서 받아 다시 만듦
    assert anon.get(f"/t/{tid}/{pid}?s=1600").status_code == 200
    assert anon.get(f"/p/{tid}/{fid}?proxy=1").content == data[:262144]     # 텍스트 미리보기 (JS 로 읽음)
    r = anon.get(f"/p/{tid}/{pid}", follow_redirects=False)
    assert r.status_code == 302 and "inline" in r.headers["location"]

    # 내 저장소 전송은 서버 보관 한도에 세지 않음
    assert mod.q("SELECT store_id FROM transfers WHERE id=?", (tid,), one=True)["store_id"] == mod.active_store("dev-user")

    # 지우면 저장소 객체도 지움
    assert user.delete(f"/api/transfers/{tid}").status_code == 200
    for _ in range(50):
        if s3.list_objects_v2(Bucket="my-bucket").get("KeyCount", 0) == 0:
            break
        time.sleep(0.05)
    assert s3.list_objects_v2(Bucket="my-bucket").get("KeyCount", 0) == 0


def test_admin_store_for_everyone_and_user_override(user, anon, mod, s3):
    assert anon.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 200
    assert anon.put("/api/admin/storage", json=conf("admin-bucket")).json()["ok"]
    a = anon.get("/api/admin/storage").json()
    assert a["active"] and a["conf"]["bucket"] == "admin-bucket"
    # 자기 저장소가 없는 사람 → 관리자 공용 저장소
    other = other_user(mod, anon)
    t = make(other, [{"name": "a.txt", "size": 3}]); upload_all(other, t, [b"abc"])
    assert mod.q("SELECT store_id FROM transfers WHERE id=?", (t["id"],), one=True)["store_id"] == mod.active_store("_admin")
    # 자기 저장소를 연결한 사람 → 자기 저장소 (관리자 것보다 우선)
    assert user.put("/api/storage", json=conf("my-bucket")).status_code == 200
    t2 = make(user, [{"name": "b.txt", "size": 3}]); upload_all(user, t2, [b"xyz"])
    assert mod.q("SELECT store_id FROM transfers WHERE id=?", (t2["id"],), one=True)["store_id"] == mod.active_store("dev-user")
    asyncio.run(mod.offload_once())
    assert s3.get_object(Bucket="admin-bucket", Key=f"sendpic/{t['id']}/{t['files'][0]['id']}")["Body"].read() == b"abc"
    assert s3.get_object(Bucket="my-bucket", Key=f"sendpic/{t2['id']}/{t2['files'][0]['id']}")["Body"].read() == b"xyz"
    # 내 저장소를 끄면: 새 전송은 관리자 공용으로, 이미 옮긴 파일은 그대로 받아짐
    assert user.delete("/api/storage").json()["ok"]
    assert user.get(f"/d/{t2['id']}/{t2['files'][0]['id']}?proxy=1").content == b"xyz"
    t3 = make(user, [{"name": "c.txt", "size": 1}])
    assert mod.q("SELECT store_id FROM transfers WHERE id=?", (t3["id"],), one=True)["store_id"] == mod.active_store("_admin")


def test_secret_kept_when_blank(user, mod, s3):
    assert user.put("/api/storage", json=conf("my-bucket")).status_code == 200
    body = {**conf("my-bucket"), "secret_key": ""}                         # 비밀 키를 비우고 다시 저장 → 기존 키 유지
    assert user.put("/api/storage", json=body).status_code == 200
    assert mod.store_conf(mod.active_store("dev-user"))["secret_key"] == SK
    raw = mod.q("SELECT conf FROM stores WHERE id=?", (mod.active_store("dev-user"),), one=True)["conf"]
    assert SK not in raw and AK not in raw                                 # DB 에는 암호화되어 있음


def test_r2_endpoint():
    import storage
    c = storage.validate({"provider": "r2", "account_id": "0123456789abcdef0123456789abcdef", "bucket": "files",
                          "access_key": "a" * 32, "secret_key": "b" * 64})
    assert storage.endpoint(c) == "https://0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com" and c["region"] == "auto"
