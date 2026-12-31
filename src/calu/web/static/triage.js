// Triage mode: answer what comes, one escalation at a time, across every session. It polls the
// database through the web server (an escalation is a row, not an event, so polling is the
// honest mechanism here) and never reloads the page while someone is typing a note.
(() => {
  const api = document.currentScript.dataset.api;
  const el = (id) => document.getElementById(id);
  let queue = [];
  let shown = null;      // the id currently on screen
  let skipped = new Set();
  let busy = false;
  let asking = false;    // the one on screen is a question of the agent, not a step to judge
  let failed = 0;        // polls that failed in a row
  let settled = false;   // the one on screen was decided elsewhere; it stays until "Next"

  // A poll that fails leaves the last queue on screen, which may be out of date: sessions can
  // wait that are not shown. One failure can be a restart; from the second on the page says so,
  // until a poll succeeds again. `why` is "" for a poll that succeeded, "signed-out" when calu web
  // does not know this browser any more, and anything else when it cannot be reached.
  function stale(why) {
    const box = el("stale");
    if (box.dataset.why === why) return;
    box.dataset.why = why;
    box.replaceChildren();
    if (!why) return;
    const card = document.createElement("div");
    card.className = "card escalation";
    card.append(why === "signed-out"
      ? window.caluShared.signedOutNote("then go on here. Until then this list is out of date.")
      : "calu web or its database cannot be reached: this list may be out of date, and " +
        "sessions may wait that are not shown here. The page keeps trying.");
    box.appendChild(card);
  }

  // Only the entry the page asks for comes with its step (`complete`).
  async function poll() {
    if (busy) return;
    try {
      const entry = next();
      const url = entry ? `${api}?for=${encodeURIComponent(entry.id)}` : api;
      const answer = await fetch(url, { headers: { accept: "application/json" } });
      if (answer.status === 401) { stale("signed-out"); return; }
      if (!answer.ok) throw new Error(`status ${answer.status}`);
      queue = (await answer.json()).escalations || [];
    } catch (error) {
      failed += 1;
      if (failed >= 2) stale("unreachable");
      return;
    }
    failed = 0;
    stale("");
    render();
  }

  // Returns the text field of the card on screen: the note, or the answer in one's own words.
  function field() {
    return el("current").querySelector("#note, input.own-answer");
  }

  // Marks the entry on screen as decided elsewhere (another client, or its session ended). It
  // stays where it is, with the typed note, and its buttons become one "Next": another step under
  // the pointer would get the click that was meant for this one.
  function settle() {
    settled = true;
    const card = el("current").firstElementChild;
    if (!card) return;
    for (const control of card.querySelectorAll("button, input[type=checkbox]")) control.disabled = true;
    const row = document.createElement("p");
    row.className = "row";
    row.setAttribute("role", "status");
    const said = document.createElement("strong");
    said.textContent = "This step does not wait any more: it was decided elsewhere, or its session ended.";
    const go = document.createElement("button");
    go.textContent = "Next (s)";
    go.onclick = forward;
    row.append(said, go);
    card.prepend(row);
  }

  // Leaves the entry on screen and shows the next one; one that still waits counts as skipped.
  function forward() {
    if (shown && !settled) skipped.add(shown);
    shown = null;
    settled = false;
    render();
  }

  // Returns the first waiting entry that was not skipped: the one on screen, or the one to show
  // next. Returns null if there is none. Changes nothing.
  function next() {
    return queue.find((entry) => !skipped.has(entry.id)) || null;
  }

  // Draws the count, the current entry and the list of the other entries from `queue`. The entry
  // on screen is not drawn again while it stays the current one, so a typed note survives. Polls
  // again when the current entry came without its step. Shows a browser notification, if the
  // user allowed them, when it puts an entry on screen while the page is hidden.
  function render() {
    el("count").textContent = queue.length ? `· ${queue.length} waiting` : "· nothing waiting";
    if (shown && !settled && !queue.some((waiting) => waiting.id === shown)) {
      // Nobody looks at a hidden page: the next step may come up there, with its notification.
      if (document.hidden && !(field() && field().value)) shown = null;
      else settle();
    }
    const entry = next();
    if (settled) {
      // Nothing takes the place of the entry on screen before the person goes on.
    } else if (!entry && queue.length) {
      const text = document.createElement("p");
      text.className = "empty";
      text.textContent = "You skipped every step that waits. ";
      const again = document.createElement("button");
      again.textContent = "Show them again";
      again.onclick = () => { skipped.clear(); render(); };
      text.appendChild(again);
      el("current").replaceChildren(text);
      shown = null;
    } else if (!entry) {
      el("current").innerHTML = '<p class="empty">Nothing is waiting. Sessions run on.</p>';
      shown = null;
    } else if (!entry.complete && entry.id !== shown) {
      // Nobody can decide a step that is not on screen: there are no buttons, and the keys a
      // and d do nothing (`answer` compares with `shown`). The key s can still skip it.
      el("current").innerHTML = '<p class="empty">Reading the next step…</p>';
      shown = null;
      poll();
    } else if (entry.id !== shown) {
      show(entry);
      if (document.hidden && window.Notification && Notification.permission === "granted") {
        new Notification("calu: a step waits for you", { body: `${entry.where}\n${entry.reason}` });
      }
    }
    const rest = queue.filter((other) => !shown || other.id !== shown);
    el("queue-count").textContent = rest.length ? `(${rest.length})` : "(none)";
    el("queue").innerHTML = "";
    for (const other of rest) {
      const row = document.createElement("p");
      row.className = "muted";
      row.textContent = window.caluShared.visible(`${other.where} — ${other.reason}`);
      if (skipped.has(other.id)) row.textContent += " (skipped)";
      el("queue").appendChild(row);
    }
  }

  // Puts one entry on screen in place of the present one: a question of the agent with its answer
  // form and Skip, any other step with its text, a note field, Allow, Deny and Skip. Sets `shown`
  // and `asking`, which decide what the keys do, and moves the focus to the text field.
  function show(entry) {
    shown = entry.id;
    const card = document.createElement("div");
    card.className = "card escalation";
    const where = document.createElement("p");
    where.className = "muted";
    const link = document.createElement("a");
    link.href = entry.session_url;
    link.textContent = window.caluShared.visible(entry.where);
    where.append(`escalation ${entry.id} · `, link, ` · since ${entry.created_at.slice(11, 19)}`);
    const why = document.createElement("p");
    why.textContent = window.caluShared.visible(entry.reason);
    // The session's process stopped saying it is there, so a decision would be recorded and
    // never acted on: say so above the buttons, not after one was pressed (D56, D57).
    let gone = null;
    if (entry.unanswerable) {
      gone = document.createElement("p");
      gone.className = "decision deny";
      gone.textContent =
        "The session's process is gone: an answer is recorded for the history, but the step " +
        "will not run and the session will not continue.";
    }
    const parts = gone ? [where, gone, why] : [where, why];
    const rendered = document.createElement("pre");
    rendered.textContent = window.caluShared.visible(entry.rendered || "");
    if ((entry.questions || []).length) {
      // A question of the agent: the options are the answer (agent/records/PLAN.md D35). The form is the
      // one of the live view (shared.js): several questions and several choices make one
      // answer text.
      const form = window.caluShared.questionForm(entry.questions, (text) => answer("answer", text));
      const skipRow = document.createElement("p");
      skipRow.className = "row";
      const skipButton = document.createElement("button");
      skipButton.textContent = "Skip";
      skipButton.onclick = forward;
      skipRow.appendChild(skipButton);
      card.append(...parts, form, skipRow);
      el("current").innerHTML = "";
      el("current").appendChild(card);
      const free = card.querySelector("input.own-answer");
      if (free) free.focus();
      asking = true;
      return;
    }
    asking = false;
    const row = document.createElement("p");
    row.className = "row";
    const note = document.createElement("input");
    note.type = "text";
    note.id = "note";
    note.placeholder = "note for Claude (optional); then Allow or Deny";
    const allow = document.createElement("button");
    allow.className = "allow";
    allow.textContent = "Allow (a)";
    // The second click of a double click would decide the next step, unseen: only the first counts.
    allow.onclick = (event) => { if (event.detail <= 1) answer("allow"); };
    const deny = document.createElement("button");
    deny.className = "danger";
    deny.textContent = "Deny (d)";
    deny.onclick = (event) => { if (event.detail <= 1) answer("deny"); };
    const skip = document.createElement("button");
    skip.textContent = "Skip (s)";
    skip.onclick = forward;
    row.append(note, allow, deny, skip);
    card.append(...parts, rendered, row);
    if (entry.command) {
      const remember = document.createElement("p");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.id = "remember";
      const label = document.createElement("label");
      label.htmlFor = "remember";
      label.textContent = window.caluShared.visible(` and remember exactly this command, in every project: ${entry.command}`);
      remember.append(box, label);
      card.appendChild(remember);
    }
    el("current").innerHTML = "";
    el("current").appendChild(card);
    note.focus();
  }

  // Sends the decision ("allow", "deny" or "answer") about the entry on screen to the server.
  // `text` is the answer to a question; without it the text of the note field is sent. If the box
  // "remember" is ticked, the request also asks for a rule for exactly this command. Does nothing
  // while another answer is under way or when the current entry is not on screen. Shows an alert
  // when the answer was not taken. The entry then leaves the queue, also after a refusal with a
  // message, but stays when the server could not be reached or could not handle the answer.
  async function answer(decision, text) {
    const entry = next();
    if (!entry || entry.id !== shown || settled || busy) return;
    busy = true;
    const note = el("note");
    const remember = el("remember");
    const given = text !== undefined ? text : (note ? note.value : "");
    try {
      const answered = await fetch(`${api}/${entry.id}/resolve`, {
        method: "POST",
        headers: { "content-type": "application/json", "x-calu-key": window.caluShared.loginKey() },
        body: JSON.stringify({
          decision,
          note: decision === "answer" ? "" : given,
          answer: decision === "answer" ? given : "",
          remember: remember && remember.checked ? entry.command : "",
        }),
      });
      // 401 (no key, or calu web was restarted) and 503 (no database) do not answer in the
      // shape below, and the escalation is still open: it stays on screen.
      let result = null;
      try { result = await answered.json(); } catch (error) { result = null; }
      if (!answered.ok && !(result && result.message)) {
        if (answered.status === 401) stale("signed-out");
        alert(answered.status === 401
          ? "not answered: this browser is not signed in to calu web any more. Sign in in " +
            "another tab, then answer again."
          : `not answered: calu web answered with status ${answered.status}`);
        return;
      }
      if (!result.ok) { alert(`not answered: ${result.message}`); }
      if (answered.status === 503) return;
      queue = queue.filter((other) => other.id !== entry.id);
      // Refused, so the step does not wait any more: it stays on screen with the typed note.
      if (result.ok) shown = null;
    } catch (error) {
      alert("not answered: calu web cannot be reached");
      return;
    } finally {
      busy = false;
    }
    render();
    poll();
  }

  el("notify").onclick = async () => {
    if (!window.Notification) return;
    const permission = await Notification.requestPermission();
    el("notify-row").textContent = permission === "granted"
      ? "Browser notifications are on."
      : "Browser notifications were refused.";
  };
  if (window.Notification && Notification.permission === "granted") {
    el("notify-row").textContent = "Browser notifications are on.";
  }

  addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const typing = document.activeElement && document.activeElement.id === "note";
    if (settled && event.key === "s" && document.activeElement !== field()) { event.preventDefault(); forward(); return; }
    // Enter in the note decides nothing: a note is typed before a denial as often as before
    // an approval, so the decision is always a button or its key (Escape leaves the note).
    if (asking) return;  // no key works while a question is shown: it needs a typed answer
    if (typing && event.key !== "Escape") return;
    // A key that is held down decides once, not every step that follows.
    if (event.key === "a") { event.preventDefault(); if (!event.repeat) answer("allow"); }
    if (event.key === "d") { event.preventDefault(); if (!event.repeat) answer("deny"); }
    if (event.key === "s") {
      event.preventDefault();
      const entry = next();
      if (entry) { shown = entry.id; forward(); }
    }
    if (event.key === "n") { event.preventDefault(); if (el("note")) el("note").focus(); }
    if (event.key === "Escape" && el("note")) el("note").blur();
  });

  poll();
  setInterval(poll, 2000);
})();
