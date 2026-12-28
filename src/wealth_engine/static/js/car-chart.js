// Car page: battery range readings over time.
(function () {
  const el = document.getElementById("range-data");
  const canvas = document.getElementById("range-chart");
  if (!el || !canvas || !window.Chart) return;
  const t = window.t || ((s) => s);
  const d = JSON.parse(el.textContent);
  const text = getComputedStyle(document.body).getPropertyValue("--pico-muted-color") || "#666";
  // Fixed left range, so the right axis (% of the first reading) lines up with it.
  const first = d.km[0] || 1;
  const lo = Math.floor((Math.min(...d.km) - 5) / 5) * 5;
  const hi = Math.ceil((Math.max(...d.km) + 5) / 5) * 5;
  const pct = (km) => (km / first) * 100;
  const num1 = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { maximumFractionDigits: 1 });
  const fmt = new Intl.DateTimeFormat(window.I18N_LOCALE || "en-IE", { month: "short", year: "2-digit" });
  new Chart(canvas, {
    type: "line",
    data: {
      labels: d.dates.map((x) => fmt.format(new Date(x))),
      datasets: [{ label: t("Battery range"), data: d.km, borderColor: "#257de0", backgroundColor: "#257de0", borderWidth: 2, pointRadius: 3, tension: 0.2 }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => `${c.parsed.y} km (${num1.format(pct(c.parsed.y))}%)` } } },
      scales: { x: { grid: { display: false }, ticks: { color: text } }, y: { min: lo, max: hi, ticks: { callback: (v) => v + " km", color: text } },
        y1: {
          position: "right",
          min: pct(lo),
          max: pct(hi),
          grid: { drawOnChartArea: false },
          ticks: { callback: (v) => num1.format(v) + "%", color: text },
          title: { display: true, text: t("% of first reading"), color: text },
        },
      },
    },
  });
})();

// Car page: km per year, running costs per month (with / without energy), maintenance.
(function () {
  const el = document.getElementById("car-trends");
  if (!el || !window.Chart) return;
  const t = window.t || ((s) => s);
  const d = JSON.parse(el.textContent);
  const text = getComputedStyle(document.body).getPropertyValue("--pico-muted-color") || "#666";
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const labels = d.months.map((ym) => MONTHS[+ym.slice(5) - 1] + " " + ym.slice(2, 4));
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const num = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { maximumFractionDigits: 0 });
  const BLUE = "#257de0", ORANGE = "#f47230", GRAY = "#b9bec6", GREEN = "#00b894";
  const line = (label, data, color, extra) => ({
    type: "line", label, data, borderColor: color, backgroundColor: color,
    borderWidth: 2, pointRadius: 0, tension: 0.2, spanGaps: false, ...extra,
  });
  const base = (fmt, legend) => ({
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { display: legend, position: "bottom" },
      tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(c.parsed.y)}` } },
    },
    scales: {
      x: { grid: { display: false }, ticks: { maxTicksLimit: 8, color: text } },
      y: { beginAtZero: true, ticks: { callback: (v) => fmt(v), color: text } },
    },
  });
  const km = (v) => num.format(v) + " km";

  const kmCanvas = document.getElementById("car-km-chart");
  if (kmCanvas) {
    const opts = base(km, true);
    opts.scales.y.title = { display: true, text: t("Last 12 months"), color: text };
    opts.scales.y1 = {
      position: "right",
      beginAtZero: true,
      grid: { drawOnChartArea: false },
      ticks: { callback: (v) => km(v), color: text },
      title: { display: true, text: t("Per month"), color: text },
    };
    new Chart(kmCanvas, {
      data: {
        labels,
        datasets: [
          line(t("Last 12 months"), d.km_year, BLUE, { order: 0 }),
          { type: "bar", label: t("Per month"), data: d.km_month, backgroundColor: GRAY, borderRadius: 4, yAxisID: "y1", order: 1 },
        ],
      },
      options: opts,
    });
  }
  const costCanvas = document.getElementById("car-cost-chart");
  if (costCanvas) {
    new Chart(costCanvas, {
      data: {
        labels,
        datasets: [
          line(t("With energy"), d.with.map((v) => (v == null ? null : v / 100)), BLUE),
          line(t("Without energy"), d.without.map((v) => (v == null ? null : v / 100)), ORANGE),
          ...(d.with_amort.length
            ? [line(t("With amortisation (right)"), d.with_amort.map((v) => (v == null ? null : v / 100)), GREEN, { yAxisID: "y1", borderDash: [6, 4] })]
            : []),
        ],
      },
      options: (() => {
        const o = base((v) => euro.format(v), true);
        if (d.with_amort.length) {
          o.scales.y1 = { position: "right", beginAtZero: true, grid: { drawOnChartArea: false }, ticks: { callback: (v) => euro.format(v), color: text } };
        }
        return o;
      })(),
    });
  }
  const maintCanvas = document.getElementById("car-maint-chart");
  if (maintCanvas) {
    new Chart(maintCanvas, {
      data: {
        labels,
        datasets: [
          line(t("12-month average"), d.maint_avg.map((v) => (v == null ? null : v / 100)), ORANGE, { order: 0 }),
          { type: "bar", label: t("That month"), data: d.maint.map((v) => v / 100), backgroundColor: GRAY, borderRadius: 4, order: 1 },
        ],
      },
      options: base((v) => euro.format(v), true),
    });
  }
})();

// Car page: costs by type over the last 12 months (donut).
(function () {
  const el = document.getElementById("car-trends");
  const canvas = document.getElementById("car-pie-chart");
  if (!el || !canvas || !window.Chart) return;
  const p = JSON.parse(el.textContent).pie;
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#8e5ed8", "#d63c3c", "#4fb3d9", "#8a8f98"];
  const total = p.values.reduce((a, b) => a + b, 0) || 1;
  new Chart(canvas, {
    type: "doughnut",
    data: {
      labels: p.labels,
      datasets: [{
        data: p.values.map((v) => v / 100),
        backgroundColor: p.labels.map((_, i) => COLORS[Math.min(i, COLORS.length - 1)]),
        borderColor: getComputedStyle(document.body).backgroundColor || "#fff",
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "60%",
      plugins: {
        legend: {
          position: "right",
          labels: {
            generateLabels: (chart) =>
              Chart.overrides.doughnut.plugins.legend.labels.generateLabels(chart).map((item, i) => ({
                ...item,
                text: `${item.text} · ${euro.format(p.values[i] / 100)} (${Math.round((p.values[i] / total) * 100)}%)`,
              })),
          },
        },
        tooltip: { callbacks: { label: (c) => `${c.label}: ${euro.format(c.parsed)} (${Math.round((c.parsed * 100 / total) * 100)}%)` } },
      },
    },
  });
})();
