// Confirm risky actions, and stop a double click from sending a form twice.
document.addEventListener("submit", (ev) => {
  const form = ev.target;
  if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) { ev.preventDefault(); return; }
  if (form.method === "post") setTimeout(() => form.querySelectorAll("button").forEach((b) => (b.disabled = true)), 0);
});
// The digital twin takes a few seconds, so say that it is working.
document.querySelectorAll("form[data-wait]").forEach((form) => form.addEventListener("submit", () => {
  const b = form.querySelector("button"); b.dataset.was = b.textContent; b.textContent = form.dataset.wait; b.setAttribute("aria-busy", "true");
}));
window.addEventListener("pageshow", () => document.querySelectorAll("[aria-busy]").forEach((b) => { b.textContent = b.dataset.was; b.removeAttribute("aria-busy"); }));
window.addEventListener("pageshow", () => document.querySelectorAll("form button:disabled").forEach((b) => (b.disabled = false)));

// Click a column heading to sort.
document.querySelectorAll("table[data-sortable]").forEach((table) => {
  table.querySelectorAll("th").forEach((th, col) => {
    if (th.textContent === "Actions") return;
    const button = document.createElement("button");
    button.type = "button"; button.textContent = th.textContent;
    th.replaceChildren(button);
    button.addEventListener("click", () => {
      const up = th.getAttribute("aria-sort") !== "ascending";
      table.querySelectorAll("th").forEach((h) => h.removeAttribute("aria-sort"));
      th.setAttribute("aria-sort", up ? "ascending" : "descending");
      const key = (row) => row.cells[col].dataset.sort ?? row.cells[col].textContent.trim();
      const rows = [...table.tBodies[0].rows].sort((a, b) => {
        const x = key(a), y = key(b), nx = Number(x), ny = Number(y);
        const order = x !== "" && y !== "" && !isNaN(nx) && !isNaN(ny) ? nx - ny : x.localeCompare(y);
        return up ? order : -order;
      });
      table.tBodies[0].append(...rows);
    });
  });
});

// Chart tooltips.
document.querySelectorAll(".plot").forEach((plot) => {
  const tip = plot.querySelector(".tip"), svg = plot.querySelector("svg");
  if (!("fromStart" in plot.dataset)) plot.scrollLeft = plot.scrollWidth;   // on a phone, start at the latest month
  plot.addEventListener("pointerover", (ev) => {
    const hit = ev.target.closest(".hit");
    if (!hit) return;
    const scale = svg.clientWidth / svg.viewBox.baseVal.width;
    tip.textContent = hit.dataset.tip; tip.hidden = false;
    const half = tip.offsetWidth / 2;
    tip.style.left = Math.min(Math.max(hit.dataset.x * scale, half), svg.clientWidth - half) + "px";
    tip.style.top = Math.max(hit.dataset.y * scale, 34) + "px";
  });
  plot.addEventListener("pointerleave", () => (tip.hidden = true));
});
