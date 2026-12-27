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
  let waiting = [];      // lines typed and not sent yet, oldest first
  let sending = false;   // true while a line is on its way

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

  // Says why the channel may be out of date, as triage.js does: "" for a read that succeeded,
  // "signed-out" when calu web does not know this browser any more, else that it cannot be reached.
  function stale(why) {
    const box = el("arc-stale");
    if (box.dataset.why === why) return;
    box.dataset.why = why;
    box.replaceChildren();
    if (!why) return;
    const card = node("div", "card escalation");
    card.append(why === "signed-out"
      ? window.caluShared.signedOutNote("then go on here.")
      : "calu web or its database cannot be reached: the channel may be out of date. The page keeps trying.");
    box.appendChild(card);
  }

  // The time of a message in this browser's time zone; with the day unless it is today's.
  function when(at) {
    const time = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
    if (at.toDateString() === new Date().toDateString()) return time;
    return `${at.toLocaleDateString([], { month: "short", day: "numeric" })} ${time}`;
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
      const time = node("span", "time", when(at));
      time.title = at.toLocaleString();
      item.appendChild(time);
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
  // so when ARC is switched off, or when the channel in view is gone; not the latter if a line of
  // this page did that (`answered`), because the answer line then holds the server's answer.
  function draw(view, answered = false) {
    const now = JSON.stringify(view);
    if (now === shown) return;
    shown = now;
    const wanted = channel;
    channel = view.channel || "";
    if (!answered && wanted && channel && channel !== wanted) answer(`There is no channel ${wanted}; this is ${channel}.`, true);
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
  // of date. `answered` as for `draw`.
  async function read(answered = false) {
    try {
      const asked = channel;
      const query = asked ? `?channel=${encodeURIComponent(asked)}` : "";
      const response = await fetch(`${api}${query}`, { headers: { accept: "application/json" } });
      if (response.status === 401) { stale("signed-out"); return; }
      if (!response.ok) throw new Error(`status ${response.status}`);
      const view = await response.json();
      // A line such as /join changed the channel meanwhile: this answer is about the one before.
      if (asked === channel) draw(view, answered);
      failed = 0;
      stale("");
    } catch (error) {
      failed += 1;
      if (failed >= 2) stale("unreachable");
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
        headers: { "content-type": "application/json", "x-calu-key": window.caluShared.loginKey() },
        body: JSON.stringify({ channel, line }),
      });
      result = await response.json();
    } catch (error) {
      result = null;
    }
    if (!result) {
      if (response && response.status === 401) stale("signed-out");
      answer(response && response.status === 401
        ? "not sent: this browser is not logged in to calu web any more."
        : "not sent: calu web cannot be reached.", true);
      return false;
    }
    if (!result.ok) { answer(result.message, true); return false; }
    channel = result.channel || "";   // "" after leaving one: the server then chooses
    answer(result.answer, false);
    await read(true);
    return true;
  }

  // Sends the waiting lines one after another. A line that was not carried out comes back into the
  // field with those behind it, before what was typed meanwhile: they may have relied on it.
  async function sendWaiting() {
    if (sending) return;
    sending = true;
    while (waiting.length) {
      const line = waiting.shift();
      if (await send(line)) continue;
      const input = el("arc-line");
      input.value = [line, ...waiting, input.value].filter(Boolean).join(" ");
      waiting = [];
    }
    sending = false;
  }

  el("arc-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = el("arc-line");
    const line = input.value;
    if (!line.trim()) return;
    input.value = "";
    waiting.push(line);
    sendWaiting();
  });

  el("arc-channels").addEventListener("click", (event) => {
    const link = event.target.closest("a[data-channel]");
    if (!link) return;
    event.preventDefault();
    if (sending) { answer("A line for this channel is still on its way.", true); return; }
    channel = link.dataset.channel;
    answer("");
    read();
  });

  read();
  setInterval(() => read(), POLL_MS);
})();
