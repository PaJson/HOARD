// A link to something inside a folded section (#rule-12 on the Rules page) opens the sections around it first.
function openTarget() {
  const target = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
  if (!target || !target.closest("details.fold")) {
    return;
  }
  for (let el = target.parentElement; el; el = el.parentElement) {
    if (el.tagName === "DETAILS") {
      el.open = true;
    }
  }
  target.scrollIntoView();
}
window.addEventListener("hashchange", openTarget);

// Folded sections (the Rules page) start closed and stay as they were left, per page, in localStorage; a section
// marked data-keep (the template's suggestions) is always open. Runs before openTarget, so a link still opens its
// section. A section is known by its heading's id, else its heading's text without the counts.
(function () {
  const folds = Array.from(document.querySelectorAll("details.fold:not([data-keep])"));
  if (!folds.length) {
    return;
  }
  const key = "hoard-folds:" + location.pathname;
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(key) || "{}");
  } catch (e) {
    saved = {};
  }
  function name(fold) {
    const summary = fold.querySelector(":scope > summary");
    const heading = summary.querySelector("[id]");
    return heading ? heading.id : summary.textContent.replace(/\d+/g, "").trim();
  }
  for (const fold of folds) {
    if (saved[name(fold)]) {
      fold.open = true;
    }
    fold.addEventListener("toggle", () => {
      saved[name(fold)] = fold.open;
      localStorage.setItem(key, JSON.stringify(saved));
    });
  }
  // Open all / Close all: every section on the page, sub-sections too.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-folds]");
    if (button) {
      folds.forEach((fold) => { fold.open = button.dataset.folds === "open"; });
    }
  });
})();
document.addEventListener("DOMContentLoaded", openTarget);

// Rule form: the tag is only for an extra, so it is switched off (and not sent) while another role is chosen.
document.addEventListener("change", (event) => {
  const role = event.target.closest("form.rule-form select[name=role]");
  const tag = role && role.form.querySelector("[data-extra-only]");
  if (tag) {
    tag.disabled = role.value !== "extra";
  }
});

// Place form: the hints follow the Layout drop-down. Only the chosen layout's note shows, and a row or text marked
// with data-kind (a space-separated list) only while the chosen layout is of that kind; a hidden field is switched
// off, so it is not sent (the server refuses Read whole for a movie or show layout).
document.addEventListener("change", (event) => {
  const select = event.target.closest("select[data-follow]");
  if (!select) {
    return;
  }
  const kind = select.selectedOptions[0]?.dataset.kind;
  for (const el of select.form.querySelectorAll("[data-layout]")) {
    el.hidden = el.dataset.layout !== select.value;
  }
  for (const el of select.form.querySelectorAll("[data-kind]:not(option)")) {
    el.hidden = !el.dataset.kind.split(" ").includes(kind);
    for (const field of el.querySelectorAll("input, select")) {
      field.disabled = el.hidden;
    }
  }
});

// A filter or sort chosen in the games toolbar applies at once, without a button. Another sort starts in its own
// order, so the kept reversed order goes.
document.addEventListener("change", (event) => {
  const select = event.target.closest("form.toolbar select");
  if (select) {
    if (select.name === "sort") {
      select.form.querySelector("input[data-dir]")?.remove();
    }
    select.form.requestSubmit();
  }
});

// The toolbar sends every field; empty ones and the default title order are left out, so the address is the same
// as the server's own links to that list (Back, bookmarks and the remembered scroll position go by it).
document.addEventListener("htmx:configRequest", (event) => {
  if (!event.detail.elt.matches?.("form.toolbar")) {
    return;
  }
  const data = event.detail.formData;
  for (const [name, value] of Array.from(data.entries())) {
    if (value === "" || (name === "sort" && value === "title")) {
      data.delete(name);
    }
  }
});

// The games toolbar's search applies as you type: half a second after the last key, so a word is typed out
// first; Enter applies at once and the × clears it. Only the list is fetched again (htmx swaps #browse); the field
// itself is kept (hx-preserve), so typing goes on while the list changes. Listeners sit on the document, as the
// form around the field is new after every swap.
let searchTimer = null;
document.addEventListener("input", (event) => {
  const input = event.target.closest("form.toolbar input[data-live]");
  if (input) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => input.form.requestSubmit(), 500);
  }
});
document.addEventListener("submit", (event) => {
  if (event.target.matches("form.toolbar")) {
    clearTimeout(searchTimer);
  }
}, true);
document.addEventListener("click", (event) => {
  if (!event.target.closest("form.toolbar [data-clear]")) {
    return;
  }
  const input = document.querySelector("form.toolbar input[data-live]");
  clearTimeout(searchTimer);
  input.value = "";
  input.focus();
  input.form.requestSubmit();
});

// The start page's search: the × empties the field and brings the category cards back (the field's htmx listens
// for the "search" event).
document.addEventListener("click", (event) => {
  if (!event.target.closest(".start-search [data-clear-start]")) {
    return;
  }
  const input = document.querySelector(".start-search input[name=q]");
  input.value = "";
  input.focus();
  input.dispatchEvent(new Event("search"));
});

// Games page: the list scrolls inside .scroller with the A-Z bar beside it. This keeps the bar's
// letter in step with the list, scrolls to a letter without piling up history entries, and
// remembers the list's position so the browser's back button returns to the same spot.
// The list's own scroller, or null on small screens, where the page itself scrolls and the bar is hidden.
function listScroller() {
  const scroller = document.querySelector(".scroller");
  return scroller && getComputedStyle(scroller).overflowY !== "visible" ? scroller : null;
}

// Leaving the page (to a game) keeps the list's position for this address; a swap of the list does not.
addEventListener("pagehide", () => {
  const scroller = listScroller();
  if (scroller) {
    sessionStorage.setItem("hoard-scroll:" + location.pathname + location.search, String(scroller.scrollTop));
  }
});

// Wire up the list that is on the page now: at load, and again after a filter swapped in a new one (htmx).
function initList(firstLoad) {
  const scroller = listScroller();
  const bar = document.querySelector(".alpha");
  if (!scroller || scroller.dataset.ready) {
    return;
  }
  scroller.dataset.ready = "1";
  const key = "hoard-scroll:" + location.pathname + location.search;

  function top(element) {
    return element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  }

  // The list's sticky header row covers the top of the panel; rows must stop below it (0 in grid view).
  function covered() {
    const head = scroller.querySelector(".lhead");
    return head ? head.offsetHeight : 0;
  }

  // The game a letter in the bar was clicked for, if any.
  let chosen = null;

  // The letter of each game: the id of the last letter anchor at or before it, in page order.
  const games = Array.from(scroller.querySelectorAll("#games > a.game"));
  const letterOf = [];
  let last = null;
  for (const game of games) {
    last = game.id.startsWith("letter-") ? game.id : last;
    letterOf.push(last);
  }

  // The current letter is that of the first game still in view. Asking "which anchor has reached the top" is not
  // enough: in the grid one row can hold the end of one letter and the start of the next, both at the same height.
  function markCurrentLetter() {
    if (!bar || !games.length) {
      return;
    }
    const line = scroller.scrollTop + covered();
    let low = 0;
    let high = games.length - 1;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (top(games[middle]) + games[middle].offsetHeight / 2 <= line) {
        low = middle + 1;
      } else {
        high = middle;
      }
    }
    // The last rows can never reach the top: at the bottom of the list the last game's letter is the current one.
    const atEnd = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2;
    let current = atEnd ? letterOf[games.length - 1] : letterOf[low];
    // A clicked letter stays marked while its row is the top one, even when that row starts with the letter before,
    // and at the bottom while its game is in view (a letter near the end cannot scroll to the top).
    if (chosen && (Math.abs(top(chosen) - top(games[low])) < 2 || (atEnd && top(chosen) >= line))) {
      current = chosen.id;
    }
    for (const link of bar.querySelectorAll("a")) {
      link.classList.toggle("on", link.getAttribute("href") === "#" + current);
    }
  }

  let waiting = false;
  scroller.addEventListener("scroll", () => {
    if (!waiting) {
      waiting = true;
      requestAnimationFrame(() => {
        waiting = false;
        markCurrentLetter();
      });
    }
  });

  if (bar) {
    bar.addEventListener("click", (event) => {
      const link = event.target.closest("a");
      const target = link && document.getElementById(link.getAttribute("href").slice(1));
      if (!target) {
        return;
      }
      event.preventDefault();
      chosen = target;
      const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
      scroller.scrollTo({ top: top(target) - covered() - 8, behavior: reduced ? "auto" : "smooth" });
      // At the bottom of the list there may be nowhere to scroll, so no scroll event: mark the letter now.
      markCurrentLetter();
    });
  }

  // Coming back to the page (Back from a game, a reload) returns to where the list was; a new filter starts at the top.
  const visit = performance.getEntriesByType("navigation")[0];
  const saved = sessionStorage.getItem(key);
  if (firstLoad && saved !== null && visit && (visit.type === "back_forward" || visit.type === "reload")) {
    scroller.style.scrollBehavior = "auto";
    scroller.scrollTop = Number(saved);
    scroller.style.scrollBehavior = "";
  }
  markCurrentLetter();
}
initList(true);
document.addEventListener("htmx:afterSettle", () => {
  initList(false);
  // The kept search field names the list it searches now (another tab: "Search Games (GOG)").
  const form = document.querySelector("form.toolbar[data-search]");
  const input = form && form.querySelector("input[data-live]");
  if (input) {
    input.placeholder = form.dataset.search;
    input.setAttribute("aria-label", form.dataset.search);
  }
});
// A page htmx restores from its history (Back between filters) is a copy that still carries the mark.
document.addEventListener("htmx:historyRestore", () => {
  document.querySelector(".scroller")?.removeAttribute("data-ready");
  initList(false);
});

// The Back button on a game page: if we came straight from that list, go back in the browser history, so the
// scroll position comes back too. Otherwise (a bookmark, a new tab, after Previous / Next) follow the link, which
// carries the list's filters and order.
document.addEventListener("click", (event) => {
  const back = event.target.closest("a[data-back]");
  if (!back) {
    return;
  }
  let from = null;
  try {
    from = new URL(document.referrer);
  } catch (error) {
    from = null;
  }
  const list = new URL(back.href);
  if (from && from.origin === location.origin && from.pathname === list.pathname && from.search === list.search
      && history.length > 1) {
    event.preventDefault();
    history.back();
  }
});

// Game page: the left and right arrow keys go to the previous and next game of the list, unless a field has the
// keyboard or a modifier is held (Alt+Left is the browser's own Back).
document.addEventListener("keydown", (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
      || event.target.closest("input, textarea, select, [contenteditable]")) {
    return;
  }
  const rel = { ArrowLeft: "prev", ArrowRight: "next" }[event.key];
  const link = rel && document.querySelector(`.prevnext a[rel=${rel}]`);
  if (link) {
    link.click();
  }
});

// Badges on or off on every page's posters: a class on the body and #games, no request; remembered in a cookie the server also reads.
document.addEventListener("click", (event) => {
  const button = event.target.closest("#badge-toggle");
  if (!button) {
    return;
  }
  const on = button.getAttribute("aria-pressed") !== "true";
  button.setAttribute("aria-pressed", String(on));
  document.getElementById("games")?.classList.toggle("no-badges", !on);
  document.body.classList.toggle("no-badges", !on);
  document.cookie = "hoard_badges=" + (on ? "on" : "off") + "; path=/; max-age=31536000; samesite=lax";
});

// Grid / List: both show the same games, so the layout is switched here, without asking the server.
// The first game on screen stays where it is, and the choice is remembered in a cookie the server also reads.
document.addEventListener("click", (event) => {
  const choice = event.target.closest("a[data-view]");
  const games = document.getElementById("games");
  if (!choice || !games) {
    return;
  }
  event.preventDefault();
  const scroller = document.querySelector(".scroller");
  const inner = getComputedStyle(scroller).overflowY !== "visible";
  const box = inner ? scroller : document.scrollingElement;
  const edge = () => (inner ? scroller.getBoundingClientRect().top : 0);
  // The list's sticky header row hides the top of the panel; the grid has none (its height is 0).
  const covered = () => {
    const head = inner ? scroller.querySelector(".lhead") : null;
    return head ? head.offsetHeight : 0;
  };
  // Keep the first game that is fully visible below the header, at the same distance from the visible top.
  const hidden = covered();
  const all = Array.from(games.querySelectorAll(".game"));
  const lead = all.find((g) => g.getBoundingClientRect().top >= edge() + hidden - 1);
  // A grid row can hold the end of one letter and the start of the next: prefer the game that starts a letter,
  // so the list opens on the letter the person picked and not on the one before it.
  const row = lead ? all.filter((g) => Math.abs(g.getBoundingClientRect().top - lead.getBoundingClientRect().top) < 2) : [];
  const first = row.find((g) => g.id.startsWith("letter-")) || lead;
  const before = first ? first.getBoundingClientRect().top - edge() - hidden : 0;
  const atTop = box.scrollTop === 0;

  // Only the view changes: the badges switch keeps its class (no-badges), or the badges would come back.
  games.classList.remove("grid", "list");
  games.classList.add(choice.dataset.view);
  for (const link of document.querySelectorAll("a[data-view]")) {
    link.classList.toggle("on", link === choice);
  }
  document.cookie = "hoard_layout=" + choice.dataset.view + "; path=/; max-age=31536000; samesite=lax";

  // At the very top stay at the top (so the list's header row shows); elsewhere keep the same game in place.
  if (first && !atTop) {
    scroller.style.scrollBehavior = "auto";
    box.scrollTop += first.getBoundingClientRect().top - edge() - covered() - before;
    scroller.style.scrollBehavior = "";
  }
  // Let the letter column catch up with the new position.
  scroller.dispatchEvent(new Event("scroll"));
});

// The category drop-down in the top bar (a <details>): a click anywhere else or Escape closes it.
document.addEventListener("click", (event) => {
  for (const menu of document.querySelectorAll("details.catmenu[open]")) {
    if (!menu.contains(event.target)) {
      menu.open = false;
    }
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    for (const menu of document.querySelectorAll("details.catmenu[open]")) {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  }
});

// The folder picker on the Admin page: "Use" puts the folder in the place form's path field and closes the picker.
document.addEventListener("click", (event) => {
  const use = event.target.closest("[data-pick]");
  const close = event.target.closest("[data-pick-close]");
  const box = document.getElementById("pick");
  if ((!use && !close) || !box) {
    return;
  }
  const field = document.getElementById("place-path");
  if (use && field) {
    field.value = use.dataset.pick;
    field.focus();
  }
  box.replaceChildren();
});
