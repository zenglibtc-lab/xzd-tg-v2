// card_shot.js —— 可移植 HTML → PNG 截图与 H-5 空卡审计脚本（v2.0）
// 用法: node card_shot.js <in.html> <out.png> [width=1200] [--strict]
const path = require('path');
const fs = require('fs');
const os = require('os');

function resolvePlaywright() {
  const candidates = [
    process.env.XZD_NODE_MODULES ? path.join(process.env.XZD_NODE_MODULES, 'playwright') : null,
    path.resolve(__dirname, '..', 'node_modules', 'playwright'),
    path.join(os.homedir(), '.workbuddy', 'binaries', 'node', 'workspace', 'node_modules', 'playwright'),
    'playwright'
  ].filter(Boolean);
  for (const mod of candidates) {
    try {
      return require(mod);
    } catch (_) {}
  }
  throw new Error('Cannot resolve playwright; set XZD_NODE_MODULES or install playwright.');
}

function resolveBrowser() {
  const candidates = [
    process.env.XZD_EDGE_PATH,
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe',
    '/usr/bin/microsoft-edge',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium'
  ].filter(Boolean);
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return null;
}

const html = process.argv[2];
const png = process.argv[3];
const width = parseInt(process.argv[4] || '1200', 10);
const strict = process.argv.includes('--strict');
if (!html || !png) {
  console.error('usage: node card_shot.js <in.html> <out.png> [width=1200] [--strict]');
  process.exit(2);
}

(async () => {
  const { chromium } = resolvePlaywright();
  const exe = resolveBrowser();
  const launch = {
    headless: true,
    args: ['--no-sandbox', '--disable-gpu', '--allow-file-access-from-files'],
  };
  if (exe) launch.executablePath = exe;

  const browser = await chromium.launch(launch);
  const page = await browser.newPage({
    viewport: { width, height: 900 },
    deviceScaleFactor: 2,
  });

  const errs = [];
  page.on('pageerror', e => errs.push('PAGEERROR: ' + (e && e.message ? e.message : e)));
  page.on('console', m => { if (m.type() === 'error') errs.push('CONSOLE: ' + m.text()); });

  const url = 'file:///' + path.resolve(html).replace(/\\/g, '/');
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForTimeout(1200);

  const audit = await page.evaluate(() => {
    const ids = (Array.isArray(window.__AUDIT_IDS__) && window.__AUDIT_IDS__.length)
      ? window.__AUDIT_IDS__
      : ['d-why', 'd-how', 'd-warn', 'factorstrip', 'idxgrid', 'baskettbl', 'advverdict', 'gnlist'];
    return ids.filter(id => {
      const e = document.getElementById(id);
      return !e || !e.innerHTML.trim();
    });
  });
  if (errs.length) console.warn('[xzd-tg-v2] 运行时错误:\n' + errs.join('\n'));
  if (audit.length) console.warn('[xzd-tg-v2] 空栏目: ' + audit.join(', '));

  const el = await page.$('#app');
  if (!el) throw new Error('#app not found');
  await el.screenshot({ path: png });
  await browser.close();

  console.log('OK shot ->', png, '| width', width, '| engine', exe ? path.basename(exe) : 'Chromium',
              '| errors', errs.length, '| empty', audit.length);
  if (strict && (errs.length || audit.length)) {
    console.error('SHOT_STRICT_FAIL: 存在运行时错误或空栏目，禁止交付');
    process.exitCode = 3;
  }
})().catch(e => {
  console.error('SHOT_FAIL', e && e.message ? e.message : e);
  process.exit(1);
});
