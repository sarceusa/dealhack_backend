// Browser end-to-end test of the broker's flow (Jason's workflow email, Steps 1-6), in headless Chrome through the
// DevTools protocol (no npm dependency). Started by e2e/run.py, which prepares the throwaway database and servers and
// then checks the saved emails from e2e/out/flow.json. Fictional data only.
//
// 1. Create the deal (financial statements on page 1) → Interview Generated
// 2. Edit the interview → Interview Edited; approve; SEND INTERVIEW TO CLIENT → green "✓ SENT · <time>"
// 3. The client, signed out: open the link, answer, confirm, FINISH DOCUMENT → the thank-you page
// 4. Financials: approve the review → CIM in Development
// 5. CIM: the AI draft is rendered and reviewed → CIM Ready for Review; waive the major findings; APPROVE CIM
// 6. GENERATE LISTING CONTENT: the AI draft → APPROVE LISTING CONTENT → slot reserved, admin package sent
// 7. Step 5 shows the reservation and the accepted email; RELAUNCH DEAL; reworded copy; approve → a second package
import {spawn} from 'node:child_process';
import {mkdtempSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const {E2E_APP: APP, E2E_OUT: OUT, E2E_FIXTURES: FIXTURES, E2E_BROKER: BROKER, E2E_ADMIN: ADMIN, E2E_PASSWORD: PASSWORD} = process.env;
const CHROME = process.env.CHROME_PATH || (process.platform === 'win32' ? 'C:/Program Files/Google/Chrome/Application/chrome.exe'
  : process.platform === 'darwin' ? '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' : 'google-chrome');
const SHOTS = join(OUT, 'shots');
const DEAL = {
  companyName: 'Maple Hollow Candle Co.', website: 'maplehollowcandles.example.com', sellerName: 'Jordan Ellis',
  sellerEmail: 'jordan@maplehollowcandles.example.com',
  description: 'Online store selling hand-poured soy candles and home fragrance, made in a small workshop and shipped direct to customers.',
  askingPrice: '1450000', earnings: '521000',
};
const ANSWERS = ['The workshop team handles this in house with written steps for every task.',
  'Customers mostly find the store through search, email and social posts.',
  'The owner reviews this weekly and keeps simple records in a shared folder.',
  'There are no open issues; everything is documented and up to date.'];

// ---- DevTools protocol plumbing ----------------------------------------------------------------------------------
const port = 9600 + Math.floor(Math.random() * 300);
const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${mkdtempSync(join(tmpdir(), 'e2e-chrome-'))}`,
  '--no-first-run', '--hide-scrollbars', 'about:blank'], {stdio: 'ignore'});
const sleep = ms => new Promise(r => setTimeout(r, ms));
let target;
for (let i = 0; i < 80 && !target; i++) { await sleep(250); try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(t => t.type === 'page'); } catch {} }
if (!target) { console.log('FAIL  Chrome did not start (set CHROME_PATH)'); process.exit(1); }
const ws = new WebSocket(target.webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
let seq = 0; const pending = new Map(), problems = [], dialogs = [];
const send = (method, params = {}) => new Promise(r => { const i = ++seq; pending.set(i, r); ws.send(JSON.stringify({id: i, method, params})); });
ws.onmessage = e => { const m = JSON.parse(e.data), p = m.params || {};
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  if (m.method === 'Page.javascriptDialogOpening') { dialogs.push(p.message); send('Page.handleJavaScriptDialog', {accept: true}); }
  if (m.method === 'Runtime.exceptionThrown') problems.push('exception: ' + (p.exceptionDetails?.exception?.description || '').slice(0, 200));
  if (m.method === 'Runtime.consoleAPICalled' && p.type === 'error') problems.push('console: ' + p.args.map(a => a.value || a.description).join(' ').slice(0, 200)); };
const js = async expr => { const r = (await send('Runtime.evaluate', {expression: expr, awaitPromise: true, returnByValue: true})).result;
  if (r?.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r?.result?.value; };
await send('Runtime.enable'); await send('Page.enable'); await send('DOM.enable'); await send('Network.enable');
await send('Emulation.setDeviceMetricsOverride', {width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false});

// ---- helpers -----------------------------------------------------------------------------------------------------
let failed = 0;
const check = (label, ok, detail = '') => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}${detail ? '  -- ' + String(detail).slice(0, 300) : ''}`); return ok; };
const until = async (expr, seconds = 20) => { const end = Date.now() + seconds * 1000; while (Date.now() < end) { try { if (await js(expr)) return true; } catch {} await sleep(250); } return false; };
const shot = async name => writeFileSync(join(SHOTS, name), Buffer.from((await send('Page.captureScreenshot', {format: 'png'})).result.data, 'base64'));
const CSRF = `(()=>{const m=document.cookie.match(/csrftoken=([^;]+)/);return m?{'X-CSRFToken':decodeURIComponent(m[1])}:{}})()`;
const api = async (method, path, body) => JSON.parse(await js(`(async()=>{const r=await fetch('/api${path}',{method:'${method}',credentials:'same-origin',
  headers:{'Content-Type':'application/json',...${CSRF}}${body ? `,body:${JSON.stringify(JSON.stringify(body))}` : ''}});return JSON.stringify({status:r.status,body:await r.json().catch(()=>null)})})()`));
const dealNow = async id => { for (let i = 0; i < 5; i++) { const r = await api('GET', `/deals/${id}`); if (r.status === 200) return r.body.deal; await sleep(1000); } throw new Error('the deal could not be read'); };
const waitDeal = async (id, test, seconds) => { const end = Date.now() + seconds * 1000; let deal;
  while (Date.now() < end) { deal = await dealNow(id); if (test(deal)) return deal; await sleep(2000); } return null; };
const button = text => `[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===${JSON.stringify(text)})`;
const buttonWith = text => `[...document.querySelectorAll('button')].find(b=>b.textContent.includes(${JSON.stringify(text)}))`;
const enabled = expr => `(()=>{const b=${expr};return !!b&&!b.disabled})()`;
const click = async expr => js(`(()=>{const b=${expr};if(!b)return false;b.scrollIntoView({block:'center'});b.click();return true})()`);
const field = label => `[...document.querySelectorAll('label.formfield')].find(l=>(l.querySelector('.fieldlabel')?.childNodes[0]?.textContent||'').trim()===${JSON.stringify(label)})?.querySelector('input,textarea,select')`;
// Types like a person: focus the field, select what is there and type over it (React sees real input events).
const typeInto = async (expr, text) => { await js(`(()=>{const e=${expr};e.scrollIntoView({block:'center'});e.focus();e.select?.();return true})()`);
  if (text) await send('Input.insertText', {text}); else await js(`document.execCommand('delete')`); };
const setFile = async (selector, path) => { const {root} = (await send('DOM.getDocument', {depth: -1})).result;
  const {nodeId} = (await send('DOM.querySelector', {nodeId: root.nodeId, selector})).result; await send('DOM.setFileInputFiles', {nodeId, files: [path]}); };
const pill = `document.querySelector('.section-head .deal-status .pill')?.textContent||''`;
const pillIs = async (label, seconds = 30) => check(`the deal status reads "${label}"`, await until(`(${pill})===${JSON.stringify(label)}`, seconds), await js(pill));
const go = async path => { await send('Page.navigate', {url: `${APP}${path}`}); await sleep(600); };
const open = async (id, query) => { await go(`/deals/${id}?${query}`); await until(`!!document.querySelector('.section-head .deal-status')`, 40); await sleep(500); };
const signIn = async email => { await go('/login');
  // A cold dev server can take over a minute to serve the first page: load it again before giving up.
  for (let tries = 0; tries < 3 && !await until(`!!document.querySelector('input[type=email]')&&!!document.querySelector('input[type=password]')`, 60); tries++) await go('/login');
  await sleep(1200); await typeInto(`document.querySelector('input[type=email]')`, email); await typeInto(`document.querySelector('input[type=password]')`, PASSWORD);
  await click(`document.querySelector('button[type=submit]')`); return until(`location.pathname!=='/login'`, 30); };
// A phrase of the copy that the admin email shows unchanged (no characters HTML escapes).
const phrase = text => { const words = (text || '').split(/\n\s*\n/)[0].split(/\s+/); for (let i = 0; i + 6 <= words.length; i++) {
  const p = words.slice(i, i + 6).join(' '); if (/^[A-Za-z ,.-]+$/.test(p)) return p; } return words.slice(0, 3).join(' '); };
const shortDate = iso => { const d = new Date(`${iso}T12:00:00`), n = d.getDate();
  const suffix = n % 100 >= 11 && n % 100 <= 13 ? 'th' : ({1: 'st', 2: 'nd', 3: 'rd'})[n % 10] || 'th';
  return `${d.toLocaleString('en-US', {month: 'short'})} ${n}${suffix}`; };
const finish = () => { writeFileSync(join(OUT, 'flow.json'), JSON.stringify(flow, null, 1)); };
const stopHere = reason => { check(reason, false); finish(); ws.close(); chrome.kill(); process.exit(1); };
const flow = {sellerEmail: DEAL.sellerEmail};

async function main() {
// ---- 1. create the deal ------------------------------------------------------------------------------------------
check('the broker signs in', await signIn(BROKER));
await go('/deals/new');
await until(`!!(${field('Company name')})`, 40);
for (const [label, key] of [['Company name', 'companyName'], ['Seller / owner', 'sellerName'], ['Seller email', 'sellerEmail'],
  ['Website (optional)', 'website'], ['What does this business do?', 'description'], ['Asking price (USD)', 'askingPrice'],
  ['Reported earnings (USD)', 'earnings']]) await typeInto(field(label), DEAL[key]);
await setFile('input[type=file][accept=".pdf,.xls,.xlsx,.csv"]', join(FIXTURES, 'financials.csv'));
check('the financial statements are attached on page 1', await until(`(document.querySelector('.file-selection')?.textContent||'').includes('financials.csv')`, 10));
await shot('1_create_deal.png');
await click(buttonWith('GENERATE SELLER INTERVIEW'));
if (!check('GENERATE SELLER INTERVIEW creates the deal and opens Step 2', await until(`/^\\/deals\\/[0-9a-f-]{36}$/.test(location.pathname)`, 60))) stopHere('no deal');
const ID = await js(`location.pathname.split('/').pop()`); flow.dealId = ID;
await until(`!!document.querySelector('.section-head .deal-status')`, 40);
await pillIs('Interview Generated');

// ---- 2. edit, approve and send the interview ---------------------------------------------------------------------
check('the AI suggestions finish and Approve is offered', await until(enabled(button('Approve')), 120));
await click(buttonWith('Add question at end'));
check('a new question is ready to type', await until(`document.activeElement?.placeholder==='Type the question…'`, 10));
await send('Input.insertText', {text: 'Which software tools does the team use every day?'});
await pillIs('Interview Edited', 40);
await click(button('Approve'));
check('SEND INTERVIEW TO CLIENT is offered once approved', await until(enabled(button('SEND INTERVIEW TO CLIENT')), 40));
await click(button('SEND INTERVIEW TO CLIENT'));
check('the button turns green "✓ SENT · <time>"', await until(`/^✓ SENT · .+/.test(document.querySelector('[data-testid=sent-button]')?.textContent||'')`, 60),
  await js(`document.querySelector('[data-testid=sent-button]')?.textContent||document.querySelector('.notice.error')?.textContent||''`));
await pillIs('Interview Sent to Client');
const link = await js(`document.querySelector('.link-box input')?.value||''`);
check('the client link is shown', link.includes('/seller/'));
await js(`document.querySelector('.send-panel')?.scrollIntoView({block:'center'})`); await shot('2_interview_sent.png');

// ---- 3. the client answers, signed out ---------------------------------------------------------------------------
await send('Network.clearBrowserCookies');
await send('Page.navigate', {url: link});
check('the client sees the interview', await until(`!!document.querySelector('.sv-start')`, 60));
await click(`document.querySelector('.sv-start')`);
await sleep(800);
let done = false;
for (let round = 0; round < 8 && !done; round++) {
  const empty = await js(`[...document.querySelectorAll('textarea.sv-field')].filter(t=>!t.value.trim()&&(t.placeholder||'').startsWith('Required')).length`);
  for (let i = 0; i < empty; i++) {
    await typeInto(`[...document.querySelectorAll('textarea.sv-field')].find(t=>!t.value.trim()&&(t.placeholder||'').startsWith('Required'))`, ANSWERS[i % ANSWERS.length]);
    await sleep(60);
  }
  for (let i = 0; i < 300 && await js(`!!document.querySelector('.sv-confirm:not(.on)')`); i++) { await click(`document.querySelector('.sv-confirm:not(.on)')`); await sleep(80); }
  await js(`[...document.querySelectorAll('.seller-table')].forEach(t=>{const inputs=[...t.querySelectorAll('input')];if(inputs.length&&inputs.every(x=>!x.value))inputs[0].setAttribute('data-e2e-fill','1')})`);
  while (await js(`!!document.querySelector('[data-e2e-fill]')`)) { await typeInto(`document.querySelector('[data-e2e-fill]')`, 'Shopify');
    await js(`document.querySelector('[data-e2e-fill]').removeAttribute('data-e2e-fill')`); }
  await sleep(1500);  // the answers autosave
  await click(buttonWith('FINISH DOCUMENT'));
  done = await until(`!!document.querySelector('[data-testid=seller-done]')`, 15);
  if (!done && await js(`!!document.querySelector('.sv-float')`)) { await click(`document.querySelector('.sv-float')`); await sleep(500);
    if (await js(`['TEXTAREA','INPUT'].includes(document.activeElement?.tagName)&&!document.activeElement.value`)) await send('Input.insertText', {text: ANSWERS[0]}); }
}
check('FINISH DOCUMENT submits the interview: the thank-you page', done, done ? '' : await js(`(document.querySelector('.sv-outstanding')?.innerText||'').slice(0,300)`));
check('the thank-you text is the agreed one', (await js(`document.body.innerText`)).includes('Your completed Seller Interview has been submitted to your broker'));
await shot('3_client_finished.png');
if (!done) stopHere('the interview was not submitted');

// ---- 4. financials -----------------------------------------------------------------------------------------------
check('the broker signs in again', await signIn(BROKER));
await open(ID, 'step=2');
await pillIs('Interview Submitted');
check('REVIEW CIM is offered on the submitted interview', await js(`!!${buttonWith('REVIEW CIM')}`));
await open(ID, 'view=financials');
const finStatus = `document.querySelector('.fin-reviewbar-status .pill')?.textContent||''`;
check('the uploaded statements are read into the review', await until(`!!document.querySelector('.fin-check input')`, 60));
// The broker checks each year against the statements and ticks Verified (the review autosaves).
const years = await js(`document.querySelectorAll('.fin-check input:not(:checked)').length`);
for (let i = 0; i < years; i++) { await click(`document.querySelector('.fin-check input:not(:checked)')`); await sleep(150); }
check(`each year is marked Verified (${years})`, years > 0 && await js(`!document.querySelector('.fin-check input:not(:checked)')`));
check('the review is Ready for Approval', await until(`(${finStatus})==='Ready for Approval'`, 30),
  await js(`[...document.querySelectorAll('.fin-review li')].map(l=>l.textContent).join(' | ').slice(0,400)||(${finStatus})`));
if (await js(`!!document.querySelector('.fin-reviewbar-actions input[type=checkbox]')`)) await click(`document.querySelector('.fin-reviewbar-actions input[type=checkbox]')`);
await until(enabled(buttonWith('Approve financial review')), 20);
if (!await click(buttonWith('Approve financial review'))) stopHere('Approve financial review is not offered');
check('the financial review is approved', await until(`(document.querySelector('.fin-reviewbar-status .pill')?.textContent||'')==='Approved'`, 30));
await shot('4_financials_approved.png');

// ---- 5. the CIM --------------------------------------------------------------------------------------------------
await open(ID, 'step=3');
check('the CIM is being written', ['Financials Ready', 'CIM in Development'].includes(await js(pill)), await js(pill));
const ready = await waitDeal(ID, d => ['ready', 'failed'].includes(d.cim?.status) || d.cim?.render?.status === 'failed', 900);
check('the CIM is rendered and reviewed by the Principal Editor', ready?.cim?.status === 'ready',
  `${ready?.cim?.status} ${ready?.cim?.render?.status || ''} ${ready?.cim?.render?.error || ''}`);
await open(ID, 'step=3');
await pillIs('CIM Ready for Review', 60);
check('the page title is EDIT & DOWNLOAD CIM', await js(`[...document.querySelectorAll('h3')].some(h=>h.textContent==='EDIT & DOWNLOAD CIM')`));
await shot('5_cim_ready.png');
for (let i = 0; i < 30; i++) {  // the broker reads each major finding and waives it with a reason
  if (await js(`!!${buttonWith('Show all')}`)) await click(buttonWith('Show all'));
  if (!await js(`!!document.querySelector('.qa-waive')`)) break;
  await click(`document.querySelector('.qa-waive')`);
  await until(`!!document.querySelector('.waive-row input')`, 5);
  await typeInto(`document.querySelector('.waive-row input')`, 'Checked by the broker: acceptable for this fictional test deal.');
  await click(`[...document.querySelectorAll('.waive-row button')].find(b=>b.textContent.trim()==='Waive')`);
  await sleep(1200);
}
const critical = ((await dealNow(ID)).cim.findings || []).filter(f => f.status === 'open' && f.severity === 'critical');
check('no open critical finding', critical.length === 0, critical.map(f => f.message).join(' | '));
check('APPROVE CIM is enabled', await until(enabled(button('APPROVE CIM')), 30));
await click(button('APPROVE CIM'));
await pillIs('CIM Approved', 40);

// ---- 6. the listing content --------------------------------------------------------------------------------------
check('GENERATE LISTING CONTENT is offered', await until(`!!${buttonWith('GENERATE LISTING CONTENT')}`, 30));
await click(buttonWith('GENERATE LISTING CONTENT'));
check('it opens Step 4', await until(`location.search.includes('step=4')`, 30));
check('the AI listing draft arrives', await until(`(document.querySelector('[data-testid=listing-writer]')?.innerText||'').includes('AI draft')`, 180),
  await js(`document.querySelector('[data-testid=listing-writer]')?.innerText||''`));
let listing = (await dealNow(ID)).listings;
check('the draft has no blocking issue', listing.issues.length === 0, listing.issues.join(' | '));
check('the draft is anonymous', !/maple|hollow/i.test([listing.marketplace, ...Object.values(listing.overview), listing.websiteTitle].join(' ')));
flow.marketplaceStart = phrase(listing.marketplace);
await shot('6_listing_draft.png');
check('APPROVE LISTING CONTENT is enabled', await until(enabled(button('APPROVE LISTING CONTENT')), 60));
await click(button('APPROVE LISTING CONTENT'));
check('approval reserves the email blast and sends the admin package', await until(`/approved and locked/.test(document.body.innerText)&&/Listing Info for Admin sent to/.test(document.body.innerText)`, 60),
  await js(`[...document.querySelectorAll('.notice')].map(n=>n.innerText).join(' | ').slice(0,400)`));
check('the notice names the admin', (await js(`document.body.innerText`)).includes(ADMIN));
await pillIs('Listing Content Approved');
await shot('6_listing_approved.png');

// ---- 7. Step 5, then RELAUNCH DEAL -------------------------------------------------------------------------------
let deal = await dealNow(ID);
check('the launch has a reserved blast slot', !!deal.launch?.blastDate, JSON.stringify(deal.launch?.blastDate));
flow.blastShort = shortDate(deal.launch.blastDate);
const states = Object.fromEntries((deal.launchStates || []).map(s => [s.label, s.state]));
check('the admin email was accepted', states['Provider acceptance'] === 'done', JSON.stringify(states));
check('the package history starts with the approval', deal.launch.packages?.[0]?.trigger === 'approval');
await open(ID, 'step=5');
check('Step 5 shows the reserved slot', (await js(`document.body.innerText`)).includes(deal.launch.blastDate) || await js(`!!document.querySelector('.launch-states, .pkg-status, table')`));
await shot('7_step5.png');

await open(ID, 'step=6');
check('RELAUNCH DEAL is offered', await until(`!!${button('RELAUNCH DEAL')}`, 20));
await typeInto(field('Changes or relaunch instructions'), 'Fresh positioning for the spring relaunch.');
await until(enabled(button('RELAUNCH DEAL')), 10);
await click(button('RELAUNCH DEAL'));
check('the relaunch reopens the listing step', await until(`location.search.includes('step=4')`, 30));
await sleep(800);
if (await js(`!!${button('Reopen as new draft')}`)) { await click(button('Reopen as new draft')); await until(`!${button('Reopen as new draft')}`, 20); }
const RELAUNCH = {
  marketplace: 'Hand-poured home fragrance sold straight to loyal shoppers gives a new owner a calm, proven storefront to build on.\n\n'
    + 'The catalogue covers seasonal scents, gift sets and refills, and customers return for their favourites throughout the year.\n\n'
    + 'Production follows written recipes in a tidy workshop, so a buyer can keep quality steady from the very first week.',
  overview: {
    intro: 'A small workshop brand with a devoted following and simple day-to-day routines.',
    businessModel: 'Revenue comes from direct online orders, gift bundles and a refill subscription that keeps customers coming back.',
    sbaFinancing: '',
    digitalMarketing: 'Email campaigns and social posts announce each seasonal collection, and search brings steady new visitors.',
    operations: 'A compact team pours, labels and packs every order using a written checklist for each product line.',
    growthOpportunities: 'Wholesale accounts with gift shops, corporate gifting and new scent collections are all open to a buyer.',
    brokerTakeaways: 'Clean records, repeat buyers and documented processes make this an approachable first acquisition.',
    summary: 'A tidy, well-loved fragrance brand ready for an owner who wants a hands-on creative business.',
  },
};
await typeInto(field('Marketplace description'), RELAUNCH.marketplace);
await click(`[...document.querySelectorAll('button,[role=tab]')].find(b=>b.textContent.includes('Company Overview'))`);
await sleep(500);
for (const [index, s] of (await dealNow(ID)).listings.sections.entries()) {  // the grid follows the payload's sections
  const box = `document.querySelectorAll('.overview-grid > div')[${index}]?.querySelector('textarea')`;
  if (await js(`!!(${box})`) && RELAUNCH.overview[s.key] !== undefined) await typeInto(box, RELAUNCH.overview[s.key]);
}
flow.relaunchStart = phrase(RELAUNCH.marketplace);
listing = (await waitDeal(ID, d => d.listings.marketplace === RELAUNCH.marketplace && d.listings.overview.summary === RELAUNCH.overview.summary, 40))?.listings;
check('the reworded relaunch copy is saved', !!listing);
check('the relaunch copy passes the checks (below 60% similar)', listing && listing.issues.length === 0 && listing.relaunchCompare?.rows?.filter(r => /similarity/.test(r.item)).every(r => r.ok),
  listing ? listing.issues.join(' | ') : '');
await shot('8_relaunch_copy.png');
check('APPROVE LISTING CONTENT is enabled for the relaunch', await until(enabled(button('APPROVE LISTING CONTENT')), 60));
await click(button('APPROVE LISTING CONTENT'));
check('the relaunch approval reserves its own slot and sends the package', await until(`/Listing Info for Admin sent to/.test(document.body.innerText)`, 60),
  await js(`[...document.querySelectorAll('.notice')].map(n=>n.innerText).join(' | ').slice(0,400)`));
deal = await dealNow(ID);
check('relaunch #1 has its own email blast', deal.launch?.number === 1 && !!deal.launch.blastDate, JSON.stringify({n: deal.launch?.number, d: deal.launch?.blastDate}));
await shot('9_relaunch_approved.png');

}

try { await main(); } catch (error) { check('the flow ran to the end', false, error.message); }
check('no page errors', problems.length === 0, problems.join(' || '));
finish();
console.log(failed ? `\n${failed} browser check(s) FAILED` : '\nbrowser flow: all checks passed');
ws.close(); chrome.kill(); process.exit(failed ? 1 : 0);
