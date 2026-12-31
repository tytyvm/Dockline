// Dockline sales site: the try-it demo, the missed-call sliders and the contact form.
// The demo asks the server for real AI replies. If the server is missing or over its
// limit, it answers with the simple scripted matcher below, and says so on the page.
{
const $ = id => document.getElementById(id);
const PRICE = 297;

const SAMPLES = [
  {kind: 'Home services', name: 'Harbor Plumbing',
   facts: 'Drain clearing: $180 flat, usually under an hour\nService call: $89, credited toward the repair\nWater heater replacement: from $1,450 installed\nEmergency visits: evenings and weekends, $150 extra\nService area: Jupiter to West Palm Beach\nHours: Monday to Friday 8 to 5\nBooking link: https://book.example.com/harbor',
   ask: ['How much to clear a drain?', 'Do you come out on weekends?', 'Can you fix my AC too?', 'Can I talk to a person?']},
  {kind: 'Fishing charter', name: 'Reel Time Charters',
   facts: 'Half day trip: $700, 4 hours, up to 4 people\nFull day trip: $1,200, 8 hours offshore, up to 4 people\nExtra people: $75 each, 6 total at most\nWhat is included: licenses, bait, tackle, ice and fish cleaning\nKids: welcome at any age, life jackets provided\nWhat to bring: food, drinks and sunscreen, no glass\nCancellation: full refund 72 hours or more ahead\nBooking link: https://book.example.com/reeltime',
   ask: ['How much is a half day?', 'Can I bring my kids?', 'What if I have to cancel?', "What's biting today?"]},
  {kind: 'Real estate', name: 'Palm Coast Homes',
   facts: 'Showings: seven days a week, 9 to 6, usually with a day of notice\nListing fee: agreed in person, depends on the home\nAreas: Jupiter, Tequesta and Palm Beach Gardens\nHome value estimate: free, takes about two days\nOpen houses: Sundays 1 to 3\nBooking link: https://book.example.com/palmcoast',
   ask: ['Can I see a house tomorrow?', 'What is my home worth?', 'Which areas do you cover?', 'Are you a robot?']},
  {kind: 'Your business', name: '', own: true,
   facts: 'Most popular service: $120, about an hour\nHours: Monday to Saturday 9 to 6\nLocation: write your address or area\nCancellation: free up to 24 hours ahead\nBooking link: https://book.example.com/you',
   ask: ['How much is it?', 'When are you open?', 'What if I need to cancel?', 'Can I book Saturday?']},
];

let biz, msgs, paused, live = false, turn = 0;

/* ---------- scripted replies ---------- */
const HINTS = {
  price: ['how much', 'price', 'cost', 'charge', 'rate', '$', 'fee'], cancel: ['cancel', 'refund', 'reschedule'],
  hours: ['open', 'close', 'hours', 'when are'], kid: ['kid', 'child', 'son', 'daughter', 'family'],
  area: ['area', 'cover', 'where', 'located', 'location', 'come to', 'address'], emergency: ['weekend', 'tonight', 'urgent', 'emergency', 'evening'],
  included: ['include', 'provide', 'gear', 'licen'], bring: ['bring', 'pack', 'wear', 'food'],
  value: ['worth', 'value', 'apprais'], showing: ['see a', 'tour', 'showing', 'visit the'],
};
const words = s => s.toLowerCase().replace(/[^a-z0-9$ ]/g, ' ').split(/\s+/).filter(w => w.length > 2 && !/^(the|and|you|your|for|can|how|much|what|are|have|with|does|need|from|usually|about)$/.test(w)).map(w => w.replace(/s$/, ''));
const link = lines => (lines.find(l => /https?:\/\//.test(l)) || '').match(/https?:\/\/\S+/)?.[0];

function scripted(text) {
  const t = text.toLowerCase(), lines = biz.facts.split('\n').map(l => l.trim()).filter(Boolean), url = link(lines);
  if (/\b(robot|bot|ai|real person|automated)\b/.test(t)) return "Yes, I'm the automated assistant. A person is available too if you'd rather. What can I help with?";
  if (/\b(human|person|manager|complain|complaint|angry|owner|call me)\b/.test(t)) return "Of course. I'll have the owner call you back shortly.";
  let best, top = 0;
  for (const l of lines) {
    if (/https?:\/\//.test(l)) continue;
    const [label, ...rest] = l.split(':'), value = rest.join(':').trim(), L = label.toLowerCase();
    let n = 0;
    for (const w of words(t)) n += words(label).includes(w) ? 3 : words(value).includes(w) ? 1 : 0;
    for (const k in HINTS) if (HINTS[k].some(h => t.includes(h)) && (L.includes(k) || HINTS[k].some(h => L.includes(h)))) n += 4;
    if (n && /how much|price|cost/.test(t) && value.includes('$')) n += 1;
    if (n > top) { top = n; best = value ? `${label}: ${value}.` : l; }
  }
  if (!best && /how much|price|cost/.test(t) && biz.own) { const l = lines.find(x => x.includes('$')); if (l) best = l + '.'; }
  if (best) return best + (url ? ' Want me to send the booking link?' : ' Anything else I can help with?');
  if (/\b(book|yes|yeah|sure|ok|okay|please|schedule|appointment|today|tomorrow|saturday|sunday|monday|friday|link)\b/.test(t) && url && !/biting/.test(t)) return `You can pick a time here: ${url} The link confirms what's open.`;
  if (/^(hi|hey|hello|yo)\b/.test(t)) return 'Hey! What can I help you with today?';
  if (/thank/.test(t)) return "You're welcome! Text back any time.";
  return "I don't want to guess on that one, so I'll have the owner follow up with you. Anything else I can help with?";
}

/* ---------- conversation ---------- */
function bubble(role, text) {
  const d = document.createElement('div');
  d.className = 'm ' + role; d.textContent = text;
  $('log').append(d); $('log').scrollTop = $('log').scrollHeight;
  return d;
}
function say(role, body) {
  msgs.push({role, body}); bubble(role, body);
  $('snip').textContent = {customer: 'Customer: ', assistant: 'Dockline: ', owner: 'You: '}[role] + body;
}
function setPaused(p) {
  paused = p; $('back').hidden = !p;
  $('state').textContent = p ? 'You have this thread. Dockline is quiet until you hand it back.'
    : 'Reply yourself at any point. Dockline goes quiet on that thread until you hand it back.';
}
function setMode() {
  $('mode').textContent = live ? 'Live AI replies. Nothing you type reaches a real customer.'
    : 'Scripted preview, so answers are simpler than the real assistant.';
}
async function post(url, data) {
  const r = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
  if (!r.ok) throw r;
  return r.json();
}
async function answer() {
  const mine = ++turn, wait = bubble('assistant dots', '');
  for (let i = 0; i < 3; i++) wait.append(document.createElement('i'));
  $('log').scrollTop = $('log').scrollHeight;
  const last = msgs.at(-1).body;
  let reply;
  if (live) {
    try {
      reply = (await post('/demo/chat', {business: biz.name, facts: biz.facts, messages: msgs.slice(-20)})).reply;
    } catch (e) { live = false; }
  } else await new Promise(r => setTimeout(r, 700));
  wait.remove();
  if (mine !== turn || paused) return;   // restarted, asked again, or the owner jumped in
  say('assistant', (reply || scripted(last)).slice(0, 600));
  setMode();
}
function start(b) {
  turn++; biz = b; msgs = [];
  $('log').textContent = ''; $('who').textContent = b.name;
  setPaused(false);
  bubble('system', 'You called. No answer.');
  say('assistant', `Hey, this is the booking assistant for ${b.name}. Sorry we missed your call! Are you looking to book, or do you have a question I can help with? (Reply STOP to opt out.)`);
  $('chips').replaceChildren(...b.ask.map(a => {
    const c = document.createElement('button');
    c.type = 'button'; c.textContent = a; c.onclick = () => ask(a);
    return c;
  }));
}
function ask(text) {
  if (!(text = text.trim())) return;
  say('customer', text);
  if (/^(stop|unsubscribe|cancel|quit|end)$/i.test(text)) {
    turn++; paused = true; bubble('system', 'Opted out. Dockline will not text this customer again. Restart the demo to keep going.');
  } else if (!paused) answer();
}
function pick(s) {
  [...$('kinds').children].forEach((k, i) => k.setAttribute('aria-pressed', SAMPLES[i] === s));
  $('own').hidden = !s.own; $('bizname').value = s.name; $('facts').value = s.facts; $('sharemsg').textContent = '';
  start({...s, name: s.name || 'Your Business'});
}
function current() {
  const s = SAMPLES.find((_, i) => $('kinds').children[i].getAttribute('aria-pressed') === 'true');
  return {...s, name: (s.own ? $('bizname').value.trim() : s.name) || 'Your Business', facts: $('facts').value.trim() || 'No facts yet'};
}

$('kinds').append(...SAMPLES.map(s => {
  const b = document.createElement('button');
  b.type = 'button'; b.textContent = s.kind; b.onclick = () => pick(s);
  return b;
}));
$('ask').onsubmit = e => { e.preventDefault(); ask($('q').value); $('q').value = ''; };
$('take').onsubmit = e => {
  e.preventDefault();
  const t = $('oq').value.trim();
  if (!t) return;
  turn++; setPaused(true); say('owner', t); $('oq').value = '';
};
$('back').onclick = () => { setPaused(false); if (msgs.at(-1).role === 'customer') answer(); };
$('reload').onclick = () => start(current());

/* A demo link carries the business inside it, so a prospect opens their own demo. */
const pack = o => btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(o)))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
const unpack = s => JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0))));
$('share').hidden = window.top !== window;
$('share').onclick = async () => {
  const b = current(), url = location.href.split('#')[0] + '#try=' + pack({n: b.name, f: b.facts});
  try { await navigator.clipboard.writeText(url); $('sharemsg').textContent = `Copied. The link opens this demo as ${b.name}.`; }
  catch (e) { $('sharemsg').textContent = url; }
};

pick(SAMPLES[0]);
if (location.hash.startsWith('#try=')) try {
  const o = unpack(location.hash.slice(5));
  pick({...SAMPLES[3]});
  $('kinds').children[3].setAttribute('aria-pressed', 'true');
  $('own').hidden = false; $('bizname').value = String(o.n).slice(0, 60); $('facts').value = String(o.f).slice(0, 2000);
  start(current());
  $('demo').scrollIntoView();
} catch (e) { /* a broken link just shows the normal page */ }

fetch('/demo/status').then(r => r.json()).then(s => { live = s.live === true; }).catch(() => {}).finally(setMode);

/* ---------- missed-call sliders ---------- */
const usd = n => '$' + Math.round(n).toLocaleString('en-US');
function sums() {
  const [calls, share, job] = ['c1', 'c2', 'c3'].map(i => +$(i).value), need = Math.ceil(PRICE / job);
  $('o1').textContent = calls; $('o2').textContent = share; $('o3').textContent = usd(job);
  $('lost').textContent = usd(calls * 52 / 12 * share / 10 * job);
  $('cover').textContent = `At ${usd(job)} a job, ${need === 1 ? 'one saved booking' : need + ' saved bookings'} a month ${need === 1 ? 'covers' : 'cover'} Dockline.`;
}
['c1', 'c2', 'c3'].forEach(i => $(i).oninput = sums);
sums();

/* ---------- contact form ---------- */
$('lead').onsubmit = async e => {
  e.preventDefault();
  const f = e.target, b = f.querySelector('.btn'), out = $('sent');
  b.disabled = true; out.textContent = 'Sending…';
  try {
    const r = await post('/demo/lead', {name: $('ln').value.trim(), business: $('lb').value.trim(), contact: $('lc').value.trim(), note: $('lt').value.trim(), website: $('lw').value});
    out.textContent = r.alerted ? "Got it. We'll be in touch soon." : 'Saved. To be sure we see it, please also email mmfreediving@gmail.com.';
    f.reset();
  } catch (err) {
    out.textContent = "That didn't go through. Please email mmfreediving@gmail.com instead.";
  }
  b.disabled = false;
};
}
