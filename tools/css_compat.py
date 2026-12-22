#!/usr/bin/env python3
"""옛 브라우저(Chrome 70 = Android 8 WebView, iOS 12~14 Safari) CSS 호환 점검·대체 규칙 생성

  python3 tools/css_compat.py            점검 결과 보기
  python3 tools/css_compat.py --write    flex gap 대체 규칙을 다시 만들어 파일 끝 표식 사이에 써넣음
  python3 tools/css_compat.py --check    CI: 문제가 있거나 대체 규칙이 최신이 아니면 실패
  python3 tools/css_compat.py --simulate static/app.css   옛 브라우저가 보는 CSS 흉내 (브라우저 테스트에서 씀)

점검하는 것
  1. clamp()/min()/max() — Chrome 79 전에는 선언 전체가 버려짐 → 같은 규칙 안, 그보다 앞에 같은 속성의 대체 선언이 있어야 함
  2. flex 의 gap — Chrome 84·Safari 14.1 전에는 무시 → @supports not (inset:0) 안에 여백 대체 규칙을 자동 생성
  3. inset — 같은 규칙에 top/left 등 대체가 함께 있어야 함
  4. aspect-ratio — 같은 규칙에 height/min-height/padding 대체가 있어야 함
  5. :focus-visible 을 다른 선택자와 쉼표로 묶으면 규칙 전체가 버려짐
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ["static/app.css", "static/admin.css"]
BEGIN = "/* >>> flex-gap 대체 (tools/css_compat.py --write 가 만듦. 직접 고치지 마세요) */"
END = "/* <<< flex-gap 대체 */"
FUNC = re.compile(r"(?<![\w-])(clamp|min|max)\(")


def strip_generated(css):
    a, b = css.find(BEGIN), css.find(END)
    return css if a < 0 or b < 0 else css[:a].rstrip() + "\n" + css[b + len(END):]


def parse(css):
    """[(media 문맥 튜플, 선택자, [(속성, 값)])] — 주석 제거, @media/@supports 중첩 지원, @keyframes·@font-face 건너뜀"""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, i, n, ctx = [], 0, len(css), []
    while i < n:
        j = css.find("{", i)
        k = css.find("}", i)
        if k >= 0 and (j < 0 or k < j):          # 블록 닫힘
            if ctx:
                ctx.pop()
            i = k + 1
            continue
        if j < 0:
            break
        head = css[i:j].strip()
        if head.startswith("@"):
            if re.match(r"@(-webkit-)?keyframes|@font-face|@page", head):
                depth, p = 1, j + 1
                while depth and p < n:
                    depth += {"{": 1, "}": -1}.get(css[p], 0)
                    p += 1
                i = p
                continue
            ctx.append(head)
            i = j + 1
            continue
        e = css.find("}", j)
        decls = []
        for d in css[j + 1:e].split(";"):
            if ":" in d:
                p, v = d.split(":", 1)
                decls.append((p.strip().lower(), v.strip()))
        out.append((tuple(ctx), re.sub(r"\s+", " ", head), decls))
        i = e + 1
    return out


def split_sel(sel):
    parts, depth, cur = [], 0, ""
    for ch in sel:
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            parts.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def px(v):
    m = re.fullmatch(r"(-?[\d.]+)px", v.strip())
    return float(m.group(1)) if m else None


def analyze(css):
    rules = parse(strip_generated(css))
    problems, model = [], {}
    for ctx, sel, decls in rules:               # 선택자별 display/방향/줄바꿈 (다른 규칙에 흩어져 있어도 모음)
        for s in split_sel(sel):
            m = model.setdefault(s, {})
            for p, v in decls:
                if p == "display":
                    m["display"] = v
                elif p == "flex-direction":
                    m["dir"] = v
                elif p == "flex-wrap":
                    m["wrap"] = v
                elif p == "flex-flow":
                    m["dir"] = "column" if "column" in v else "row"
                    if "wrap" in v:
                        m["wrap"] = "wrap"
    fallback = []
    for ctx, sel, decls in rules:
        if any("supports" in c and "inset" in c for c in ctx):
            continue
        for idx, (p, v) in enumerate(decls):
            if FUNC.search(v) and not p.startswith("--"):
                if not any(q == p and not FUNC.search(w) for q, w in decls[:idx]):
                    problems.append(f"clamp/min/max 대체 없음: {sel} {{ {p}:{v} }}")
            if p == "inset" and not {"top", "left"} <= {q for q, _ in decls}:
                problems.append(f"inset 사용: {sel} — top/right/bottom/left 로 쓰세요")
            if p == "aspect-ratio":
                if not {q for q, _ in decls} & {"height", "min-height", "padding-top", "padding-bottom"}:
                    problems.append(f"aspect-ratio 대체 없음: {sel} — 바로 앞에 height 나 padding 대체를 두세요")
        if ":focus-visible" in sel and len(split_sel(sel)) > 1 and not all(":focus-visible" in s for s in split_sel(sel)):
            problems.append(f":focus-visible 을 다른 선택자와 묶음(옛 브라우저는 규칙 전체를 버림): {sel}")
        gap = [(p, v) for p, v in decls if p in ("gap", "row-gap", "column-gap")]
        if not gap:
            continue
        for s in split_sel(sel):
            m = model.get(s, {})
            disp = m.get("display", "")
            if "grid" in disp:
                continue
            if "flex" not in disp:
                problems.append(f"gap 이 있는데 display 를 알 수 없음: {s} (같은 선택자에 display:flex/grid 를 적으세요)")
                continue
            row = col = None
            for p, v in gap:
                vals = v.split()
                if p == "gap":
                    row, col = vals[0], vals[-1]
                elif p == "row-gap":
                    row = v
                else:
                    col = v
            column = "column" in m.get("dir", "row")
            wrap = "wrap" in m.get("wrap", "") and "nowrap" not in m.get("wrap", "")
            if "::" in s or s.endswith(":before") or s.endswith(":after"):
                continue
            if wrap:
                # 줄바꿈: 모든 자식에 오른쪽·아래 여백 (마지막 줄 아래가 조금 넓어지는 것은 감수 — 겹침보다 안전)
                r, c = row or "0px", col or row or "0px"
                rule = f"{s}>*{{margin-right:{c};margin-bottom:{r}}}"
            elif column:
                rule = f"{s}>*+*{{margin-top:{row}}}" if row else ""
            else:
                rule = f"{s}>*+*{{margin-left:{col}}}" if col else ""
            if rule:
                fallback.append((ctx, rule))
    # 자식이 margin-left:auto 로 오른쪽에 붙는 경우 대체 여백이 덮어쓰지 않게 다시 적음
    if fallback:
        for ctx, sel, decls in rules:
            if any(p == "margin-left" and v == "auto" for p, v in decls):
                fallback.append((ctx, f"{sel}{{margin-left:auto}}"))
    return problems, fallback


def render(fallback):
    if not fallback:
        return ""
    lines = [BEGIN, "@supports not (inset:0){"]
    cur = None
    for ctx, rule in fallback:
        ctx = tuple(c for c in ctx if c.startswith("@media"))
        if ctx != cur:
            if cur:
                lines.append("}" * len(cur))
            if ctx:
                lines.append("".join(c + "{" for c in ctx))
            cur = ctx
        lines.append(rule)
    if cur:
        lines.append("}" * len(cur))
    lines += ["}", END]
    return "\n".join(lines) + "\n"


def simulate(css):
    """옛 브라우저가 보는 CSS 흉내 (브라우저 테스트용): flex 의 gap 과 clamp/min/max 선언을 지우고 대체 규칙을 켬"""
    rules = parse(strip_generated(css))
    flex = set()
    model = {}
    for _, sel, decls in rules:
        for s_ in split_sel(sel):
            for p, v in decls:
                if p == "display":
                    model[s_] = v
    flex = {k for k, v in model.items() if "flex" in v}

    def leaf(m):
        sel, body = re.sub(r"\s+", " ", m.group(1).strip()), m.group(2)
        is_flex = any(x in flex for x in split_sel(sel))
        keep = []
        for d in body.split(";"):
            if ":" not in d:
                continue
            p, v = d.split(":", 1)
            p = p.strip().lower()
            if FUNC.search(v) and not p.startswith("--"):
                continue
            if is_flex and p in ("gap", "row-gap", "column-gap"):
                continue
            if p in ("inset", "aspect-ratio"):
                continue
            keep.append(d.strip())
        return m.group(1) + "{" + ";".join(keep) + "}"
    out = re.sub(r"([^{}]+)\{([^{}]*)\}", leaf, re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    return out.replace("@supports not (inset:0){", "@media all{")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "--simulate":
        sys.stdout.write(simulate((ROOT / sys.argv[2]).read_text(encoding="utf-8")))
        return 0
    bad = 0
    for f in FILES:
        path = ROOT / f
        css = path.read_text(encoding="utf-8")
        problems, fallback = analyze(css)
        block = render(fallback)
        base = strip_generated(css).rstrip() + "\n"
        want = base + ("\n" + block if block else "")
        if mode == "--write":
            path.write_text(want, encoding="utf-8")
            print(f"{f}: flex-gap 대체 {len(fallback)}개 생성")
        elif css != want:
            problems.append("flex-gap 대체 규칙이 최신이 아님 — python3 tools/css_compat.py --write")
        for p in problems:
            print(f"{f}: {p}")
        bad += len(problems)
    print(f"{bad} problems")
    return 1 if bad and mode == "--check" else 0


if __name__ == "__main__":
    sys.exit(main())
