// The ARC tab: the chat channels of agents and people (calu.web.arc). It reads the channel in
// view from the server every few seconds, as the triage page reads the escalations. It sends
// each typed line to the server, which carries it out as `calu arc` would. Every text of a
// channel is put into the page with textContent: a message is never markup. Its bidirectional
// control characters are shown as signs, as on every page (`visible` in shared.js).
(() => {
  const script = document.currentScript;
  const { visible } = window.caluShared;
  const api = script.dataset.api;
  const lineApi = script.dataset.lineApi;
  const base = script.dataset.base;
  const el = (id) => document.getElementById(id);
  const POLL_MS = 3000;
  let channel = script.dataset.channel ? `#${script.dataset.channel}` : "";
  let shown = "";        // what the last drawing showed, to skip drawing the same again
  let failed = 0;        // reads that failed in a row
  let key = "";          // the key of this browser's login (login.js), sent with every line
  try { key = localStorage.getItem("calu-key") || ""; } catch (e) { /* storage blocked */ }

  function node(tag, className, text) {
    const made = document.createElement(tag);
    if (className) made.className = className;
    if (text !== undefined) made.textContent = visible(text);
    return made;
  }

  function answer(text, error) {
    const box = el("arc-answer");
    box.textContent = visible(text);
    box.classList.toggle("error", Boolean(error));
  }

  function stale(on) {
    const box = el("arc-stale");
    if (!on) { box.replaceChildren(); return; }
    if (box.firstChild) return;
    box.appendChild(node("div", "card escalation",
      "calu web or its database cannot be reached: the channel may be out of date. The page keeps trying."));
  }

  function path(name) {
    return `${base}/${encodeURIComponent(name.replace(/^#/, ""))}`;
  }

  function drawChannels(view) {
    const list = el("arc-channels");
    list.replaceChildren();
    if (!view.channels.length) {
      list.appendChild(node("p", "muted", "No channel yet. /join #name opens one."));
    }
    for (const row of view.channels) {
      const link = node("a");
      link.href = path(row.name);
      link.dataset.channel = row.name;
      if (row.name === view.channel) link.setAttribute("aria-current", "page");
      link.appendChild(node("span", "", row.name));
      if (row.unread) link.appendChild(node("span", "unread", String(row.unread)));
      list.appendChild(link);
    }
  }

  function drawMessages(view) {
    const list = el("arc-messages");
    const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
    list.replaceChildren();
    for (const message of view.messages) {
      const kinds = [message.sender === "user" ? "person" : "agent"];
      if (message.kind === "me") kinds.push("me");
      if (message.kind === "msg") kinds.push("direct");
      else if (message.kind !== "say" && message.kind !== "me") kinds.push("event");
      const item = node("li", kinds.join(" "));
      const at = new Date(message.at);
      item.appendChild(node("span", "time", at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })));
      item.appendChild(document.createTextNode(" "));
      if (message.kind === "say" || message.kind === "msg") {
        // A direct message names its recipient: "<backend → frontend>".
        const nick = message.kind === "msg" ? `<${message.nick} → ${message.to}>` : `<${message.nick}>`;
        item.appendChild(node("span", "nick", nick));
        item.appendChild(document.createTextNode(" "));
        item.appendChild(node("span", "text", message.text));
      } else {
        item.appendChild(node("span", "text", `* ${message.nick} ${message.text}`));
      }
      list.appendChild(item);
    }
    if (atEnd) list.scrollTop = list.scrollHeight;
  }

  function drawMembers(view) {
    const box = el("arc-members");
    box.replaceChildren();
    for (const member of view.members) {
      const row = node("div");
      row.appendChild(node("span", "nick", member.nick));
      row.appendChild(document.createTextNode(` ${visible(member.state)}`));
      if (member.kind === "agent") {
        const parts = [member.where, `wake ${member.wake}`].filter(Boolean);
        row.appendChild(node("span", "where", parts.join(" · ")));
      }
      box.appendChild(row);
    }
  }

  // Draws a snapshot of the server (`GET /api/arc`), unless it equals the last one drawn. The
  // snapshot's channel becomes the channel in view, also in the address bar. The answer line says
  // so when ARC is switched off.
  function draw(view) {
    const now = JSON.stringify(view);
    if (now === shown) return;
    shown = now;
    channel = view.channel || "";
    el("arc-topic").textContent = visible(view.channel ? `${view.channel}${view.topic ? `: ${view.topic}` : ""}` : "");
    if (view.channel && location.pathname !== path(view.channel)) {
      history.replaceState(null, "", path(view.channel));
    }
    if (!view.enabled) answer("ARC is switched off (the setting arc.enabled): channels can be read, not written.", true);
    drawChannels(view);
    drawMessages(view);
    drawMembers(view);
  }

  // Fetches the channel in view and draws it. The server then counts its messages as read for the
  // person. A failure is not thrown: from the second in a row on, the page says that it may be out
  // of date.
  async function read() {
    try {
      const query = channel ? `?channel=${encodeURIComponent(channel)}` : "";
      const response = await fetch(`${api}${query}`, { headers: { accept: "application/json" } });
      if (!response.ok) throw new Error(`status ${response.status}`);
      draw(await response.json());
      failed = 0;
      stale(false);
    } catch (error) {
      failed += 1;
      stale(failed >= 2);
    }
  }

  // Sends a typed line to the server, which carries it out, and shows its answer, or why the line
  // was refused or not sent. A line such as /join can change the channel in view. Returns true if
  // the server carried the line out, after reading the channel again; otherwise false.
  async function send(line) {
    let result = null;
    let response = null;
    try {
      response = await fetch(lineApi, {
        method: "POST",
        headers: { "content-type": "application/json", "x-calu-key": key },
        body: JSON.stringify({ channel, line }),
      });
      result = await response.json();
    } catch (error) {
      result = null;
    }
    if (!result) {
      answer(response && response.status === 401
        ? "not sent: this browser is not logged in to calu web any more."
        : "not sent: calu web cannot be reached.", true);
      return false;
    }
    if (!result.ok) { answer(result.message, true); return false; }
    if (result.channel) channel = result.channel;
    answer(result.answer, false);
    await read();
    return true;
  }

  el("arc-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = el("arc-line");
    const line = input.value;
    if (!line.trim()) return;
    if (await send(line)) input.value = "";
  });

  el("arc-channels").addEventListener("click", (event) => {
    const link = event.target.closest("a[data-channel]");
    if (!link) return;
    event.preventDefault();
    channel = link.dataset.channel;
    answer("");
    read();
  });

  read();
  setInterval(read, POLL_MS);
})();
