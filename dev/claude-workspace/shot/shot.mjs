#!/usr/bin/env node
// shot — look at a web page the way a browser renders it, from the workspace.
//
//   shot URL|FILE.html|DIR [options]        screenshot (+ console errors, failed requests)
//   shot diff A.png B.png [-o DIFF.png]      pixel diff of two screenshots
//
// Real headless Chromium (Playwright's headless shell) with SwiftShader WebGL,
// so canvas/WebGL pages render too, slowly. Local files and directories are
// served over http on 127.0.0.1, so module scripts and fetch() work. See
// dev/claude-workspace/shot/README.md in the selfhosted repo.

import { chromium } from 'playwright';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { createRequire } from 'node:module';
import { PNG } from 'pngjs';
import pixelmatch from 'pixelmatch';

const require = createRequire(import.meta.url);

const HELP = `shot — screenshots from real headless Chromium

  shot TARGET [options]       TARGET: a URL, an .html file, or a directory (serves its index.html)
  shot diff A.png B.png [-o DIFF.png] [--threshold 0.1]

Options:
  -o, --out PATH          output file (one shot) or directory (several). Default $WORKSPACE_SCRATCH/shots/
  --viewport WxH          repeatable; default 1280x800
  --mobile                390x844 at 3x, touch, mobile user agent
  --both                  desktop 1280x800 and mobile
  --dark | --light        prefers-color-scheme (default: light)
  --reduced-motion        prefers-reduced-motion: reduce
  --full                  the whole scrollable page, not just the viewport
  --selector CSS          only this element
  --wait MS               extra settle time after load (default 500)
  --wait-for CSS          wait until this selector is visible
  --click CSS             click before the shot; repeatable, in order
  --scroll Y              scroll to Y pixels (or "bottom") before the shot
  --eval JS               run in the page before the shot
  --header 'K: V'         extra request header; repeatable
  --timeout S             navigation timeout (default 60; WebGL pages want 240)
  --a11y                  run axe-core and list accessibility violations
  --text                  print the page's visible text
  --strict                exit 1 if the page logged errors or a request failed
  --diff BASELINE.png     also diff the shot against a baseline

Output paths are printed one per line on stdout; everything else goes to stderr.`;

function die(msg, code = 2) {
  process.stderr.write(`shot: ${msg}\n`);
  process.exit(code);
}
const say = (msg) => process.stderr.write(`shot: ${msg}\n`);

function parseArgs(argv) {
  const o = { viewports: [], clicks: [], headers: {}, wait: 500, timeout: 60, scheme: 'light' };
  const pos = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const val = () => {
      if (i + 1 >= argv.length) die(`${a} needs a value`);
      return argv[++i];
    };
    switch (a) {
      case '-h': case '--help': process.stdout.write(HELP + '\n'); process.exit(0);
      case '-o': case '--out': o.out = val(); break;
      case '--viewport': {
        const m = /^(\d+)x(\d+)$/.exec(val());
        if (!m) die('--viewport wants WxH, e.g. 1440x900');
        o.viewports.push({ label: `${m[1]}x${m[2]}`, width: +m[1], height: +m[2] });
        break;
      }
      case '--mobile': o.mobile = true; break;
      case '--both': o.both = true; break;
      case '--dark': o.scheme = 'dark'; break;
      case '--light': o.scheme = 'light'; break;
      case '--reduced-motion': o.reducedMotion = true; break;
      case '--full': o.full = true; break;
      case '--selector': o.selector = val(); break;
      case '--wait': o.wait = +val(); break;
      case '--wait-for': o.waitFor = val(); break;
      case '--click': o.clicks.push(val()); break;
      case '--scroll': o.scroll = val(); break;
      case '--eval': o.eval = val(); break;
      case '--header': {
        const h = val(); const k = h.indexOf(':');
        if (k < 1) die("--header wants 'Name: value'");
        o.headers[h.slice(0, k).trim()] = h.slice(k + 1).trim();
        break;
      }
      case '--timeout': o.timeout = +val(); break;
      case '--a11y': o.a11y = true; break;
      case '--text': o.text = true; break;
      case '--strict': o.strict = true; break;
      case '--diff': o.diff = val(); break;
      case '--threshold': o.threshold = +val(); break;
      default:
        if (a.startsWith('-') && a !== '-') die(`unknown option ${a} (shot --help)`);
        pos.push(a);
    }
  }
  return { o, pos };
}

const MOBILE = {
  label: 'mobile', width: 390, height: 844, deviceScaleFactor: 3, isMobile: true, hasTouch: true,
  userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1',
};
const DESKTOP = { label: '1280x800', width: 1280, height: 800 };

const MIME = {
  '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
  '.webp': 'image/webp', '.avif': 'image/avif', '.ico': 'image/x-icon', '.woff': 'font/woff',
  '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.otf': 'font/otf', '.wasm': 'application/wasm',
  '.txt': 'text/plain; charset=utf-8', '.xml': 'application/xml', '.mp4': 'video/mp4',
  '.webm': 'video/webm', '.glb': 'model/gltf-binary', '.gltf': 'model/gltf+json', '.csv': 'text/csv',
};

// Serve ROOT on 127.0.0.1 so a local page loads the way it would from a host.
function serve(root) {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      let p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
      let f = path.join(root, p);
      if (!f.startsWith(root)) { res.writeHead(403); return res.end(); }
      try {
        if (fs.statSync(f).isDirectory()) f = path.join(f, 'index.html');
        const body = fs.readFileSync(f);
        res.writeHead(200, { 'content-type': MIME[path.extname(f).toLowerCase()] || 'application/octet-stream' });
        res.end(body);
      } catch {
        res.writeHead(404); res.end('not found');
      }
    });
    srv.listen(0, '127.0.0.1', () => resolve(srv));
  });
}

async function resolveTarget(t) {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(t) || t.startsWith('about:') || t.startsWith('data:')) return { url: t };
  if (!fs.existsSync(t)) {
    if (/^[\w.-]+\.[a-z]{2,}(\/|$)/i.test(t)) return { url: `https://${t}` };
    die(`no such file, and not a URL: ${t}`);
  }
  const abs = path.resolve(t);
  const isDir = fs.statSync(abs).isDirectory();
  const root = isDir ? abs : path.dirname(abs);
  const srv = await serve(root);
  const { port } = srv.address();
  return { url: `http://127.0.0.1:${port}/${isDir ? '' : encodeURIComponent(path.basename(abs))}`, srv };
}

function outPaths(o, target, views) {
  const base = process.env.WORKSPACE_SCRATCH ? path.join(process.env.WORKSPACE_SCRATCH, 'shots') : path.resolve('shots');
  const slug = target.replace(/^[a-z]+:\/\//i, '').replace(/[^a-zA-Z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'page';
  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\..*/, '').replace('T', '-');
  const name = (v) => `${stamp}-${slug}-${v.label}${o.scheme === 'dark' ? '-dark' : ''}${o.full ? '-full' : ''}.png`;
  if (o.out && o.out.toLowerCase().endsWith('.png')) {
    // A file name: used as is for one shot, suffixed per viewport for several.
    const f = path.resolve(o.out);
    if (views.length === 1) return [f];
    return views.map((v) => f.replace(/\.png$/i, `-${v.label}.png`));
  }
  const dir = o.out ? path.resolve(o.out) : base;
  return views.map((v) => path.join(dir, name(v)));
}

function diffPng(a, b, out, threshold = 0.1) {
  const A = PNG.sync.read(fs.readFileSync(a));
  const B = PNG.sync.read(fs.readFileSync(b));
  if (A.width !== B.width || A.height !== B.height) {
    return { error: `sizes differ: ${A.width}x${A.height} vs ${B.width}x${B.height}` };
  }
  const D = new PNG({ width: A.width, height: A.height });
  const n = pixelmatch(A.data, B.data, D.data, A.width, A.height, { threshold });
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, PNG.sync.write(D));
  return { pixels: n, percent: (100 * n) / (A.width * A.height), out };
}

async function shoot(browser, o, target, view, out) {
  const ctx = await browser.newContext({
    viewport: { width: view.width, height: view.height },
    deviceScaleFactor: view.deviceScaleFactor || 1,
    isMobile: !!view.isMobile, hasTouch: !!view.hasTouch,
    ...(view.userAgent ? { userAgent: view.userAgent } : {}),
    colorScheme: o.scheme, reducedMotion: o.reducedMotion ? 'reduce' : 'no-preference',
    extraHTTPHeaders: o.headers, ignoreHTTPSErrors: true,
  });
  const page = await ctx.newPage();
  const problems = [];
  page.on('console', (m) => {
    if (m.type() === 'error' || m.type() === 'warning') {
      const loc = m.location();
      problems.push(`console.${m.type()}: ${m.text()}${loc?.url ? ` (${loc.url.replace(/^.*\//, '')}:${loc.lineNumber})` : ''}`);
    }
  });
  page.on('pageerror', (e) => problems.push(`uncaught: ${e.message}`));
  page.on('requestfailed', (r) => problems.push(`request failed: ${r.url()} — ${r.failure()?.errorText}`));
  page.on('response', (r) => { if (r.status() >= 400) problems.push(`HTTP ${r.status()}: ${r.url()}`); });

  const t0 = Date.now();
  let resp;
  try {
    resp = await page.goto(target.url, { waitUntil: 'load', timeout: o.timeout * 1000 });
  } catch (e) {
    await ctx.close();
    return { fatal: `could not load ${target.url}: ${e.message.split('\n')[0]}` };
  }
  await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
  if (o.waitFor) await page.waitForSelector(o.waitFor, { state: 'visible', timeout: o.timeout * 1000 });
  for (const c of o.clicks) await page.click(c, { timeout: 15000 });
  if (o.scroll) {
    await page.evaluate((y) => window.scrollTo(0, y === 'bottom' ? document.body.scrollHeight : +y), o.scroll);
  }
  if (o.eval) await page.evaluate(o.eval);
  if (o.wait) await page.waitForTimeout(o.wait);

  fs.mkdirSync(path.dirname(out), { recursive: true });
  const shotOpts = { path: out, timeout: Math.max(o.timeout, 30) * 1000 };
  if (o.selector) await page.locator(o.selector).first().screenshot(shotOpts);
  else await page.screenshot({ ...shotOpts, fullPage: !!o.full });

  const info = {
    status: resp ? resp.status() : null, title: await page.title(), ms: Date.now() - t0, problems,
    overflow: await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth),
  };
  if (o.text) info.text = await page.evaluate(() => document.body?.innerText ?? '');
  if (o.a11y) {
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    info.a11y = await page.evaluate(async () => {
      // eslint-disable-next-line no-undef
      const r = await axe.run(document, { resultTypes: ['violations'] });
      return r.violations.map((v) => ({
        id: v.id, impact: v.impact, help: v.help, count: v.nodes.length,
        targets: v.nodes.slice(0, 3).map((n) => n.target.join(' ')),
      }));
    });
  }
  await ctx.close();
  return info;
}

async function main() {
  const argv = process.argv.slice(2);
  if (!argv.length) { process.stdout.write(HELP + '\n'); process.exit(2); }

  if (argv[0] === 'diff') {
    const { o, pos } = parseArgs(argv.slice(1));
    if (pos.length !== 2) die('usage: shot diff A.png B.png [-o DIFF.png]');
    const out = o.out || pos[1].replace(/\.png$/i, '') + '.diff.png';
    const r = diffPng(pos[0], pos[1], out, o.threshold);
    if (r.error) die(r.error, 1);
    say(`${r.pixels} pixels differ (${r.percent.toFixed(3)}%)`);
    console.log(r.out);
    process.exit(r.pixels ? 1 : 0);
  }

  const { o, pos } = parseArgs(argv);
  if (pos.length !== 1) die('one TARGET, please (shot --help)');
  const views = o.both ? [DESKTOP, MOBILE] : [...o.viewports, ...(o.mobile ? [MOBILE] : [])];
  if (!views.length) views.push(DESKTOP);
  const target = await resolveTarget(pos[0]);
  const outs = outPaths(o, pos[0], views);

  const browser = await chromium.launch({
    // SwiftShader: software WebGL2, since the pod has no GPU. Without these
    // flags Chromium blocklists it and every canvas.getContext('webgl') is null.
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist',
           '--disable-dev-shm-usage', '--hide-scrollbars', '--font-render-hinting=none'],
  });
  let bad = false;
  try {
    for (let i = 0; i < views.length; i++) {
      const r = await shoot(browser, o, target, views[i], outs[i]);
      if (r.fatal) die(r.fatal, 1);
      say(`${views[i].label}: HTTP ${r.status ?? '-'} "${r.title}" in ${(r.ms / 1000).toFixed(1)}s`);
      if (r.overflow > 1) say(`  page is ${r.overflow}px wider than the viewport (horizontal scroll)`);
      for (const p of r.problems.slice(0, 25)) say('  ' + p);
      if (r.problems.length > 25) say(`  … and ${r.problems.length - 25} more`);
      if (r.problems.length) bad = true;
      if (r.a11y) {
        if (!r.a11y.length) say('  a11y: no axe violations');
        for (const v of r.a11y) say(`  a11y ${v.impact}: ${v.id} ×${v.count} — ${v.help} [${v.targets.join(' | ')}]`);
      }
      if (r.text !== undefined) process.stderr.write(`----- text (${views[i].label}) -----\n${r.text}\n-----\n`);
      console.log(outs[i]);
      if (o.diff) {
        const d = diffPng(o.diff, outs[i], outs[i].replace(/\.png$/, '.diff.png'), o.threshold);
        if (d.error) say(`  diff: ${d.error}`);
        else { say(`  diff: ${d.pixels} pixels (${d.percent.toFixed(3)}%) → ${d.out}`); console.log(d.out); }
      }
    }
  } finally {
    await browser.close();
    target.srv?.close();
  }
  process.exit(o.strict && bad ? 1 : 0);
}

main().catch((e) => die(e.stack || String(e), 1));
