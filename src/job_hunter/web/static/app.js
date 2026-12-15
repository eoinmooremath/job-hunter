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

// Markdown editor: a small toolbar and a live preview rendered by the server (same code as the PDF).
(function () {
  var md = document.getElementById("md");
  var preview = document.getElementById("md-preview");
  if (!md || !preview) return;
  var timer = null;
  function refresh() {
    var body = new URLSearchParams();
    body.set("markdown", md.value);
    fetch("/documents/preview", { method: "POST", body: body })
      .then(function (r) { return r.text(); })
      .then(function (html) { preview.innerHTML = html; });  // escaped Markdown rendered by the server
  }
  md.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(refresh, 250); });
  refresh();
  function wrap(before, after) {
    var s = md.selectionStart, e = md.selectionEnd, v = md.value;
    md.value = v.slice(0, s) + before + v.slice(s, e) + after + v.slice(e);
    md.selectionStart = s + before.length; md.selectionEnd = e + before.length;
    md.focus(); md.dispatchEvent(new Event("input"));
  }
  function prefixLines(prefix) {
    var s = md.value.lastIndexOf("\n", md.selectionStart - 1) + 1, e = md.selectionEnd, v = md.value;
    var block = v.slice(s, e).split("\n").map(function (l) { return l.startsWith(prefix) ? l : prefix + l; }).join("\n");
    md.value = v.slice(0, s) + block + v.slice(e);
    md.focus(); md.dispatchEvent(new Event("input"));
  }
  document.querySelectorAll("[data-md]").forEach(function (b) {
    b.addEventListener("click", function () {
      var k = b.dataset.md;
      if (k === "bold") wrap("**", "**");
      else if (k === "italic") wrap("*", "*");
      else if (k === "heading") prefixLines("## ");
      else if (k === "bullet") prefixLines("- ");
    });
  });
  var form = document.getElementById("doc-form");
  var dirty = false;
  md.addEventListener("input", function () { dirty = true; });
  if (form) form.addEventListener("submit", function () { dirty = false; });
  window.addEventListener("beforeunload", function (e) { if (dirty) { e.preventDefault(); e.returnValue = ""; } });
})();

// Attachment pickers: keep the preview, edit and changes links in step with the chosen document.
document.querySelectorAll("select[data-att]").forEach(function (select) {
  var links = select.closest(".att-row").querySelector(".att-links");
  function sync() {
    var ref = select.value, kind = select.dataset.att, email = links.dataset.email;
    var pdf = links.querySelector("[data-link=pdf]"), edit = links.querySelector("[data-link=edit]"),
        diff = links.querySelector("[data-link=diff]");
    pdf.hidden = edit.hidden = !ref;
    diff.hidden = ref.indexOf("doc:") !== 0;
    if (ref) {
      pdf.href = "/documents/pdf?ref=" + encodeURIComponent(ref);
      edit.href = "/documents/new?kind=" + kind + "&base=" + encodeURIComponent(ref) + "&email=" + email;
    }
    if (ref.indexOf("doc:") === 0) diff.href = "/documents/" + ref.slice(4) + "/diff";
  }
  select.addEventListener("change", sync);
  sync();
});
