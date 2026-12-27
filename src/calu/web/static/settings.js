// The settings page (templates/settings.html): which pane is shown, the search, what is unsaved,
// "Reset", and editors that grow with their text. Without JavaScript every pane is shown, one
// below the other. With it, an inline script of the template sets the class `st-js`, which
// hides the panes until this file shows one. Saving needs JavaScript in any case, because
// every change carries the login's key (calu.js adds it).
(() => {
  const root = document.getElementById("st");
  const form = document.getElementById("st-form");
  const panes = [...root.querySelectorAll(".st-pane")];
  const links = [...root.querySelectorAll(".st-nav a[data-pane]")];
  const rows = [...root.querySelectorAll(".st-row")];
  const search = document.getElementById("st-search");
  const results = document.getElementById("st-results");
  const empty = document.getElementById("st-empty");
  const saveBar = document.getElementById("st-save");
  const paneOf = (id) => panes.find((pane) => pane.id === id);
  let active = "";

  // ---- editors grow with their text, up to the CSS max-height
  const fit = (area) => {
    if (!area.offsetParent) return; // hidden: sized when its pane is shown
    const at = scrollY;
    area.style.height = "auto";
    area.style.height = `${area.scrollHeight + 2}px`;
    // The page was shorter for a moment, and the browser may have scrolled up for that.
    if (scrollY !== at) scrollTo(0, at);
  };
  const fitAll = () => root.querySelectorAll(".st-editor textarea").forEach(fit);

  // ---- one pane at a time
  const show = (id, { scroll = true } = {}) => {
    if (!paneOf(id)) id = panes[0].id;
    active = id;
    for (const pane of panes) pane.classList.toggle("is-active", pane.id === id);
    for (const link of links) link.setAttribute("aria-current", String(link.dataset.pane === id));
    links.find((link) => link.dataset.pane === id)?.scrollIntoView({ block: "nearest", inline: "nearest" });
    try { sessionStorage.setItem("calu-settings-pane", id); } catch (e) { /* storage blocked */ }
    fitAll();
    if (scroll) scrollTo(0, 0);
  };
  const remembered = () => {
    try { return sessionStorage.getItem("calu-settings-pane") || ""; } catch (e) { return ""; }
  };
  const fromHash = () => decodeURIComponent(location.hash.slice(1));
  addEventListener("hashchange", () => { clearSearch(); show(fromHash()); });
  root.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-pane], a[data-goto]");
    if (!link) return;
    // Also when the hash does not change: leave the search and go to the pane.
    clearSearch();
    show(link.dataset.pane || link.dataset.goto);
  });

  // ---- search across every pane
  const applySearch = () => {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const searching = words.length > 0;
    root.classList.toggle("is-searching", searching);
    let shown = 0;
    for (const row of rows) {
      const match = !searching || words.every((word) => row.dataset.search.includes(word));
      row.hidden = !match;
      shown += match ? 1 : 0;
    }
    for (const group of root.querySelectorAll(".st-group")) {
      group.hidden = searching && !group.querySelector(".st-row:not([hidden])");
    }
    for (const pane of panes) {
      const any = Boolean(pane.querySelector(".st-row:not([hidden])"));
      pane.classList.toggle("has-match", searching && any);
      links.find((link) => link.dataset.pane === pane.id)?.classList.toggle("is-nomatch", searching && !any);
    }
    results.hidden = !searching || shown === 0;
    results.textContent = `${shown} setting${shown === 1 ? "" : "s"} match “${search.value.trim()}”`;
    empty.hidden = !searching || shown !== 0;
    fitAll();
  };
  const clearSearch = () => {
    if (!search.value) return;
    search.value = "";
    applySearch();
  };
  search.addEventListener("input", applySearch);
  document.getElementById("st-clear").addEventListener("click", () => { clearSearch(); search.focus(); });

  // ---- what is unsaved
  const controls = [...form.elements].filter((el) => el.name && el.type !== "hidden" && el.type !== "submit");
  const valueOf = (el) => (el.type === "checkbox" ? String(el.checked) : el.value);
  const initial = new Map(controls.map((el) => [el, valueOf(el)]));
  const pendingReset = (row) => form.querySelector(`input[name="_reset"][value="${CSS.escape(row.dataset.field)}"]`);
  const refresh = () => {
    const dirtyPanes = new Map();
    let dirty = 0;
    for (const el of controls) {
      const row = el.closest(".st-row");
      // A value the last save refused, or a pending "Reset", is still only in this page: it counts
      // as unsaved, so that it can be saved again and leaving the page asks first.
      const changed = valueOf(el) !== initial.get(el) || Boolean(row && pendingReset(row))
        || Boolean(row && row.classList.contains("has-error") && row.dataset.field === el.name);
      row?.classList.toggle("is-dirty", changed);
      if (!changed) continue;
      dirty += 1;
      const pane = el.closest(".st-pane");
      dirtyPanes.set(pane.id, pane.dataset.title);
    }
    for (const link of links) link.querySelector(".st-dot").hidden = !dirtyPanes.has(link.dataset.pane);
    document.getElementById("st-dirty-count").textContent = dirty;
    document.getElementById("st-dirty-word").textContent = dirty === 1 ? "change" : "changes";
    document.getElementById("st-dirty-where").textContent = dirty ? `in ${[...dirtyPanes.values()].join(", ")}` : "";
    saveBar.hidden = dirty === 0;
  };
  form.addEventListener("input", (event) => {
    // Typing into a field takes back a pending "Reset" of it.
    const row = event.target.closest(".st-row");
    if (row && event.isTrusted) pendingReset(row)?.remove();
    if (event.target.matches(".st-editor textarea")) fit(event.target);
    refresh();
  });
  form.addEventListener("change", refresh);

  // ---- model fields: a list of known models that fills the text field, which stays free
  const OTHER = "__other__";
  const syncModel = (select) => {
    const input = document.getElementById(select.dataset.modelFor);
    const known = [...select.options].some((option) => option.value === input.value);
    select.value = known ? input.value : OTHER;
    // The text field shows only for a model the list does not have; for a listed one the
    // string behind the entry is shown instead (nothing for the default, which has none).
    input.hidden = known;
    const id = select.parentElement.querySelector("[data-model-id]");
    id.textContent = input.value;
    id.hidden = !known || !input.value;
  };
  const modelSelects = [...root.querySelectorAll("select[data-model-for]")];
  for (const select of modelSelects) {
    const input = document.getElementById(select.dataset.modelFor);
    select.addEventListener("change", () => {
      if (select.value === OTHER) {
        input.hidden = false;
        select.parentElement.querySelector("[data-model-id]").hidden = true;
        input.focus();
        input.select();
      } else {
        input.value = select.value;
        syncModel(select);
      }
      refresh();
    });
    // Typing a listed model by hand selects it in the list when the field is left.
    input.addEventListener("change", () => syncModel(select));
    syncModel(select);
  }
  const syncModels = () => modelSelects.forEach(syncModel);

  // ---- "Reset": show the inherited value and ask the server to drop the stored one
  root.addEventListener("click", (event) => {
    const button = event.target.closest("[data-reset]");
    if (!button) return;
    const row = button.closest(".st-row");
    const el = controls.find((control) => control.name === button.dataset.reset);
    if (el.type === "checkbox") el.checked = row.dataset.base === "true";
    else el.value = row.dataset.base;
    if (!pendingReset(row)) {
      const marker = document.createElement("input");
      marker.type = "hidden";
      marker.name = "_reset";
      marker.value = row.dataset.field;
      form.append(marker);
    }
    if (el.matches("textarea")) fit(el);
    syncModels();
    refresh();
  });

  // ---- "Use the present version": an older shipped text, unchanged, gets the present one
  // in its editor (agent/records/PLAN.md D248); Save stores it like any edit. Like typing, it
  // takes back a pending "Reset", with which Save would remove the stored text instead.
  root.addEventListener("click", (event) => {
    const button = event.target.closest("[data-use-shipped]");
    if (!button) return;
    const name = button.dataset.useShipped;
    const source = [...root.querySelectorAll("template[data-shipped-text]")]
      .find((template) => template.dataset.shippedText === name);
    const el = controls.find((control) => control.name === name);
    if (!source || !el) return;
    el.value = source.content.textContent;
    pendingReset(button.closest(".st-row"))?.remove();
    if (el.matches("textarea")) fit(el);
    refresh();
  });

  // ---- "Discard": back to the stored values. After a refused save the page holds the refused
  // text in place of the stored one, so it is loaded again. The address has no fragment: the
  // page's own address with one would only scroll. The pane is the remembered one (`show`).
  let leaving = false;
  document.getElementById("st-discard").addEventListener("click", () => {
    if (form.querySelector(".st-row.has-error")) {
      leaving = true;
      location.href = form.action.split("#")[0];
      return;
    }
    form.reset();
    form.querySelectorAll('input[name="_reset"]').forEach((marker) => marker.remove());
    fitAll();
    syncModels();
    refresh();
  });

  // ---- a value the browser refuses (3.5 in a field for whole numbers)
  // The browser then sends nothing and shows its message at the first such field, but only if the
  // field is visible. A pane that is not shown hides it, and "Save" did nothing without a word. So
  // the field's pane is shown first: the browser looks for the field after these events.
  form.addEventListener("invalid", () => {
    const first = controls.find((el) => el.willValidate && !el.validity.valid);
    const pane = first?.closest(".st-pane");
    if (!pane) return;
    clearSearch();
    if (pane.id !== active) show(pane.id);
  }, true); // `invalid` does not bubble

  // ---- saving, leaving, the scope and the keyboard
  form.addEventListener("submit", () => {
    leaving = true;
    // The pane to come back to: a redirect keeps the fragment of the URL that was posted to.
    form.action = `${form.action.split("#")[0]}#${active}`;
  });
  addEventListener("beforeunload", (event) => {
    if (!leaving && !saveBar.hidden) { event.preventDefault(); event.returnValue = ""; }
  });
  document.getElementById("st-scope").addEventListener("change", (event) => {
    location.href = `${event.target.value}#${active}`;
  });
  addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "s") {
      event.preventDefault();
      if (!saveBar.hidden) form.requestSubmit(document.getElementById("st-submit"));
    } else if (event.key === "/" && !event.target.closest("input, textarea, select")) {
      event.preventDefault();
      search.focus();
    } else if (event.key === "Escape" && event.target === search) {
      clearSearch();
    }
  });
  // Also when a phone is turned or opens its keyboard: the editor in use stays in view.
  addEventListener("resize", () => {
    fitAll();
    document.activeElement?.closest(".st-editor")?.scrollIntoView({ block: "nearest" });
  });

  show(root.dataset.open || fromHash() || remembered(), { scroll: false });
  refresh();
})();
