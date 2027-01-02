// PlayStation Plus monthly games (Essential tier) → "Add to Library".
//
// Not an upstream script: vogler/free-games-claimer has no PlayStation
// support (discussion #107). The chart mounts this file at /fgc/ps-plus.js so
// it can share upstream's helpers, profile and config, and it follows gog.js
// in shape: same log lines, same data/<store>.json and screenshots. Unlike
// the others it never logs in itself (see ensureSignedIn): signed out is a
// failure whose push says to run login-browser.sh psn.
//
// Flow:
//   1. www.playstation.com/en-us/ps-plus/whats-new/: the "monthly games" block
//      lists this month's games, each a link to its game page.
//   2. Each game page embeds the PS Store's own buy box (data-qa mfeCtaMain).
//      For a member it offers "Included with PlayStation Plus" and the button
//      reads "Add to Library"; once claimed it reads something else (Download,
//      In Library, ...). A non-member sees "Subscribe".
//
// The game pages, not store.playstation.com: the store answers a scripted
// browser with Akamai's "Access Denied" more readily, and the game page's
// buy box is already the exact edition PlayStation is giving away.

import { chromium } from 'patchright';
import chalk from 'chalk';
import { resolve, jsonDb, datetime, filenamify, notify, html_game_list, handleSIGINT } from './src/util.js';
import { cfg } from './src/config.js';

const screenshot = (...a) => resolve(cfg.dir.screenshots, 'ps-plus', ...a);

const URL_MONTHLY = 'https://www.playstation.com/en-us/ps-plus/whats-new/';
const MONTHLY_BLOCK = '.cmp-experiencefragment--wn-latest-monthly-games';
const CTA = '[data-qa="mfeCtaMain#cta#action"]';
const SIGN_IN = '[data-qa="web-toolbar#profile-container#signin-button"]';
const PROFILE = '[data-qa="web-toolbar#profile-container"]';
// Button text once the game is yours. "Add to Library" is the only claimable
// state; "Subscribe" means the account has no PS Plus.
const OWNED = /in library|purchased|download|installed|^play\b|^open\b/i;
const CLAIMABLE = /add to library/i;

console.log(datetime(), 'started checking ps-plus');

const db = await jsonDb('ps-plus.json', {});

const context = await chromium.launchPersistentContext(cfg.dir.browser, {
  headless: cfg.headless,
  viewport: { width: cfg.width, height: cfg.height },
  locale: 'en-US',
  recordVideo: cfg.record ? { dir: 'data/record/', size: { width: cfg.width, height: cfg.height } } : undefined,
  recordHar: cfg.record ? { path: `data/record/ps-plus-${filenamify(datetime())}.har` } : undefined,
  handleSIGINT: false,
  args: ['--hide-crash-restore-bubble'],
});

handleSIGINT(context);

if (!cfg.debug) context.setDefaultTimeout(cfg.timeout);

const page = context.pages().length ? context.pages()[0] : await context.newPage();
await page.setViewportSize({ width: cfg.width, height: cfg.height });

const notify_games = [];
let user;

const text = async (loc) => ((await loc.first().textContent().catch(_ => '')) || '').replace(/\s+/g, ' ').trim();

// The toolbar and the buy box hydrate separately and after
// domcontentloaded. Poll until one of them has decided: the "Sign In" button
// shows (signed out), or the profile container is there without it and the
// buy box has a label (signed in).
async function signInState(timeoutMs = 45000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await page.locator(SIGN_IN).first().isVisible().catch(_ => false)) return 'out';
    if (await page.locator(PROFILE).count() && !await page.locator(SIGN_IN).count() && await text(page.locator(CTA))) return 'in';
    await page.waitForTimeout(500);
  }
  return 'unknown';
}

// The buy box, read from the DOM in one go. (patchright's selector engine
// mishandles :has() with :text-matches(), so no locator tricks here.) Each
// offer is a mfeCtaMain#offerN label with its own radio, price and
// "Included with PlayStation Plus" / "Offer ends ..." lines.
async function buyBox() {
  return await page.evaluate(() => {
    const clean = e => (e?.textContent || '').replace(/\s+/g, ' ').trim();
    const offers = [...document.querySelectorAll('[data-qa^="mfeCtaMain#offer"]')]
      .filter(e => /^mfeCtaMain#offer\d+$/.test(e.dataset.qa))
      .map(e => ({
        qa: e.dataset.qa,
        info: clean(e.querySelector('[data-qa$="#discountInfo"]')),
        ends: clean(e.querySelector('[data-qa$="#discountDescriptor"]')),
        checked: e.querySelector('input[type="radio"]')?.checked ?? null,
      }));
    return { cta: clean(document.querySelector('[data-qa="mfeCtaMain#cta#action"]')), offers };
  });
}

// Best effort: the Online ID, to key the claim record the way the other
// stores key theirs by account. Falls back to "psn".
async function onlineId() {
  const p = page.locator(PROFILE).first();
  for (const get of [
    () => p.locator('[data-qa*="onlineId"], [data-qa*="online-id"]').first().textContent({ timeout: 2000 }),
    () => p.locator('img[alt]').first().getAttribute('alt', { timeout: 2000 }),
    () => p.locator('button[aria-label]').first().getAttribute('aria-label', { timeout: 2000 }),
  ]) {
    const v = (await get().catch(_ => '') || '').trim();
    if (v && !/sign in|profile|avatar|menu|^account$/i.test(v)) return v;
  }
  return 'psn';
}

async function ensureSignedIn() {
  let state = await signInState();
  if (state == 'unknown') throw new Error('could not tell whether PSN is signed in (toolbar and buy box never rendered; Akamai block?)');
  if (state == 'in') return;
  // No in-browser login here: Sony's sign-in page crashes this Chromium
  // (136) with SIGSEGV, so clicking Sign In only ever shows "Aw, Snap!".
  // login-browser.sh psn signs in with a current Chrome for Testing and copies
  // the cookies into this profile. Fail with that instruction (the job's
  // failure push carries it) instead of waiting on a login that cannot work.
  throw new Error('PSN is signed out. Sign in with: games/free-games-claimer/login-browser.sh psn (Sony\'s sign-in crashes this Chromium)');
}

// The game links of the monthly block: the block itself is only a heading,
// the cards are in the fragments that follow it, up to the next heading
// (Game Trials, Classics, ...). Hogwarts-style Game Catalog promos sit before
// it, so walking forward never picks them up.
async function monthlyGames() {
  await page.goto(URL_MONTHLY, { waitUntil: 'domcontentloaded' });
  await page.locator(MONTHLY_BLOCK).first().waitFor({ state: 'attached' });
  await page.locator('a[href*="/games/"]').first().waitFor({ state: 'attached' });
  return await page.evaluate(sel => {
    const block = document.querySelector(sel);
    const games = [];
    const add = root => {
      for (const a of root.querySelectorAll('a[href*="/games/"]')) {
        const href = a.href.split('?')[0];
        if (!/\/games\/[^/]+\/?$/.test(href) || games.some(g => g.url == href)) continue;
        const card = a.closest('.box') || a.parentElement;
        const title = card?.querySelector('h2, h3, h4, .txt-style-medium-title, [class*="title"]')?.textContent.replace(/\s+/g, ' ').trim();
        games.push({ url: href, title: title || href.replace(/\/$/, '').split('/').pop() });
      }
    };
    add(block);
    let frag = block.closest('.experiencefragment') || block;
    for (let n = frag.nextElementSibling; n; n = n.nextElementSibling) {
      const before = games.length;
      add(n);
      // Stop at the first fragment after the cards that adds nothing (an
      // empty spacer, then the Game Trials heading): the trials and classics
      // below are game links too, and are not claimable.
      if (games.length > before) continue;
      if (games.length) break;
    }
    return games;
  }, MONTHLY_BLOCK);
}

let failed = 0;

try {
  const games = await monthlyGames();
  if (!games.length) throw new Error(`no games found under ${MONTHLY_BLOCK} on ${URL_MONTHLY} (layout changed?)`);
  console.log(`Monthly games: ${games.map(g => g.title).join(', ')}`);

  for (const { url, title: listed } of games) {
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    if (!user) {
      await ensureSignedIn();
      user = await onlineId();
      console.log(`Signed in as ${user}`);
      db.data[user] ||= {};
    }
    await page.locator(CTA).first().waitFor({ state: 'attached' });
    // The buy box renders the signed-out state first ("Subscribe", "Included
    // with PlayStation Plus") and only then the member's ("Add to Library",
    // "... with your PlayStation Plus subscription"). Wait for it to settle:
    // up to 20s for a label other than empty or Subscribe.
    for (let i = 0; i < 40; i++) {
      const t = await text(page.locator(CTA));
      if (t && !/^subscribe$/i.test(t)) break;
      await page.waitForTimeout(500);
    }

    // The card's title from the what's-new page. Not the game page's first
    // h1: some pages carry a hidden "Access Denied" h1 from an embed.
    const title = listed;
    let box = await buyBox();
    // Signed out: "Included with PlayStation Plus". Member: "Included with
    // your PlayStation Plus subscription".
    const plus = box.offers.find(o => /^included with (your )?playstation plus( subscription)?$/i.test(o.info));
    console.log(`Current monthly game: ${chalk.blue(title)}${plus?.ends ? ` (${plus.ends})` : ''} - ${url}`);
    db.data[user][title] ||= { title, time: datetime(), url };

    let cta = box.cta;
    let status;
    if (OWNED.test(cta)) {
      status = 'existed';
      console.log(`  Already in library ("${cta}")! Nothing to claim.`);
    } else {
      // Pick the PS Plus offer when the buy box lists several (PS Plus vs a
      // sale price). The button label follows the selected offer.
      if (plus && plus.checked === false) {
        await page.locator(`[data-qa="${plus.qa}#offerSelector"]`).first().click();
        await page.waitForTimeout(1000);
        cta = (await buyBox()).cta;
      }
      if (CLAIMABLE.test(cta)) {
        if (cfg.dryrun) {
          status = 'dryrun';
          console.log(`  Would click "${cta}" (DRYRUN).`);
        } else {
          await page.locator(CTA).first().click();
          // The button flips once the entitlement is granted. Give it time,
          // and accept a confirmation dialog if one appears.
          let after = cta;
          for (let i = 0; i < 60; i++) {
            await page.waitForTimeout(500);
            const confirm = page.locator('[role="dialog"] button:text-matches("^(add to library|confirm|ok|continue)$", "i")').first();
            if (await confirm.isVisible().catch(_ => false)) await confirm.click().catch(_ => { });
            after = await text(page.locator(CTA));
            if (OWNED.test(after)) break;
          }
          if (OWNED.test(after)) {
            status = 'claimed';
            console.log(`  Claimed successfully! ("${after}")`);
          } else {
            status = 'failed';
            failed++;
            console.error(`  Claim did not take: button still reads "${after}".`);
          }
        }
      } else if (!plus) {
        // Not part of the Essential offer on this page (e.g. a Game Catalog
        // or upsell link that slipped into the list). Skip, don't fail.
        status = 'no PS Plus offer';
        console.log(`  No "Included with PlayStation Plus" offer here (button: "${cta}"). Skipping.`);
      } else {
        status = `unexpected button: ${cta}`;
        failed++;
        console.error(`  Unexpected button "${cta}"${/subscribe/i.test(cta) ? ' (PS Plus lapsed?)' : ''}.`);
      }
    }
    await page.screenshot({ path: screenshot(`${filenamify(title)}.png`) }).catch(_ => { });
    db.data[user][title].status = status == 'existed' ? (db.data[user][title].status || status) : status;
    notify_games.push({ title, url, status });
  }
  if (failed) process.exitCode = 1;
} catch (error) {
  process.exitCode ||= 1;
  console.error('--- Exception:');
  console.error(error);
  await page.screenshot({ path: screenshot(`error-${filenamify(datetime())}.png`) }).catch(_ => { });
  if (error.message && process.exitCode != 130) notify(`ps-plus failed: ${error.message.split('\n')[0]}`);
} finally {
  await db.write();
  if (notify_games.filter(g => g.status != 'existed').length) {
    notify(`ps-plus (${user}):<br>${html_game_list(notify_games)}`);
  }
}
if (page.video()) console.log('Recorded video:', await page.video().path());
await context.close();
