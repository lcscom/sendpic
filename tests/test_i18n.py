"""다국어: 언어 고르기, 화면·서버 메시지·링크 카드 번역, 사전 완결성"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

import i18n_catalog as C

ROOT = Path(__file__).resolve().parents[1]
HAN = re.compile(r"[\uac00-\ud7a3]")


def test_catalog_complete():
    r = subprocess.run([sys.executable, str(ROOT / "tools/i18n_keys.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("cookie,al,want", [
    (None, None, "ko"), (None, "en-US,en;q=0.9", "en"), (None, "zh-CN,zh;q=0.9", "zh"),
    (None, "ja-JP", "ja"), (None, "es-MX,es;q=0.8", "es"), (None, "fr-FR", "en"),
    (None, "fr;q=0.9,ja;q=0.8", "ja"), ("es", "ja-JP", "es"), ("xx", "ko-KR", "ko"),
])
def test_language_pick(anon, mod, cookie, al, want):
    class R:  # 최소한의 요청 흉내
        cookies = {"sp_lang": cookie} if cookie else {}
        headers = {"accept-language": al} if al else {}
    assert mod.req_lang(R) == want


@pytest.mark.parametrize("lang", ["en", "zh", "ja", "es"])
def test_pages_fully_translated(anon, lang):
    for path in ("/", "/privacy"):
        r = anon.get(path, headers={"Accept-Language": lang})
        assert r.status_code == 200 and r.headers["content-language"] == lang
        assert f'<html lang="{lang}"' in r.text
        visible = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|data-i18n=\"[^\"]*\"", "", r.text, flags=re.S)
        left = HAN.findall(visible)
        # 언어 고르기의 "한국어" 이름 말고는 한글이 남지 않아야 함
        assert "".join(left) in ("", "한국어"), (path, re.findall(r".{20}[\uac00-\ud7a3]+.{20}", visible)[:5])
        assert path != "/" or f"/i18n/{lang}.js" in r.text


def test_korean_default_untouched(anon):
    r = anon.get("/")
    assert '<html lang="ko"' in r.text and "보내기" in r.text and "<!--" not in r.text


def test_dict_script(anon):
    r = anon.get("/i18n/ja.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]
    assert "SP_DICT" in r.text and "受け取る" in r.text
    assert anon.get("/i18n/xx.js").status_code == 404


def test_server_errors_translated(user, anon):
    # 로그인 없이 보내기
    r = anon.post("/api/transfers", json={"files": [{"name": "a", "size": 1}]}, headers={"Accept-Language": "en"})
    assert r.status_code == 401 and r.json()["detail"] == "Kakao login required."
    # 자리값이 있는 메시지
    r = user.post("/api/transfers", json={"files": [{"name": "a", "size": 10**13}]}, headers={"Accept-Language": "es"})
    d = r.json()["detail"]
    assert r.status_code in (400, 413) and not HAN.search(d), d
    # 없는 번호
    r = anon.post("/api/redeem", json={"pin": "000000"}, headers={"Accept-Language": "zh"})
    assert r.status_code == 404 and r.json()["detail"] == "取件码错误或已过期。", r.json()
    # 한국어는 그대로
    r = anon.post("/api/transfers", json={"files": [{"name": "a", "size": 1}]})
    assert r.json()["detail"] == "카카오 로그인이 필요합니다."


def test_cookie_beats_header(anon):
    anon.cookies.set("sp_lang", "ja")
    r = anon.get("/", headers={"Accept-Language": "en"})
    assert '<html lang="ja"' in r.text
    anon.cookies.clear()


def test_og_card_localized(user, anon):
    t = user.post("/api/transfers", json={"files": [{"name": "a.txt", "size": 3}]}).json()
    r = anon.get(f"/r/{t['id']}", headers={"Accept-Language": "en"})
    og = re.search(r'property="og:title" content="([^"]*)"', r.text).group(1)
    assert "file" in og and og.endswith("from 테스트 사용자"), og


def test_plural_and_vars(mod):
    assert mod.tr("en", "파일 {n}개", n=1) == "1 file"
    assert mod.tr("en", "파일 {n}개", n=3) == "3 files"
    assert mod.tr("es", "{n}픽", n=1) == "1 Pick"
    assert mod.tr("ko", "파일 {n}개", n=3) == "파일 3개"
