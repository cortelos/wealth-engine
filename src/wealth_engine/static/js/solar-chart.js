// Solar page: the running total against the investment, and the monthly saving (stacked bars).
(function () {
  const t = window.t || ((s) => s);
  const el = document.getElementById("solar-data");
  if (!el || !window.Chart) return;
  const d = JSON.parse(el.textContent);
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const label = (ym) => MONTHS[+ym.slice(5) - 1] + " " + ym.slice(2, 4);
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const text = getComputedStyle(document.body).getPropertyValue("--pico-muted-color") || "#666";
  const labels = d.months.map(label);
  const base = (stacked) => ({
    responsive: true,
    maintainAspectRatio: false,
    interaction: { mode: "index", intersect: false },
    scales: {
      x: { stacked, grid: { display: false }, ticks: { color: text } },
      y: { stacked, beginAtZero: true, ticks: { callback: (v) => euro.format(v), color: text } },
    },
    plugins: {
      legend: { position: "bottom" },
      tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${euro.format(c.parsed.y)}` } },
    },
  });
  const total = document.getElementById("solar-total");
  if (total) {
    new Chart(total, {
      type: "line",
      data: {
        labels,
        datasets: [
          { label: t("Saved so far"), data: d.cumulative, borderColor: "#257de0", backgroundColor: "#257de0", borderWidth: 2, pointRadius: 0, tension: 0.2 },
          { label: t("Investment"), data: d.months.map(() => d.investment), borderColor: "#444", borderDash: [6, 4], borderWidth: 2, pointRadius: 0 },
          { label: t("Monthly saving, 12-month average"), data: d.avg12, borderColor: "#f2a600", backgroundColor: "#f2a600", borderWidth: 2, pointRadius: 0, tension: 0.2, yAxisID: "y2" },
        ],
      },
      options: (() => {
        const o = base(false);
        // the monthly average is ~60 €: it gets its own scale on the right
        o.scales.y2 = { position: "right", beginAtZero: true, grid: { display: false }, title: { display: true, text: t("per month"), color: text }, ticks: { callback: (v) => euro.format(v), color: text } };
        return o;
      })(),
    });
  }
  const monthly = document.getElementById("solar-monthly");
  if (monthly) {
    new Chart(monthly, {
      type: "bar",
      data: {
        labels,
        datasets: [
          { label: t("Used yourself"), data: d.saved, backgroundColor: "#f2a600", borderRadius: 4 },
          { label: t("Sold"), data: d.earned, backgroundColor: "#00b894", borderRadius: 4 },
        ],
      },
      options: base(true),
    });
  }
})();
