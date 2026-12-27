// Portfolio page: stacked month-end value by class, with the money put in as a dashed line.
(function () {
  const t = window.t || ((s) => s);
  const el = document.getElementById("pf-data");
  const canvas = document.getElementById("pf-chart");
  if (!el || !canvas || !window.Chart) return;
  const data = JSON.parse(el.textContent);
  const COLORS = { real_estate: "#257de0", brokers: "#f47230", crypto: "#00b894", metals: "#f2a600" };
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const label = (ym) => MONTHS[+ym.slice(5) - 1] + " " + ym.slice(2, 4);
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const text = getComputedStyle(document.body).getPropertyValue("--pico-muted-color") || "#666";
  let chart = null;

  function slice(n) {
    const from = n ? Math.max(0, data.months.length - n) : 0;
    return {
      months: data.months.slice(from),
      classes: data.classes.map((c) => ({ ...c, values: c.values.slice(from) })),
      put_in: data.put_in.slice(from),
    };
  }

  function draw(n) {
    const d = slice(n);
    const datasets = d.classes.map((c) => ({
      type: "line",
      label: c.label,
      data: c.values.map((v) => v / 100),
      backgroundColor: COLORS[c.key],
      borderColor: COLORS[c.key],
      borderWidth: 2,
      pointRadius: 0,
      fill: true,
      stack: "value",
      tension: 0.2,
    }));
    datasets.push({
      type: "line",
      label: t("Money put in"),
      data: d.put_in.map((v) => v / 100),
      borderColor: "#444",
      borderDash: [6, 4],
      borderWidth: 2,
      pointRadius: 0,
      fill: false,
      stack: "put_in",
    });
    if (chart) chart.destroy();
    chart = new Chart(canvas, {
      data: { labels: d.months.map(label), datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          x: { grid: { display: false }, ticks: { maxTicksLimit: 12, color: text } },
          y: { stacked: true, ticks: { callback: (v) => euro.format(v), color: text } },
        },
        plugins: {
          legend: { position: "bottom" },
          tooltip: {
            callbacks: {
              label: (c) => `${c.dataset.label}: ${euro.format(c.parsed.y)}`,
              footer: (items) => {
                const total = items.filter((i) => i.dataset.stack === "value").reduce((a, i) => a + i.parsed.y, 0);
                return t("Total value") + ": " + euro.format(total);
              },
            },
          },
        },
      },
    });
    table(d);
  }

  function table(d) {
    const box = document.getElementById("pf-table");
    const tbl = document.createElement("table");
    tbl.className = "striped";
    const head = tbl.createTHead().insertRow();
    [t("Month"), ...d.classes.map((c) => c.label), t("Total"), t("Money put in")].forEach((h, i) => {
      const th = document.createElement("th");
      th.textContent = h;
      if (i) th.className = "num";
      head.appendChild(th);
    });
    const body = tbl.createTBody();
    for (let i = d.months.length - 1; i >= 0; i--) {
      const r = body.insertRow();
      const cells = [label(d.months[i])];
      let total = 0;
      d.classes.forEach((c) => { cells.push(euro.format(c.values[i] / 100)); total += c.values[i]; });
      cells.push(euro.format(total / 100), euro.format(d.put_in[i] / 100));
      cells.forEach((v, j) => { const td = r.insertCell(); td.textContent = v; if (j) td.className = "num"; });
    }
    box.replaceChildren(tbl);
  }

  document.querySelectorAll("[data-range]").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("[data-range]").forEach((x) => x.setAttribute("aria-pressed", x === b ? "true" : "false"));
      draw(+b.dataset.range);
    })
  );
  const toggle = document.getElementById("pf-table-toggle");
  toggle.addEventListener("click", () => {
    const box = document.getElementById("pf-table");
    box.hidden = !box.hidden;
    toggle.textContent = box.hidden ? t("Show as a table") : t("Hide the table");
  });
  draw(0);
})();
