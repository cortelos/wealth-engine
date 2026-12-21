"""Build a demo database with ten years of made-up but realistic data.

    uv run python -m wealth_engine.demo data/demo/wealth-demo.db

A couple (Rui and Ana) from Jan 2017 to mid-Dec 2026: two salaries, their own home and a
rented flat (both with mortgages), a current account with day-to-day spending, a credit
card, savings and a term deposit, an ETF broker and a PPR tracked by value, crypto and gold
tracked trade by trade. Net worth ends close to 1 million euros.

Everything is random but repeatable (fixed seed). Nothing here comes from real data.
"""

import calendar
import random
import sys
import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from wealth_engine.config import Settings
from wealth_engine.db import make_engine, make_session_factory, run_migrations
from wealth_engine.models import (
    Account,
    Asset,
    BalanceSnapshot,
    Category,
    CategoryRule,
    Institution,
    Price,
    PropertyDetails,
    PropertyRule,
    Trade,
    Transaction,
)
from wealth_engine.services import loans
from wealth_engine.services.investments import LINK_PREFIX

START = date(2017, 1, 1)
END = date(2026, 12, 15)  # last day with data
SEED = 2017

CATEGORIES = {
    "Rendimento": ["Ordenado Rui", "Ordenado Ana", "Juros", "Reembolso IRS", "Outros rendimentos"],
    "Casa": [
        "Prestação",
        "Condomínio",
        "Eletricidade",
        "Água",
        "Internet e TV",
        "Supermercado",
        "IMI",
        "Seguro casa",
        "Manutenção casa",
    ],
    "Imobiliário": ["Renda", "Prestação", "Condomínio", "IMI", "Seguro", "Manutenção"],
    "Lazer": ["Comes e Bebes", "Viagens", "Cultura e lazer", "Ginásio"],
    "Transportes": ["Combustível", "Portagens", "Seguro automóvel", "IUC", "Oficina"],
    "Saúde": ["Farmácia", "Consultas"],
    "Educação": ["Creche e escola", "Livros e material"],
    "Compras": ["Vestuário", "Casa e decoração", "Tecnologia", "Presentes"],
}

SUPERMARKETS = ["CONTINENTE", "PINGO DOCE", "LIDL", "MERCADONA", "AUCHAN", "MINIPRECO"]
RESTAURANTS = [
    "O PATEO",
    "TASCA DO BAIRRO",
    "PASTELARIA ESTRELA",
    "SUSHI KAIZEN",
    "PIZZARIA LUZZO",
    "CERVEJARIA RAMIRO",
    "CAFE CENTRAL",
    "H3",
    "MCDONALDS",
]
FUEL = ["GALP", "BP", "REPSOL", "PRIO"]
SHOPS = [
    "ZARA",
    "PRIMARK",
    "FNAC",
    "WORTEN",
    "IKEA",
    "LEROY MERLIN",
    "DECATHLON",
    "EL CORTE INGLES",
]


def months():
    y, m = START.year, START.month
    while (y, m) <= (END.year, END.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def day(y: int, m: int, d: int) -> date:
    return date(y, m, min(d, calendar.monthrange(y, m)[1]))


def _month_days(y: int, m: int):
    """d(15) -> the 15th of that month (or its last day)."""
    return lambda dd: day(y, m, dd)


def cents(euros: float) -> int:
    return int(Decimal(str(euros)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def interpolate(anchors: dict[tuple[int, int], float], y: int, m: int) -> float:
    """Geometric interpolation between (year, month) anchor values."""
    keys = sorted(anchors)
    t = y * 12 + m
    for a, b in zip(keys, keys[1:], strict=False):
        ta, tb = a[0] * 12 + a[1], b[0] * 12 + b[1]
        if ta <= t <= tb:
            f = (t - ta) / (tb - ta)
            return anchors[a] * (anchors[b] / anchors[a]) ** f
    return anchors[keys[0]] if t < keys[0][0] * 12 + keys[0][1] else anchors[keys[-1]]


# Euro prices on the 1st of the month, roughly as markets went (made smooth, then noised).
BTC = {
    (2017, 1): 900,
    (2017, 12): 12000,
    (2018, 12): 3300,
    (2019, 6): 9500,
    (2020, 3): 5600,
    (2020, 12): 24000,
    (2021, 4): 48000,
    (2021, 7): 28000,
    (2021, 11): 56000,
    (2022, 6): 19000,
    (2022, 12): 15800,
    (2023, 6): 27000,
    (2023, 12): 38500,
    (2024, 3): 62000,
    (2024, 8): 53000,
    (2024, 12): 92000,
    (2025, 4): 74000,
    (2025, 9): 96000,
    (2026, 3): 78000,
    (2026, 12): 86000,
}
ETH = {
    (2017, 1): 9,
    (2017, 12): 600,
    (2018, 12): 95,
    (2019, 6): 260,
    (2020, 3): 120,
    (2020, 12): 600,
    (2021, 5): 2900,
    (2021, 7): 1700,
    (2021, 11): 4000,
    (2022, 6): 1050,
    (2022, 12): 1150,
    (2023, 6): 1700,
    (2023, 12): 2100,
    (2024, 3): 3300,
    (2024, 8): 2300,
    (2024, 12): 3500,
    (2025, 4): 1500,
    (2025, 9): 3800,
    (2026, 3): 2400,
    (2026, 12): 2900,
}
GOLD_G = {
    (2017, 1): 37,
    (2018, 12): 36,
    (2019, 9): 45,
    (2020, 8): 55,
    (2021, 3): 47,
    (2022, 3): 56,
    (2022, 9): 55,
    (2023, 12): 61,
    (2024, 10): 78,
    (2025, 4): 93,
    (2025, 10): 110,
    (2026, 12): 118,
}


class Demo:
    def __init__(self, session):
        self.s = session
        self.r = random.Random(SEED)
        self.cat: dict[tuple[str, str], Category] = {}
        self.balance: dict[int, int] = {}  # running balance of accounts with transactions

    # --- building blocks ---------------------------------------------------------------------

    def account(
        self, name, type_, purpose, inst=None, mode="detailed", opened=START, opening=0, notes=None
    ) -> Account:
        institution = None
        if inst:
            institution = self.s.query(Institution).filter_by(name=inst).one_or_none()
            if institution is None:
                institution = Institution(name=inst)
                self.s.add(institution)
        acc = Account(
            name=name,
            type=type_,
            purpose=purpose,
            institution=institution,
            tracking_mode=mode,
            opened_on=opened,
            opening_balance=cents(opening),
            notes=notes,
        )
        self.s.add(acc)
        self.s.flush()
        self.balance[acc.id] = acc.opening_balance
        return acc

    def tx(self, acc, d, amount, desc, cat=None, prop=None, transfer_id=None, notes=None):
        if d > END:
            return None
        category = self.cat[cat] if cat else None
        t = Transaction(
            account_id=acc.id,
            date=d,
            amount=cents(amount) if isinstance(amount, float) else amount,
            description=desc,
            notes=notes,
            category_id=category.id if category else None,
            property_id=prop.id if prop else None,
            transfer_id=transfer_id,
            source="import",
        )
        self.s.add(t)
        self.balance[acc.id] += t.amount
        return t

    def transfer(self, src, dst, d, euros_cents: int, desc_out, desc_in):
        if d > END or euros_cents <= 0:
            return
        tid = str(uuid.UUID(int=self.r.getrandbits(128)))
        self.tx(src, d, -euros_cents, desc_out, transfer_id=tid)
        self.tx(dst, d, euros_cents, desc_in, transfer_id=tid)

    def snapshot(self, acc, d, value_cents: int, note=None):
        if d <= END:
            self.s.add(BalanceSnapshot(account_id=acc.id, date=d, value=value_cents, note=note))

    def price(self, asset, d, euros: float):
        if d <= END:
            self.s.add(Price(asset_id=asset.id, date=d, price_text=f"{euros:.2f}", source="manual"))

    def trade(
        self, acc, asset, d, side, qty: Decimal, total_cents: int, fee_cents: int, bank, desc
    ):
        if d > END:
            return
        t = Trade(
            account_id=acc.id,
            asset_id=asset.id,
            date=d,
            side=side,
            total_cents=total_cents,
            fee_cents=fee_cents,
        )
        t.quantity = qty
        self.s.add(t)
        self.s.flush()
        line = self.tx(bank, d, -total_cents if side == "buy" else total_cents, desc)
        line.transfer_id = f"{LINK_PREFIX}{t.id}"
        self.s.flush()
        t.transaction_id = line.id

    def noisy(self, low, high):
        return round(self.r.uniform(low, high), 2)

    # --- the story ---------------------------------------------------------------------------

    def build(self):
        for parent, children in CATEGORIES.items():
            p = Category(name=parent)
            self.s.add(p)
            self.s.flush()
            for child in children:
                c = Category(name=child, parent_id=p.id)
                self.s.add(c)
                self.cat[(parent, child)] = c
        self.s.flush()

        conta = self.account("Conta Ordem", "current", "daily", "Millennium BCP", opening=5200)
        card = self.account("Cartão de Crédito", "credit_card", "daily", "Millennium BCP")
        poupanca = self.account("Poupança", "savings", "daily", "Millennium BCP", opening=12000)
        deposito = self.account(
            "Depósito a Prazo",
            "savings",
            "investment",
            "Caixa Geral de Depositos",
            opening=30000,
            notes="Term deposit, interest paid every quarter",
        )
        etf = self.account(
            "Corretora ETFs",
            "brokerage",
            "investment",
            "Interactive Brokers",
            mode="balance_only",
            opening=38000,
            notes="World ETF portfolio, value entered monthly",
        )
        ppr = self.account(
            "PPR",
            "brokerage",
            "investment",
            "Optimize",
            mode="balance_only",
            opened=date(2017, 12, 1),
            notes="Retirement savings plan",
        )
        crypto = self.account(
            "Exchange Cripto", "crypto_exchange", "investment", "Kraken", opened=date(2019, 1, 1)
        )
        ouro = self.account(
            "Ouro Físico",
            "metals",
            "investment",
            opened=date(2018, 3, 1),
            notes="Coins kept at home",
        )
        casa = self.account(
            "Casa Lisboa",
            "real_estate",
            "investment",
            mode="balance_only",
            opened=date(2015, 6, 1),
            notes="Our home",
        )
        flat = self.account(
            "Apartamento Setúbal",
            "real_estate",
            "investment",
            mode="balance_only",
            opened=date(2019, 3, 15),
            notes="Rented since May 2019",
        )
        loan_casa = self.account(
            "Crédito Habitação Casa", "loan", "daily", "Millennium BCP", opened=date(2015, 6, 1)
        )
        loan_flat = self.account(
            "Crédito Apartamento",
            "loan",
            "daily",
            "Caixa Geral de Depositos",
            opened=date(2019, 3, 15),
        )
        loan_casa.loan_ref, loan_flat.loan_ref = "0311452", "0498221"
        self.s.add_all(
            [
                PropertyDetails(
                    account_id=casa.id,
                    purchase_date=date(2015, 6, 1),
                    purchase_price=cents(215000),
                    purchase_costs=cents(14500),
                    mortgage_account_id=loan_casa.id,
                ),
                PropertyDetails(
                    account_id=flat.id,
                    purchase_date=date(2019, 3, 15),
                    purchase_price=cents(148000),
                    purchase_costs=cents(11800),
                    mortgage_account_id=loan_flat.id,
                ),
                PropertyRule(property_id=flat.id, keyword="setubal"),
                PropertyRule(property_id=flat.id, keyword="inquilino"),
                PropertyRule(property_id=flat.id, keyword="0498221"),
                CategoryRule(
                    keyword="continente", category_id=self.cat[("Casa", "Supermercado")].id
                ),
                CategoryRule(
                    keyword="pingo doce", category_id=self.cat[("Casa", "Supermercado")].id
                ),
                CategoryRule(
                    keyword="galp", category_id=self.cat[("Transportes", "Combustível")].id
                ),
            ]
        )

        btc = Asset(name="Bitcoin (BTC)", kind="crypto", unit="BTC")
        eth = Asset(name="Ethereum (ETH)", kind="crypto", unit="ETH")
        gold = Asset(
            name="Ouro (moedas)", kind="gold", unit="g", notes="Krugerrand and Philharmoniker"
        )
        self.s.add_all([btc, eth, gold])
        self.s.flush()

        self.houses(casa, flat, loan_casa, loan_flat)
        self.prices(btc, eth, gold)
        self.markets(etf, ppr, conta)
        self.daily(conta, card, poupanca, deposito, casa, flat, crypto, ouro, btc, eth, gold)
        self.s.commit()

    def houses(self, casa, flat, loan_casa, loan_flat):
        # values: noted once a year (and at purchase), Lisbon and Setúbal prices kept rising
        for y in range(2017, 2027):
            self.snapshot(
                casa,
                date(y, 1, 15),
                cents(round(228000 * 1.072 ** (y - 2017), -3)),
                "Valor estimado",
            )
        self.snapshot(flat, date(2019, 3, 15), cents(148000), "Valor de compra")
        for y in range(2020, 2027):
            self.snapshot(
                flat,
                date(y, 1, 15),
                cents(round(152000 * 1.088 ** (y - 2020), -3)),
                "Valor estimado",
            )
        # mortgages: balance on the 1st of each month (annuity)
        for loan, principal, start, years, rate in (
            (loan_casa, 182000, date(2015, 6, 1), 30, 0.021),
            (loan_flat, 104000, date(2019, 4, 1), 25, 0.018),
        ):
            i, n = rate / 12, years * 12
            pay = principal * i / (1 - (1 + i) ** -n)
            bal, d, k = principal, start, 0
            while d <= END:
                if d >= START or k == 0:
                    self.snapshot(loan, d, -cents(round(bal, 2)))
                bal = bal * (1 + i) - pay
                k += 1
                d = day(d.year + (d.month // 12), d.month % 12 + 1, 1)
            loan.notes = f"Monthly installment about {pay:,.2f} EUR"

    def prices(self, btc, eth, gold):
        for y, m in months():
            d = date(y, m, 1)
            if y >= 2019:
                self.price(btc, d, interpolate(BTC, y, m) * self.r.uniform(0.93, 1.07))
                self.price(eth, d, interpolate(ETH, y, m) * self.r.uniform(0.92, 1.08))
            if (y, m) >= (2018, 3):
                self.price(gold, d, interpolate(GOLD_G, y, m) * self.r.uniform(0.98, 1.02))
        self.s.flush()

    def markets(self, etf, ppr, conta):
        """Value-only accounts: monthly deposits (transfers) and the value on the 1st."""
        shocks = {
            (2018, 10): -0.06,
            (2018, 12): -0.07,
            (2020, 2): -0.07,
            (2020, 3): -0.13,
            (2020, 4): 0.09,
            (2022, 1): -0.05,
            (2022, 6): -0.07,
            (2022, 9): -0.06,
            (2025, 4): -0.07,
            (2025, 5): 0.05,
        }
        value_etf, value_ppr = 38000.0, 0.0
        for y, m in months():
            r = shocks.get((y, m), self.r.gauss(0.0085, 0.025))
            monthly = 1000 if y < 2020 else 1400 if y < 2023 else 1900
            value_etf = value_etf * (1 + r)
            self.transfer(conta, etf, day(y, m, 2), cents(monthly), "TRF IBKR DEPOSITO", "Depósito")
            value_etf += monthly
            if (y, m) >= (2017, 12):
                value_ppr = value_ppr * (1 + r * 0.6 + 0.001)
                if m == 12:
                    self.transfer(
                        conta, ppr, day(y, m, 18), cents(2000), "TRF PPR OPTIMIZE", "Entrega"
                    )
                    value_ppr += 2000
            nxt = day(y + (m // 12), m % 12 + 1, 1)
            self.snapshot(etf, nxt, cents(round(value_etf, 2)))
            if value_ppr:
                self.snapshot(ppr, nxt, cents(round(value_ppr, 2)))

    def daily(self, conta, card, poupanca, deposito, casa, flat, crypto, ouro, btc, eth, gold):
        r = self.r
        sal_rui, sal_ana = 2450.0, 1980.0
        rent = 650.0
        kid_from = date(2020, 9, 1)
        card_spend = 0
        for y, m in months():
            yrs = y - 2017
            if m == 1 and yrs:
                sal_rui *= 1.045
                sal_ana *= 1.04
            if m == 5 and y > 2019:
                rent = round(rent * 1.03)
            d = _month_days(y, m)

            # --- income ---
            extra = 2 if m in (6, 11) else 1  # holiday and Christmas pay
            self.tx(
                conta,
                d(25),
                cents(round(sal_rui * extra, 2)),
                "TRF ORDENADO TECNOSOFT LDA",
                ("Rendimento", "Ordenado Rui"),
            )
            self.tx(
                conta,
                d(26),
                cents(round(sal_ana * extra, 2)),
                "TRF ORDENADO HOSPITAL LUZ",
                ("Rendimento", "Ordenado Ana"),
            )
            if m == 8:
                self.tx(
                    conta,
                    d(12),
                    cents(self.noisy(450, 1400)),
                    "REEMBOLSO IRS AT",
                    ("Rendimento", "Reembolso IRS"),
                )
            if (y, m) >= (2019, 5) and (y, m) not in ((2022, 1), (2022, 2)):
                self.tx(
                    conta,
                    d(3),
                    cents(rent),
                    "TRF INQUILINO SETUBAL RENDA",
                    ("Imobiliário", "Renda"),
                    flat,
                )
            if m in (3, 6, 9, 12):
                rate = 0.0005 if y < 2022 else 0.012 if y < 2023 else 0.022
                self.tx(
                    poupanca,
                    d(28),
                    max(1, int(self.balance[poupanca.id] * rate / 4)),
                    "JUROS CONTA POUPANCA",
                    ("Rendimento", "Juros"),
                )
                drate = 0.001 if y < 2022 else 0.02 if y < 2023 else 0.03
                self.tx(
                    deposito,
                    d(28),
                    max(1, int(self.balance[deposito.id] * drate / 4)),
                    "JUROS DEPOSITO PRAZO",
                    ("Rendimento", "Juros"),
                )

            # --- house costs ---
            self.tx(
                conta,
                d(1),
                cents(-round(780.24 if y < 2023 else 912.37, 2)),
                "PRESTACAO CREDITO HAB 0311452",
                ("Casa", "Prestação"),
            )
            self.tx(
                conta,
                d(8),
                cents(-(45 if y < 2022 else 55)),
                "DD CONDOMINIO ED. ALVALADE",
                ("Casa", "Condomínio"),
            )
            winter = m in (12, 1, 2)
            self.tx(
                conta,
                d(14),
                cents(-self.noisy(85, 130) if winter else -self.noisy(48, 80)),
                "DD EDP COMERCIAL",
                ("Casa", "Eletricidade"),
            )
            self.tx(conta, d(16), cents(-self.noisy(24, 38)), "DD EPAL AGUAS", ("Casa", "Água"))
            self.tx(
                conta,
                d(10),
                cents(-(39.99 + 5 * (y > 2021))),
                "DD MEO SERVICOS",
                ("Casa", "Internet e TV"),
            )
            if m == 5:
                self.tx(conta, d(20), cents(-412.6), "PAG IMI AT LISBOA", ("Casa", "IMI"))
            if m == 2:
                self.tx(
                    conta, d(5), cents(-268.3), "DD FIDELIDADE SEGURO MR", ("Casa", "Seguro casa")
                )
            if (y, m) >= (2019, 4):
                self.tx(
                    conta,
                    d(1),
                    cents(-428.11 if y < 2023 else -489.65),
                    "PRESTACAO CREDITO 0498221 SETUBAL",
                    ("Imobiliário", "Prestação"),
                    flat,
                )
                self.tx(
                    conta,
                    d(9),
                    cents(-35),
                    "DD CONDOMINIO SETUBAL",
                    ("Imobiliário", "Condomínio"),
                    flat,
                )
                if m == 5 and y > 2019:
                    self.tx(
                        conta,
                        d(21),
                        cents(-286.4),
                        "PAG IMI AT SETUBAL",
                        ("Imobiliário", "IMI"),
                        flat,
                    )
                if m == 3 and y > 2019:
                    self.tx(
                        conta,
                        d(6),
                        cents(-142.9),
                        "DD SEGURO MR SETUBAL",
                        ("Imobiliário", "Seguro"),
                        flat,
                    )
                if r.random() < 0.12:
                    self.tx(
                        conta,
                        d(r.randint(5, 25)),
                        cents(-self.noisy(60, 650)),
                        "CANALIZADOR SETUBAL REPARACAO",
                        ("Imobiliário", "Manutenção"),
                        flat,
                    )
            if (y, m) in ((2019, 4), (2019, 5)):
                self.tx(
                    conta,
                    d(12),
                    cents(-self.noisy(1800, 2600)),
                    "LEROY MERLIN SETUBAL OBRAS",
                    ("Imobiliário", "Manutenção"),
                    flat,
                )
            if (y, m) == (2021, 10):
                self.tx(
                    conta,
                    d(18),
                    cents(-6400),
                    "COZINHAS RENOVA OBRA CASA",
                    ("Casa", "Manutenção casa"),
                )

            # --- everyday spending (bank account) ---
            for _ in range(r.randint(8, 12)):
                shop = r.choice(SUPERMARKETS)
                self.tx(
                    conta,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(9, 115) * (1 + yrs * 0.025)),
                    f"COMPRA {r.randint(1000, 9999)} {shop} LISBOA",
                    ("Casa", "Supermercado"),
                )
            for _ in range(r.randint(3, 4)):
                self.tx(
                    conta,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(42, 72)),
                    f"COMPRA {r.choice(FUEL)} AREEIRO",
                    ("Transportes", "Combustível"),
                )
            self.tx(
                conta,
                d(20),
                cents(-self.noisy(12, 45)),
                "VIA VERDE PORTUGAL",
                ("Transportes", "Portagens"),
            )
            self.tx(
                conta,
                d(4),
                cents(-(34.9 if y < 2022 else 42.9)),
                "DD GINASIO SOLINCA",
                ("Lazer", "Ginásio"),
            )
            for _ in range(r.randint(0, 3)):
                self.tx(
                    conta,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(6, 48)),
                    "FARMACIA SAUDE",
                    ("Saúde", "Farmácia"),
                )
            if r.random() < 0.3:
                self.tx(
                    conta,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(40, 90)),
                    "CLINICA CUF CONSULTA",
                    ("Saúde", "Consultas"),
                )
            if date(y, m, 1) >= kid_from:
                self.tx(
                    conta,
                    d(5),
                    cents(-(380 if y < 2023 else 420)),
                    "DD COLEGIO PEQUENOS PASSOS",
                    ("Educação", "Creche e escola"),
                )
                if m == 9:
                    self.tx(
                        conta,
                        d(7),
                        cents(-self.noisy(120, 240)),
                        "BERTRAND LIVROS ESCOLARES",
                        ("Educação", "Livros e material"),
                    )
            if m == 7:
                self.tx(
                    conta,
                    d(15),
                    cents(-self.noisy(280, 420)),
                    "DD TRANQUILIDADE AUTO",
                    ("Transportes", "Seguro automóvel"),
                )
                self.tx(conta, d(22), cents(-142.0), "PAG IUC AT", ("Transportes", "IUC"))
            if r.random() < 0.15:
                self.tx(
                    conta,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(90, 780)),
                    "OFICINA AUTO REPARACAO",
                    ("Transportes", "Oficina"),
                )

            # --- card spending, paid in full on the 8th of the next month ---
            spent = 0
            for _ in range(r.randint(5, 9)):
                t = self.tx(
                    card,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(9, 75)),
                    f"COMPRA {r.choice(RESTAURANTS)} LISBOA",
                    ("Lazer", "Comes e Bebes"),
                )
                spent += -t.amount if t else 0
            for _ in range(r.randint(1, 3)):
                shop = r.choice(SHOPS)
                cat = (
                    ("Compras", "Tecnologia")
                    if shop in ("FNAC", "WORTEN")
                    else (
                        ("Compras", "Casa e decoração")
                        if shop in ("IKEA", "LEROY MERLIN")
                        else ("Compras", "Vestuário")
                    )
                )
                t = self.tx(
                    card, d(r.randint(1, 28)), cents(-self.noisy(15, 160)), f"COMPRA {shop}", cat
                )
                spent += -t.amount if t else 0
            if r.random() < 0.5:
                t = self.tx(
                    card,
                    d(r.randint(1, 28)),
                    cents(-self.noisy(12, 70)),
                    "CINEMA NOS / TEATRO",
                    ("Lazer", "Cultura e lazer"),
                )
                spent += -t.amount if t else 0
            if m == 8 or (m == 4 and r.random() < 0.6):
                t = self.tx(
                    card,
                    d(r.randint(1, 20)),
                    cents(-self.noisy(900, 3200) * (1 + yrs * 0.03)),
                    r.choice(["BOOKING.COM", "TAP AIR PORTUGAL", "EDREAMS", "AIRBNB"]),
                    ("Lazer", "Viagens"),
                )
                spent += -t.amount if t else 0
            if m == 12:
                t = self.tx(
                    card,
                    d(r.randint(5, 22)),
                    cents(-self.noisy(350, 750)),
                    "EL CORTE INGLES NATAL",
                    ("Compras", "Presentes"),
                )
                spent += -t.amount if t else 0
            if card_spend:
                self.transfer(
                    conta, card, d(8), card_spend, "PAG CARTAO CREDITO", "Pagamento recebido"
                )
            card_spend = spent

            # --- investments with every trade ---
            if y >= 2019:
                px = self.s.query(Price).filter_by(asset_id=btc.id, date=date(y, m, 1)).one()
                amount = 100 if y < 2021 else 200
                fee = cents(round(amount * 0.004, 2))
                qty = (Decimal(cents(amount) - fee) / 100 / Decimal(px.price_text)).quantize(
                    Decimal("0.00000001")
                )
                self.trade(
                    crypto, btc, d(10), "buy", qty, cents(amount), fee, conta, "KRAKEN COMPRA BTC"
                )
                pe = self.s.query(Price).filter_by(asset_id=eth.id, date=date(y, m, 1)).one()
                amount = 50 if y < 2021 else 100
                fee = cents(round(amount * 0.004, 2))
                qty = (Decimal(cents(amount) - fee) / 100 / Decimal(pe.price_text)).quantize(
                    Decimal("0.00000001")
                )
                self.trade(
                    crypto, eth, d(10), "buy", qty, cents(amount), fee, conta, "KRAKEN COMPRA ETH"
                )
            if (y, m) == (2021, 11):  # took some profit at the 2021 top
                px = Decimal(
                    self.s.query(Price)
                    .filter_by(asset_id=btc.id, date=date(y, m, 1))
                    .one()
                    .price_text
                )
                qty = Decimal("0.04")
                total = int(qty * px * 100 * Decimal("0.996"))
                self.trade(
                    crypto,
                    btc,
                    d(16),
                    "sell",
                    qty,
                    total,
                    int(qty * px * 100) - total,
                    conta,
                    "KRAKEN VENDA BTC",
                )
            if (y, m) >= (2018, 3) and (m == 10 or (m == 3 and y < 2021)):
                pg = Decimal(
                    self.s.query(Price)
                    .filter_by(asset_id=gold.id, date=date(y, m, 1))
                    .one()
                    .price_text
                )
                qty = Decimal("31.1")  # one 1 oz coin
                total = int(qty * pg * 100 * Decimal("1.04"))  # dealer premium
                self.trade(ouro, gold, d(14), "buy", qty, total, 0, conta, "NUMISMATICA PORTO OURO")

            # --- the rented flat: down payment from the term deposit (not day-to-day money) ---
            if (y, m) == (2019, 3):
                self.tx(
                    deposito,
                    d(15),
                    -cents(148000 - 104000 + 11800),
                    "ESCRITURA APARTAMENTO SETUBAL",
                    notes="Down payment and purchase costs of the flat",
                )

            # --- keep the current account between about 3k and 9k: the rest goes to savings ---
            eom = day(y, m, 28)
            if eom <= END:
                bal = self.balance[conta.id]
                if bal > cents(9000):
                    self.transfer(
                        conta,
                        poupanca,
                        eom,
                        (bal - cents(6000)) // 10000 * 10000,
                        "TRF POUPANCA",
                        "Transferência da conta à ordem",
                    )
                elif bal < cents(3000):
                    self.transfer(
                        poupanca,
                        conta,
                        eom,
                        (cents(6000) - bal) // 10000 * 10000,
                        "TRF CONTA ORDEM",
                        "TRF DA POUPANCA",
                    )
                if self.balance[poupanca.id] > cents(35000):
                    self.transfer(
                        poupanca,
                        deposito,
                        eom,
                        cents(20000),
                        "TRF DEPOSITO PRAZO",
                        "Reforço depósito",
                    )
            self.s.flush()


def build(path: Path) -> Path:
    path = Path(path)
    if path.exists():
        raise SystemExit(f"{path} already exists; choose another name or delete it first.")
    settings = Settings(db_path=path, auto_backup=False)
    run_migrations(settings)
    engine = make_engine(settings)
    with make_session_factory(engine)() as session:
        Demo(session).build()
        loans.switch_on(session)  # installments split into interest + capital, as in the app
        session.flush()
        loans.apply(session, loans.payments(session))
        session.commit()
    engine.dispose()
    return path


if __name__ == "__main__":  # pragma: no cover
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "data/demo/wealth-demo.db")
    target.parent.mkdir(parents=True, exist_ok=True)
    print(f"Demo database written to {build(target)}")
