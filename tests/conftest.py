import os
import sys
import tempfile
from pathlib import Path

import pytest

# app 을 가져오기 전에 테스트용 설정 (임시 데이터 폴더, 카카오 없이 테스트 로그인)
_DATA = tempfile.mkdtemp(prefix="sendpic-test-")
os.environ.update({
    "SENDPIC_DATA": _DATA, "SENDPIC_DEV": "1", "SENDPIC_BASE_URL": "http://testserver",
    "SENDPIC_MIN_FREE_GB": "0", "SENDPIC_USER_QUOTA_GB": "0.05", "SENDPIC_SECRET": "test-secret",
    "SENDPIC_METRICS_TOKEN": "metrics-token", "SENDPIC_ADMIN_PASSWORD": "admin-pw",
})
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app as sendpic  # noqa: E402


@pytest.fixture()
def anon():
    with TestClient(sendpic.app) as c:      # with: 이벤트 루프 유지 (백그라운드 검사 작업용)
        yield c


@pytest.fixture()
def user():
    with TestClient(sendpic.app) as c:
        r = c.get("/auth/kakao/login", follow_redirects=False)
        assert r.status_code == 302 and "sp_sess" in r.cookies
        c.cookies.set("sp_sess", r.cookies["sp_sess"])
        sendpic._create_hits.clear()        # 시간당 전송 수 제한이 테스트끼리 쌓이지 않게
        yield c


@pytest.fixture()
def mod():
    return sendpic
