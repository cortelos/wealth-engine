// Home: trend charts under each card. Lines for net worth and debt; monthly bars with a
// 12-month moving average for balance, income and expenses; 12-month growth vs target.
(function () {
  const t = window.t || ((s) => s);
  const el = document.getElementById("home-charts");
  if (!el || !window.Chart) return;
  const charts = JSON.parse(el.textContent);
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const label = (ym) => MONTHS[+ym.slice(5) - 1] + " " + ym.slice(2, 4);
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const PT = (window.I18N_LOCALE || "").startsWith("pt");
  const short = (v) => {
    const a = Math.abs(v);
    let s = a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? Math.round(a / 1e3) + "k" : String(Math.round(a));
    if (PT) return (v < 0 ? "−" : "") + s.replace(".", ",") + " €";
    return (v < 0 ? "−€" : "€") + s;
  };
  const BLUE = "#257de0", ORANGE = "#f47230", GRAY = "#8a8f98", GREEN = "#00b894", RED = "#d63c3c";

  const SLICES = [BLUE, ORANGE, GREEN, "#f2a600", "#8e5ed8"];
  function donut(canvas, c) {
    const total = c.values.reduce((a, b) => a + b, 0) || 1;
    const share = (v) => Math.round((v / total) * 100) + "%";
    const colors = c.months.map((l, i) => (c.has_other && i === c.months.length - 1 ? GRAY : SLICES[i % SLICES.length]));
    new Chart(canvas, {
      type: "doughnut",
      data: {
        labels: c.months,
        datasets: [{
          data: c.values.map((v) => v / 100),
          backgroundColor: colors,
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
            position: "bottom",
            labels: {
              boxWidth: 10,
              font: { size: 11 },
              generateLabels: (chart) =>
                Chart.overrides.doughnut.plugins.legend.labels.generateLabels(chart).map((item, i) => ({
                  ...item,
                  text: `${c.months[i]} · ${share(c.values[i])}`,
                })),
            },
          },
          tooltip: { callbacks: { label: (x) => `${x.label}: ${euro.format(x.parsed)} (${share(c.values[x.dataIndex])})` } },
        },
      },
    });
  }

  document.querySelectorAll("canvas[data-chart]").forEach((canvas) => {
    const c = charts[+canvas.dataset.chart];
    if (c.kind === "donut") return donut(canvas, c);
    const labels = c.months.map(label);
    const growth = c.kind === "growth";
    const pct = (v) => (v > 0 ? "+" : "") + Number(v).toFixed(1).replace(".", PT ? "," : ".") + "%";
    const datasets = growth
      ? [
          { type: "line", label: t("12-month growth"), data: c.values, borderColor: BLUE, borderWidth: 2, pointRadius: 0, tension: 0.15, spanGaps: false },
          { type: "line", label: t("Growth in €"), data: c.amounts.map((v) => v / 100), yAxisID: "y2", borderColor: ORANGE, borderWidth: 2, pointRadius: 0, tension: 0.15 },
          { type: "line", label: t("Target %s%").replace("%s", c.target), data: c.values.map(() => c.target), borderColor: GRAY, borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
        ]
      : c.kind === "bars"
        ? [
            {
              type: "bar",
              label: c.label || t("Spent"),
              data: c.values.map((v) => v / 100),
              backgroundColor: c.color === "signed" ? c.values.map((v) => (v < 0 ? RED : GREEN)) : c.color === "green" ? GREEN : ORANGE,
              borderRadius: 2,
              order: 2,
            },
            { type: "line", label: t("12-month average"), data: c.avg.map((v) => (v == null ? null : v / 100)), borderColor: BLUE, borderWidth: 2, pointRadius: 0, order: 1, spanGaps: false },
          ]
        : [
            { type: "line", label: t("Value"), data: c.values.map((v) => v / 100), borderColor: BLUE, backgroundColor: "rgba(37,125,224,0.12)", fill: true, borderWidth: 2, pointRadius: 0, tension: 0.15 },
          ];
    new Chart(canvas, {
      data: { labels, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        scales: {
          x: { grid: { display: false }, ticks: { maxTicksLimit: 5, maxRotation: 0, font: { size: 10 } } },
          y: { beginAtZero: growth || c.kind === "bars", ticks: { maxTicksLimit: 4, callback: growth ? pct : short, font: { size: 10 } } },
          ...(growth ? { y2: { position: "right", beginAtZero: true, grid: { display: false }, ticks: { maxTicksLimit: 4, callback: short, font: { size: 10 }, color: ORANGE } } } : {}),
        },
        plugins: {
          legend: { display: c.kind === "bars" || growth, position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } },
          tooltip: { callbacks: { label: (x) => `${x.dataset.label}: ${growth && x.dataset.yAxisID !== "y2" ? pct(x.parsed.y) : euro.format(x.parsed.y)}` } },
        },
      },
    });
  });
})();
