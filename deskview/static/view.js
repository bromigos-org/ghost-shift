// The live view of VECTOR's desk (docs/desk.md): the desk's screen through
// noVNC (MPL-2.0, served beside this file) on an x11vnc desk, or through Kasm's
// own client on a KasmVNC desk (KasmScreen, below), and the call's chat.
import RFB from './novnc/core/rfb.js';

const $ = (id) => document.getElementById(id);
let me = null;
let rfb = null;
let wheel = false;
let lastReply = 0;
let lastMessage = 0;
const seen = new Set();

async function api(path, body) {
  const options = body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const answer = await fetch(path, { credentials: 'same-origin', cache: 'no-store', ...options });
  let data = {};
  try { data = await answer.json(); } catch (e) { /* not JSON */ }
  if (answer.status === 401 && !path.startsWith('/api/signin') && path !== '/api/grant') { showSignin(path === '/api/me' ? '' : (data.error || '')); throw new Error('signed out'); }
  return { status: answer.status, data };
}

// Why a redirect sign-in came back without one (deskview.py `web_callback`), in words.
const SIGNIN_ERRORS = { expired: 'That sign-in took too long or was started in another browser: try again.',
                        declined: 'The sign-in was not approved.', refused: 'The Bromigos account did not sign you in: try again, or use a code.',
                        not_a_member: 'That account is not an owner or member of this company.', store: 'The session store did not answer: try again.' };
const AUTO = 'deskview-auto-signin';   // this tab tried the redirect sign-in once already (never a loop)
let ways = null;
let fromApp = false;

async function signinWays() {
  if (!ways) {
    try { ways = await (await fetch('/api/signin/ways', { credentials: 'same-origin', cache: 'no-store' })).json(); } catch (e) { ways = { web: false, code: true }; }
  }
  return ways;
}

function webSignin() {
  const next = new URLSearchParams(location.search).get('next');
  location.href = '/signin/start' + (next ? '?next=' + encodeURIComponent(next) : '');
}

function showSignin(message) {
  stopFollowing();
  me = null;
  $('main').hidden = true; $('signin').hidden = false; $('signout').hidden = true; $('wheel').hidden = true; $('paste').hidden = true; $('paste-box').hidden = true;
  $('doctor').hidden = true;
  $('handback').hidden = true;
  $('typein').hidden = true; $('typein-text').value = '';
  const query = new URLSearchParams(location.search);
  const came = query.get('signin_error');
  if (came) { query.delete('signin_error'); history.replaceState(null, '', location.pathname + (query.toString() ? '?' + query : '')); }
  if (message || came || !fromApp) $('signin-error').textContent = message || SIGNIN_ERRORS[came] || (came ? 'Not signed in.' : '');
  if (rfb) { rfb.disconnect(); rfb = null; }
  showing(false);
  signinWays().then((w) => {
    $('signin-web').hidden = !w.web;
    $('signin-code').textContent = w.web ? 'Use a code instead (TV or phone)' : 'Sign in with Bromigos';
    // One click is none: a browser already signed in to Bromigos goes straight through, once per tab,
    // never after an error, a sign-out or the app's view.
    if (w.web && !message && !came && !fromApp && !sessionStorage.getItem(AUTO)) { sessionStorage.setItem(AUTO, '1'); webSignin(); }
  });
}

function hello(name) {
  const box = $('hello');
  box.textContent = name ? `Signed in as ${name}` : 'Signed in';
  box.hidden = false;
  setTimeout(() => { box.hidden = true; }, 6000);
}

// Separate links for watching and control (docs/desk.md, "Links to watch and to control"): each control screen
// asks for a ticket of this sign-in's own first (once, within a minute); the view checks an owner's sign-in with
// the store again, and a wheel grant's lasts minutes. Refused, the page watches on, read-only, without reloading.
let connecting = 0;
let pending = false;

// What the page says while it shows no picture: what is so, never a guess. "Not running" only when the view
// could not reach the desk; a desk that runs and whose screen does not come says that (docs/desk.md, "The page").
const PICTURE_SLOW = 10000;    // no picture this long: say that the screen does not answer
const PICTURE_GIVEUP = 30000;  // a connection open this long without a picture is closed and tried again
let picture = false;
let waitingSince = Date.now();
let slowTimer;

function overlay() {
  clearTimeout(slowTimer);
  $('away').hidden = picture;
  if (picture) return;
  const d = currentDesk && currentDesk.desk;
  let title = "Looking for VECTOR's desk", text = 'This page connects by itself.';
  if (d && d.state === 'away') {
    title = d.always_on ? "VECTOR's desk does not answer" : "VECTOR's desk is not running";
    text = (d.always_on ? 'It is always on and starts again by itself, usually within a few minutes.' : 'Start it from the Desk workflow.')
      + ' This page connects by itself once it is up.';
  } else if (d) {
    const left = waitingSince + PICTURE_SLOW - Date.now();
    title = left > 0 ? "Connecting to the desk's screen" : "The desk is running, but its screen does not answer";
    text = left > 0 ? 'The desk is running.' : 'This page keeps trying. "Check the desk", at the top, says which part is wrong.';
    if (left > 0) slowTimer = setTimeout(overlay, left + 1);
  }
  // Written only when it changes: a screen reader says each change once.
  if ($('away-title').textContent !== title) $('away-title').textContent = title;
  if ($('away-text').textContent !== text) $('away-text').textContent = text;
}

function showing(on) {
  if (picture && !on) waitingSince = Date.now();
  picture = on;
  overlay();
}

// The desk's screen through Kasm's own web client (docs/desk.md, "The screen on a KasmVNC desk"), for a desk
// whose screen is KasmVNC: noVNC cannot drive KasmVNC (it is not plain RFB). Kasm's client is the one the desk's
// KasmVNC serves itself (MPL-2.0), carried same-origin by this view under /kasm/, in a frame in the page's screen
// area. Its WebSocket comes back to this view's /ws, which signs in to KasmVNC as `viewer` (watching) or `pilot`
// (the wheel): no password ever reaches the browser.
//
// The roles, in the page: watching loads the client view-only, with no clipboard; the wheel loads it on the
// pilot's socket (a ticket of its own) with Kasm's clipboard on both ways, and the frame may use Chrome's
// clipboard. Taking or handing back the wheel swaps the frame, never the page.
//
// It has the part of noVNC's RFB the page uses: `viewOnly`, `focus()`, `disconnect()`, `clipboardPasteFrom()`,
// and the events `connect`, `disconnect` and `clipboard` (later, never inside a call), from what Kasm's client
// tells the page it is in (its `postMessage`s to its parent: `connection_state`, `disconnectrx`, `clipboardrx`).

// What Kasm's client reads from its address (its app/ui.js `initSetting`, the address before its stored settings).
function kasmAddress(path, viewOnly, https) {
  const flag = (on) => (on ? '1' : '0');
  const settings = new URLSearchParams({
    autoconnect: '1',
    path: String(path).replace(/^\/+/, ''),
    encrypt: flag(https),
    view_only: flag(viewOnly),
    shared: '1',
    // The page reconnects with a fresh ticket itself: the client's own retry would reuse a spent one.
    reconnect: '0',
    // The desk keeps its size: the picture is scaled to the page, the desk never resized to it.
    resize: 'scale',
    clipboard_up: flag(!viewOnly),
    clipboard_down: flag(!viewOnly),
    clipboard_seamless: flag(!viewOnly),
  });
  return '/kasm/vnc.html?' + settings.toString();
}

class KasmScreen extends EventTarget {
  constructor(target, path, { viewOnly = true } = {}) {
    super();
    this.kind = 'kasm';
    this.viewOnly = Boolean(viewOnly);
    this.open = true;
    const frame = document.createElement('iframe');
    frame.className = 'kasm';
    frame.title = "VECTOR's desk, live";
    // Chrome's clipboard inside the frame, both ways, at the wheel alone; a watcher's frame gets neither.
    if (!this.viewOnly) frame.setAttribute('allow', 'clipboard-read; clipboard-write');
    frame.src = kasmAddress(path, this.viewOnly, location.protocol === 'https:');
    this.frame = frame;
    this.heard = (event) => this.message(event);
    window.addEventListener('message', this.heard);
    target.appendChild(frame);
  }

  message(event) {
    // Only this frame's own client, from this view's own origin.
    if (!this.open || event.source !== this.frame.contentWindow || event.origin !== location.origin) return;
    const data = event.data;
    if (!data || typeof data !== 'object' || typeof data.action !== 'string') return;
    if (data.action === 'connection_state' && data.value === 'connected') this.dispatchEvent(new Event('connect'));
    else if ((data.action === 'connection_state' && data.value === 'disconnected') || data.action === 'disconnectrx') this.disconnect();
    else if (data.action === 'clipboardrx' && !this.viewOnly && typeof data.value === 'string') {
      // Desk to owner: the text is handed on, never kept here.
      this.dispatchEvent(new CustomEvent('clipboard', { detail: { text: data.value } }));
    }
  }

  // Owner to desk: the text goes on the desk's clipboard, over the pilot's socket (Kasm's `clipboardsnd`).
  clipboardPasteFrom(text) {
    if (!this.open || this.viewOnly || typeof text !== 'string' || !this.frame.contentWindow) return false;
    this.frame.contentWindow.postMessage({ action: 'clipboardsnd', value: text }, location.origin);
    return true;
  }

  focus() {
    if (!this.open) return;
    this.frame.focus();
    if (this.frame.contentWindow) this.frame.contentWindow.focus();
  }

  disconnect() {
    if (!this.open) return;
    this.open = false;
    window.removeEventListener('message', this.heard);
    this.frame.remove();   // its WebSocket ends with the frame
    setTimeout(() => this.dispatchEvent(new Event('disconnect')), 0);
  }
}

async function connect() {
  const mine = ++connecting;
  // noVNC says a screen closed later, as an event. Closing the old screen here (taking or handing back the
  // wheel) must never let its event touch the new one: each screen's events count only while it is the screen.
  if (rfb) { const old = rfb; rfb = null; old.disconnect(); showing(false); }
  // The client for the desk shown now (/api/desk `screen`): Kasm's own on a KasmVNC desk, noVNC otherwise.
  const kasm = Boolean(currentDesk && currentDesk.screen === 'kasm');
  const base = 'ws?mode=';
  let url = base + (wheel ? 'control' : 'view');
  if (wheel) {
    pending = true;
    let answer = null;
    try { answer = await api('/api/wheel/ticket', {}); } catch (e) { answer = null; }
    pending = false;
    if (mine !== connecting) return;
    if (answer && answer.status === 200 && answer.data.ticket) url += '&ticket=' + encodeURIComponent(answer.data.ticket);
    else if (answer && answer.status === 403) {   // refused; anything else (a view from before tickets) tries as before
      holdWheel(false);
      if (held) handBack('failed');   // VECTOR is not left paused for a wheel nobody can hold
      if (me && me.kind === 'wheel') me.kind = 'view';
      line('note', 'The wheel', null, (answer && answer.data.error) || 'The wheel is not yours now: you are watching.');
      url = base + 'view';
    }
  }
  if (mine !== connecting || rfb) return;
  // Watching or at the wheel, the role is the socket's (viewer or pilot) and the client's (view-only or not).
  const screen = kasm ? new KasmScreen($('screen'), url, { viewOnly: !wheel })
    : new RFB($('screen'), (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/' + url, { wsProtocols: ['binary'], shared: true });
  rfb = screen;
  screen.viewOnly = !wheel;
  if (!kasm) { screen.scaleViewport = true; screen.resizeSession = false; }
  // No password is ever asked of a person here: a screen that wants one, or refuses, is a screen that does not answer.
  const givingUp = setTimeout(() => { if (rfb === screen) screen.disconnect(); }, PICTURE_GIVEUP);
  screen.addEventListener('connect', () => { clearTimeout(givingUp); if (rfb === screen) showing(true); });
  screen.addEventListener('credentialsrequired', () => screen.disconnect());
  // Desk to owner: what is copied on the desk lands on this computer's clipboard, when the browser allows it.
  // noVNC sends this event only at the wheel (never to a view-only screen), and Kasm's client only with its
  // clipboard on, which is at the wheel alone (KasmScreen). The text is not kept or logged.
  screen.addEventListener('clipboard', (event) => {
    if (rfb !== screen || !wheel) return;
    const text = event.detail && event.detail.text;
    if (typeof text !== 'string' || !navigator.clipboard || !navigator.clipboard.writeText) return;
    navigator.clipboard.writeText(text).catch(() => { /* not allowed now (the tab not focused): nothing to do */ });
  });
  screen.addEventListener('disconnect', () => {
    clearTimeout(givingUp);
    if (rfb !== screen) return;   // a screen closed on purpose: not the desk going away
    showing(false);
    rfb = null;
    setTimeout(() => { if (!rfb && !pending && me) connect(); }, 4000);
  });
}

// Paste into the desk, while the wheel is held (docs/desk.md, "Paste at the wheel").
//
// The owner's clipboard is often a password (a password manager, for the seat's Google sign-in). So the
// text is TYPED into the desk, key by key, over the VNC socket alone: typing reaches password fields, where
// an X selection does not. It is also handed to x11vnc's selection (clipboardPasteFrom), for a desk app that
// pastes. The pasted text is never logged, never stored (no variable outlives the paste, nothing in
// sessionStorage), never shown, and never sent to this view's server API (nothing below calls the page's API
// helper or fetch): it goes only to the desk, over the screen's WebSocket.
const PASTE_LIMIT = 4096;   // characters: a password or a line, never a whole file typed key by key
const MODIFIERS = [0xffe1, 0xffe2, 0xffe3, 0xffe4, 0xffe7, 0xffe8, 0xffe9, 0xffea, 0xffeb, 0xffec];   // Shift, Control, Meta, Alt, Super (L, R)

// The keysym for one character: printable ASCII is its own keysym, a line break is Return, a tab is Tab,
// anything else is X's Unicode keysym (0x01000000 + the code point).
function keysymFor(ch) {
  const cp = ch.codePointAt(0);
  if (cp === 0x0a) return 0xff0d;
  if (cp === 0x09) return 0xff09;
  if (cp >= 0x20 && cp <= 0x7e) return cp;
  if (cp < 0x20 || cp === 0x7f) return 0;   // other control characters: not typed
  return 0x01000000 + cp;
}

function typeIntoDesk(text) {
  const screen = rfb;
  if (!screen || !wheel || typeof text !== 'string' || !text) return false;
  text = text.replace(/\r\n?/g, '\n').replace(/\n+$/, '').slice(0, PASTE_LIMIT);   // a trailing line break never submits a form by itself
  if (!text) return false;
  // Kasm's client: Ctrl+V on its screen pastes by itself (its clipboard reads Chrome's); the button puts the
  // text on the desk's clipboard, to paste there. It types no keys for the page: the "Type into the desk" box does.
  if (screen.kind === 'kasm') return screen.clipboardPasteFrom(text);
  // Ctrl or Cmd is still down on the desk from the paste's own key: let go of every modifier first, or the
  // desk reads Ctrl+each letter. (noVNC sends the real key-up later as well, which is harmless.)
  for (const keysym of MODIFIERS) screen.sendKey(keysym, null, false);
  screen.clipboardPasteFrom(text);
  for (const ch of text) {
    const keysym = keysymFor(ch);
    if (keysym) screen.sendKey(keysym, null);
  }
  return true;
}

const inScreen = (node) => { const box = $('screen'); return Boolean(node && box && (node === box || (box.contains && box.contains(node)))); };

// noVNC takes every key on the screen and cancels it, so the browser never pastes there. Ctrl+V or Cmd+V at
// the wheel is let through to the browser instead (it is not sent to the desk as a key), and its paste lands below.
window.addEventListener('keydown', (event) => {
  if (!wheel || !rfb || !inScreen(event.target)) return;
  if ((event.ctrlKey || event.metaKey) && !event.altKey && (event.code === 'KeyV' || String(event.key).toLowerCase() === 'v')) event.stopPropagation();
}, true);

document.addEventListener('paste', (event) => {
  if (!wheel || !rfb || !inScreen(event.target)) return;
  const data = event.clipboardData;
  const text = data ? data.getData('text/plain') || data.getData('text') : '';
  event.preventDefault();
  typeIntoDesk(text);
});

// The Paste button: reads the clipboard on the click (the browser asks or allows it over https), or, when it
// refuses, opens a small box to paste into by hand. The box is a password field: a shared tab never shows it.
function showPasteBox(on) {
  $('paste-box').hidden = !on;
  $('paste-text').value = '';
  if (on) $('paste-text').focus();
}

$('paste').addEventListener('click', async () => {
  if (!wheel || !rfb) return;
  let text = null;
  try { text = navigator.clipboard && navigator.clipboard.readText ? await navigator.clipboard.readText() : null; } catch (e) { text = null; }
  if (typeof text === 'string' && text) {
    const kasm = rfb.kind === 'kasm';
    if (typeIntoDesk(text) && kasm) line('note', 'Paste', null, "It is on the desk's clipboard: press Ctrl+V on the desk to paste it.");
    if (rfb) rfb.focus();
    return;
  }
  showPasteBox(true);
});

$('paste-box').addEventListener('submit', (event) => {
  event.preventDefault();
  typeIntoDesk($('paste-text').value);
  showPasteBox(false);
  if (rfb) rfb.focus();
});
$('paste-cancel').addEventListener('click', () => showPasteBox(false));

// The wheel's buttons, without a new screen (setWheel connects one).
function holdWheel(on) {
  wheel = on;
  $('wheel').classList.toggle('on', wheel);
  $('wheel').setAttribute('aria-label', wheel ? 'Hand the wheel back to VECTOR' : 'Take over');
  $('paste').hidden = !wheel;
  if (!wheel) showPasteBox(false);
  // Type into the desk: only while the wheel is held, and emptied when it is handed back.
  $('typein').hidden = !wheel;
  if (!wheel) { $('typein-text').value = ''; $('typein-said').textContent = ''; }
}

function line(kind, who, at, text) {
  const empty = $('feed').querySelector('.empty');
  if (empty) empty.remove();
  const row = document.createElement('div');
  row.className = 'msg ' + kind;
  const face = document.createElement('div');
  face.className = 'face' + (kind === 'person' ? ' person' : '');
  if (kind === 'person') { face.textContent = (who || '?').slice(0, 1).toUpperCase(); }
  else { const img = document.createElement('img'); img.src = 'vector.webp'; img.alt = ''; face.appendChild(img); }
  const body = document.createElement('div');
  const meta = document.createElement('div');
  meta.className = 'meta';
  const name = document.createElement('b');
  name.textContent = who;
  meta.appendChild(name);
  if (at) { const t = document.createElement('time'); t.dateTime = at; t.textContent = new Date(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); meta.appendChild(t); }
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.textContent = text || '';
  body.appendChild(meta); body.appendChild(bubble);
  row.appendChild(face); row.appendChild(body);
  $('feed').appendChild(row);
  $('feed').scrollTop = $('feed').scrollHeight;
}

const STATES = { ready: ['ok', 'Ready'], listening: ['ok', 'Listening'], working: ['ok', 'Working'], starting: ['', 'Starting'],
                 'wrapping up': ['', 'Wrapping up'], 'brain stopped': ['amber', 'Brain stopped'], away: ['', 'Not running'],
                 'signing in': ['amber', 'Sign the seat in'], 'signed in': ['ok', 'Seat signed in'], 'not signed in': ['red', 'Seat not signed in'] };

function setWheel(on) {
  if (wheel === on) return;
  holdWheel(on);
  connect();
}

// Take over and hand back (docs/desk.md, "Take over and hand back"): taking the wheel tells the desk a person
// has it, and VECTOR pauses (no screenshot, nothing done on the desk, no new turn, and it stops presenting in
// Meet) until "Done" or "Couldn't do it" hands it back. The desk then re-reads where things stand and VECTOR
// checks the screen before it carries on; this page re-runs the desk's checks and shows the next step.
let held = false;

async function takeOver() {
  if (held) return true;
  let answer = { status: 0, data: {} };
  try { answer = await api('/api/wheel/take', {}); } catch (e) { return false; }
  // 404 or 501: a view or desk from before taking over; the wheel still works, VECTOR is just not paused.
  if (![200, 404, 501].includes(answer.status)) {
    line('note', 'Not taken', null, answer.data.error || "The desk did not give you the wheel.");
    return false;
  }
  held = true;
  $('handback').hidden = false;
  $('handback-text').textContent = answer.status === 200
    ? "VECTOR is paused: it takes no screenshots, does nothing on the desk, and stops presenting in Meet. Hand it back when you're through."
    : "This desk is from before taking over: VECTOR is not paused while you hold the wheel.";
  setWheel(true);
  return true;
}

async function handBack(outcome) {
  const was = held;
  held = false;
  $('handback').hidden = true;
  setWheel(false);
  if (!was) return;
  // If this does not arrive, the view hands the wheel back by itself once no control screen is open.
  try { await api('/api/wheel/done', { outcome }); } catch (e) { /* signed out: the view hands it back */ }
  guide.at = 0;
  recheck();
}

// The next step, guided (docs/desk.md, "Signing the seat in"): the desk's checks (its doctor, when this
// view has one) say what is wrong, first things first, and the page shows only the next step. VECTOR's
// seat is the one a person does at the wheel: one click takes over and has the desk open Google's sign-in
// with the seat's address filled in; the owner types only the password and the 2-step code on the desk's
// screen. Nothing typed is kept here.
const guide = { report: null, at: 0, shown: '', asked: false, doneAt: 0 };
let currentDesk = null;
let guideTimer;
const STEP_ORDER = ['desk', 'view', 'wheel', 'display', 'devtools', 'profile', 'seat', 'meet'];

async function recheck() {
  guide.at = Date.now();
  try {
    const answer = await api('/api/doctor');
    guide.report = answer.status === 200 && Array.isArray(answer.data.checks) ? answer.data : null;
  } catch (e) { /* signed out or away: tried again later */ }
  updateGuide();
}

function updateGuide() {
  clearTimeout(guideTimer);
  if (!me || !currentDesk || currentDesk.desk.state === 'away') return;
  stepGuide(currentDesk.desk, currentDesk.seat);
  if (guide.shown) {
    if (guide.doneAt && !held) guideTimer = setTimeout(updateGuide, Math.max(1, guide.doneAt + 15001 - Date.now()));
    else guideTimer = setTimeout(recheck, Math.max(1, guide.at + 30000 - Date.now()));
  }
}

function seatNeeded(d) {
  if (!d || d.state === 'away') return false;
  return d.seat === 'signed_out' || d.seat === 'signing_in' || (d.mode === 'sign_in' && d.seat !== 'signed_in');
}

function nextStep(d) {
  if (seatNeeded(d)) return { id: 'seat' };
  const red = ((guide.report && guide.report.checks) || []).filter((c) => c.ok === false && STEP_ORDER.includes(c.id));
  red.sort((a, b) => STEP_ORDER.indexOf(a.id) - STEP_ORDER.indexOf(b.id));
  // The desk's seat as it says it now outweighs an older check that read it signed out.
  return red.find((c) => !(c.id === 'seat' && d.seat === 'signed_in')) || null;
}

async function openSeat() {
  guide.asked = true;
  const answer = await api('/api/seat/open', {});
  if (answer.status !== 200 && answer.status !== 429) $('seat-text').textContent = answer.data.error || 'The desk did not open Google\'s sign-in.';
}

function stepGuide(d, seat) {
  const who = seat || d.seat_email || "VECTOR's seat";
  const owner = me && me.role === 'owner' && me.kind !== 'view';
  const step = nextStep(d);
  if (step && step.id === 'seat') {
    guide.shown = 'seat'; guide.doneAt = 0;
    $('seat').hidden = false; $('seat').className = 'seatbar';
    $('seat-title').textContent = `Sign in ${who}`;
    $('seat-go').hidden = !owner || held;
    $('seat-again').hidden = !owner || !held;
    if (!owner) { $('seat-text').textContent = `An owner signs ${who} in here, at the wheel.`; return; }
    if (!held) {
      $('seat-text').textContent = `VECTOR's Google seat is not signed in. Take over: VECTOR pauses, Google's sign-in opens on the desk with ${who} filled in, and you type only the password and the 2-step code.`;
      return;
    }
    $('seat-text').textContent = `Google's sign-in is open on the desk with ${who} filled in. Type only the password and the 2-step code on the desk's screen; nothing you type is kept here. Then press Done.`;
    if (!guide.asked) openSeat();
    return;
  }
  if (step) {
    // Another part of the desk: what is wrong and its fix. Those are the desk's own; the wheel does not mend them.
    guide.shown = step.id; guide.doneAt = 0;
    $('seat').hidden = false; $('seat').className = 'seatbar red';
    $('seat-title').textContent = step.line || 'Part of the desk needs a fix';
    $('seat-text').textContent = step.fix ? 'Fix: ' + step.fix : '';
    $('seat-go').hidden = true; $('seat-again').hidden = true;
    return;
  }
  if (guide.shown === 'seat' && d.seat === 'signed_in') {
    if (!guide.doneAt) {
      guide.doneAt = Date.now();
      $('seat').className = 'seatbar ok';
      $('seat-title').textContent = `${who} is signed in`;
      $('seat-go').hidden = true; $('seat-again').hidden = true;
    }
    $('seat-text').textContent = held ? 'Press Done to hand the desk back to VECTOR: it checks the screen first, then carries on.'
      : d.mode === 'sign_in' ? 'It stays signed in from call to call. You can close this tab.'
        : 'It stays signed in from call to call. Ask VECTOR to join the call again.';
    if (!held && Date.now() - guide.doneAt > 15000) { $('seat').hidden = true; guide.shown = ''; guide.asked = false; }
    return;
  }
  if (guide.shown && guide.shown !== 'seat') { $('seat').hidden = true; guide.shown = ''; }
}

let changes = null;
let retry;
let reading = false;
let dirty = false;

function stopFollowing() {
  if (changes) changes.close();
  changes = null;
  clearTimeout(retry);
  clearTimeout(guideTimer);
  currentDesk = null;
  dirty = false;
}

function follow() {
  if (!me || changes) return;
  if (typeof EventSource === 'undefined') {
    refresh();
    retry = setTimeout(follow, 10000);
    return;
  }
  const source = new EventSource('/api/desk/events');
  changes = source;
  function unavailable() {
    if (changes !== source) return;
    source.close();
    changes = null;
    clearTimeout(retry);
    refresh();
    retry = setTimeout(follow, 5000);
  }
  retry = setTimeout(unavailable, 5000);
  source.onerror = unavailable;
  source.onmessage = () => {
    if (changes !== source) return;
    clearTimeout(retry);
    refresh();
  };
}

async function refresh() {
  if (!me) return;
  if (reading) { dirty = true; return; }
  reading = true;
  const viewer = me;
  try {
    const desk = await api('/api/desk');
    if (me !== viewer) return;
    if (desk.status !== 200 || !desk.data.desk) throw new Error('desk unavailable');
    currentDesk = desk.data;
    const d = currentDesk.desk;
    if (d.state === 'away') waitingSince = Date.now();   // its screen's time counts from when the desk is there
    overlay();
    if (d.state !== 'away' && !guide.at) recheck();
    updateGuide();
    if (d.state !== 'away' && !rfb && !pending) connect();
    if (me.kind !== 'token') return;
    $('call').textContent = d.state === 'away' ? (d.say || 'Not running')
      : d.mode === 'sign_in' ? `VECTOR's seat sign-in · ${d.business || ''}`
      : d.service && !d.in_call ? 'Between calls' : `Call ${d.date || ''} · ${d.business || ''}`;
    const [tone, words] = d.wheel && d.wheel.held && d.state !== 'away' ? ['amber', `${d.wheel.by || 'A person'} has the wheel · VECTOR paused`]
      : STATES[d.state] || (String(d.state || '').startsWith('broken') ? ['red', 'Machine trouble'] : ['', d.state || '…']);
    $('state').textContent = words;
    $('state').className = 'chip' + (tone ? ' ' + tone : '');
    $('emitter').className = 'emitter ' + (d.state === 'working' ? 'working' : (tone === 'ok' ? 'listening' : (tone ? 'trouble' : '')));
    const chat = await api(`/api/chat?reply=${lastReply}&message=${lastMessage}`);
    if (me !== viewer) return;
    if (chat.status !== 200) throw new Error('chat unavailable');
    for (const m of chat.data.messages || []) {
      lastMessage = Math.max(lastMessage, m.number || 0);
      if (seen.has('m' + m.number)) continue;
      seen.add('m' + m.number);
      line('person', m.mine ? 'You' : 'Founder', m.at, m.text);
    }
    for (const r of chat.data.replies || []) {
      lastReply = Math.max(lastReply, r.n || 0);
      if (r.who) continue; // a person's own words, already shown from the store
      line('vector', 'Vector', r.at, r.text);
    }
  } catch (error) {
    if (me === viewer && changes) {
      clearTimeout(retry);
      retry = setTimeout(refresh, 5000);
    }
  } finally {
    reading = false;
    if (dirty) { dirty = false; refresh(); }
  }
}

window.addEventListener('pagehide', stopFollowing);
window.addEventListener('pageshow', event => { if (event.persisted) follow(); });

async function start() {
  try {
    const answer = await api('/api/me');
    me = answer.data;
  } catch (e) { return; }
  const query = new URLSearchParams(location.search);
  const next = query.get('next');
  if (next && (next.startsWith('/made/') || next.startsWith('/pages'))) { location.href = next; return; }
  if (query.get('signed_in')) { history.replaceState(null, '', location.pathname); hello(me.name); }
  sessionStorage.removeItem(AUTO);
  $('signin').hidden = true; $('main').hidden = false; $('signout').hidden = me.kind !== 'token';
  $('signout').dataset.hint = me.name ? `Signed in as ${me.name}. Sign this browser out of VECTOR's desk` : "Sign this browser out of VECTOR's desk";
  // The wheel: an owner signed in here, or an owner's wheel grant from the app (asked for on its own);
  // or the desk's end-to-end check, which the view lets drive only inside a check window (docs/desk-always-on.md).
  $('wheel').hidden = !((me.role === 'owner' && me.kind !== 'view') || me.check);
  document.body.classList.toggle('app-view', me.kind !== 'token');
  holdWheel(wheel);
  // An owner's wheel grant from the app: they asked to take over.
  if (me.kind === 'wheel' && !held) takeOver();
  follow();
}

// A desk grant from the BRODEC app, in the address's fragment (never sent to a server by the browser):
// exchanged once for this view's own sign-in, then taken out of the address.
async function fromGrant() {
  const hash = new URLSearchParams(location.hash.slice(1));
  const grant = hash.get('grant'), sig = hash.get('sig');
  if (!grant || !sig) return;
  fromApp = true;
  history.replaceState(null, '', location.pathname + location.search);
  const answer = await api('/api/grant', { grant, sig });
  if (answer.status !== 200) $('signin-error').textContent = answer.data.error || 'The app\'s view did not open.';
}

// The code on the website (a TV or a phone, or when the view has no redirect sign-in): the account's page
// opens in a new tab with the code filled in, the page signs itself in, closes that tab and comes back.
let codeTimer = null;
let approval = null;

function openApproval(url) {
  try {
    approval = window.open(url, '_blank');
    if (approval) approval.opener = null;   // the account's page never reaches back into this one
  } catch (e) { approval = null; }
  return Boolean(approval);
}

$('signin-code').addEventListener('click', async () => {
  $('signin-error').textContent = '';
  clearTimeout(codeTimer);
  // A blank tab now, while the click still counts, so the browser lets it open; the address follows.
  const opened = openApproval('about:blank');
  const started = await api('/api/signin/code', {});
  if (started.status !== 200) {
    if (approval) approval.close();
    $('signin-error').textContent = started.data.error || 'The sign-in did not start.'; return;
  }
  const s = started.data;
  const target = s.verification_uri_complete || s.verification_uri;
  $('code').textContent = s.user_code;
  $('code-link').textContent = s.verification_uri;
  $('code-link').href = target;
  if (opened && approval && !approval.closed) approval.location.href = target;
  $('code-open').hidden = Boolean(opened);
  $('code-open').onclick = () => { if (openApproval(target)) $('code-open').hidden = true; };
  $('code-wait').textContent = opened ? 'Approve it in the tab that just opened: this page signs itself in and closes that tab.'
    : 'Open the account page (or type the code there on another device): this page signs itself in.';
  $('code-box').hidden = false; $('signin-code').hidden = true; $('signin-web').hidden = true;
  const step = async () => {
    const polled = await api('/api/signin/code/poll', { flow: s.flow });
    if (polled.status === 200) {
      if (approval && !approval.closed) approval.close();
      approval = null;
      window.focus();
      $('code-box').hidden = true; $('signin-code').hidden = false;
      const next = new URLSearchParams(location.search).get('next');
      if (next && (next.startsWith('/made/') || next.startsWith('/pages'))) { location.href = next; return; }
      await start();
      hello(polled.data.name);
      return;
    }
    if (polled.status === 202) { codeTimer = setTimeout(step, (s.interval + (polled.data.slow ? 5 : 0)) * 1000); return; }
    $('code-box').hidden = true; $('signin-code').hidden = false;
    if (ways && ways.web) $('signin-web').hidden = false;
    $('signin-error').textContent = polled.data.error || 'Not signed in.';
  };
  codeTimer = setTimeout(step, s.interval * 1000);
});

$('signin-web').addEventListener('click', () => { sessionStorage.setItem(AUTO, '1'); webSignin(); });
$('signout').addEventListener('click', async () => {
  await api('/api/signout', {});
  me = null;
  sessionStorage.setItem(AUTO, '1');   // signed out on purpose: not straight back in
  showSignin('');
});
$('wheel').addEventListener('click', () => { if (held || wheel) handBack('done'); else takeOver(); });
$('handback-done').addEventListener('click', () => handBack('done'));
$('handback-failed').addEventListener('click', () => handBack('failed'));
$('seat-go').addEventListener('click', async () => { if (await takeOver()) openSeat(); });
$('seat-again').addEventListener('click', async () => { if (await takeOver()) openSeat(); });
// The desk doctor (docs/desk.md, "The desk doctor"): every part of the desk, one green or red line each, a red
// line's fix under it. Read again every 20 s while it is open; the test join of Meet is an owner's ask.
let doctorTimer = null;

function doctorLines(report) {
  const list = $('doctor-lines');
  list.textContent = '';
  for (const c of report.checks || []) {
    const row = document.createElement('li');
    row.className = c.ok === true ? 'ok' : c.ok === false ? 'red' : '';
    const words = document.createElement('span');
    words.textContent = c.line || '';
    row.appendChild(words);
    if (c.ok === false && c.fix) {
      const fix = document.createElement('span');
      fix.className = 'fix';
      fix.textContent = 'Fix: ' + c.fix;
      row.appendChild(fix);
    }
    list.appendChild(row);
  }
  const red = (report.checks || []).filter((c) => c.ok === false).length;
  $('doctor-title').textContent = red ? `${red} part${red === 1 ? '' : 's'} of the desk need${red === 1 ? 's' : ''} a fix` : 'Every part of the desk is working';
}

async function runDoctor(meet) {
  clearTimeout(doctorTimer);
  if ($('doctor').hidden) return;
  $('doctor-title').textContent = meet ? 'Test-joining Meet, listen-only…' : 'Checking the desk…';
  try {
    const answer = await api('/api/doctor' + (meet ? '?meet=test' : ''));
    if (answer.status === 200) doctorLines(answer.data);
    else $('doctor-title').textContent = answer.data.error || 'The checks did not run.';
  } catch (e) { return; }
  doctorTimer = setTimeout(() => runDoctor(false), 20000);
}

$('doctor-open').addEventListener('click', () => {
  $('doctor').hidden = !$('doctor').hidden;
  $('doctor-meet').hidden = !(me && me.role === 'owner');
  if (!$('doctor').hidden) runDoctor(false); else clearTimeout(doctorTimer);
});
$('doctor-again').addEventListener('click', () => runDoctor(false));
$('doctor-meet').addEventListener('click', () => runDoctor(true));
$('doctor-close').addEventListener('click', () => { $('doctor').hidden = true; clearTimeout(doctorTimer); });
// Type into the desk (docs/desk.md, "Type into the desk"): a password or a 2-step code, pasted or typed here (a
// password manager fills this box like any field), goes over this signed-in page's own channel to the desk, which
// types it into the field that has the focus in its Chrome. The box is emptied before it is sent; the text is
// never kept, logged or shown, here or on the desk, and VECTOR never sees it. Ctrl+V on the desk's screen still
// pastes there; this box is for what a paste cannot reach.
async function typeIn(enter) {
  const box = $('typein-text');
  const text = box.value;
  box.value = '';
  if (!text || !wheel) return;
  $('typein-said').textContent = 'Typing…';
  let answer;
  try { answer = await api('/api/type', { text, enter }); } catch (e) { return; }
  $('typein-said').textContent = answer.status === 200
    ? (enter && answer.data.enter !== false ? 'Typed into the desk, and Enter pressed.' : 'Typed into the desk.')
    : (answer.data.error || 'Not typed.');
  setTimeout(() => { if ($('typein-said').textContent !== 'Typing…') $('typein-said').textContent = ''; }, 6000);
}

$('typein-go').addEventListener('click', () => typeIn(false));
$('typein-text').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); typeIn(true); }
});
$('share').addEventListener('click', () => {
  line('note', 'How to share', null, 'In Meet: Present now, then A tab, then this tab. Everyone in the call then sees VECTOR\'s desk live.');
});
$('chat-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = $('chat').value.trim();
  if (!text) return;
  const answer = await api('/api/chat', { text });
  if (answer.status === 200) { $('chat').value = ''; refresh(); }
  else line('note', 'Not sent', null, answer.data.error || 'The message did not go.');
});
$('chat').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); $('chat-form').requestSubmit(); }
});

fromGrant().then(start);
