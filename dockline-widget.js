/* Dockline chat widget — single-file, no dependencies.
 *
 * Usage on any website (e.g. mmfreediving.com), before </body>:
 *
 *   <script>
 *     window.DocklineConfig = {
 *       apiUrl: "https://YOUR-BACKEND-URL/chat",   // your FastAPI /chat endpoint
 *       brand:  "MM Freediving",                   // shown in the header
 *       accent: "#36D3A2",                         // optional brand color
 *       greeting: "Hey! Ask me about freediving courses, dates, or booking \uD83E\uDD3F"
 *     };
 *   </script>
 *   <script src="dockline-widget.js" defer></script>
 */
(function () {
  var cfg = window.DocklineConfig || {};
  var API = cfg.apiUrl;
  var BRAND = cfg.brand || "Chat";
  var ACCENT = cfg.accent || "#36D3A2";
  var GREETING = cfg.greeting || ("Hi! How can I help you today?");

  if (!API) { console.error("[Dockline] Missing DocklineConfig.apiUrl"); return; }

  // Persist a per-browser session id so the conversation has continuity.
  var KEY = "dockline_session_id";
  var sessionId = localStorage.getItem(KEY);
  if (!sessionId) {
    sessionId = "web_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    localStorage.setItem(KEY, sessionId);
  }

  var css = `
  .dl-btn{position:fixed;bottom:22px;right:22px;width:60px;height:60px;border-radius:50%;
    background:${ACCENT};border:none;cursor:pointer;box-shadow:0 8px 24px rgba(0,0,0,.25);
    display:flex;align-items:center;justify-content:center;z-index:2147483000;transition:transform .15s}
  .dl-btn:hover{transform:scale(1.06)}
  .dl-btn svg{width:28px;height:28px}
  .dl-panel{position:fixed;bottom:94px;right:22px;width:370px;max-width:calc(100vw - 32px);
    height:520px;max-height:calc(100vh - 130px);background:#fff;border-radius:16px;
    box-shadow:0 24px 60px rgba(0,0,0,.28);display:none;flex-direction:column;overflow:hidden;
    z-index:2147483000;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif}
  .dl-panel.open{display:flex}
  .dl-head{background:#0d2438;color:#fff;padding:15px 18px;font-weight:600;font-size:16px;
    display:flex;align-items:center;justify-content:space-between}
  .dl-head .dl-sub{font-weight:400;font-size:12px;opacity:.7;margin-top:2px}
  .dl-x{background:none;border:none;color:#fff;font-size:22px;cursor:pointer;opacity:.8;line-height:1}
  .dl-body{flex:1;overflow-y:auto;padding:16px;background:#f7f8fa;display:flex;flex-direction:column;gap:10px}
  .dl-msg{max-width:80%;padding:10px 13px;border-radius:14px;font-size:14.5px;line-height:1.45;white-space:pre-wrap;word-wrap:break-word}
  .dl-in{align-self:flex-start;background:#fff;border:1px solid #e6eaee;color:#1c2630;border-bottom-left-radius:5px}
  .dl-out{align-self:flex-end;background:${ACCENT};color:#04231a;border-bottom-right-radius:5px}
  .dl-typing{align-self:flex-start;background:#fff;border:1px solid #e6eaee;border-radius:14px;padding:12px 14px;display:flex;gap:4px}
  .dl-typing i{width:7px;height:7px;border-radius:50%;background:#9fb6bd;animation:dlb 1.4s infinite both}
  .dl-typing i:nth-child(2){animation-delay:.2s}.dl-typing i:nth-child(3){animation-delay:.4s}
  @keyframes dlb{0%,60%,100%{opacity:.3}30%{opacity:1}}
  .dl-foot{border-top:1px solid #eceff2;padding:10px;display:flex;gap:8px;background:#fff}
  .dl-foot input{flex:1;border:1px solid #d8dee4;border-radius:10px;padding:11px 13px;font-size:14.5px;outline:none}
  .dl-foot input:focus{border-color:${ACCENT}}
  .dl-send{background:${ACCENT};border:none;border-radius:10px;padding:0 16px;cursor:pointer;font-weight:600;color:#04231a}
  .dl-send:disabled{opacity:.5;cursor:default}`;

  var style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  var btn = document.createElement("button");
  btn.className = "dl-btn";
  btn.setAttribute("aria-label", "Open chat");
  btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none"><path d="M21 11.5a8.4 8.4 0 0 1-9 8.4L3 21l1.1-3.6A8.5 8.5 0 1 1 21 11.5z" stroke="#04231a" stroke-width="1.8" stroke-linejoin="round"/></svg>';

  var panel = document.createElement("div");
  panel.className = "dl-panel";
  panel.innerHTML =
    '<div class="dl-head"><div><div>' + BRAND + '</div><div class="dl-sub">Typically replies instantly</div></div>' +
    '<button class="dl-x" aria-label="Close">\u00d7</button></div>' +
    '<div class="dl-body" id="dl-body"></div>' +
    '<div class="dl-foot"><input id="dl-input" type="text" placeholder="Type a message\u2026" autocomplete="off"/>' +
    '<button class="dl-send" id="dl-send">Send</button></div>';

  document.body.appendChild(btn);
  document.body.appendChild(panel);

  var body = panel.querySelector("#dl-body");
  var input = panel.querySelector("#dl-input");
  var sendBtn = panel.querySelector("#dl-send");
  var greeted = false;

  function bubble(text, who) {
    var d = document.createElement("div");
    d.className = "dl-msg " + (who === "out" ? "dl-out" : "dl-in");
    d.textContent = text;
    body.appendChild(d);
    body.scrollTop = body.scrollHeight;
    return d;
  }
  function typing(on) {
    var ex = body.querySelector(".dl-typing");
    if (on && !ex) {
      var t = document.createElement("div");
      t.className = "dl-typing";
      t.innerHTML = "<i></i><i></i><i></i>";
      body.appendChild(t);
      body.scrollTop = body.scrollHeight;
    } else if (!on && ex) { ex.remove(); }
  }

  function toggle() {
    panel.classList.toggle("open");
    if (panel.classList.contains("open")) {
      if (!greeted) { bubble(GREETING, "in"); greeted = true; }
      input.focus();
    }
  }
  btn.addEventListener("click", toggle);
  panel.querySelector(".dl-x").addEventListener("click", toggle);

  // Messages the business owner types on the Dockline dashboard. Only visitors who
  // have written something are checked, and only while the page is on screen.
  var SEEN = "dockline_last_owner_message", WROTE = "dockline_wrote";
  var checking = false;
  async function checkOwner() {
    if (checking || document.hidden || !localStorage.getItem(WROTE)) return;
    checking = true;
    try {
      var res = await fetch(API.replace(/\/$/, "") + "/updates?session_id=" + encodeURIComponent(sessionId) +
        "&after=" + (localStorage.getItem(SEEN) || 0));
      var fresh = res.ok ? (await res.json()).messages : [];
      if (fresh.length && !panel.classList.contains("open")) toggle();
      fresh.forEach(function (m) {
        bubble(m.body, "in");
        localStorage.setItem(SEEN, m.id);
      });
    } catch (e) { /* try again next time */ }
    checking = false;
  }
  setInterval(checkOwner, 6000);
  checkOwner();

  async function send() {
    var text = input.value.trim();
    if (!text) return;
    input.value = "";
    bubble(text, "out");
    sendBtn.disabled = true;
    typing(true);
    try {
      var res = await fetch(API, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session_id: sessionId, message: text, live: true })
      });
      var data = await res.json();
      typing(false);
      localStorage.setItem(WROTE, "1");
      // An empty reply means the owner is answering this chat in person.
      if (data.reply !== "") bubble(data.reply || "Sorry, something went wrong \u2014 please try again.", "in");
      checkOwner();
    } catch (e) {
      typing(false);
      bubble("I couldn't reach the server. Please try again in a moment.", "in");
    } finally {
      sendBtn.disabled = false;
      input.focus();
    }
  }

  sendBtn.addEventListener("click", send);
  input.addEventListener("keydown", function (e) { if (e.key === "Enter") send(); });
})();
