// 구형 기기(iOS 15 Safari·Android 10 Chrome)가 읽을 수 있는 문법인지 검사: ES2017 까지만 허용
// (?. ?? 클래스 필드·정규식 lookbehind 같은 최신 문법이 섞이면 실패)
// 실행: npm i --no-save acorn@8 && node tools/check_es2017.js
const fs = require("fs");
const path = require("path");
const acorn = require("acorn");
const dir = path.join(__dirname, "..", "static");
let bad = 0;
for (const f of fs.readdirSync(dir).filter((n) => n.endsWith(".js"))) {
  const src = fs.readFileSync(path.join(dir, f), "utf8");
  try {
    acorn.parse(src, { ecmaVersion: 2017, sourceType: "script" });
    // lookbehind 는 파서가 못 잡는 경우가 있어 따로 확인 (iOS 15 는 지원 안 함)
    if (/\(\?<[=!]/.test(src)) throw new Error("정규식 lookbehind (?<= / ?<!) 사용");
    // 문법은 맞아도 iOS 15.0 에 없는 내장 함수
    const m = src.match(/\.at\(|structuredClone|\.findLast|Object\.hasOwn|\.toSorted|AbortSignal\.timeout/);
    if (m) throw new Error("iOS 15.0 에 없는 기능: " + m[0]);
    console.log("ok   " + f);
  } catch (e) {
    bad++;
    console.log("FAIL " + f + ": " + e.message);
  }
}
process.exit(bad ? 1 : 0);
