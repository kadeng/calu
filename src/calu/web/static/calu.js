// What every page of the web interface carries: the attention badge and the jump palette.
//
// The badge answers "does anything need me?" without opening a page, because the point of
// the interface is many sessions at once. The palette answers "take me to that session" in two
// keystrokes (Ctrl/Cmd+K). Both read /api/sessions, which also counts the waiting escalations,
// so one poll serves both. No framework, no build step.
(() => {
  const api = document.body.dataset.sessionsApi;
  const triage = document.body.dataset.triageUrl;
  if (!api) return;
  const badge = document.getElementById("attention");
  const base = document.title;
  let sessions = [];
  let waiting = 0;
  let seen = Number(sessionStorage.getItem("calu-waiting") || "0");

  // `failed` counts the polls that failed in a row. One failure can be a restart. From the
  // second on, the badge says that the count is not known, because "nothing waiting" would be
  // a guess.
  let failed = 0;

  async function poll() {
    let data;
    try {
      const answer = await fetch(api, { headers: { accept: "application/json" } });
      if (!answer.ok) throw new Error(`status ${answer.status}`);
      data = await answer.json();
    } catch (error) {
      failed += 1;  // the server or its database went away; the next tick tries again
      render();
      return;
    }
    failed = 0;
    sessions = data.sessions || [];
    waiting = data.waiting || 0;
    render();
  }

  // Shows the last polled count of waiting escalations in the page's title and in the badge; after
  // two failed polls in a row the badge says "not connected" instead. Raises a browser
  // notification when the count is above the last one noted while the tab is hidden. The noted
  // count is kept in sessionStorage, for the next page of this tab.
  function render() {
    // The live view writes its own title (what waits in that session): it is left alone.
    if (!document.body.dataset.ownTitle) {
      document.title = waiting ? `(${waiting}) ${base}` : base;
    }
    if (!badge) return;
    if (failed >= 2) {
      badge.textContent = "not connected";
      badge.title = "calu web or its database cannot be reached; what waits is not known";
      return;
    }
    if (!waiting) {
      badge.textContent = "";
      badge.removeAttribute("title");
      // The next escalation counts as a rise again. While polls fail, 0 may only mean that no
      // poll has succeeded on this page yet, so the remembered count stays.
      if (!failed) remember(0);
      return;
    }
    badge.innerHTML = "";
    const link = document.createElement("a");
    link.href = triage || "#";
    link.textContent = `${waiting} waiting`;
    badge.appendChild(link);
    badge.title = "sessions that cannot go on without a human";
    // A rising count while the tab is in the background is worth a notification; the triage
    // page asks for the permission, this only uses it if it was given.
    if (waiting > seen && document.hidden && window.Notification
        && Notification.permission === "granted") {
      new Notification("calu: a step waits for you", { body: `${waiting} waiting` });
    }
    remember(waiting);
  }

  // Keeps the count that the next one is compared with, also for the tab's next page.
  function remember(count) {
    seen = count;
    sessionStorage.setItem("calu-waiting", String(count));
  }

  // ---------------------------------------------------------------- the jump palette
  const MAX_ROWS = 12;  // matches shown; the arrow keys and Enter reach these only
  let palette = null;
  let chosen = 0;

  function open() {
    if (palette) return;
    palette = document.createElement("div");
    palette.id = "palette";
    const box = document.createElement("div");
    box.className = "palette-box";
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "jump to a session: name, host, directory or state";
    input.setAttribute("aria-label", "jump to a session");
    const list = document.createElement("div");
    list.className = "palette-list";
    box.append(input, list);
    palette.appendChild(box);
    palette.onclick = (event) => { if (event.target === palette) close(); };
    document.body.appendChild(palette);
    chosen = 0;
    const draw = () => {
      const needle = input.value.trim().toLowerCase();
      const found = sessions.filter((s) =>
        !needle || `${s.name || ""} ${s.where} ${s.state} ${s.id}`.toLowerCase().includes(needle))
        .slice(0, MAX_ROWS);
      chosen = Math.max(0, Math.min(chosen, found.length - 1));
      list.innerHTML = "";
      found.forEach((s, index) => {
        const row = document.createElement("a");
        row.href = s.live || s.url;
        row.className = index === chosen ? "palette-row chosen" : "palette-row";
        const waits = s.open_escalations ? ` · ${s.open_escalations} waiting` : "";
        const named = s.name ? `${s.name} · ` : "";
        row.textContent = window.caluShared.visible(`${named}${s.where} — ${s.state}${waits}`);
        row.onmouseenter = () => { chosen = index; draw(); };
        list.appendChild(row);
      });
      if (!found.length) {
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = sessions.length ? "no session matches" : "no session is running";
        list.appendChild(empty);
      }
      return found;
    };
    let found = draw();
    input.oninput = () => { chosen = 0; found = draw(); };
    input.onkeydown = (event) => {
      if (event.key === "ArrowDown") { chosen += 1; found = draw(); event.preventDefault(); }
      if (event.key === "ArrowUp") { chosen -= 1; found = draw(); event.preventDefault(); }
      if (event.key === "Enter" && found[chosen]) {
        location.href = found[chosen].live || found[chosen].url;
      }
      if (event.key === "Escape") close();
    };
    input.focus();
  }

  function close() {
    if (palette) { palette.remove(); palette = null; }
  }

  addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "k") {
      event.preventDefault();
      palette ? close() : open();
    }
  });

  poll();
  setInterval(poll, 4000);
})();

// The key of this browser's login (login.js stored it). The server changes nothing for a request
// without it. So every form that posts gets it as the hidden field `_key`: once when the page
// has loaded (which also covers `form.submit()`), and again at submit for a form added later.
// The scripts that post with fetch send it as the header `X-Calu-Key` themselves.
//
// A form is sent only while calu web answers and this browser is signed in. A restarted calu web
// knows no browser any more; the answer would be an error page, and everything typed would be lost
// with this page.
(() => {
  const posts = (form) => (form.getAttribute("method") || "").toLowerCase() === "post";
  const give = (form) => {
    const key = window.caluShared.loginKey();
    if (!key || !posts(form)) return;
    let field = form.querySelector('input[type="hidden"][name="_key"]');
    if (!field) {
      field = document.createElement("input");
      field.type = "hidden";
      field.name = "_key";
      form.appendChild(field);
    }
    field.value = key;
  };
  document.querySelectorAll("form").forEach(give);

  // Shows a bar at the bottom of the window that says why the form was not sent and what to do.
  const explain = (status) => {
    document.getElementById("signed-out")?.remove();
    const bar = document.createElement("div");
    bar.id = "signed-out";
    bar.className = "signed-out";
    bar.setAttribute("role", "alert");
    bar.append(status === 401
      ? window.caluShared.signedOutNote("then send this again. What you typed is still here.")
      : "Not sent: calu web or its database cannot be reached. What you typed is still here; send it again later.");
    document.body.appendChild(bar);
  };

  let checked = null;   // the form whose sign-in was just confirmed, while it is submitted again
  let sent = false;     // whether that submit went out: no handler and no field stopped it
  addEventListener("submit", (event) => { sent = !event.defaultPrevented; });

  // From the click to the answer's page, the body has the class `is-sending`: the buttons look
  // inactive (calu.css), and a second click sends nothing. The answer replaces this page. If none
  // comes within SENDING_MS, or the browser comes back to this page, forms can be sent again.
  const SENDING_MS = 30000;
  let release = 0;
  const sending = (on) => {
    clearTimeout(release);
    document.body.classList.toggle("is-sending", on);
    if (on) release = setTimeout(() => sending(false), SENDING_MS);
  };
  addEventListener("pageshow", () => sending(false));

  document.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!posts(form)) return;
    if (checked === form) {
      give(form);
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    if (document.body.classList.contains("is-sending")) return;
    sending(true);
    let status = 0;
    try {
      status = (await fetch(document.body.dataset.sessionsApi, {
        headers: { accept: "application/json" }, signal: AbortSignal.timeout(10000),
      })).status;
    } catch (error) { /* not reachable */ }
    if (!status || status === 401 || status >= 500) { sending(false); explain(status); return; }
    document.getElementById("signed-out")?.remove();
    checked = form;
    sent = false;
    try { form.requestSubmit(event.submitter || undefined); } finally { checked = null; }
    if (!sent) sending(false);
  }, true);
})();

// The theme switch in the header cycles through the system's theme, then light, then dark, then
// the system's theme again. The choice lives in this browser only (localStorage). The inline
// script in base.html applies it before the stylesheet, so a reload never flashes the other
// theme.
(() => {
  const button = document.getElementById("theme-switch");
  if (!button) return;
  const order = ["system", "light", "dark"];
  const labels = { system: "Theme: system", light: "Theme: light", dark: "Theme: dark" };
  const read = () => {
    try {
      const stored = localStorage.getItem("calu-theme");
      return order.includes(stored) ? stored : "system";
    } catch (e) {
      return "system";
    }
  };
  const apply = (theme) => {
    if (theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
    button.textContent = labels[theme];
    try {
      if (theme === "system") localStorage.removeItem("calu-theme");
      else localStorage.setItem("calu-theme", theme);
    } catch (e) { /* storage blocked: the choice lasts for this page only */ }
  };
  // Kept here rather than re-read on each click: with storage blocked, re-reading would answer
  // "system" every time and the switch would never get past "light".
  let current = read();
  apply(current);
  button.addEventListener("click", () => {
    current = order[(order.indexOf(current) + 1) % order.length];
    apply(current);
  });
})();

// The copy buttons exist because a command line to paste into a terminal is what the session
// page offers. Copying it should not depend on selecting a line that scrolls sideways.
document.addEventListener("click", async (event) => {
  const button = event.target.closest("button.copy[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    button.textContent = "Copied";
    button.classList.add("done");
    setTimeout(() => { button.textContent = "Copy"; button.classList.remove("done"); }, 1500);
  } catch (e) {
    button.textContent = "Select and copy";
  }
});

// A link to a collapsed section (`<details id="...">`, e.g. "fork before this turn" on a
// session's page) opens that section: a browser only scrolls to it, and a closed section
// shows nothing of what the link promised.
(() => {
  const reveal = () => {
    let target = null;
    try { target = document.getElementById(decodeURIComponent(location.hash.slice(1))); } catch (e) { /* a malformed fragment names nothing */ }
    if (target && target.tagName === "DETAILS") {
      target.open = true;
      target.scrollIntoView({ block: "center" });
    }
  };
  window.addEventListener("hashchange", reveal);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", reveal);
  else reveal();
})();

// Pages that show a state which changes without them (the fleet, the escalations) reload
// themselves: `<main data-reload-after="5000">`. A reload would wipe what a person is typing
// (a filter, a note for Claude), so it is skipped while a field has the focus, while a text
// field holds something that was not sent, while a form is being sent, while the jump palette is
// open, and while the browser is on its way to another page: a reload would end the way there.
(() => {
  const main = document.querySelector("main[data-reload-after]");
  if (!main) return;
  const every = Number(main.dataset.reloadAfter) || 5000;
  let left = -Infinity;   // when the browser last set out for another page; not every one arrives
  addEventListener("beforeunload", () => { left = performance.now(); });
  setInterval(() => {
    const at = document.activeElement;
    const typing = at && ["INPUT", "TEXTAREA", "SELECT"].includes(at.tagName);
    const unsent = [...document.querySelectorAll("input[type=text], textarea")]
      .some((field) => field.value !== field.defaultValue);
    if (typing || unsent || document.querySelector("#palette, #signed-out, body.is-sending")) return;
    if (performance.now() - left < 30000) return;
    location.reload();
  }, every);
})();

// Enter in a note for Claude decides nothing. Without this a browser submits the form with its
// first button, which is "Allow": a note typed before a denial would approve the step.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  const field = event.target;
  if (field instanceof HTMLInputElement && field.name === "note" && field.form
      && field.form.querySelector('button[name="decision"]')) {
    event.preventDefault();
  }
});
