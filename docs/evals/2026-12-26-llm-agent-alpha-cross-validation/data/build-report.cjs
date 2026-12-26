// 把 data/sources.json 注入 ../report.html 的 `const DATA = …`，让报告保持单文件、离线可读。
// 改过 sources.json 之后运行：node data/build-report.cjs
const fs = require('fs');
const path = require('path');

const htmlPath = path.join(__dirname, '..', 'report.html');
const data = fs.readFileSync(path.join(__dirname, 'sources.json'), 'utf8').trim();
try { JSON.parse(data); } // 来源表不是合法 JSON 时直接报错，不写坏报告
catch (e) { console.error('data/sources.json 不是合法 JSON，未改动 report.html：' + e.message); process.exit(1); }

const html = fs.readFileSync(htmlPath, 'utf8');
// 行尾兼容 LF 与 CRLF（Windows 检出时 autocrlf 会把 report.html 转成 CRLF）；捕获组原样保留换行
const re = /const DATA = [\s\S]*?;(\r?\n\r?\n)const \$ = /;
if (!re.test(html)) { console.error('report.html 里找不到 DATA 注入点'); process.exit(1); }
fs.writeFileSync(htmlPath, html.replace(re, (m, nl) => 'const DATA = ' + data + ';' + nl + 'const $ = '));
console.log('已注入 ' + data.length + ' 字节 -> ' + htmlPath);
