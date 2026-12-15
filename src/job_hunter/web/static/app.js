// A little help in the browser. The server enforces every rule on its own.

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
