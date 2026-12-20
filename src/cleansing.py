###############################################################################
# Script Name   : cleansing.py
# Objective     : Reusable cleansing functions: whitespace, casing, defaults,
#                 email check, dates, money and quantities.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 21-12-2026
# Modified By   : Krishna
# Comments      : No database access and no logging, so each function can be
#                 tested on its own. A value that cannot be repaired raises
#                 ValueError; the caller rejects the row and logs the reason.
###############################################################################

"""
Pseudocode:
Step 1: Treat empty text and NULL words as missing.
Step 2: Trim and collapse whitespace with a regex, then fix the casing.
Step 3: Fill missing values with the defaults of the STTM.
Step 4: Validate emails, dates, money and quantities.
"""

import re
import unicodedata
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

NULL_WORDS = {"", "NULL", "N/A", "#N/A", "NA", "NONE", "NAN"}
DEFAULT_EMAIL = "not_provided@unknown.com"

WHITESPACE = re.compile(r"\s+")
TRAILING_PUNCTUATION = re.compile(r"[\s.,;:!_/\-]+$")
WORD = re.compile(r"\w+(?:['\u2019]\w+)*")
EMAIL = re.compile(r"[a-z0-9_%+'-]+(?:\.[a-z0-9_%+'-]+)*"
                   r"@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}")
DECIMAL_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
WHOLE_NUMBER = re.compile(r"[+-]?[0-9]+(?:\.0+)?")

CENT = Decimal("0.01")
MAX_INT = 2147483647


# =============================================================================
# TEXT
# =============================================================================
def collapse_spaces(value):
    """Trim the text and turn every run of whitespace into one space."""
    return WHITESPACE.sub(" ", unicodedata.normalize("NFC", value or "")).strip()


def clean_text(value):
    """Return the trimmed text, or None if the value is missing."""
    text = collapse_spaces(value)
    return None if text.upper() in NULL_WORDS else text


def check_length(text, max_length, field):
    """Return the text, or raise ValueError if it does not fit the column."""
    if len(text) > max_length:
        raise ValueError(f"{field} is longer than {max_length} characters")
    return text


def title_word(match):
    """Title-case one word: sharma -> Sharma, d'souza -> D'Souza, women's -> Women's."""
    parts = re.split(r"(['\u2019])", match.group(0).lower())
    result = parts[0].capitalize()
    for i in range(1, len(parts), 2):
        mark, rest = parts[i], parts[i + 1]
        # D'Souza and O'Brien have one letter before the apostrophe; women's does not
        result += mark + (rest.capitalize() if len(parts[i - 1]) == 1 else rest)
    return result


def title_case(text):
    """Title-case a text without breaking apostrophes."""
    return WORD.sub(title_word, text)


def clean_upper(value, default, max_length, field):
    """Trim, collapse spaces, uppercase and default a missing value."""
    text = clean_text(value)
    return check_length(text.upper(), max_length, field) if text else default


def clean_title(value, default, max_length, field):
    """Trim, collapse spaces, Title Case and default a missing value."""
    text = clean_text(value)
    return check_length(title_case(text), max_length, field) if text else default


def clean_name(value, default, max_length, field):
    """Same as clean_title, and also strip punctuation at the end of the name."""
    text = TRAILING_PUNCTUATION.sub("", clean_text(value) or "")
    return clean_title(text, default, max_length, field)


def clean_key(value, max_length, field):
    """Clean a business ID (trim, uppercase); a missing ID raises ValueError."""
    text = clean_text(value)
    if text is None:
        raise ValueError(f"{field} is missing")
    return check_length(text.upper(), max_length, field)


def clean_email(value, max_length=100):
    """Trim and lowercase an email; return the default if it is missing or not valid."""
    text = (clean_text(value) or "").lower()
    if not text or len(text) > max_length or not EMAIL.fullmatch(text):
        return DEFAULT_EMAIL
    return text


# =============================================================================
# DATES
# =============================================================================
def parse_datetime(value, formats, field):
    """Return a datetime without fractions of a second, or None if missing."""
    text = clean_text(value)
    if text is None:
        return None
    for fmt in formats:
        try:
            return datetime.strptime(text, fmt).replace(microsecond=0)
        except ValueError:
            continue
    raise ValueError(f"{field} '{text}' is not a valid date")


def parse_date(value, formats, field):
    """Return a date, or None if missing."""
    parsed = parse_datetime(value, formats, field)
    return parsed.date() if parsed else None


# =============================================================================
# NUMBERS (Decimal only, never float)
# =============================================================================
def round_money(amount):
    """Round to 2 decimal places, halves away from zero (same as MySQL ROUND)."""
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def parse_decimal(value, field):
    """Return a Decimal with 2 decimal places, or None if missing."""
    text = clean_text(value)
    if text is None:
        return None
    if not DECIMAL_NUMBER.fullmatch(text):
        raise ValueError(f"{field} '{text}' is not a number")
    number = Decimal(text)
    if number != round_money(number):
        raise ValueError(f"{field} '{text}' has more than 2 decimal places")
    return round_money(number)


def parse_quantity(value, field):
    """Return a whole number; missing, fractional or too large raises ValueError."""
    text = clean_text(value)
    if text is None:
        raise ValueError(f"{field} is missing")
    if not WHOLE_NUMBER.fullmatch(text):
        raise ValueError(f"{field} '{text}' is not a whole number")
    number = int(Decimal(text))
    if abs(number) > MAX_INT:
        raise ValueError(f"{field} '{text}' is too large")
    return number
