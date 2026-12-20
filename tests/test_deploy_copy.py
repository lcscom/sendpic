"""install.sh 가 복사하는 파일만으로 앱이 뜨는지 (새 .py 모듈을 빠뜨려 VM 에서 서비스가 죽는 일 방지)"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_installed_copy_boots():
    line = next(ln for ln in (ROOT / "install.sh").read_text().splitlines() if ln.startswith("cp -R") and "static" in ln)
    dst = Path(tempfile.mkdtemp(prefix="sendpic-inst-"))
    cmd = line.split("#")[0]
    subprocess.run(["bash", "-c", f'set -e; SRC="{ROOT}"; APP_DIR="{dst}"; {cmd}'], check=True)
    data = tempfile.mkdtemp()
    env = dict(os.environ, SENDPIC_DATA=data, SENDPIC_SECRET="x", SENDPIC_MIN_FREE_GB="0", PYTHONPATH="")
    code = ("import sys; sys.path.insert(0, '.'); from fastapi.testclient import TestClient; import app; "
            "c = TestClient(app.app); r = c.get('/healthz'); assert r.status_code == 200, r.text; "
            "assert c.get('/', headers={'Accept-Language': 'ja'}).text.count('受け取る') > 0; print('ok')")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd=dst, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr[-2000:]
    # 저장소 최상위 .py 는 모두 설치본에 있어야 함
    missing = [p.name for p in ROOT.glob("*.py") if not (dst / p.name).exists()]
    assert not missing, missing
