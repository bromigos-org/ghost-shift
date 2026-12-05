// The live view of VECTOR's desk (docs/desk.md): the desk's screen through
// noVNC (MPL-2.0, served beside this file), and the call's chat.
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

function showSignin(message) {
  $('main').hidden = true; $('signin').hidden = false; $('signout').hidden = true; $('wheel').hidden = true;
  $('signin-error').textContent = message || '';
  if (rfb) { rfb.disconnect(); rfb = null; }
}

function connect() {
  if (rfb) { rfb.disconnect(); rfb = null; }
  const url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws?mode=' + (wheel ? 'control' : 'view');
  rfb = new RFB($('screen'), url, { wsProtocols: ['binary'], shared: true });
  rfb.viewOnly = !wheel;
  rfb.scaleViewport = true;
  rfb.resizeSession = false;
  rfb.addEventListener('connect', () => { $('away').hidden = true; });
  rfb.addEventListener('disconnect', () => { $('away').hidden = false; rfb = null; setTimeout(() => { if (!rfb && me) connect(); }, 4000); });
}

function line(kind, who, at, text) {
  const empty = $('feed').querySelector('.empty');
  if (empty) empty.remove();
  const row = document.createElement('div');
  row.className = 'msg ' + kind;
  const face = document.createElement('div');
  face.className = 'face' + (kind === 'person' ? ' person' : '');
  if (kind === 'person') { face.textContent = (who || '?').slice(0, 1).toUpperCase(); }
  else { const img = document.createElement('img'); img.src = 'vector.svg'; img.alt = ''; face.appendChild(img); }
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
                 'wrapping up': ['', 'Wrapping up'], 'brain stopped': ['amber', 'Brain stopped'], away: ['', 'Not running'] };

async function poll() {
  try {
    const desk = await api('/api/desk');
    if (me && me.kind !== 'token') { /* the app's view: the screen and the desk's state only */
      const d0 = desk.data.desk || {};
      if (d0.state !== 'away' && !rfb) connect();
      setTimeout(poll, 2500);
      return;
    }
    const d = desk.data.desk || {};
    $('call').textContent = d.state === 'away' ? (d.say || 'Not running') : `Call ${d.date || ''} · ${d.business || ''}`;
    const [tone, words] = STATES[d.state] || (String(d.state || '').startsWith('broken') ? ['red', 'Machine trouble'] : ['', d.state || '…']);
    $('state').textContent = words;
    $('state').className = 'chip' + (tone ? ' ' + tone : '');
    $('emitter').className = 'emitter ' + (d.state === 'working' ? 'working' : (tone === 'ok' ? 'listening' : (tone ? 'trouble' : '')));
    if (d.state !== 'away' && !rfb) connect();
    const chat = await api(`/api/chat?reply=${lastReply}&message=${lastMessage}`);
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
  } catch (e) { /* signed out, or the view is away: tried again below */ }
  setTimeout(poll, 2500);
}

async function start() {
  try {
    const answer = await api('/api/me');
    me = answer.data;
  } catch (e) { return; }
  const next = new URLSearchParams(location.search).get('next');
  if (next && next.startsWith('/made/')) { location.href = next; return; }
  $('signin').hidden = true; $('main').hidden = false; $('signout').hidden = me.kind !== 'token';
  // The wheel: an owner signed in here, or an owner's wheel grant from the app (asked for on its own).
  $('wheel').hidden = me.role !== 'owner' || me.kind === 'view';
  document.body.classList.toggle('app-view', me.kind !== 'token');
  if (me.kind === 'wheel' && !wheel) { wheel = true; $('wheel').classList.add('on'); }
  poll();
}

// A desk grant from the BRODEC app, in the address's fragment (never sent to a server by the browser):
// exchanged once for this view's own sign-in, then taken out of the address.
async function fromGrant() {
  const hash = new URLSearchParams(location.hash.slice(1));
  const grant = hash.get('grant'), sig = hash.get('sig');
  if (!grant || !sig) return;
  history.replaceState(null, '', location.pathname + location.search);
  const answer = await api('/api/grant', { grant, sig });
  if (answer.status !== 200) $('signin-error').textContent = answer.data.error || 'The app\'s view did not open.';
}

let codeTimer = null;
$('signin-code').addEventListener('click', async () => {
  $('signin-error').textContent = '';
  const started = await api('/api/signin/code', {});
  if (started.status !== 200) { $('signin-error').textContent = started.data.error || 'The sign-in did not start.'; return; }
  const s = started.data;
  $('code').textContent = s.user_code;
  $('code-link').textContent = s.verification_uri;
  $('code-link').href = s.verification_uri_complete || s.verification_uri;
  $('code-box').hidden = false; $('signin-code').hidden = true;
  const step = async () => {
    const polled = await api('/api/signin/code/poll', { flow: s.flow });
    if (polled.status === 200) {
      $('code-box').hidden = true; $('signin-code').hidden = false;
      const next = new URLSearchParams(location.search).get('next');
      if (next && next.startsWith('/made/')) { location.href = next; return; }
      start(); return;
    }
    if (polled.status === 202) { codeTimer = setTimeout(step, (s.interval + (polled.data.slow ? 5 : 0)) * 1000); return; }
    $('code-box').hidden = true; $('signin-code').hidden = false;
    $('signin-error').textContent = polled.data.error || 'Not signed in.';
  };
  codeTimer = setTimeout(step, s.interval * 1000);
});

$('signout').addEventListener('click', async () => { await api('/api/signout', {}); me = null; showSignin(''); });
$('wheel').addEventListener('click', () => {
  wheel = !wheel;
  $('wheel').classList.toggle('on', wheel);
  $('wheel').setAttribute('aria-label', wheel ? 'Hand the wheel back' : 'Take the wheel');
  connect();
});
$('share').addEventListener('click', () => {
  line('note', 'How to share', null, 'In Meet: Present now, then A tab, then this tab. Everyone in the call then sees VECTOR\'s desk live.');
});
$('chat-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = $('chat').value.trim();
  if (!text) return;
  const answer = await api('/api/chat', { text });
  if (answer.status === 200) $('chat').value = ''; else line('note', 'Not sent', null, answer.data.error || 'The message did not go.');
});
$('chat').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); $('chat-form').requestSubmit(); }
});

fromGrant().then(start);
