"""Investments: holdings, assets and prices, trades (buy, sell, move)."""

from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from wealth_engine.dates import parse_date
from wealth_engine.i18n import _, format_date
from wealth_engine.models import (
    ASSET_KIND_LABELS,
    DEFAULT_UNITS,
    Account,
    Asset,
    AssetKind,
    Price,
    Side,
    TrackingMode,
    Trade,
)
from wealth_engine.money import MoneyError, cents_to_input, format_money, parse_money
from wealth_engine.routes.templating import base_context, templates
from wealth_engine.services.accounts import list_balances
from wealth_engine.services.investments import (
    OversellError,
    QuantityError,
    book,
    build_book,
    check_book,
    delete_trade,
    fmt_price,
    fmt_qty,
    investment_accounts,
    link_payment,
    load_trades,
    new_pair_id,
    parse_price,
    parse_quantity,
    record_trade_price,
    set_price,
    unlink_payment,
    yearly_realised,
    yearly_return,
)

router = APIRouter(prefix="/investments")

templates.env.filters["qty"] = fmt_qty
templates.env.filters["price"] = fmt_price


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _money_accounts(session: Session) -> list[Account]:
    """Accounts a trade can be paid from: daily accounts and savings (not houses or loans)."""
    return list(
        session.scalars(
            select(Account)
            .where(
                Account.type.in_(["current", "savings", "cash", "credit_card"]),
                Account.archived.is_(False),
            )
            .order_by(Account.name)
        )
    )


def _assets(session: Session) -> list[Asset]:
    return list(session.scalars(select(Asset).order_by(Asset.name)))


# --- overview ------------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def overview(request: Request):
    with request.app.state.session_factory() as session:
        b = book(session)
        accounts = investment_accounts(session)
        balances = {x.account.id: x for x in list_balances(session)}
        groups = []
        for account in accounts:
            holdings = b.for_account(account.id)
            groups.append(
                {
                    "account": account,
                    "holdings": holdings,
                    "balance": balances.get(account.id),
                    "cost": sum(h.cost for h in holdings),
                    "value": sum(h.value if h.value is not None else h.cost for h in holdings),
                }
            )
        balance_only = [
            x
            for x in balances.values()
            if x.account.purpose == "investment"
            and x.account.tracking_mode == TrackingMode.BALANCE_ONLY
            and x.account.type != "real_estate"
        ]
        held = [h for g in groups for h in g["holdings"]]
        realised = yearly_realised(b.sales)
        cash_total = sum(
            g["balance"].balance - g["value"] for g in groups if g["holdings"] and g["balance"]
        )
        # Value-only accounts count too: what you put in vs their latest value (all unrealised)
        bo_invested = sum(x.invested if x.invested is not None else x.balance for x in balance_only)
        bo_value = sum(x.balance for x in balance_only)
        invested = sum(h.cost for h in held) + bo_invested
        value = sum(h.value if h.value is not None else h.cost for h in held) + bo_value
        context = base_context(request, "investments") | {
            "groups": groups,
            "balance_only": sorted(balance_only, key=lambda x: x.account.name),
            "invested": invested,
            "value": value,
            "gain": value - invested,
            "cash_total": cash_total,
            "gain_pct": (value - invested) / invested * 100 if invested else None,
            "realised_year": realised.get(date.today().year, 0),
            "realised": realised,
            "missing_prices": [h for h in held if h.price is None],
            "sales": sorted(b.sales, key=lambda s: s.trade.date, reverse=True)[:20],
            "has_assets": bool(_assets(session)),
        }
        return templates.TemplateResponse(request, "investments/index.html", context)


# --- assets and prices ---------------------------------------------------------------------


def _assets_context(request, session, values=None, error=None, price_error=None) -> dict:
    b = book(session)
    rows = []
    for asset in _assets(session):
        holdings = b.for_asset(asset.id)
        qty = sum((h.quantity for h in holdings), Decimal(0))
        latest = session.scalar(
            select(Price).where(Price.asset_id == asset.id).order_by(Price.date.desc()).limit(1)
        )
        rows.append(
            {
                "asset": asset,
                "quantity": qty,
                "price": latest,
                "value": round(qty * latest.price * 100) if latest else None,
                "cost": sum(h.cost for h in holdings),
            }
        )
    return base_context(request, "investments") | {
        "rows": rows,
        "kinds": ASSET_KIND_LABELS,
        "default_units": DEFAULT_UNITS,
        "values": values or {"kind": "gold", "unit": "g"},
        "error": error,
        "price_error": price_error,
        "today": date.today().isoformat(),
    }


@router.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request):
    with request.app.state.session_factory() as session:
        context = _assets_context(request, session)
        return templates.TemplateResponse(request, "investments/assets.html", context)


@router.post("/assets", response_class=HTMLResponse)
async def create_asset(request: Request):
    form = await request.form()
    values = {k: (form.get(k) or "").strip() for k in ("name", "kind", "unit", "notes")}
    with request.app.state.session_factory() as session:
        error = None
        if not values["name"]:
            error = _("Give the asset a name, e.g. Gold or Bitcoin (BTC).")
        elif values["kind"] not in {k.value for k in AssetKind}:
            error = _("Choose a kind.")
        elif not values["unit"]:
            error = _("Give the unit you count it in, e.g. g or BTC.")
        elif session.scalar(select(Asset).where(Asset.name == values["name"])):
            error = _("There is already an asset called “%(name)s”.", name=values["name"])
        if error:
            context = _assets_context(request, session, values, error)
            return templates.TemplateResponse(
                request, "investments/assets.html", context, status_code=422
            )
        asset = Asset(
            name=values["name"],
            kind=values["kind"],
            unit=values["unit"],
            notes=values["notes"] or None,
        )
        session.add(asset)
        session.commit()
        back = form.get("next") or "/investments/assets"
        if back.startswith("/investments/trades/new"):
            back = f"/investments/trades/new?asset={asset.id}"
        return RedirectResponse(back if back.startswith("/") else "/", status_code=303)


def _get_asset(session: Session, asset_id: int) -> Asset:
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404)
    return asset


@router.post("/assets/{asset_id}/price", response_class=HTMLResponse)
async def add_price(request: Request, asset_id: int):
    form = await request.form()
    back = form.get("next") or f"/investments/assets/{asset_id}"
    with request.app.state.session_factory() as session:
        asset = _get_asset(session, asset_id)
        try:
            price = parse_price(form.get("price") or "")
            day = parse_date(form.get("date") or "") if form.get("date") else date.today()
        except ValueError as exc:
            message = str(exc) if isinstance(exc, QuantityError) else _("Enter a valid date.")
            if back == "/investments/assets":
                context = _assets_context(request, session, price_error=(asset.id, message))
                return templates.TemplateResponse(
                    request, "investments/assets.html", context, status_code=422
                )
            context = _asset_context(request, session, asset, price_error=message)
            return templates.TemplateResponse(
                request, "investments/asset.html", context, status_code=422
            )
        set_price(session, asset.id, day, price)
        session.commit()
    return RedirectResponse(back if back.startswith("/") else "/", status_code=303)


@router.post("/prices/{price_id}/delete")
def delete_price(request: Request, price_id: int):
    with request.app.state.session_factory() as session:
        price = session.get(Price, price_id)
        if price is None:
            raise HTTPException(status_code=404)
        asset_id = price.asset_id
        session.delete(price)
        session.commit()
    return RedirectResponse(f"/investments/assets/{asset_id}", status_code=303)


def _asset_context(request, session, asset: Asset, price_error=None, edit_error=None) -> dict:
    b = book(session)
    trades = session.scalars(
        select(Trade)
        .where(Trade.asset_id == asset.id)
        .options(selectinload(Trade.account), selectinload(Trade.transaction))
        .order_by(Trade.date.desc(), Trade.id.desc())
    ).all()
    prices = session.scalars(
        select(Price).where(Price.asset_id == asset.id).order_by(Price.date.desc())
    ).all()
    holdings = b.for_asset(asset.id)
    sales = [s for s in b.sales if s.trade.asset_id == asset.id]
    quantity = sum((h.quantity for h in holdings), Decimal(0))
    cost = sum(h.cost for h in holdings)
    value = sum(h.value or 0 for h in holdings) if prices else None
    # yearly return since the first purchase: buys out, sales in, today's value in
    flows = [
        (t.date, -t.total_cents if t.side == Side.BUY else t.total_cents)
        for t in trades
        if t.side in (Side.BUY, Side.SELL)
    ]
    if value and prices:
        flows.append(
            (max(prices[0].date, max((t.date for t in trades), default=prices[0].date)), value)
        )
    return base_context(request, "investments") | {
        "asset": asset,
        "yearly": yearly_return(flows) if value else None,
        "since": (since := min((t.date for t in trades if t.side == Side.BUY), default=None)),
        # under a year a yearly rate blows small moves up: show the plain change instead
        "short": since is not None and (date.today() - since).days < 365,
        "trades": trades,
        "prices": prices,
        "holdings": holdings,
        "quantity": quantity,
        "cost": cost,
        "average": Decimal(cost) / 100 / quantity if quantity else None,
        "value": value,
        "sales": {s.trade.id: s for s in sales},
        "today": date.today().isoformat(),
        "price_error": price_error,
        "edit_error": edit_error,
        "kinds": ASSET_KIND_LABELS,
        "account_names": dict(session.execute(select(Account.id, Account.name)).all()),
    }


@router.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_page(request: Request, asset_id: int, note: str = ""):
    with request.app.state.session_factory() as session:
        asset = _get_asset(session, asset_id)
        context = _asset_context(request, session, asset) | {"note": note}
        return templates.TemplateResponse(request, "investments/asset.html", context)


@router.post("/assets/{asset_id}/edit", response_class=HTMLResponse)
async def edit_asset(request: Request, asset_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        asset = _get_asset(session, asset_id)
        name = (form.get("name") or "").strip()
        unit = (form.get("unit") or "").strip()
        error = None
        if not name or not unit:
            error = _("Name and unit can't be empty.")
        elif session.scalar(select(Asset).where(Asset.name == name, Asset.id != asset.id)):
            error = _("There is already an asset called “%(name)s”.", name=name)
        if error:
            context = _asset_context(request, session, asset, edit_error=error)
            return templates.TemplateResponse(
                request, "investments/asset.html", context, status_code=422
            )
        asset.name = name
        asset.unit = unit
        if form.get("kind") in {k.value for k in AssetKind}:
            asset.kind = form.get("kind")
        asset.notes = (form.get("notes") or "").strip() or None
        session.commit()
    return RedirectResponse(f"/investments/assets/{asset_id}", status_code=303)


@router.post("/assets/{asset_id}/delete")
def delete_asset(request: Request, asset_id: int):
    with request.app.state.session_factory() as session:
        asset = _get_asset(session, asset_id)
        if session.scalar(select(Trade.id).where(Trade.asset_id == asset.id).limit(1)):
            raise HTTPException(status_code=400, detail=_("Delete its trades first."))
        session.delete(asset)
        session.commit()
    return RedirectResponse("/investments/assets", status_code=303)


# --- trades --------------------------------------------------------------------------------


def _trade_form_context(request, session, values: dict, errors: dict, trade=None) -> dict:
    return base_context(request, "investments") | {
        "accounts": investment_accounts(session),
        "assets": _assets(session),
        "pay_accounts": _money_accounts(session),
        "values": values,
        "errors": errors,
        "trade": trade,
        "kinds": ASSET_KIND_LABELS,
        "default_units": DEFAULT_UNITS,
    }


def _read_trade_form(form) -> tuple[dict, dict, dict]:
    keys = ("account_id", "asset_id", "date", "side", "quantity", "total", "fee", "notes", "pay")
    values = {k: (form.get(k) or "").strip() for k in keys}
    errors: dict[str, str] = {}
    parsed: dict = {}
    parsed["account_id"] = _int(values["account_id"])
    parsed["asset_id"] = _int(values["asset_id"])
    if not parsed["account_id"]:
        errors["account_id"] = _("Choose the account that holds it.")
    if not parsed["asset_id"]:
        errors["asset_id"] = _("Choose the asset.")
    if values["side"] not in (Side.BUY, Side.SELL):
        errors["side"] = _("Choose buy or sell.")
    try:
        parsed["date"] = parse_date(values["date"])
    except ValueError:
        errors["date"] = _("Enter a valid date.")
    try:
        parsed["quantity"] = parse_quantity(values["quantity"])
    except QuantityError as exc:
        errors["quantity"] = str(exc)
    try:
        parsed["total"] = abs(parse_money(values["total"]))
        if parsed["total"] == 0:
            errors["total"] = _("Enter what you paid or received.")
    except MoneyError as exc:
        errors["total"] = str(exc)
    try:
        parsed["fee"] = abs(parse_money(values["fee"])) if values["fee"] else 0
    except MoneyError as exc:
        errors["fee"] = str(exc)
    return values, errors, parsed


def _apply_payment(session, trade: Trade, pay: str) -> str | None:
    """pay: '' (not recorded), 'cash' (this account's own cash) or an account id."""
    unlink_payment(session, trade)
    trade.uses_cash = pay == "cash"
    pay_id = _int(pay)
    if pay_id:
        account = session.get(Account, pay_id)
        if account is not None and account.id != trade.account_id:
            tx, created = link_payment(session, trade, account)
            if created:
                return _(
                    "Added %(amount)s to %(account)s.",
                    amount=format_money(tx.amount),
                    account=account.name,
                )
            return _(
                "Linked to the matching line in %(account)s (%(date)s).",
                account=account.name,
                date=format_date(tx.date),
            )
    return None


@router.get("/trades/new", response_class=HTMLResponse)
def new_trade(request: Request, account: str = "", asset: str = "", side: str = "buy"):
    with request.app.state.session_factory() as session:
        values = {
            "account_id": account,
            "asset_id": asset,
            "date": date.today().isoformat(),
            "side": side if side in ("buy", "sell") else "buy",
            "pay": "",
        }
        context = _trade_form_context(request, session, values, {})
        return templates.TemplateResponse(request, "investments/trade_form.html", context)


def _save_trade(request, session, form, trade: Trade | None):
    values, errors, parsed = _read_trade_form(form)
    account = session.get(Account, parsed["account_id"] or 0)
    asset = session.get(Asset, parsed["asset_id"] or 0)
    if parsed["account_id"] and account is None:
        errors["account_id"] = _("Choose the account that holds it.")
    if parsed["asset_id"] and asset is None:
        errors["asset_id"] = _("Choose the asset.")
    if not errors and parsed["fee"] > parsed["total"] and values["side"] == Side.BUY:
        errors["fee"] = _("The fee is part of the total, so it can't be bigger.")
    if errors:
        context = _trade_form_context(request, session, values, errors, trade)
        return templates.TemplateResponse(
            request, "investments/trade_form.html", context, status_code=422
        )
    created = trade is None
    if created:
        trade = Trade()
        session.add(trade)
    trade.account_id = account.id
    trade.asset_id = asset.id
    trade.asset = asset
    trade.date = parsed["date"]
    trade.side = values["side"]
    trade.quantity = parsed["quantity"]
    trade.total_cents = parsed["total"]
    trade.fee_cents = parsed["fee"]
    trade.notes = values["notes"] or None
    try:
        check_book(session)
    except OversellError as exc:
        session.rollback()
        context = _trade_form_context(request, session, values, {"quantity": str(exc)}, trade)
        return templates.TemplateResponse(
            request, "investments/trade_form.html", context, status_code=422
        )
    note = _apply_payment(session, trade, values["pay"])
    record_trade_price(session, trade)
    session.commit()
    url = f"/investments/assets/{asset.id}"
    if note:
        url += "?" + urlencode({"note": note})
    return RedirectResponse(url, status_code=303)


@router.post("/trades/new", response_class=HTMLResponse)
async def create_trade(request: Request):
    form = await request.form()
    with request.app.state.session_factory() as session:
        return _save_trade(request, session, form, None)


def _get_trade(session: Session, trade_id: int) -> Trade:
    trade = session.get(Trade, trade_id)
    if trade is None:
        raise HTTPException(status_code=404)
    return trade


@router.get("/trades/{trade_id}/edit", response_class=HTMLResponse)
def edit_trade(request: Request, trade_id: int):
    with request.app.state.session_factory() as session:
        trade = _get_trade(session, trade_id)
        if trade.side not in (Side.BUY, Side.SELL):
            return RedirectResponse(f"/investments/assets/{trade.asset_id}", status_code=303)
        pay = "cash" if trade.uses_cash else ""
        if trade.transaction is not None:
            pay = str(trade.transaction.account_id)
        values = {
            "account_id": str(trade.account_id),
            "asset_id": str(trade.asset_id),
            "date": trade.date.isoformat(),
            "side": trade.side,
            "quantity": format(trade.quantity, "f"),
            "total": cents_to_input(trade.total_cents),
            "fee": cents_to_input(trade.fee_cents) if trade.fee_cents else "",
            "notes": trade.notes or "",
            "pay": pay,
        }
        context = _trade_form_context(request, session, values, {}, trade)
        return templates.TemplateResponse(request, "investments/trade_form.html", context)


@router.post("/trades/{trade_id}/edit", response_class=HTMLResponse)
async def update_trade(request: Request, trade_id: int):
    form = await request.form()
    with request.app.state.session_factory() as session:
        trade = _get_trade(session, trade_id)
        return _save_trade(request, session, form, trade)


@router.post("/trades/{trade_id}/delete")
def remove_trade(request: Request, trade_id: int):
    with request.app.state.session_factory() as session:
        trade = _get_trade(session, trade_id)
        asset_id = trade.asset_id
        delete_trade(session, trade)
        try:
            check_book(session)
        except OversellError as exc:
            session.rollback()
            raise HTTPException(
                status_code=400,
                detail=_("Can't delete it: a later sale needs these units.") + f" {exc}",
            ) from exc
        session.commit()
    return RedirectResponse(f"/investments/assets/{asset_id}", status_code=303)


@router.post("/trades/preview", response_class=HTMLResponse)
async def preview_trade(request: Request):
    """Price per unit and, for a sale, the FIFO cost and gain - shown while you type."""
    form = await request.form()
    values, errors, parsed = _read_trade_form(form)
    context: dict = {"unit_price": None, "sale": None, "error": None, "asset": None}
    with request.app.state.session_factory() as session:
        asset = session.get(Asset, parsed.get("asset_id") or 0)
        context["asset"] = asset
        if "quantity" in parsed and "total" in parsed and asset:
            context["unit_price"] = Decimal(parsed["total"]) / 100 / parsed["quantity"]
        if (
            values["side"] == Side.SELL
            and not errors
            and asset
            and session.get(Account, parsed["account_id"] or 0)
        ):
            trades = [t for t in load_trades(session) if t.id != _int(form.get("trade_id"))]
            probe = Trade(
                id=10**9,
                account_id=parsed["account_id"],
                asset_id=asset.id,
                asset=asset,
                date=parsed["date"],
                side=Side.SELL,
                quantity_text=format(parsed["quantity"], "f"),
                total_cents=parsed["total"],
            )
            try:
                b = build_book([*trades, probe])
                context["sale"] = next(s for s in b.sales if s.trade is probe)
            except OversellError as exc:
                context["error"] = str(exc)
            session.expunge_all()
    return templates.TemplateResponse(request, "investments/_preview.html", context)


# --- moves between your own accounts -------------------------------------------------------


@router.get("/moves/new", response_class=HTMLResponse)
def new_move(request: Request, asset: str = "", account: str = ""):
    with request.app.state.session_factory() as session:
        context = base_context(request, "investments") | {
            "accounts": investment_accounts(session),
            "assets": _assets(session),
            "values": {"asset_id": asset, "from_id": account, "date": date.today().isoformat()},
            "error": None,
        }
        return templates.TemplateResponse(request, "investments/move_form.html", context)


@router.post("/moves/new", response_class=HTMLResponse)
async def create_move(request: Request):
    form = await request.form()
    values = {k: (form.get(k) or "").strip() for k in ("asset_id", "from_id", "to_id", "date")}
    values["quantity"] = (form.get("quantity") or "").strip()
    values["notes"] = (form.get("notes") or "").strip()
    with request.app.state.session_factory() as session:
        asset = session.get(Asset, _int(values["asset_id"]) or 0)
        src = session.get(Account, _int(values["from_id"]) or 0)
        dst = session.get(Account, _int(values["to_id"]) or 0)
        error = None
        try:
            qty = parse_quantity(values["quantity"])
            day = parse_date(values["date"])
        except QuantityError as exc:
            error = str(exc)
        except ValueError:
            error = _("Enter a valid date.")
        if asset is None or src is None or dst is None:
            error = _("Choose the asset and both accounts.")
        elif src.id == dst.id:
            error = _("Choose two different accounts.")
        if not error:
            pair = new_pair_id()
            for account, side in ((src, Side.TRANSFER_OUT), (dst, Side.TRANSFER_IN)):
                t = Trade(
                    account_id=account.id,
                    asset_id=asset.id,
                    asset=asset,
                    date=day,
                    side=side,
                    total_cents=0,
                    fee_cents=0,
                    notes=values["notes"] or None,
                    pair_id=pair,
                )
                t.quantity = qty
                session.add(t)
            try:
                check_book(session)
            except OversellError as exc:
                session.rollback()
                error = str(exc)
        if error:
            context = base_context(request, "investments") | {
                "accounts": investment_accounts(session),
                "assets": _assets(session),
                "values": values,
                "error": error,
            }
            return templates.TemplateResponse(
                request, "investments/move_form.html", context, status_code=422
            )
        session.commit()
        return RedirectResponse(f"/investments/assets/{asset.id}", status_code=303)
