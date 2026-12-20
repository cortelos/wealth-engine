// Rolling 12-month income / expenses / balance on the Spending page.
(function () {
  const t = window.t || ((s) => s);
  const dataEl = document.getElementById("trend-data");
  const canvas = document.getElementById("trend-chart");
  if (!dataEl || !canvas || !window.Chart) return;
  const points = JSON.parse(dataEl.textContent);
  const MONTHS = window.I18N_MONTHS || ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const labels = points.map((p) => MONTHS[+p.month.slice(5) - 1] + " " + p.month.slice(2, 4));
  const COLORS = { income: "#00b894", expenses: "#f47230", balance: "#257de0" };
  const euro = new Intl.NumberFormat(window.I18N_LOCALE || "en-IE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const euroShort = (v) => (Math.abs(v) >= 1000 ? ((window.I18N_LOCALE || "").startsWith("pt") ? (v < 0 ? "−" : "") + Math.round(Math.abs(v) / 1000) + "k €" : (v < 0 ? "−" : "") + "€" + Math.round(Math.abs(v) / 1000) + "k") : euro.format(v));

  function build(mode) {
    const div = mode === "avg" ? 1200 : 100; // cents -> euros (÷12 for a monthly average)
    const roll = (key) => points.map((p) => p[key] / div);
    const datasets = [
      { type: "line", label: t("Income"), data: roll("roll_income"), borderColor: COLORS.income },
      { type: "line", label: t("Expenses"), data: roll("roll_expenses").map((v) => (v === null ? null : -v)), borderColor: COLORS.expenses },
      { type: "line", label: t("Balance"), data: roll("roll_net"), borderColor: COLORS.balance, borderWidth: 3 },
    ];
    datasets.forEach((d) => Object.assign(d, { backgroundColor: d.borderColor, borderWidth: d.borderWidth || 2, pointRadius: 0, pointHoverRadius: 5, tension: 0.25,
      // dashed while there are fewer than 12 months behind the point
      segment: { borderDash: (ctx) => (points[ctx.p1DataIndex].full_year ? undefined : [5, 4]) } }));
    if (mode === "avg") {
      datasets.push({
        type: "bar", label: t("Balance that month"), order: 10,
        data: points.map((p) => (p.income + p.expenses) / 100),
        backgroundColor: "rgba(37, 125, 224, 0.15)", borderRadius: 4, borderSkipped: "start",
      });
    }
    return datasets;
  }

  const chart = new Chart(canvas, {
    data: { labels, datasets: build("total") },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "start", labels: { usePointStyle: true, pointStyle: "line", boxWidth: 24, color: "#374151" } },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              if (ctx.parsed.y === null) return null;
              let text = `${ctx.dataset.label}: ${euro.format(ctx.parsed.y)}`;
              const p = points[ctx.dataIndex];
              if ((ctx.dataset.label === t("Expenses") || ctx.dataset.label === t("Balance")) && p.roll_income > 0) {
                const part = ctx.dataset.label === t("Expenses") ? -p.roll_expenses : p.roll_net;
                text += ` (${Math.round((part / p.roll_income) * 100)}% of income)`;
              }
              return text;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: "#6b7280", maxRotation: 0, autoSkipPadding: 16 } },
        y: { beginAtZero: true, grid: { color: "#eef0f3" }, border: { display: false }, ticks: { color: "#6b7280", callback: euroShort } },
      },
    },
  });

  for (const btn of document.querySelectorAll(".mode-switch button")) {
    btn.addEventListener("click", function () {
      for (const b of document.querySelectorAll(".mode-switch button")) {
        const on = b === btn;
        b.setAttribute("aria-pressed", on);
        b.classList.toggle("secondary", !on);
        b.classList.toggle("outline", !on);
      }
      chart.data.datasets = build(btn.dataset.mode);
      chart.update();
    });
  }
})();
