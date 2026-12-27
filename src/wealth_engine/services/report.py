"""Family asset report: a PDF listing every account and asset, written daily to Google Drive.

The report is for André's family, so it is always in Portuguese whatever the app's language.
"""

import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.config import PACKAGE_DIR, Settings
from wealth_engine.i18n import format_date, reset_language, set_language
from wealth_engine.models import Account, AccountType
from wealth_engine.models.settings import AppSettings
from wealth_engine.money import format_money
from wealth_engine.services import cars as car_service
from wealth_engine.services import rents
from wealth_engine.services.accounts import list_balances, totals
from wealth_engine.services.investments import book, fmt_price, fmt_qty

log = logging.getLogger("wealth_engine")

DEFAULT_DIR = r"G:\O meu disco\Wealth Engine\Relatório"
FILE_NAME = "Patrimonio.pdf"
MONTHLY_KEEP = 12
FONT_DIR = PACKAGE_DIR / "static" / "fonts"

# (title, account types), in the order they appear in the report
GROUPS = [
    ("Contas à ordem e dinheiro", {AccountType.CURRENT, AccountType.CASH}),
    ("Poupança", {AccountType.SAVINGS}),
    (
        "Investimentos",
        {
            AccountType.BROKERAGE,
            AccountType.CRYPTO_EXCHANGE,
            AccountType.CRYPTO_WALLET,
            AccountType.METALS,
        },
    ),
    ("Imóveis", {AccountType.REAL_ESTATE}),
    ("Créditos e cartões de crédito", {AccountType.LOAN, AccountType.CREDIT_CARD}),
    ("Dinheiro de terceiros (não é seu)", {AccountType.HELD}),
]


@dataclass
class Row:
    name: str
    institution: str
    number: str
    holder: str
    value: int  # cents
    as_of: date | None
    details: list[str] = field(default_factory=list)  # holdings, mortgage, tenant, notes


@dataclass
class Section:
    title: str
    rows: list[Row]

    @property
    def total(self) -> int:
        return sum(r.value for r in self.rows)


@dataclass
class RentRow:
    house: str
    tenant: str
    marks: list[str]  # one per month of RentGrid.months: ✓ paid, ✗ late, … due, – not owed


@dataclass
class RentGrid:
    months: list[str]  # "YYYY-MM", oldest first
    rows: list[RentRow]


@dataclass
class Report:
    owner: str
    made_at: datetime
    net_worth: int
    assets: int
    debts: int
    notes: str
    sections: list[Section]
    cars: list[Row]
    rents: RentGrid | None = None


def _prefs(session: Session) -> AppSettings | None:
    return session.scalar(select(AppSettings).limit(1))


def collect(session: Session, now: datetime | None = None) -> Report:
    """Everything the report shows, as of now (open accounts only)."""
    now = now or datetime.now()
    balances = [b for b in list_balances(session) if not b.account.archived]
    accounts = {
        a.id: a
        for a in session.scalars(
            select(Account).options(
                selectinload(Account.institution), selectinload(Account.property_details)
            )
        )
    }
    by_id = {b.account.id: b for b in balances}
    holdings: dict[int, list] = {}
    for h in book(session).holdings.values():
        if h.lots and h.quantity > 0:
            holdings.setdefault(h.account_id, []).append(h)
    leases = {}
    statuses = rents.all_status(session, now.date())
    for st in statuses:
        if st.lease.end is None or st.lease.end >= now.date():
            rent = st.months[-1].rent if st.months else None
            leases.setdefault(st.lease.property_id, []).append(
                (st.lease.tenant, rent, st.lease.tenant_info)
            )

    sections = []
    for title, types in GROUPS:
        rows = []
        for b in sorted(balances, key=lambda b: b.account.name.lower()):
            acc = accounts[b.account.id]
            if acc.type not in types:
                continue
            details = []
            for h in sorted(holdings.get(acc.id, []), key=lambda h: h.asset.name.lower()):
                line = f"{h.asset.name}: {fmt_qty(h.quantity)} {h.asset.unit}"
                if h.price:
                    line += (
                        f" × {fmt_price(h.price.price)} = {format_money(h.value)}"
                        f" (preço de {format_date(h.price.date)})"
                    )
                details.append(line)
            pd = acc.property_details
            if pd is not None:
                if pd.own_home:
                    details.append("Habitação própria / da família")
                loan = by_id.get(pd.mortgage_account_id) if pd.mortgage_account_id else None
                if loan is not None:
                    details.append(
                        f"Crédito: {loan.account.name}, em dívida {format_money(abs(loan.balance))}"
                    )
                for tenant, rent, info in leases.get(acc.id, []):
                    text = f"Arrendada a {tenant}"
                    details.append(text + (f", renda {format_money(rent)}/mês" if rent else ""))
                    if info:
                        details.append("Inquilino: " + " · ".join(info.splitlines()))
            if acc.url:
                details.append(f"Site: {acc.url}")
            if acc.notes:
                details.append(f"Notas: {acc.notes}")
            rows.append(
                Row(
                    name=acc.name,
                    institution=acc.institution.name if acc.institution else "",
                    number=acc.account_number or "",
                    holder=acc.holder or "",
                    value=b.balance,
                    as_of=b.as_of,
                    details=details,
                )
            )
        if rows:
            sections.append(Section(title, rows))

    car_rows = []
    for car in car_service.load_cars(session):
        if car.sold_on:
            continue
        s = car_service.summary(session, car, now.date())
        last = car.values[-1].date if car.values else None
        car_rows.append(
            Row(
                name=car.name,
                institution="",
                number="",
                holder="",
                value=s.value or 0,
                as_of=last,
                details=[f"Comprado em {format_date(car.bought_on)}"] if car.bought_on else [],
            )
        )

    t = totals(balances)
    grid = _rent_grid(statuses, accounts, now.date())
    prefs = _prefs(session)
    return Report(
        owner=(prefs.user_name if prefs and prefs.user_name else "") or "",
        made_at=now,
        net_worth=t.net_worth,
        assets=sum(b.balance for b in balances if b.balance > 0 and not b.account.is_negative),
        debts=t.debts,
        notes=(prefs.report_notes if prefs else None) or "",
        sections=sections,
        cars=car_rows,
        rents=grid,
    )


MARKS = {rents.PAID: "✓", rents.LATE: "✗", rents.DUE: "…", rents.NOT_OWED: "–"}


def _rent_grid(statuses, accounts, today: date) -> RentGrid | None:
    """The last 12 months of every contract that ran in them: paid or not, month by month."""
    y, m = today.year, today.month
    months = []
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    months.reverse()
    rows = []
    for st in statuses:
        by_month = {ms.month: ms for ms in st.months}
        if not any(k in by_month for k in months):
            continue
        marks = [MARKS.get(by_month[k].state, "") if k in by_month else "" for k in months]
        house = accounts[st.lease.property_id].name if st.lease.property_id in accounts else ""
        rows.append(RentRow(house, st.lease.tenant, marks))
    rows.sort(key=lambda r: (r.house.lower(), r.tenant.lower()))
    return RentGrid(months, rows) if rows else None


def render(report: Report) -> bytes:
    token = set_language("pt")  # numbers and dates in Portuguese
    try:
        return _render(report)
    finally:
        reset_language(token)


def _pdf_class():
    # imported here so the app still starts if `uv sync` hasn't installed fpdf2 yet
    from fpdf import FPDF

    class _PDF(FPDF):
        made_at: datetime

        def footer(self):
            self.set_y(-12)
            self.set_font("DejaVu", size=7)
            self.set_text_color(120)
            stamp = format_date(self.made_at, "%d %b %Y %H:%M")
            self.cell(0, 5, f"Gerado pelo Wealth Engine em {stamp}", align="L")
            self.set_x(-40)
            self.cell(25, 5, f"Página {self.page_no()}/{{nb}}", align="R")

    return _PDF


def _render(report: Report) -> bytes:
    pdf = _pdf_class()(format="A4")
    pdf.made_at = report.made_at
    pdf.add_font("DejaVu", "", str(FONT_DIR / "DejaVuSans.ttf"))
    pdf.add_font("DejaVu", "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(True, 18)
    pdf.alias_nb_pages()
    pdf.set_title("Património")
    pdf.add_page()
    width = pdf.epw

    # cover
    pdf.set_font("DejaVu", "B", 20)
    title = f"Património de {report.owner}" if report.owner else "Património"
    pdf.multi_cell(width, 10, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", size=10)
    pdf.set_text_color(90)
    stamp = format_date(report.made_at, "%d %b %Y, %H:%M")
    pdf.cell(width, 6, f"Situação em {stamp}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_text_color(0)
    for label, value in (
        ("Património líquido", report.net_worth),
        ("Total de bens", report.assets),
        ("Total de dívidas", report.debts),
    ):
        pdf.set_font("DejaVu", size=11)
        pdf.cell(70, 8, label)
        pdf.set_font("DejaVu", "B", 11)
        pdf.cell(50, 8, format_money(value), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("DejaVu", size=8)
    pdf.set_text_color(90)
    pdf.multi_cell(
        width,
        4.5,
        "Os valores são os últimos registados na aplicação; a coluna Atualizado diz de quando é "
        "cada um. Imóveis e carros são valores estimados.",
    )
    pdf.set_text_color(0)

    if report.notes.strip():
        _heading(pdf, "O que fazer")
        pdf.set_font("DejaVu", size=10)
        pdf.multi_cell(width, 5.5, report.notes.strip(), new_x="LMARGIN", new_y="NEXT")

    for section in report.sections:
        _heading(pdf, section.title)
        _table(pdf, section.rows, total=section.total)

    if report.rents:
        _heading(pdf, "Rendas dos últimos 12 meses")
        _rent_table(pdf, report.rents)

    if report.cars:
        _heading(pdf, "Carros (valor estimado)")
        _table(pdf, report.cars, total=sum(r.value for r in report.cars), with_numbers=False)

    return bytes(pdf.output())


def _heading(pdf, text: str) -> None:
    if pdf.get_y() > pdf.h - 50:
        pdf.add_page()
    pdf.ln(6)
    pdf.set_font("DejaVu", "B", 13)
    pdf.set_text_color(15, 118, 110)
    pdf.cell(pdf.epw, 8, text, new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0)


def _table(pdf, rows: list[Row], total: int, with_numbers: bool = True) -> None:
    from fpdf.fonts import FontFace

    pdf.set_font("DejaVu", size=8)
    if with_numbers:
        widths = (64, 38, 28, 30, 20)
        head = ("Conta", "Número", "Titular", "Valor", "Atualizado")
    else:
        widths = (130, 30, 20)
        head = ("Carro", "Valor", "Atualizado")
    right = {len(head) - 2}
    with pdf.table(
        col_widths=widths,
        text_align=tuple("RIGHT" if i in right else "LEFT" for i in range(len(head))),
        headings_style=FontFace(emphasis="BOLD", fill_color=(224, 242, 240)),
        line_height=4.2,
        padding=1.2,
        borders_layout="HORIZONTAL_LINES",
    ) as table:
        table.row(head)
        for r in rows:
            first = r.name + (f"\n{r.institution}" if r.institution else "")
            if r.details:
                first += "\n" + "\n".join(f"• {d}" for d in r.details)
            when = format_date(r.as_of, "%d/%m/%Y") if r.as_of else ""
            cells = (first, r.number, r.holder) if with_numbers else (first,)
            table.row((*cells, format_money(r.value), when))
        filler = ("Total", "", "") if with_numbers else ("Total",)
        row = table.row()
        for text in (*filler, format_money(total), ""):
            row.cell(text, style=FontFace(emphasis="BOLD"))


MONTH_ABBR = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _rent_table(pdf, grid: RentGrid) -> None:
    from fpdf.fonts import FontFace

    pdf.set_font("DejaVu", size=7.5)
    heads = [f"{MONTH_ABBR[int(k[5:]) - 1]}\n{k[2:4]}" for k in grid.months]
    with pdf.table(
        col_widths=(60, *([10] * len(grid.months))),
        text_align=("LEFT", *(["CENTER"] * len(grid.months))),
        headings_style=FontFace(emphasis="BOLD", fill_color=(224, 242, 240)),
        line_height=4,
        padding=1,
        borders_layout="HORIZONTAL_LINES",
    ) as table:
        table.row(("Casa · inquilino", *heads))
        for r in grid.rows:
            row = table.row()
            row.cell(f"{r.house}\n{r.tenant}")
            for mark in r.marks:
                color = (200, 30, 30) if mark == "✗" else (15, 118, 110) if mark == "✓" else None
                row.cell(mark, style=FontFace(color=color) if color else None)
    pdf.set_font("DejaVu", size=7.5)
    pdf.set_text_color(90)
    pdf.multi_cell(
        pdf.epw,
        4,
        "✓ paga · ✗ em atraso · … ainda dentro do prazo · – não era devida (p. ex. desconto) · "
        "vazio = sem contrato nesse mês. O mês é o da renda (paga no mês anterior).",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_text_color(0)


# ---- writing it daily ----


def status_path(settings: Settings) -> Path:
    return settings.db_path.parent / "report-status.json"


def read_status(settings: Settings) -> dict:
    try:
        return json.loads(status_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_status(settings: Settings, **changes) -> None:
    status = read_status(settings) | changes
    status_path(settings).parent.mkdir(parents=True, exist_ok=True)
    status_path(settings).write_text(json.dumps(status, indent=2), encoding="utf-8")


def folder(session: Session) -> Path:
    prefs = _prefs(session)
    return Path((prefs.report_dir if prefs else None) or DEFAULT_DIR)


def write(settings: Settings, session: Session, now: datetime | None = None) -> Path:
    """Write today's PDF (replacing the last one) and this month's copy; keep 12 monthly."""
    now = now or datetime.now()
    target = folder(session)
    try:
        target.mkdir(parents=True, exist_ok=True)
        data = render(collect(session, now))
        tmp = target / (FILE_NAME + ".tmp")
        tmp.write_bytes(data)
        path = target / FILE_NAME
        tmp.replace(path)
        monthly = target / f"Patrimonio {now:%Y-%m}.pdf"
        shutil.copyfile(path, monthly)  # the month's copy ends up as its last day's report
        for old in sorted(target.glob("Patrimonio ????-??.pdf"))[:-MONTHLY_KEEP]:
            old.unlink()
    except OSError as exc:
        message = f"{target}: {exc.strerror or exc}"
        _write_status(settings, last_error=message, last_error_at=now.isoformat())
        log.warning("Asset report not written: %s", message)
        raise
    _write_status(settings, last_ok=now.isoformat(), last_error=None, path=str(path))
    log.info("Asset report written to %s", path)
    return path


def write_if_due(settings: Settings, session_factory, now: datetime | None = None) -> Path | None:
    """Once a day (if switched on): skipped when today's report was already written."""
    now = now or datetime.now()
    with session_factory() as session:
        prefs = _prefs(session)
        if prefs is not None and not prefs.report_auto:
            return None
        last = read_status(settings).get("last_ok")
        if last and last[:10] == now.date().isoformat() and (folder(session) / FILE_NAME).exists():
            return None
        try:
            return write(settings, session, now)
        except OSError:
            return None  # status already says why; retried next hour
        except Exception as exc:  # noqa: BLE001 - shown on the report page; retried next hour
            log.exception("Asset report failed")
            _write_status(settings, last_error=str(exc), last_error_at=now.isoformat())
            return None
