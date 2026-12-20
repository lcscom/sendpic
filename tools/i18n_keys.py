"""번역 키 추출: 앱(app.js·human.js T()), 화면(index.html·privacy.html), 서버 사용자 메시지(i18n_catalog.SERVER_KEYS 와 신고 사유 등)
   python3 tools/i18n_keys.py          → 키 목록
   python3 tools/i18n_keys.py --check  → 사전에 빠졌거나 자리표시자({n} 등)가 다른 번역이 있으면 실패 (CI)"""
import re, sys, json
from html.parser import HTMLParser
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
HAN = re.compile(r"[가-힣]")


def js_keys():
    src = "\n".join((ROOT / "static" / f).read_text(encoding="utf-8") for f in ("app.js", "human.js"))
    return {m.encode().decode("unicode_escape") if "\\u" in m else m.replace('\\"', '"')
            for m in re.findall(r'T\("((?:[^"\\]|\\.)*)"', src)
            # T(조건 ? "가" : "나") 처럼 첫 인자가 삼항식인 경우도
            + re.findall(r'T\([^"()]*\?\s*"((?:[^"\\]|\\.)*)"', src)
            + re.findall(r'T\([^"()]*\?\s*"(?:[^"\\]|\\.)*"\s*:\s*"((?:[^"\\]|\\.)*)"', src) if HAN.search(m)}


class _H(HTMLParser):
    def __init__(self):
        super().__init__(); self.keys = set(); self.skip = 0; self.block = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"): self.skip += 1
        if "data-i18n" in a: self.keys.add(a["data-i18n"])
        for k in ("placeholder", "aria-label", "title", "alt", "content"):
            if a.get(k) and HAN.search(a[k]): self.keys.add(a[k].strip())

    def handle_endtag(self, tag):
        if tag in ("script", "style"): self.skip -= 1

    def handle_data(self, d):
        if not self.skip and HAN.search(d): self.keys.add(d.strip())


def html_keys(name):
    h = _H(); h.feed((ROOT / "static" / name).read_text(encoding="utf-8")); return h.keys


def all_keys():
    import i18n_catalog as C
    keys = js_keys() | html_keys("index.html") | html_keys("privacy.html") | set(C.SERVER_KEYS)
    # privacy.html 의 data-i18n 블록 안 글자는 블록 키로 번역되므로 개별 키에서 뺌
    return keys - set(C.BLOCK_PARTS)


if __name__ == "__main__":
    import i18n_catalog as C
    keys = all_keys()
    if "--check" not in sys.argv:
        for k in sorted(keys): print(k)
        print(len(keys), "keys", file=sys.stderr); sys.exit(0)
    bad = 0
    ph = re.compile(r"\{(\w+)(?:\|[^}]*)?\}")
    for k in sorted(keys):
        tr = C.CATALOG.get(k)
        if not tr or len(tr) != 4 or not all(tr):
            print("MISSING", k); bad += 1; continue
        want = sorted(set(ph.findall(k)))
        for lang, t in zip(C.LANGS[1:], tr):
            got = sorted(set(ph.findall(t)))
            if got != want:
                print("PLACEHOLDER", lang, k, "→", t); bad += 1
            if HAN.search(t):
                print("HANGUL-LEFT", lang, k, "→", t); bad += 1
    unused = set(C.CATALOG) - keys
    for k in sorted(unused): print("UNUSED", k)
    print(f"{len(keys)} keys, {bad} problems, {len(unused)} unused")
    sys.exit(1 if bad else 0)
