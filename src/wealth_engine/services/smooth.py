"""Values entered now and then (a house once a year), read as a straight line in charts."""

from datetime import date


def between(points: list[tuple[date, int]], day: date) -> int | None:
    """The value on a day, on a straight line between the entered values around it.

    Before the first value: None. After the last one: the last value (flat until a new one).
    `points` are (date, value) sorted by date.
    """
    before = after = None
    for d, v in points:
        if d <= day:
            before = (d, v)
        else:
            after = (d, v)
            break
    if before is None:
        return None
    if after is None or before[0] == day:
        return before[1]
    share = (day - before[0]).days / (after[0] - before[0]).days
    return round(before[1] + (after[1] - before[1]) * share)


def house_points(acc, snaps: list[tuple[date, int]]) -> list[tuple[date, int]]:
    """A house's entered values, starting from its purchase (date, price) when known."""
    d = acc.property_details
    if d is None or d.purchase_date is None or d.purchase_price is None:
        return snaps
    later = [(day, v) for day, v in snaps if day > d.purchase_date]
    return [(d.purchase_date, d.purchase_price), *later]
