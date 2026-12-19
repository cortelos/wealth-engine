// Searchable category fields: the visible text box (.cat-pick) picks a name from
// <datalist id="category-options">; the hidden .cat-id right after it carries the id.
// Boxes with hx-post save straight away (via the "pick" event).
(function () {
  function categoryId(text) {
    for (const o of document.getElementById("category-options").options) {
      if (o.value === text) return o.dataset.id;
    }
    return null;
  }
  document.addEventListener("change", function (e) {
    const box = e.target;
    if (!box.matches(".cat-pick")) return;
    const hidden = box.nextElementSibling;
    const text = box.value.trim();
    const id = text === "" ? "" : categoryId(text);
    if (id === null) {  // not a known category: put the old value back
      box.value = box.defaultValue;
      box.classList.add("cat-invalid");
      setTimeout(() => box.classList.remove("cat-invalid"), 1200);
      return;
    }
    hidden.value = id;
    if (box.hasAttribute("hx-post")) htmx.trigger(box, "pick");
  });
})();
