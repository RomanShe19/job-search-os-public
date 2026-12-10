"""Explicit RUB salary bounds and conservative net comparison."""

import re
from decimal import Decimal

_AMOUNT = r"(?P<number>\d{1,3}(?: \d{3})+|\d+(?:[.,]\d+)?)(?:\s*(?P<unit>тыс\.?|[kк]))?"


def salary_filter(text: str) -> dict:
    normalized = text.lower().replace("\xa0", " ").replace("\u202f", " ")
    result = dict(
        salary_min_net_rub=None,
        salary_max_net_rub=None,
        salary_filter_status="PASS_SALARY_UNSPECIFIED",
    )
    if re.search(r"\$|€|usd|eur|тенге|₸", normalized) and not re.search(r"₽|руб|rub", normalized):
        return result
    matches = list(re.finditer(_AMOUNT, normalized))
    # Bare small numbers are not salaries; multipliers and currency make them explicit.
    matches = [
        m
        for m in matches
        if m["unit"]
        or int(Decimal(m["number"].replace(" ", "").replace(",", "."))) >= 10000
        or re.search(r"₽|руб|rub", normalized)
    ]
    if not matches:
        return result
    values = [
        int(Decimal(m["number"].replace(" ", "").replace(",", ".")) * (1000 if m["unit"] else 1))
        for m in matches[:2]
    ]
    if re.search(r"до вычета|gross", normalized):
        values = [int(Decimal(value) * Decimal("0.87")) for value in values]
    prefix = normalized[: matches[0].start()].strip()
    if len(values) == 2:
        low, high = values
        if high < low:
            return result
    elif re.search(r"\bот$", prefix):
        low, high = values[0], None
    elif re.search(r"\bдо$", prefix):
        low, high = None, values[0]
    else:
        low = high = values[0]
    if high is not None and high < 150000:
        status = "EXCLUDED_BELOW_SALARY_FLOOR"
    elif low is not None and low >= 150000:
        status = "PASS_SALARY_MEETS_FLOOR"
    else:
        status = "PASS_SALARY_OVERLAPS_FLOOR"
    return dict(salary_min_net_rub=low, salary_max_net_rub=high, salary_filter_status=status)
