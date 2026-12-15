"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createHash } = require("node:crypto");

const dir = path.join(__dirname, "..", "examples", "parity-lesson");
const read = name => fs.readFileSync(path.join(dir, name), "utf8").replace(/\r\n/g, "\n");
const html = read("index.html"), paper = read("KE.txt");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
// Test the actual inline logic before the DOM is attached.
const api = vm.runInNewContext(script.replace(/\nlaunch\(\);\s*$/, "\n({build, puzzle, analyze, differences, hint, reveal})"));
const { build, puzzle, analyze, differences, hint, reveal } = api;
const source = ["11011","01001","01010","01111","10111"];
const copy = ["11011","01001","00010","01111","10111"];
const rows = board => Array.from(board, row => row.join(""));
const coord = k => "ABCDE"[Math.floor(k / 5)] + (k % 5 + 1);
function flip(board, k) { board[Math.floor(k / 5)][k % 5] ^= 1; }
const signature = check => [check.oddRows.join(""), check.oddCols.join(""), check.candidate];

test("纸版、纯文本、互动板的原表和抄本逐格相同", () => {
  const grids = [...paper.matchAll(/^[ABCDE] \| ([01] [01] [01] [01]) \| ([01]) \|/gm)]
    .map(m => m[1].replaceAll(" ", "") + m[2]);
  assert.deepEqual(grids, [...source, ...copy]);
  for (const [id, name, expected] of [["source","reset",source], ["copy","start",copy]]) {
    const body = html.split('<table id="' + id + '"')[1].split("<tbody>")[1].split("</tbody>")[0];
    const grid = [...body.matchAll(/<tr><th scope="row">([ABCDE])<\/th>(.*?)<\/tr>/g)];
    assert.equal(grid.map(m => m[1]).join(""), "ABCDE");
    assert.deepEqual(grid.map(m => [...m[2].matchAll(/<td>([01])<\/td>/g)].map(x => x[1]).join("")), expected);
    assert.deepEqual(rows(puzzle(name)), expected);
    const result = analyze(puzzle(name));
    assert.equal(result.rows.join(""), name === "reset" ? "42244" : "42144");
    assert.equal(result.cols.join(""), name === "reset" ? "24244" : "23244");
  }
  assert.equal(differences(puzzle("start")).join(), "C2");
  assert.deepEqual(signature(analyze(puzzle("start"))), ["C","2","C2"]);
  assert.deepEqual(signature(analyze(puzzle("reset"))), ["","",""]);
  for (const text of [paper, html]) {
    for (const fact of ["25 张","16 个数据格","4、2、1、4、4","2、3、2、4、4",
      "4、2、2、4、4","2、4、2、4、4","A2、A4、C4","A2、A4、C2、C4",
      "确定只翻了一格","全是偶数只说明这次没查出错","SHA-256","XOR","不能检查或修复真实文件"]) {
      assert.ok(text.includes(fact), fact);
    }
  }
});

test("原表的补位规则包括右下角，0 也能配对", () => {
  for (const bits of [0, 0xffff, 0xa5a5, ...Array.from({length:16}, (_,i) => 1 << i)]) {
    const data = Array.from({length:4}, (_,i) => Array.from({length:4}, (_,j) => bits >> (4*i+j) & 1));
    const result = build(data);
    assert.equal(result.length, 5);
    assert.ok(result.every(row => row.length === 5));
    assert.equal(result[4][4], data.flat().reduce((a,b) => a ^ b));
    assert.deepEqual(signature(analyze(result)), ["","",""]);
  }
});

test("25 个单错，包括校验行、列和角格，均可定位并翻回原表", () => {
  for (let k = 0; k < 25; k++) {
    const board = puzzle("reset");
    flip(board, k);
    const result = analyze(board);
    assert.equal(result.candidate, coord(k));
    assert.ok(hint(result).includes("只有确定只翻了一格"));
    assert.equal(differences(board).join(), coord(k));
    flip(board, k);
    assert.deepEqual(rows(board), source);
  }
});

test("双错可见却不能唯一定位，含同一行和同一列", () => {
  const pair = puzzle("pair");
  assert.equal(differences(pair).join(), "A2,C4");
  assert.deepEqual(signature(analyze(pair)), ["AC","24",""]);
  const twin = puzzle("reset");
  flip(twin, 3); flip(twin, 11); // A4 + C2
  assert.deepEqual(signature(analyze(twin)), signature(analyze(pair)));
  for (const [k, expected] of [[3, ["","24",""]], [11, ["AC","",""]]]) {
    const board = puzzle("reset");
    flip(board, 1); flip(board, k);
    assert.deepEqual(signature(analyze(board)), expected);
  }
});

test("三错把线索指向正确的 C2，再翻它会形成全偶的四角错", () => {
  const board = puzzle("triple"), checked = analyze(board);
  assert.equal(differences(board).join(), "A2,A4,C4");
  assert.deepEqual(signature(checked), ["C","2","C2"]);
  assert.match(reveal(board, checked), /C2 和原表一样/);
  flip(board, 11);
  assert.deepEqual(rows(board), rows(puzzle("square")));
  assert.equal(differences(board).join(), "A2,A4,C2,C4");
  const missed = analyze(board);
  assert.equal(missed.rows[2], 0);
  assert.deepEqual(signature(missed), ["","",""]);
  assert.match(hint(missed), /仍可能/);
  assert.match(reveal(board, missed), /4 格不同.*躲过/);
  assert.deepEqual(rows(puzzle("reset")), source);
});

test("穷举 300 组双错、2300 组三错、12650 组四错", () => {
  const board = puzzle("reset");
  const cases = [0,0,0,0,0], missed = cases.slice(), misleading = cases.slice();
  function tryNext(start, chosen) {
    const n = chosen.length;
    if (n >= 2) {
      const result = analyze(board);
      cases[n]++;
      if (!result.oddRows.length && !result.oddCols.length) missed[n]++;
      if (result.candidate) {
        misleading[n]++;
        assert.ok(!chosen.includes(result.candidate));
      }
    }
    if (n === 4) return;
    for (let k = start; k < 25; k++) {
      flip(board, k);
      tryNext(k + 1, [...chosen, coord(k)]);
      flip(board, k);
    }
  }
  tryNext(0, []);
  assert.deepEqual(cases.slice(2), [300,2300,12650]);
  // 10 pairs of rows x 10 pairs of columns. Each rectangle has 4 possible missing corners.
  assert.deepEqual(misleading.slice(2), [0,400,0]);
  assert.deepEqual(missed.slice(2), [0,0,100]);
});

test("单文件无外链，禁脚本仍可见纸题和答案，打印另起答案页", () => {
  assert.equal(html.match(/<script\b/g).length, 1);
  const digest = createHash("sha256").update(script).digest("base64");
  assert.ok(html.includes("script-src 'sha256-" + digest + "'"));
  assert.ok(html.includes("default-src 'none'") && html.includes("connect-src 'none'"));
  assert.doesNotMatch(html, /\b(?:src|href)\s*=|@import|url\s*\(|\b(?:fetch|XMLHttpRequest|WebSocket|localStorage|sessionStorage|indexedDB|sendBeacon)\b|document\.cookie/i);
  assert.match(html, /<section id="lab" hidden/);
  assert.match(html, /<noscript>.*打印/);
  assert.match(html, /<article id="exercise">[\s\S]*<article id="answers">/);
  assert.match(html, /@media\(max-width:640px\)[\s\S]*?\.two\{grid-template-columns:minmax\(0,1fr\)/);
  assert.match(html, /@media print[\s\S]*?#lab,button,\.screen\{display:none[\s\S]*?#exercise\{break-after:page[\s\S]*?#answers\{display:block/);
  assert.ok(paper.indexOf("\f") > paper.indexOf("抄本（在这里数）"));
  assert.ok(paper.indexOf("把 C2 的 0 改成 1") > paper.indexOf("\f"));
});
