"""번역 누락 검사: app.js 에서 T("…") 밖에 남은 한국어 찾기 (주석 제외)"""
import re, sys
src = open(sys.argv[1] if len(sys.argv) > 1 else "static/app.js", encoding="utf-8").read()
src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
bad = []
for i, line in enumerate(src.split("\n"), 1):
    code = re.sub(r'T\("(?:[^"\\]|\\.)*"', 'T(""', line)
    # 줄 끝 주석 제거
    m = re.search(r'(?<![:"\'])//', code)
    if m and code[:m.start()].count('"') % 2 == 0 and code[:m.start()].count("'") % 2 == 0:
        code = code[:m.start()]
    if re.search(r"[가-힣]", code):
        bad.append((i, line.strip()[:160]))
for b in bad:
    print(*b)
print("LEFT:", len(bad))
