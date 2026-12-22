"""옛 브라우저(Chrome 70·iOS 12~14) CSS 호환: 대체 없는 clamp/min/max·flex gap·inset 이 없어야 하고 대체 규칙이 최신이어야 함"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_css_compat_gate():
    r = subprocess.run([sys.executable, "tools/css_compat.py", "--check"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_simulated_old_css_has_fallbacks():
    out = subprocess.run([sys.executable, "tools/css_compat.py", "--simulate", "static/app.css"], cwd=ROOT, capture_output=True, text=True).stdout
    assert "clamp(" not in out and "@supports not (inset:0)" not in out
    assert ".reply-q>*{margin-right:8px;margin-bottom:8px}" in out        # 줄바꿈 flex 대체
    assert ".selbar-r{margin-left:auto}" in out                            # 오른쪽 붙임 유지


def test_viewport_interactive_widget_only_for_chromium(anon):
    chrome = anon.get("/", headers={"User-Agent": "Mozilla/5.0 (Linux; Android 8.0) AppleWebKit/537.36 Chrome/70.0 Mobile Safari/537.36"}).text
    safari = anon.get("/", headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 15_8 like Mac OS X) AppleWebKit/605.1.15 Version/15.6 Mobile/15E148 Safari/604.1"}).text
    assert "interactive-widget=resizes-content" in chrome and "interactive-widget" not in safari
