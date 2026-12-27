# Owner: Emirhan Ulu (ulue23)
"""Parsing of submitted numbers within the limits of the column types in sql/schema.sql."""
from decimal import Decimal, InvalidOperation
import re

INTEGER_MAX = 2147483647
MONEY_MAX = Decimal("99999999.99")  # NUMERIC(10, 2)
SHIPPING_COST_MAX = Decimal("999999.99")  # NUMERIC(8, 2)

# Shown when PostgreSQL still rejects a value (psycopg2.DataError)
INVALID_VALUE_MESSAGE = (
    "Nothing was saved: a value is too large or not valid. Check the fields and try again."
)

# int() and Decimal() also accept underscores, non-ASCII digits, NaN and Infinity; str.isdigit()
# even accepts characters such as '²' that int() rejects. The length limit keeps int() from failing.
_INTEGER_RE = re.compile(r"[+-]?[0-9]{1,1000}")
_DECIMAL_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _check_range(value, label: str, minimum, maximum) -> None:
    if value < minimum:
        if minimum == 0:
            raise ValueError(f"{label} cannot be negative.")
        raise ValueError(f"{label} must be at least {minimum:,}.")
    if value > maximum:
        raise ValueError(f"{label} must be at most {maximum:,}.")


def parse_integer(raw: str, label: str, minimum: int = 0, maximum: int = INTEGER_MAX) -> int:
    """Return the submitted whole number, or raise ValueError with a message for the user."""
    text = (raw or "").strip()
    if not _INTEGER_RE.fullmatch(text):
        raise ValueError(f"{label} must be a whole number.")
    value = int(text)
    _check_range(value, label, minimum, maximum)
    return value


def parse_decimal(raw: str, label: str, maximum: Decimal = MONEY_MAX) -> Decimal:
    """Return the submitted non-negative number rounded to two decimal places.

    Raises ValueError with a message for the user.
    """
    text = (raw or "").strip()
    try:
        if not _DECIMAL_RE.fullmatch(text):
            raise InvalidOperation
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{label} must be a number (e.g. 0.18 or 9.99).") from None
    # Checked before rounding, because quantize() fails on very large numbers.
    _check_range(value, label, 0, maximum)
    return value.quantize(Decimal("0.01"))


def parse_id(raw: str):
    """Return a positive integer that fits a key column, or None if blank or invalid."""
    try:
        return parse_integer(raw, "ID", minimum=1)
    except ValueError:
        return None
