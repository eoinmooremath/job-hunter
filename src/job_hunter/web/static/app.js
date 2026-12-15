// A little help in the browser. The server enforces every rule on its own; every page works without this.

// A draft with warnings: the approve buttons wait for the "I've checked these" tick.
document.querySelectorAll("form.draft-form").forEach(function (form) {
  var box = form.querySelector(".checked-box");
  if (!box) return;
  var buttons = form.querySelectorAll("button.needs-check");
  function sync() { buttons.forEach(function (b) { b.disabled = !box.checked; }); }
  box.addEventListener("change", sync);
  sync();
});

// Ask before destructive or real actions.
document.querySelectorAll("form.confirm").forEach(function (form) {
  form.addEventListener("submit", function (event) {
    if (!window.confirm(form.dataset.confirm || "Are you sure?")) event.preventDefault();
  });
});
document.querySelectorAll("button.confirm-btn").forEach(function (button) {
  button.addEventListener("click", function (event) {
    if (!window.confirm(button.dataset.confirm || "Are you sure?")) event.preventDefault();
  });
});

// Theme: auto (follow the OS), light or dark, remembered in this browser.
(function () {
  var buttons = document.querySelectorAll("[data-theme-choice]");
  function current() { try { return localStorage.getItem("jh-theme") || "auto"; } catch (e) { return "auto"; } }
  function apply(choice) {
    if (choice === "light" || choice === "dark") document.documentElement.dataset.theme = choice;
    else delete document.documentElement.dataset.theme;
    buttons.forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.themeChoice === choice)); });
  }
  buttons.forEach(function (b) {
    b.addEventListener("click", function () {
      try { localStorage.setItem("jh-theme", b.dataset.themeChoice); } catch (e) {}
      apply(b.dataset.themeChoice);
    });
  });
  apply(current());
})();

// Chart tooltips: any mark with data-tip="Title|label:value|label:value". Text only, never HTML.
(function () {
  var tip = document.getElementById("tip");
  if (!tip) return;
  function show(el, x, y) {
    var parts = (el.getAttribute("data-tip") || "").split("|");
    tip.textContent = "";
    var head = document.createElement("strong");
    head.textContent = parts[0];
    tip.appendChild(head);
    parts.slice(1).forEach(function (part) {
      var i = part.indexOf(":");
      var row = document.createElement("div");
      row.className = "row";
      var key = el.getAttribute("data-key");
      if (key) {
        var k = document.createElement("span");
        k.className = "k";
        k.style.background = getComputedStyle(document.documentElement).getPropertyValue(key);
        row.appendChild(k);
      }
      var label = document.createElement("span");
      label.textContent = i >= 0 ? part.slice(0, i) : part;
      row.appendChild(label);
      if (i >= 0) {
        var value = document.createElement("b");
        value.textContent = part.slice(i + 1);
        row.appendChild(value);
      }
      tip.appendChild(row);
    });
    tip.style.display = "block";
    var w = tip.offsetWidth, h = tip.offsetHeight;
    tip.style.left = Math.min(window.innerWidth - w - 8, x + 14) + "px";
    tip.style.top = Math.max(8, y - h - 10) + "px";
  }
  function hide() { tip.style.display = "none"; }
  document.querySelectorAll("[data-tip]").forEach(function (el) {
    el.addEventListener("pointermove", function (e) { show(el, e.clientX, e.clientY); });
    el.addEventListener("pointerleave", hide);
    el.addEventListener("focus", function () { var r = el.getBoundingClientRect(); show(el, r.right, r.top); });
    el.addEventListener("blur", hide);
  });
})();

// Review queue keyboard: j / k move between drafts, e edits the body, s saves, a approves, ? shows help.
(function () {
  var cards = Array.prototype.slice.call(document.querySelectorAll("article.card[id^='email-']"));
  if (!cards.length) return;
  var index = Math.max(0, cards.findIndex(function (c) { return "#" + c.id === location.hash; }));
  function focusCard(i) {
    index = Math.max(0, Math.min(cards.length - 1, i));
    cards.forEach(function (c, n) { c.classList.toggle("current", n === index); });
    cards[index].scrollIntoView({ block: "start", behavior: "smooth" });
    history.replaceState(null, "", "#" + cards[index].id);
  }
  function press(selector) {
    var button = cards[index].querySelector(selector);
    if (button && !button.disabled) button.click();
  }
  document.addEventListener("keydown", function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
    if (e.key === "Escape" && typing) { e.target.blur(); return; }
    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === "j") { focusCard(index + 1); e.preventDefault(); }
    else if (e.key === "k") { focusCard(index - 1); e.preventDefault(); }
    else if (e.key === "e") { var body = cards[index].querySelector("textarea"); if (body) { body.focus(); e.preventDefault(); } }
    else if (e.key === "s") { press("button[value='save']"); }
    else if (e.key === "a") { press("button[value='approve']"); }
    else if (e.key === "?") { var help = document.getElementById("kbd-help"); if (help) help.hidden = !help.hidden; }
  });
  if (location.hash) focusCard(index); else cards[0].classList.add("current");
})();

// Wide tables scroll inside their own box instead of pushing the whole page sideways.
document.querySelectorAll("main table.plain").forEach(function (table) {
  if (table.parentElement.classList.contains("table-scroll")) return;
  var box = document.createElement("div");
  box.className = "table-scroll";
  if (table.classList.contains("narrow")) box.classList.add("narrow");
  table.parentNode.insertBefore(box, table);
  box.appendChild(table);
});
