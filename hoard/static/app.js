// A filter or sort chosen in the games toolbar applies at once, without a button.
document.addEventListener("change", (event) => {
  const select = event.target.closest("form.toolbar select");
  if (select) {
    select.form.requestSubmit();
  }
});

// Games page: the list scrolls inside .scroller with the A-Z bar beside it. This keeps the bar's
// letter in step with the list, scrolls to a letter without piling up history entries, and
// remembers the list's position so the browser's back button returns to the same spot.
(function () {
  const scroller = document.querySelector(".scroller");
  const bar = document.querySelector(".alpha");
  // On small screens the page itself scrolls and the bar is hidden; there is nothing to do.
  if (!scroller || getComputedStyle(scroller).overflowY === "visible") {
    return;
  }
  const key = "hoard-scroll:" + location.pathname + location.search;
  const anchors = Array.from(scroller.querySelectorAll('[id^="letter-"]'));

  function top(element) {
    return element.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
  }

  function markCurrentLetter() {
    if (!bar) {
      return;
    }
    let current = anchors.length ? anchors[0].id : null;
    for (const anchor of anchors) {
      if (top(anchor) - scroller.scrollTop <= 24) {
        current = anchor.id;
      }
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
      const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
      scroller.scrollTo({ top: top(target) - 8, behavior: reduced ? "auto" : "smooth" });
    });
  }

  addEventListener("pagehide", () => sessionStorage.setItem(key, String(scroller.scrollTop)));
  const visit = performance.getEntriesByType("navigation")[0];
  const saved = sessionStorage.getItem(key);
  if (saved !== null && visit && (visit.type === "back_forward" || visit.type === "reload")) {
    scroller.style.scrollBehavior = "auto";
    scroller.scrollTop = Number(saved);
    scroller.style.scrollBehavior = "";
  }
  markCurrentLetter();
})();
