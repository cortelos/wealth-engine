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
