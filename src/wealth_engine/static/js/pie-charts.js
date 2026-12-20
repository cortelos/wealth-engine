// Income and expense donuts on the Spending page. Slice colours follow the fixed
// categorical order; "Others" is always grey. The list beside each chart is its legend.
(function () {
  const t = window.t || ((s) => s);
  const dataEl = document.getElementById("pie-data");
  if (!dataEl || !window.Chart) return;
  const pies = JSON.parse(dataEl.textContent);
  const SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
  const OTHER = "#b8bec7";
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const colorsFor = (slices) => slices.map((s, i) => (s.other ? OTHER : SLOTS[i % SLOTS.length]));

  // paint the legend swatches with the same colours
  for (const sw of document.querySelectorAll(".pie-legend .swatch[data-slot]")) {
    sw.style.background = sw.hasAttribute("data-other") ? OTHER : SLOTS[+sw.dataset.slot % SLOTS.length];
  }

  function donut(id, slices) {
    const canvas = document.getElementById(id);
    if (!canvas || !slices.length) return;
    const total = slices.reduce((a, s) => a + s.value, 0);
    new Chart(canvas, {
      type: "doughnut",
      data: {
        labels: slices.map((s) => s.label),
        datasets: [{
          data: slices.map((s) => s.value / 100),
          backgroundColor: colorsFor(slices),
          borderColor: "#ffffff", borderWidth: 2, hoverOffset: 6,
        }],
      },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "58%",
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (ctx) => `${ctx.label}: ${euro.format(ctx.parsed)} (${Math.round((ctx.parsed * 100 / total) * 100)}%)`,
            },
          },
        },
      },
    });
  }
  donut("pie-income", pies.income);
  donut("pie-expenses", pies.expenses);
})();
