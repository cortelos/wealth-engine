// Spending page: click a sub-category to see it month by month with a 12-month average.
(function () {
  const t = window.t || ((s) => s);
  const dialog = document.getElementById("cat-dialog");
  const canvas = document.getElementById("cat-chart");
  if (!dialog || !canvas || !window.Chart) return;
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const label = (ym) => MONTHS[+ym.slice(5) - 1] + " " + ym.slice(2, 4);
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const euro0 = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const COLORS = { expense: "#f47230", income: "#00b894", avg: "#257de0" };
  let chart = null;

  function cell(text, cls) {
    const td = document.createElement("td");
    td.textContent = text;
    if (cls) td.className = cls;
    return td;
  }

  function render(data) {
    document.getElementById("cat-dialog-title").textContent = data.name;
    document.getElementById("cat-dialog-tx").href = data.transactions;
    const pts = data.points;
    const last = pts[pts.length - 1];
    document.getElementById("cat-dialog-sub").textContent = pts.length
      ? (data.kind === "expense" ? t("Spent per month, completed months only. Last 12 months average: %s a month.") : t("Received per month, completed months only. Last 12 months average: %s a month.")).replace("%s", euro.format(last.avg / 100))
      : t("Nothing in this category for the selected accounts.");
    const color = COLORS[data.kind];
    if (chart) chart.destroy();
    chart = new Chart(canvas, {
      data: {
        labels: pts.map((p) => label(p.month)),
        datasets: [
          { type: "line", label: t("12-month average"), data: pts.map((p) => p.avg / 100), borderColor: COLORS.avg, backgroundColor: COLORS.avg,
            borderWidth: 2, pointRadius: 0, pointHoverRadius: 5, tension: 0.25, order: 1,
            segment: { borderDash: (ctx) => (pts[ctx.p1DataIndex].full ? undefined : [5, 4]) } },
          { type: "bar", label: t(data.kind === "expense" ? "Spent that month" : "Received that month"), data: pts.map((p) => p.value / 100), backgroundColor: color,
            borderRadius: 4, borderSkipped: "start", order: 2, maxBarThickness: 18 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { position: "top", align: "start", labels: { usePointStyle: true, boxWidth: 20, color: "#374151" } },
          tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${euro.format(ctx.parsed.y)}` } },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: "#6b7280", maxRotation: 0, autoSkipPadding: 16 } },
          y: { beginAtZero: true, grid: { color: "#eef0f3" }, border: { display: false }, ticks: { color: "#6b7280", callback: (v) => euro0.format(v) } },
        },
      },
    });
    // table view, newest first
    const table = document.createElement("table");
    table.className = "striped";
    const head = table.createTHead().insertRow();
    for (const h of [t("Month"), data.kind === "expense" ? t("Spent") : t("Received"), t("12-month average")]) {
      const th = document.createElement("th");
      th.textContent = h;
      if (h !== t("Month")) th.className = "num";
      head.appendChild(th);
    }
    const body = table.createTBody();
    for (const p of [...pts].reverse()) {
      const tr = body.insertRow();
      tr.append(cell(label(p.month)), cell(euro.format(p.value / 100), "num"), cell(euro.format(p.avg / 100), "num"));
    }
    document.getElementById("cat-table").replaceChildren(table);
  }

  document.addEventListener("click", async function (e) {
    const btn = e.target.closest("button.cat-chart");
    if (btn) {
      e.stopPropagation();
      document.getElementById("cat-dialog-title").textContent = "Loading…";
      dialog.showModal();
      const res = await fetch(`/spending/category/${btn.dataset.category}${window.location.search}`);
      if (res.ok) render(await res.json());
      else document.getElementById("cat-dialog-sub").textContent = t("Couldn't load this category.");
      return;
    }
    if (e.target.closest(".close-dialog") || e.target === dialog) dialog.close();
  });
})();
