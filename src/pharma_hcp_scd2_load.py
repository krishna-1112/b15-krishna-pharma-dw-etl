###############################################################################
# Script Name   : pharma_hcp_scd2_load.py
# Objective     : Run the whole HCP territory realignment pipeline in one
#                 script: create the star schema, load Dim_HCP (incremental +
#                 SCD Type 2), Dim_Product and Fact_Rx_Sales, then run the
#                 tests D-1 to F-2 and write the test execution document.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 22-12-2026
# Modified By   : Krishna
# Comments      : One script: the helper modules and the test runner were
#                 merged into this file. MySQL details and file paths are read
#                 from config/config.ini. Another config file can be given with
#                 --config <path> or the environment variable PHARMA_ETL_CONFIG.
#                 The DDL is in ddl/*.sql and the test queries in tests/*.sql.
#                 Log -> logs/pharma_hcp_scd2_load_<YYYYMMDD_HHMMSS>.log
###############################################################################

"""
Pseudocode:
Step 1: Read config.ini and start the timestamped log file.
Step 2: Create the database and tables, seed the UNKNOWN provider and the watermark.
Step 3: Validate the 4 CSV files (exists, not empty, required columns, has data).
Step 4: Load the Day 1 provider file into Dim_HCP and advance the watermark.
Step 5: Load the Day 2 provider file into Dim_HCP with SCD Type 2 and advance the watermark.
Step 6: Load the product file into Dim_Product (SCD Type 1).
Step 7: Load the sales into Fact_Rx_Sales with point-in-time surrogate keys.
Step 8: Verify the loaded tables (row counts, one active version per provider).
Step 9: Run every check of tests/test_*.sql and compare actual with expected.
Step 10: Export the evidence queries to CSV files.
Step 11: Write the test execution document and print the execution summary.
"""

import argparse
import configparser
import csv
import glob
import logging
import os
import re
import sys
import unicodedata
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

import mysql.connector
import pandas as pd
from mysql.connector import pooling
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# Project root = one folder above src/ (works from any terminal folder)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_NAME = os.path.splitext(os.path.basename(__file__))[0]
CONFIG_ENV_VARIABLE = "PHARMA_ETL_CONFIG"

# Cleansing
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

# Dim_HCP
TABLE_ID = "Dim_HCP"
UNKNOWN_HCP_SK = -1
UNKNOWN_HCP_ID = "UNKNOWN"
OPEN_END_DATE = datetime(9999, 12, 31, 23, 59, 59)

HCP_COLUMNS = ["hcp_id", "npi", "full_name", "specialty", "clinic_city", "territory_code",
               "tier", "email", "created_date", "modified_date"]
# A change in one of these creates a new version (SCD Type 2)
TRACKED_COLUMNS = ["territory_code", "tier", "specialty", "clinic_city"]
# A change only in these updates the active version in place (no new version)
UNTRACKED_COLUMNS = ["full_name", "npi", "email"]

# Dim_Product
PRODUCT_COLUMNS = ["product_id", "brand_name", "therapeutic_area", "unit_price",
                   "rebate_pct", "launch_date"]
COMPARED_COLUMNS = ["brand_name", "therapeutic_area", "unit_price", "rebate_pct",
                    "launch_date", "launch_year"]
MAX_PRICE = Decimal("99999999.99")

# Fact_Rx_Sales
RX_COLUMNS = ["rx_id", "rx_date", "hcp_id", "product_id", "trx_qty", "nrx_qty"]
FACT_COLUMNS = ["rx_date", "hcp_sk", "product_sk", "trx_qty", "nrx_qty", "gross_sales_amt",
                "discount_amt", "net_sales_amt", "nrx_pct"]
HUNDRED = Decimal("100")
MAX_AMOUNT = Decimal("9999999999.99")

# Tests and the test execution document
ZERO_ROWS = "ZERO ROWS"
INFO_ONLY = "INFO"
MAX_LOGGED_ROWS = 15

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
STATUS_FILL = {"PASS": PatternFill("solid", fgColor="C6EFCE"),
               "FAIL": PatternFill("solid", fgColor="FFC7CE"),
               "INFO": PatternFill("solid", fgColor="DDEBF7")}
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

log = logging.getLogger(SCRIPT_NAME)


# =============================================================================
# PATHS, CONFIG AND LOG FILE
# =============================================================================
def now_text():
    """Current date and time as DD/MM/YYYY HH:MM:SS for the log."""
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def resolve(path):
    """Turn a path from config.ini into a full path under the project root."""
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


def read_config(description):
    """Read the config file chosen on the command line and return (config, path)."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--config", default=os.environ.get(
        CONFIG_ENV_VARIABLE, os.path.join("config", "config.ini")),
        help="config file to use (default: config/config.ini)")
    path = resolve(parser.parse_args().config)

    # interpolation=None lets the password and the date formats contain a % sign
    config = configparser.ConfigParser(interpolation=None)
    if not config.read(path, encoding="utf-8"):
        raise FileNotFoundError(f"{path} not found")
    return config, path


def setup_logging(log_dir, script_name):
    """Log to the console and to logs/<Scriptname_Timestamp>.log."""
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"{script_name}_{datetime.now():%Y%m%d_%H%M%S}.log")
    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s",
                                  datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    log.setLevel(logging.INFO)
    log.handlers.clear()
    log.addHandler(file_handler)
    log.addHandler(console_handler)
    return log_file


# =============================================================================
# SQL FILES
# =============================================================================
def read_sql_statements(path):
    """Return the statements of a .sql file (a statement ends with ; at a line end)."""
    statements, current = [], []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip().startswith("--"):
                continue
            current.append(line)
            if line.rstrip().endswith(";"):
                statements.append("".join(current).strip().rstrip(";"))
                current = []
    if "".join(current).strip():
        statements.append("".join(current).strip())
    return statements


# =============================================================================
# CSV FILES AND REJECTED ROWS
# =============================================================================
def reject(rejects, source_file, row_no, record_id, reason, raw_record):
    """Log a rejected row at WARNING and keep it for the output file."""
    log.warning(f"    {record_id or f'row {row_no}'}: REJECTED -> {reason}")
    rejects.append({"source_file": source_file, "source_row_no": row_no,
                    "record_id": record_id, "reason": reason, "raw_record": raw_record})


def read_csv_rows(path, rejects):
    """Read a CSV as text and return a list of dicts; rows with a wrong field count are rejected."""
    source_file = os.path.basename(path)
    good_rows = []
    # csv.reader is used because pandas silently cuts off the extra fields of a row
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = [c.strip().lower() for c in next(reader, [])]
        for row_no, fields in enumerate((r for r in reader if r), start=1):
            if len(fields) != len(header):
                reject(rejects, source_file, row_no, fields[0].strip(),
                       f"row has {len(fields)} field(s), the header has {len(header)}",
                       "|".join(fields))
                continue
            good_rows.append([row_no] + fields)
    frame = pd.DataFrame(good_rows, columns=["source_row_no"] + header)
    return frame.to_dict("records")


def raw_text(row):
    """Join the source values of a row into one text for the rejected file."""
    return "|".join(str(v) for k, v in row.items() if k != "source_row_no")


def write_rejects(rejects, output_dir):
    """Write the rejected rows to one CSV in output/ and return its path."""
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"rejected_records_{datetime.now():%Y%m%d_%H%M%S}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rejects[0]))
        writer.writeheader()
        writer.writerows(rejects)
    return path


# =============================================================================
# DATABASE CONNECTIONS
# =============================================================================
def connection_settings(db):
    """Turn the [mysql] config section into connector settings."""
    return {"host": db["host"], "port": int(db["port"]), "user": db["user"],
            "password": db["password"], "autocommit": False}


def connect_server(db):
    """Open one connection without a database, because the DDL creates the database."""
    return mysql.connector.connect(**connection_settings(db))


def create_pool(db):
    """Create a connection pool on the project database."""
    return pooling.MySQLConnectionPool(pool_name="pharma_pool",
                                       pool_size=int(db["pool_size"]),
                                       database=db["database"], **connection_settings(db))


def rollback_connection(conn):
    """Undo the open transaction, if there is a connection."""
    if conn is not None and conn.is_connected():
        conn.rollback()
        log.warning("    ROLLBACK: changes since the last commit were undone")


def close_connection(conn, cursor):
    """Close the cursor and the connection (a pooled connection goes back to the pool)."""
    if cursor is not None:
        cursor.close()
    if conn is not None and conn.is_connected():
        conn.close()
        log.info("    MySQL connection closed")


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


# =============================================================================
# CLEANSING OF ONE PROVIDER ROW
# =============================================================================
def cleanse_hcp(row, formats):
    """Return the cleansed provider row; ValueError if it cannot be loaded."""
    hcp_id = clean_key(row["hcp_id"], 20, "hcp_id")
    if hcp_id == UNKNOWN_HCP_ID:
        raise ValueError("hcp_id UNKNOWN is reserved for the default member")
    created = parse_datetime(row["created_date"], formats, "created_date")
    modified = parse_datetime(row["modified_date"], formats, "modified_date")
    if created is None and modified is None:
        raise ValueError("created_date and modified_date are both missing")

    return {
        "source_row_no": row["source_row_no"],
        "hcp_id": hcp_id,
        "npi": clean_upper(row["npi"], "UNKNOWN", 15, "npi"),
        "full_name": clean_name(row["full_name"], "Unknown", 100, "full_name"),
        "specialty": clean_upper(row["specialty"], "GENERAL PRACTICE", 50, "specialty"),
        "clinic_city": clean_title(row["clinic_city"], "Unknown", 50, "clinic_city"),
        "territory_code": clean_upper(row["territory_code"], "UNASSIGNED", 20,
                                         "territory_code"),
        "tier": clean_title(row["tier"], "Standard", 20, "tier"),
        "email": clean_email(row["email"]),
        "created_date": created or modified,
        "modified_date": modified or created,
    }


# =============================================================================
# STAGING
# =============================================================================
def stage_hcp_rows(cursor, batch_name, path, formats, rejects):
    """Reload both staging tables for the batch and return (rows read, rows rejected)."""
    # SQL used by this function (DELETE, because TRUNCATE would commit)
    delete_raw = "DELETE FROM stg_hcp_raw WHERE batch_name = %s"
    delete_clean = "DELETE FROM stg_hcp_clean WHERE batch_name = %s"
    insert_raw = """
        INSERT INTO stg_hcp_raw
            (batch_name, source_row_no, hcp_id, npi, full_name, specialty, clinic_city,
             territory_code, tier, email, created_date, modified_date, load_timestamp)
        VALUES (%(batch_name)s, %(source_row_no)s, %(hcp_id)s, %(npi)s, %(full_name)s,
                %(specialty)s, %(clinic_city)s, %(territory_code)s, %(tier)s, %(email)s,
                %(created_date)s, %(modified_date)s, NOW())
    """
    insert_clean = """
        INSERT INTO stg_hcp_clean
            (batch_name, source_row_no, hcp_id, npi, full_name, specialty, clinic_city,
             territory_code, tier, email, created_date, modified_date, load_timestamp)
        VALUES (%(batch_name)s, %(source_row_no)s, %(hcp_id)s, %(npi)s, %(full_name)s,
                %(specialty)s, %(clinic_city)s, %(territory_code)s, %(tier)s, %(email)s,
                %(created_date)s, %(modified_date)s, NOW())
    """
    rejected_before = len(rejects)
    rows = read_csv_rows(path, rejects)
    cursor.execute(delete_raw, (batch_name,))
    cursor.execute(delete_clean, (batch_name,))

    raw_rows, clean_rows, bad_emails = [], [], []
    for row in rows:
        raw_rows.append({"batch_name": batch_name, "source_row_no": row["source_row_no"],
                         **{c: row[c] or None for c in HCP_COLUMNS}})
        try:
            clean = cleanse_hcp(row, formats)
        except ValueError as e:
            reject(rejects, os.path.basename(path), row["source_row_no"],
                   row["hcp_id"].strip(), str(e), raw_text(row))
            continue
        if clean_text(row["email"]) and clean["email"] == DEFAULT_EMAIL:
            bad_emails.append(clean["hcp_id"])
        clean_rows.append({"batch_name": batch_name, **clean})

    if raw_rows:
        cursor.executemany(insert_raw, raw_rows)
    if clean_rows:
        cursor.executemany(insert_clean, clean_rows)
    rejected = len(rejects) - rejected_before
    log.info(f"    {len(raw_rows)} raw row(s) staged, {len(clean_rows)} cleansed, "
             f"{rejected} rejected")
    if bad_emails:
        log.info(f"        Invalid email replaced with the default: {', '.join(bad_emails)}")
    return len(clean_rows) + rejected, rejected


# =============================================================================
# DELTA: WATERMARK FILTER + DEDUPLICATION + ACTIVE VERSION
# =============================================================================
def read_watermark(cursor):
    """Return the Dim_HCP watermark row and lock it until the batch ends."""
    select_watermark = """
        SELECT max_created_date, max_modified_date
        FROM control_table
        WHERE table_id = %s
        FOR UPDATE
    """
    cursor.execute(select_watermark, (TABLE_ID,))
    watermark = cursor.fetchone()
    if watermark is None:
        raise ValueError(f"control_table has no row for {TABLE_ID}; run the seed script")
    return watermark


def read_delta(cursor, batch_name, watermark):
    """Return the rows newer than the watermark, ranked per provider, with the active row."""
    # rn = 1 is the latest row. created_date and source_row_no settle a tie, so the
    # result is always the same.
    select_delta = """
        WITH ranked AS (
            SELECT s.*,
                   ROW_NUMBER() OVER (PARTITION BY s.hcp_id
                                      ORDER BY s.modified_date DESC,
                                               s.created_date DESC,
                                               s.source_row_no DESC) AS rn
            FROM stg_hcp_clean s
            WHERE s.batch_name = %(batch_name)s
              AND (s.created_date > %(max_created_date)s
                   OR s.modified_date > %(max_modified_date)s)
        )
        SELECT r.source_row_no, r.rn, r.hcp_id, r.npi, r.full_name, r.specialty,
               r.clinic_city, r.territory_code, r.tier, r.email,
               r.created_date, r.modified_date,
               d.hcp_sk           AS cur_hcp_sk,
               d.npi              AS cur_npi,
               d.full_name        AS cur_full_name,
               d.specialty        AS cur_specialty,
               d.clinic_city      AS cur_clinic_city,
               d.territory_code   AS cur_territory_code,
               d.tier             AS cur_tier,
               d.email            AS cur_email,
               d.eff_start_date   AS cur_eff_start_date,
               d.modified_date    AS cur_modified_date
        FROM ranked r
        LEFT JOIN Dim_HCP d
               ON d.hcp_id = r.hcp_id
              AND d.is_current = TRUE
              AND d.hcp_sk <> %(unknown_sk)s
        ORDER BY r.hcp_id, r.rn
    """
    cursor.execute(select_delta, {"batch_name": batch_name, "unknown_sk": UNKNOWN_HCP_SK,
                                  **watermark})
    return cursor.fetchall()


def classify_delta(delta):
    """Split the delta into new providers, changed providers and in-place updates."""
    new, changed, in_place = [], [], []
    skipped = unchanged = 0

    for row in delta:
        hcp_id = row["hcp_id"]
        if row["rn"] > 1:
            skipped += 1
            log.warning(f"    {hcp_id}: SKIPPED -> duplicate (row {row['source_row_no']}, "
                        f"modified {row['modified_date']}), another record is used")
            continue

        # Path 1: provider not in Dim_HCP
        if row["cur_hcp_sk"] is None:
            new.append({**row, "eff_start_date": row["created_date"]})
            log.info(f"    {hcp_id}: NEW -> valid from {row['created_date']}")
            continue
        if row["modified_date"] < row["cur_modified_date"]:
            skipped += 1
            log.warning(f"    {hcp_id}: SKIPPED -> modified {row['modified_date']} is older "
                        f"than the active version ({row['cur_modified_date']})")
            continue

        tracked = [c for c in TRACKED_COLUMNS if row[c] != row[f"cur_{c}"]]
        untracked = [c for c in UNTRACKED_COLUMNS if row[c] != row[f"cur_{c}"]]
        # The new version starts at midnight of the day the source changed
        change_start = datetime.combine(row["modified_date"].date(), time.min)

        # Path 2: tracked change on a later day -> expire the old version, add a new one
        if tracked and change_start > row["cur_eff_start_date"]:
            changed.append({**row, "eff_start_date": change_start,
                            "old_end_date": change_start - timedelta(seconds=1)})
            details = ", ".join(f"{c} {row[f'cur_{c}']} -> {row[c]}" for c in tracked)
            log.info(f"    {hcp_id}: CHANGED -> {details}")
        # Path 3: untracked change, or a tracked change on the day the version started
        elif tracked or untracked:
            in_place.append(row)
            reason = "same day as the version start" if tracked else "not tracked for history"
            log.info(f"    {hcp_id}: UPDATED IN PLACE -> {', '.join(tracked + untracked)} "
                     f"({reason})")
        else:
            unchanged += 1
    return new, changed, in_place, skipped, unchanged


# =============================================================================
# WRITE THE BATCH TO DIM_HCP
# =============================================================================
def write_dimension(cursor, new, changed, in_place):
    """Expire the changed versions, insert the new rows and apply in-place updates."""
    # SQL used by this function
    expire_version = """
        UPDATE Dim_HCP
        SET is_current = FALSE, eff_end_date = %(old_end_date)s, load_timestamp = NOW()
        WHERE hcp_sk = %(cur_hcp_sk)s AND is_current = TRUE
    """
    insert_version = """
        INSERT INTO Dim_HCP
            (hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier, email,
             eff_start_date, eff_end_date, is_current, created_date, modified_date,
             load_timestamp)
        VALUES (%(hcp_id)s, %(npi)s, %(full_name)s, %(specialty)s, %(clinic_city)s,
                %(territory_code)s, %(tier)s, %(email)s, %(eff_start_date)s,
                %(open_end_date)s, TRUE, %(created_date)s, %(modified_date)s, NOW())
    """
    update_in_place = """
        UPDATE Dim_HCP
        SET npi = %(npi)s, full_name = %(full_name)s, specialty = %(specialty)s,
            clinic_city = %(clinic_city)s, territory_code = %(territory_code)s,
            tier = %(tier)s, email = %(email)s, modified_date = %(modified_date)s,
            load_timestamp = NOW()
        WHERE hcp_sk = %(cur_hcp_sk)s
    """
    for row in changed:
        cursor.execute(expire_version, row)
        if cursor.rowcount != 1:
            raise ValueError(f"{row['hcp_id']}: the active version could not be expired")
    for row in changed + new:
        cursor.execute(insert_version, {**row, "open_end_date": OPEN_END_DATE})
    for row in in_place:
        cursor.execute(update_in_place, row)


def advance_watermark(cursor, delta, watermark):
    """Move the watermark to the newest dates in the delta and return it."""
    update_watermark = """
        UPDATE control_table
        SET max_created_date = %(max_created_date)s,
            max_modified_date = %(max_modified_date)s,
            load_timestamp = NOW()
        WHERE table_id = %(table_id)s
    """
    after = {
        "max_created_date": max([watermark["max_created_date"]]
                                + [r["created_date"] for r in delta]),
        "max_modified_date": max([watermark["max_modified_date"]]
                                 + [r["modified_date"] for r in delta]),
    }
    if after != watermark:
        cursor.execute(update_watermark, {"table_id": TABLE_ID, **after})
    return after


def write_audit(cursor, values):
    """Save the batch result and the Dim_HCP counts of this moment in etl_batch_audit."""
    insert_audit = """
        INSERT INTO etl_batch_audit
            (batch_name, source_file, rows_read, rows_rejected, rows_in_delta,
             providers_inserted, versions_expired, updated_in_place,
             max_created_before, max_modified_before, max_created_after, max_modified_after,
             dim_total_rows, dim_active_rows, dim_expired_rows, dim_default_rows,
             load_timestamp)
        SELECT %(batch_name)s, %(source_file)s, %(rows_read)s, %(rows_rejected)s,
               %(rows_in_delta)s, %(providers_inserted)s, %(versions_expired)s,
               %(updated_in_place)s, %(max_created_before)s, %(max_modified_before)s,
               %(max_created_after)s, %(max_modified_after)s,
               COUNT(*),
               COALESCE(SUM(is_current = TRUE AND hcp_sk <> %(unknown_sk)s), 0),
               COALESCE(SUM(is_current = FALSE), 0),
               COALESCE(SUM(hcp_sk = %(unknown_sk)s), 0),
               NOW()
        FROM Dim_HCP
    """
    cursor.execute(insert_audit, {"unknown_sk": UNKNOWN_HCP_SK, **values})


# =============================================================================
# ONE BATCH = ONE TRANSACTION
# =============================================================================
def process_hcp_batch(conn, cursor, batch_name, path, formats, rejects, summary):
    """Load one provider file into Dim_HCP and advance the watermark in one transaction."""
    before = read_watermark(cursor)
    log.info(f"    Watermark before: created {before['max_created_date']}, "
             f"modified {before['max_modified_date']}")

    rows_read, rejected = stage_hcp_rows(cursor, batch_name, path, formats, rejects)
    delta = read_delta(cursor, batch_name, before)
    log.info(f"    {len(delta)} row(s) newer than the watermark, "
             f"{rows_read - rejected - len(delta)} bypassed")

    new, changed, in_place, skipped, unchanged = classify_delta(delta)
    write_dimension(cursor, new, changed, in_place)
    after = advance_watermark(cursor, delta, before)
    write_audit(cursor, {
        "batch_name": batch_name, "source_file": os.path.basename(path),
        "rows_read": rows_read, "rows_rejected": rejected, "rows_in_delta": len(delta),
        "providers_inserted": len(new), "versions_expired": len(changed),
        "updated_in_place": len(in_place),
        "max_created_before": before["max_created_date"],
        "max_modified_before": before["max_modified_date"],
        "max_created_after": after["max_created_date"],
        "max_modified_after": after["max_modified_date"]})
    conn.commit()

    summary["hcp_new"] += len(new)
    summary["hcp_changed"] += len(changed)
    summary["hcp_in_place"] += len(in_place)
    summary["hcp_skipped"] += skipped
    log.info(f"    {len(in_place)} row(s) updated in place, {unchanged} without a change")
    log.info(f"    Watermark after: created {after['max_created_date']}, "
             f"modified {after['max_modified_date']}")
    log.info(f"    COMMIT: {len(new) + len(changed)} row(s) inserted, "
             f"{len(changed)} expired in Dim_HCP")


# =============================================================================
# CLEANSING OF ONE PRODUCT ROW
# =============================================================================
def cleanse_product(row, formats):
    """Return the cleansed product row; ValueError if it cannot be loaded."""
    product_id = clean_key(row["product_id"], 20, "product_id")
    price = parse_decimal(row["unit_price"], "unit_price")
    if price is None or not 0 < price <= MAX_PRICE:
        raise ValueError(f"unit_price '{row['unit_price'].strip()}' is not a positive price")
    rebate = parse_decimal(row["rebate_pct"], "rebate_pct")
    if rebate is None:
        rebate = Decimal("0.00")
        log.info(f"    {product_id}: rebate_pct is missing, set to {rebate}")
    if not 0 <= rebate <= 100:
        raise ValueError(f"rebate_pct {rebate} is not between 0 and 100")
    launch_date = parse_date(row["launch_date"], formats, "launch_date")

    return {
        "product_id": product_id,
        "brand_name": clean_title(row["brand_name"], "Unknown", 100, "brand_name"),
        "therapeutic_area": clean_upper(row["therapeutic_area"], "UNKNOWN", 50,
                                           "therapeutic_area"),
        "unit_price": price,
        "rebate_pct": rebate,
        "launch_date": launch_date,
        "launch_year": launch_date.year if launch_date else None,
    }



# =============================================================================
# CLEANSING OF ONE SALE AND CALCULATIONS
# =============================================================================
def cleanse_sale(row, formats, allow_zero_nrx):
    """Return the cleansed sale; ValueError if it breaks a business rule."""
    rx_id = clean_key(row["rx_id"], 20, "rx_id")
    rx_date = parse_date(row["rx_date"], formats, "rx_date")
    if rx_date is None:
        raise ValueError("rx_date is missing")
    product_id = clean_key(row["product_id"], 20, "product_id")
    trx_qty = parse_quantity(row["trx_qty"], "trx_qty")
    nrx_qty = parse_quantity(row["nrx_qty"], "nrx_qty")
    if trx_qty <= 0:
        raise ValueError(f"trx_qty {trx_qty} is not positive")
    if nrx_qty < 0 or (nrx_qty == 0 and not allow_zero_nrx):
        raise ValueError(f"nrx_qty {nrx_qty} is not positive")
    if nrx_qty > trx_qty:
        raise ValueError(f"nrx_qty {nrx_qty} is more than trx_qty {trx_qty}")

    return {"source_row_no": row["source_row_no"], "rx_id": rx_id, "rx_date": rx_date,
            "hcp_id": clean_upper(row["hcp_id"], None, 20, "hcp_id"),
            "product_id": product_id, "trx_qty": trx_qty, "nrx_qty": nrx_qty}


def calculate_amounts(trx_qty, nrx_qty, unit_price, rebate_pct):
    """Return gross, discount, net and NRx percentage as Decimals."""
    gross = round_money(trx_qty * unit_price)
    if gross > MAX_AMOUNT:
        raise ValueError(f"gross_sales_amt {gross} is too large")
    discount = round_money(gross * rebate_pct / HUNDRED)
    nrx_pct = round_money(nrx_qty * HUNDRED / trx_qty) if trx_qty else None
    return {"gross_sales_amt": gross, "discount_amt": discount,
            "net_sales_amt": gross - discount, "nrx_pct": nrx_pct}


# =============================================================================
# STAGING AND SURROGATE KEY LOOKUP
# =============================================================================
def stage_sales(cursor, path, formats, allow_zero_nrx, rejects):
    """Reload stg_rx_sales and return {rx_id: raw record} for the staged rows."""
    # SQL used by this function (DELETE, because TRUNCATE would commit)
    delete_staging = "DELETE FROM stg_rx_sales"
    insert_staging = """
        INSERT INTO stg_rx_sales
            (source_row_no, rx_id, rx_date, hcp_id, product_id, trx_qty, nrx_qty,
             load_timestamp)
        VALUES (%(source_row_no)s, %(rx_id)s, %(rx_date)s, %(hcp_id)s, %(product_id)s,
                %(trx_qty)s, %(nrx_qty)s, NOW())
    """
    source_file = os.path.basename(path)
    sales, raw_records = [], {}
    for row in read_csv_rows(path, rejects):
        try:
            sale = cleanse_sale(row, formats, allow_zero_nrx)
            if sale["rx_id"] in raw_records:
                raise ValueError("duplicate rx_id in the file, the first row is used")
        except ValueError as e:
            reject(rejects, source_file, row["source_row_no"], row["rx_id"].strip(), str(e),
                   raw_text(row))
            continue
        sales.append(sale)
        raw_records[sale["rx_id"]] = raw_text(row)

    cursor.execute(delete_staging)
    if sales:
        cursor.executemany(insert_staging, sales)
    log.info(f"    {len(sales)} sale(s) staged")
    return raw_records


def resolve_keys(cursor):
    """Return each staged sale with its surrogate keys, price and rebate."""
    select_resolved = """
        SELECT s.source_row_no, s.rx_id, s.rx_date, s.hcp_id, s.product_id,
               s.trx_qty, s.nrx_qty,
               d.hcp_sk AS matched_hcp_sk,
               COALESCE(d.hcp_sk, %(unknown_sk)s) AS hcp_sk,
               EXISTS (SELECT 1 FROM Dim_HCP k WHERE k.hcp_id = s.hcp_id) AS hcp_known,
               p.product_sk, p.unit_price, p.rebate_pct
        FROM stg_rx_sales s
        LEFT JOIN Dim_HCP d
               ON d.hcp_id = s.hcp_id
              AND d.hcp_sk <> %(unknown_sk)s
              AND s.rx_date BETWEEN DATE(d.eff_start_date) AND DATE(d.eff_end_date)
        LEFT JOIN Dim_Product p
               ON p.product_id = s.product_id
        ORDER BY s.source_row_no
    """
    cursor.execute(select_resolved, {"unknown_sk": UNKNOWN_HCP_SK})
    resolved = cursor.fetchall()

    seen = set()
    for sale in resolved:
        if sale["rx_id"] in seen:
            raise ValueError(f"{sale['rx_id']} matches more than one version of "
                             f"{sale['hcp_id']} in Dim_HCP")
        seen.add(sale["rx_id"])
    return resolved


# =============================================================================
# TEST HELPERS (used by steps 9 to 11)
# =============================================================================
def read_test_file(path):
    """Return the test title, the objective and its checks (title, expected rows, query)."""
    title = objective = ""
    checks, check = [], None
    with open(path, encoding="utf-8") as f:
        for line in f:
            text = line.strip()
            if text.startswith("-- test "):
                title = text.split(":", 1)[1].strip()
            elif text.startswith("-- objective "):
                objective = text.split(":", 1)[1].strip()
            elif text.startswith("-- check:"):
                check = {"title": text.split(":", 1)[1].strip(), "expected": [], "query": ""}
                checks.append(check)
            elif text.startswith("-- expected:"):
                check["expected"].append(text.split(":", 1)[1].strip())
            elif text.startswith("--"):
                # A comment line between check and expected continues the check title
                if check is not None and not check["expected"]:
                    check["title"] += " " + text[2:].strip()
            elif check is not None:
                check["query"] += line
    for check in checks:
        check["query"] = check["query"].strip()
        if not check["expected"] or not check["query"]:
            raise ValueError(f"{os.path.basename(path)}: '{check['title']}' has no "
                             f"expected result or no query")
    return title, objective, checks


def row_text(row):
    """Join the values of a result row into one text."""
    return " | ".join("NULL" if value is None else str(value) for value in row)


def write_table(sheet, start_row, headers, rows, widths):
    """Write a formatted table to a sheet; a PASS / FAIL / INFO cell is coloured."""
    for col, (header, width) in enumerate(zip(headers, widths), start=1):
        cell = sheet.cell(row=start_row, column=col, value=header)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEADER_FILL
        cell.border = BORDER
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        sheet.column_dimensions[cell.column_letter].width = width
    for r, row in enumerate(rows, start=start_row + 1):
        for col, value in enumerate(row, start=1):
            cell = sheet.cell(row=r, column=col, value=value)
            cell.data_type = "s" if isinstance(value, str) else cell.data_type
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = BORDER
            if value in STATUS_FILL:
                cell.fill = STATUS_FILL[value]
                cell.font = Font(bold=True)



# =============================================================================
# STEP 1: READ CONFIG.INI AND START LOGGING
# =============================================================================
def step_1_load_config():
    """Read the config file, start the log file and return (config, log file)."""
    config, config_path = read_config("Pharma HCP SCD Type 2 pipeline")
    log_file = setup_logging(resolve(config["paths"]["log_dir"]), SCRIPT_NAME)

    log.info(f"{SCRIPT_NAME}.py started at {now_text()}")
    log.info("step_1: Read configuration started")
    log.info(f"step_1 completed: configuration loaded from {os.path.basename(config_path)}")
    return config, log_file


# =============================================================================
# STEP 2: CREATE AND SEED THE DATABASE
# =============================================================================
def step_2_create_tables(db, sql_files):
    """Run the DDL and seed files on their own connection, then close it."""
    log.info("step_2: Create and seed the database started")
    conn = cursor = None
    try:
        conn = connect_server(db)
        cursor = conn.cursor()
        for key in ("ddl_file", "seed_file"):
            path = resolve(sql_files[key])
            for statement in read_sql_statements(path):
                cursor.execute(statement)
            log.info(f"    {os.path.basename(path)} executed")
        cursor.execute("SELECT DATABASE()")
        created = cursor.fetchone()[0]
        if created.lower() != db["database"].lower():
            raise ValueError(f"the SQL files use database {created}, but config.ini "
                             f"says {db['database']}")
        conn.commit()
        log.info(f"    COMMIT: tables and seed rows are ready in {created}")
    except Exception:
        rollback_connection(conn)
        raise
    finally:
        close_connection(conn, cursor)
    log.info("step_2 completed successfully")


# =============================================================================
# STEP 3: VALIDATE THE SOURCE FILES
# =============================================================================
def step_3_validate_files(source, summary):
    """Check the 4 source files and return {config key: full path}."""
    log.info("step_3: File-level validation started")
    required = {"hcp_day1_file": HCP_COLUMNS, "hcp_day2_file": HCP_COLUMNS,
                "product_file": PRODUCT_COLUMNS, "rx_sales_file": RX_COLUMNS}
    files = {}

    for key, columns in required.items():
        path = os.path.join(resolve(source["data_dir"]), source[key])
        log.info(f"    {source[key]}")
        if not os.path.isfile(path):
            raise FileNotFoundError(f"{path} does not exist")
        log.info("        File exists: OK")
        size = os.path.getsize(path)
        if size == 0:
            raise ValueError(f"{source[key]} is empty")
        log.info(f"        File size: {size} bytes: OK")
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            header = [c.strip().lower() for c in next(reader, [])]
            row_count = sum(1 for row in reader if row)
        missing = [c for c in columns if c not in header]
        if missing:
            raise ValueError(f"{source[key]} has no column(s): {', '.join(missing)}")
        log.info(f"        Header has all {len(columns)} required columns: OK")
        if row_count == 0:
            raise ValueError(f"{source[key]} has no data rows")
        log.info(f"        File contains data rows: OK ({row_count} rows)")
        files[key] = path
        summary["files_read"] += 1
        summary["rows_read"] += row_count

    log.info("step_3 completed successfully")
    return files


# =============================================================================
# STEP 4: DAY 1 BASELINE
# =============================================================================
def step_4_load_day1_baseline(conn, cursor, path, formats, rejects, summary):
    """Load the Day 1 provider file into Dim_HCP."""
    log.info("step_4: Day 1 baseline load of Dim_HCP started")
    process_hcp_batch(conn, cursor, "DAY1", path, formats, rejects, summary)
    log.info("step_4 completed successfully")


# =============================================================================
# STEP 5: DAY 2 INCREMENTAL + SCD TYPE 2
# =============================================================================
def step_5_load_day2_incremental(conn, cursor, path, formats, rejects, summary):
    """Load the Day 2 provider file into Dim_HCP as SCD Type 2."""
    log.info("step_5: Day 2 incremental load of Dim_HCP started")
    process_hcp_batch(conn, cursor, "DAY2", path, formats, rejects, summary)
    log.info("step_5 completed successfully")


# =============================================================================
# STEP 6: PRODUCT FILE -> DIM_PRODUCT (SCD TYPE 1)
# =============================================================================
def step_6_load_products(conn, cursor, path, formats, rejects, summary):
    """Insert new products and overwrite changed products in one transaction."""
    log.info("step_6: Dim_Product load (SCD Type 1) started")

    # SQL used by this step
    select_products = """
        SELECT product_id, brand_name, therapeutic_area, unit_price, rebate_pct,
               launch_date, launch_year
        FROM Dim_Product
        FOR UPDATE
    """
    insert_product = """
        INSERT INTO Dim_Product
            (product_id, brand_name, therapeutic_area, unit_price, rebate_pct,
             launch_date, launch_year, load_timestamp)
        VALUES (%(product_id)s, %(brand_name)s, %(therapeutic_area)s, %(unit_price)s,
                %(rebate_pct)s, %(launch_date)s, %(launch_year)s, NOW())
    """
    update_product = """
        UPDATE Dim_Product
        SET brand_name = %(brand_name)s, therapeutic_area = %(therapeutic_area)s,
            unit_price = %(unit_price)s, rebate_pct = %(rebate_pct)s,
            launch_date = %(launch_date)s, launch_year = %(launch_year)s,
            load_timestamp = NOW()
        WHERE product_id = %(product_id)s
    """
    source_file = os.path.basename(path)
    products = {}
    for row in read_csv_rows(path, rejects):
        try:
            product = cleanse_product(row, formats)
            if product["product_id"] in products:
                raise ValueError("duplicate product_id in the file, the first row is used")
        except ValueError as e:
            reject(rejects, source_file, row["source_row_no"], row["product_id"].strip(),
                   str(e), raw_text(row))
            continue
        products[product["product_id"]] = product

    cursor.execute(select_products)
    existing = {r["product_id"]: r for r in cursor.fetchall()}
    inserts, updates = [], []
    for product_id, product in products.items():
        current = existing.get(product_id)
        if current is None:
            inserts.append(product)
        elif any(product[c] != current[c] for c in COMPARED_COLUMNS):
            updates.append(product)
            log.info(f"    {product_id}: CHANGED -> overwritten (SCD Type 1)")

    if inserts:
        cursor.executemany(insert_product, inserts)
    if updates:
        cursor.executemany(update_product, updates)
    conn.commit()

    summary["product_inserted"] = len(inserts)
    summary["product_updated"] = len(updates)
    log.info(f"    COMMIT: {len(inserts)} row(s) inserted, {len(updates)} updated, "
             f"{len(products) - len(inserts) - len(updates)} unchanged in Dim_Product")
    log.info("step_6 completed successfully")


# =============================================================================
# STEP 7: SALES FILE -> FACT_RX_SALES
# =============================================================================
def step_7_load_sales(conn, cursor, path, formats, allow_zero_nrx, rejects, summary):
    """Load the sales with point-in-time surrogate keys in one transaction."""
    log.info("step_7: Fact_Rx_Sales load started")

    # SQL used by this step
    select_existing = """
        SELECT f.rx_id, f.rx_date, f.hcp_sk, f.product_sk, f.trx_qty, f.nrx_qty,
               f.gross_sales_amt, f.discount_amt, f.net_sales_amt, f.nrx_pct
        FROM Fact_Rx_Sales f
        JOIN stg_rx_sales s ON s.rx_id = f.rx_id
    """
    insert_fact = """
        INSERT INTO Fact_Rx_Sales
            (rx_id, rx_date, hcp_sk, product_sk, trx_qty, nrx_qty, gross_sales_amt,
             discount_amt, net_sales_amt, nrx_pct, load_timestamp)
        VALUES (%(rx_id)s, %(rx_date)s, %(hcp_sk)s, %(product_sk)s, %(trx_qty)s,
                %(nrx_qty)s, %(gross_sales_amt)s, %(discount_amt)s, %(net_sales_amt)s,
                %(nrx_pct)s, NOW())
    """
    update_fact = """
        UPDATE Fact_Rx_Sales
        SET rx_date = %(rx_date)s, hcp_sk = %(hcp_sk)s, product_sk = %(product_sk)s,
            trx_qty = %(trx_qty)s, nrx_qty = %(nrx_qty)s,
            gross_sales_amt = %(gross_sales_amt)s, discount_amt = %(discount_amt)s,
            net_sales_amt = %(net_sales_amt)s, nrx_pct = %(nrx_pct)s,
            load_timestamp = NOW()
        WHERE rx_id = %(rx_id)s
    """
    raw_records = stage_sales(cursor, path, formats, allow_zero_nrx, rejects)
    facts, orphans = [], 0
    for sale in resolve_keys(cursor):
        rx_id = sale["rx_id"]
        try:
            if sale["product_sk"] is None:
                raise ValueError(f"product_id {sale['product_id']} is not in Dim_Product")
            amounts = calculate_amounts(sale["trx_qty"], sale["nrx_qty"],
                                        sale["unit_price"], sale["rebate_pct"])
        except ValueError as e:
            reject(rejects, os.path.basename(path), sale["source_row_no"], rx_id, str(e),
                   raw_records[rx_id])
            continue
        if sale["matched_hcp_sk"] is None:
            orphans += 1
            reason = (f"has no version valid on {sale['rx_date']}" if sale["hcp_known"]
                      else "is not in Dim_HCP")
            log.warning(f"    {rx_id}: provider {sale['hcp_id'] or '(missing)'} {reason}, "
                        f"hcp_sk = {UNKNOWN_HCP_SK}")
        facts.append({**sale, **amounts})

    cursor.execute(select_existing)
    existing = {r["rx_id"]: r for r in cursor.fetchall()}
    inserts = [f for f in facts if f["rx_id"] not in existing]
    updates = [f for f in facts if f["rx_id"] in existing
               and any(f[c] != existing[f["rx_id"]][c] for c in FACT_COLUMNS)]
    if inserts:
        cursor.executemany(insert_fact, inserts)
    if updates:
        cursor.executemany(update_fact, updates)
    conn.commit()

    summary["fact_inserted"] = len(inserts)
    summary["fact_updated"] = len(updates)
    summary["fact_orphans"] = orphans
    log.info(f"    COMMIT: {len(inserts)} row(s) inserted, {len(updates)} updated, "
             f"{len(facts) - len(inserts) - len(updates)} unchanged in Fact_Rx_Sales")
    log.info("step_7 completed successfully")


# =============================================================================
# STEP 8: VERIFY THE LOADED TABLES
# =============================================================================
def step_8_verify_load(cursor, summary):
    """Count the rows and check that every provider has exactly one active version."""
    log.info("step_8: Verification started")

    # SQL used by this step
    count_hcp = """
        SELECT COUNT(*) AS total,
               COALESCE(SUM(is_current = TRUE AND hcp_sk <> %(unknown_sk)s), 0) AS active,
               COALESCE(SUM(is_current = FALSE), 0) AS expired
        FROM Dim_HCP
    """
    count_others = """
        SELECT (SELECT COUNT(*) FROM Dim_Product) AS products,
               (SELECT COUNT(*) FROM Fact_Rx_Sales) AS facts
    """
    select_bad_providers = """
        SELECT hcp_id
        FROM Dim_HCP
        GROUP BY hcp_id
        HAVING SUM(is_current) <> 1
    """
    cursor.execute(count_hcp, {"unknown_sk": UNKNOWN_HCP_SK})
    hcp = cursor.fetchone()
    cursor.execute(count_others)
    others = cursor.fetchone()
    summary["hcp_rows"] = f"{hcp['total']} / {hcp['active']} / {hcp['expired']}"
    summary["product_rows"] = others["products"]
    summary["fact_rows"] = others["facts"]
    log.info(f"    Dim_HCP: {hcp['total']} row(s) = {hcp['active']} active + "
             f"{hcp['expired']} expired + 1 default member")
    log.info(f"    Dim_Product: {others['products']} row(s)")
    log.info(f"    Fact_Rx_Sales: {others['facts']} row(s)")

    cursor.execute(select_bad_providers)
    bad = [r["hcp_id"] for r in cursor.fetchall()]
    if bad:
        raise ValueError(f"provider(s) without exactly one active version: {', '.join(bad)}")
    log.info("    Each provider has exactly one active version: OK")
    log.info("step_8 completed successfully")


# =============================================================================
# STEP 9: RUN THE CHECKS
# =============================================================================
def step_9_run_tests(cursor, tests_dir, summary):
    """Run every check in tests/test_*.sql and return the results."""
    log.info("step_9: Validation suite started")
    files = sorted(glob.glob(os.path.join(tests_dir, "test_*.sql")))
    if not files:
        raise FileNotFoundError(f"no test_*.sql files in {tests_dir}")
    results = []

    for path in files:
        title, objective, checks = read_test_file(path)
        log.info(f"    {title}")
        failed = 0
        for check in checks:
            started = datetime.now()
            try:
                cursor.execute(check["query"])
                actual = [row_text(row) for row in cursor.fetchall()]
                columns = row_text(cursor.column_names)
            except mysql.connector.Error as e:
                actual, columns = [f"QUERY ERROR: {e}"], ""
            expected = [] if check["expected"] == [ZERO_ROWS] else check["expected"]

            if check["expected"] == [INFO_ONLY] and columns:
                status = "INFO"
            elif actual == expected:
                status = "PASS"
            else:
                status = "FAIL"
            log.log(logging.ERROR if status == "FAIL" else logging.INFO,
                    f"        {status}: {check['title']}")
            if status == "FAIL":
                failed += 1
                log.error(f"            Expected: {'; '.join(check['expected'])}")
            if status != "PASS":
                for row in (actual or [ZERO_ROWS])[:MAX_LOGGED_ROWS]:
                    log.info(f"            {'Actual: ' if status == 'FAIL' else ''}{row}")
            summary[status.lower()] += 1
            results.append({"test": title, "objective": objective,
                            "file": os.path.basename(path), "check": check["title"],
                            "query": check["query"], "columns": columns,
                            "expected": "\n".join(check["expected"]),
                            "actual": "\n".join(actual) or ZERO_ROWS,
                            "executed_at": started.strftime("%Y-%m-%d %H:%M:%S"),
                            "status": status})
        summary["tests"] += 1
        summary["tests_failed"] += 1 if failed else 0
        log.info(f"        Result: {'FAIL' if failed else 'PASS'}")

    log.info(f"step_9 completed: {summary['pass']} check(s) passed, {summary['fail']} failed")
    return results


# =============================================================================
# STEP 10: EXPORT THE EVIDENCE
# =============================================================================
def step_10_export_evidence(cursor, evidence_file, evidence_dir, summary):
    """Write the result of each evidence query to its own CSV and return the file names."""
    log.info("step_10: Evidence export started")
    os.makedirs(evidence_dir, exist_ok=True)
    with open(evidence_file, encoding="utf-8") as f:
        names = [line.split(":", 1)[1].strip() for line in f if line.startswith("-- extract:")]
    queries = [s for s in read_sql_statements(evidence_file)
               if not s.upper().startswith("USE ")]
    if len(names) != len(queries):
        raise ValueError(f"{os.path.basename(evidence_file)}: {len(names)} extract name(s) "
                         f"but {len(queries)} quer(ies)")

    files = []
    for name, query in zip(names, queries):
        cursor.execute(query)
        rows = cursor.fetchall()
        path = os.path.join(evidence_dir, f"{name}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(cursor.column_names)
            writer.writerows(rows)
        files.append((os.path.basename(path), len(rows)))
        summary["extracts"] += 1
        log.info(f"    {name}.csv: {len(rows)} row(s)")
    log.info("step_10 completed successfully")
    return files


# =============================================================================
# STEP 11: WRITE THE TEST EXECUTION DOCUMENT
# =============================================================================
def step_11_write_document(results, extracts, data_note, db, server_version, path, log_file):
    """Write the summary, the executed checks, the queries and the evidence list to Excel."""
    log.info("step_11: Test execution document started")
    book = Workbook()

    # Sheet 1: one line per test
    sheet = book.active
    sheet.title = "Summary"
    tests = {}
    for r in results:
        test = tests.setdefault(r["test"], {"objective": r["objective"], "file": r["file"],
                                            "PASS": 0, "FAIL": 0, "INFO": 0,
                                            "executed_at": r["executed_at"]})
        test[r["status"]] += 1
    overall = "FAIL" if any(t["FAIL"] for t in tests.values()) else "PASS"
    sheet["A1"] = "ETL Test Execution Document - Pharma HCP SCD Type 2"
    sheet["A1"].font = Font(bold=True, size=14)
    facts = [("Executed at", results[0]["executed_at"]),
             ("Database", f"{db['database']} on {db['host']}:{db['port']} "
                          f"(MySQL {server_version})"),
             ("Source data", data_note), ("Log file", os.path.basename(log_file)),
             ("Overall result", overall)]
    for i, (label, value) in enumerate(facts, start=2):
        sheet.cell(row=i, column=1, value=label).font = Font(bold=True)
        cell = sheet.cell(row=i, column=2, value=value)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        if value in STATUS_FILL:
            cell.fill = STATUS_FILL[value]
            cell.font = Font(bold=True)
    sheet.row_dimensions[4].height = 48
    write_table(sheet, 8, ["Test", "Objective", "SQL file", "Checks passed", "Checks failed",
                           "Executed at", "Result"],
                [[name, t["objective"], t["file"], t["PASS"], t["FAIL"], t["executed_at"],
                  "FAIL" if t["FAIL"] else "PASS"] for name, t in tests.items()],
                [34, 60, 32, 12, 12, 20, 10])

    # Sheet 2: expected and actual side by side
    sheet = book.create_sheet("Expected vs Actual")
    write_table(sheet, 1, ["No.", "Test", "Check", "Result columns", "Expected", "Actual",
                           "Executed at", "Result"],
                [[i, r["test"], r["check"], r["columns"], r["expected"], r["actual"],
                  r["executed_at"], r["status"]] for i, r in enumerate(results, start=1)],
                [6, 26, 38, 30, 46, 70, 20, 10])
    sheet.freeze_panes = "D2"

    # Sheet 3: the query text
    sheet = book.create_sheet("SQL Queries")
    write_table(sheet, 1, ["No.", "Test", "Check", "SQL query executed"],
                [[i, r["test"], r["check"], r["query"]]
                 for i, r in enumerate(results, start=1)], [6, 26, 38, 110])
    sheet.freeze_panes = "A2"

    # Sheet 4: evidence files and the screenshots that must be taken by hand
    sheet = book.create_sheet("Evidence")
    write_table(sheet, 1, ["CSV extract (docs/evidence)", "Rows"], extracts, [60, 60])
    screenshots = [
        ("control_table before and after the Day 2 run",
         "Query 01 and 02 of tests/evidence_queries.sql"),
        ("Dim_HCP: expired and active rows of HCP-001 and HCP-003",
         "Query 04 of tests/evidence_queries.sql"),
        ("Fact_Rx_Sales: RX-1001, RX-1009 and RX-1011",
         "Query 05 of tests/evidence_queries.sql"),
        ("pharma_hcp_scd2_load.py: terminal with the load summary",
         "src/pharma_hcp_scd2_load.py"),
        ("pharma_hcp_scd2_load.py: terminal with the test PASS lines",
         "src/pharma_hcp_scd2_load.py")]
    write_table(sheet, len(extracts) + 4,
                ["Screenshot to take (not included yet)", "Run this, then paste below"],
                screenshots, [60, 60])

    os.makedirs(os.path.dirname(path), exist_ok=True)
    book.save(path)
    log.info(f"    {path}")
    log.info("step_11 completed successfully")




# =============================================================================
# EXECUTION SUMMARY
# =============================================================================
def print_summary(summary, status, log_file):
    """Write the execution summary block at the end of the log."""
    line, thin_line = "=" * 50, "-" * 50
    log.info(line)
    log.info("ETL PIPELINE EXECUTION SUMMARY")
    log.info(line)
    log.info(f"{'Source Files Validated':<31}: {summary['files_read']}")
    log.info(f"{'Source Rows Found':<31}: {summary['rows_read']}")
    log.info(f"{'Rows Rejected':<31}: {summary['rejected']}")
    log.info(thin_line)
    log.info(f"{'HCP New Providers':<31}: {summary['hcp_new']}")
    log.info(f"{'HCP Versions Expired / Added':<31}: "
             f"{summary['hcp_changed']} / {summary['hcp_changed']}")
    log.info(f"{'HCP Updated In Place':<31}: {summary['hcp_in_place']}")
    log.info(f"{'HCP Duplicate / Old Skipped':<31}: {summary['hcp_skipped']}")
    log.info(f"{'Products (inserted / updated)':<31}: "
             f"{summary['product_inserted']} / {summary['product_updated']}")
    log.info(f"{'Sales (inserted / updated)':<31}: "
             f"{summary['fact_inserted']} / {summary['fact_updated']}")
    log.info(f"{'Sales With Unknown Provider':<31}: {summary['fact_orphans']}")
    log.info(thin_line)
    log.info(f"{'Dim_HCP (total/active/expired)':<31}: {summary['hcp_rows']}")
    log.info(f"{'Dim_Product Rows':<31}: {summary['product_rows']}")
    log.info(f"{'Fact_Rx_Sales Rows':<31}: {summary['fact_rows']}")
    log.info(thin_line)
    log.info(f"{'Tests Run / Failed':<31}: {summary['tests']} / {summary['tests_failed']}")
    log.info(f"{'Checks Passed / Failed':<31}: {summary['pass']} / {summary['fail']}")
    log.info(f"{'Information Queries':<31}: {summary['info']}")
    log.info(f"{'Evidence Files Written':<31}: {summary['extracts']}")
    log.info(line)
    log.info(f"{'Status':<31}: {status}")
    log.info(line)
    log.info(f"{SCRIPT_NAME}.py {'completed' if status == 'SUCCESS' else 'failed'} at {now_text()}")
    log.info(f"Log file: {log_file}")


# =============================================================================
# MAIN: RUNS THE STEPS IN ORDER
# =============================================================================
def main():
    """Run the steps in order and return 0 (success) or 1 (failure)."""
    conn = None
    cursor = None
    test_cursor = None
    status = "SUCCESS"
    rejects = []
    summary = {"files_read": 0, "rows_read": 0, "rejected": 0, "hcp_new": 0,
               "hcp_changed": 0, "hcp_in_place": 0, "hcp_skipped": 0,
               "product_inserted": 0, "product_updated": 0, "fact_inserted": 0,
               "fact_updated": 0, "fact_orphans": 0, "hcp_rows": "not checked",
               "product_rows": "not checked", "fact_rows": "not checked",
               "tests": 0, "tests_failed": 0, "pass": 0, "fail": 0, "info": 0,
               "extracts": 0}

    # Step 1 runs first on its own: the log is not ready until it finishes
    try:
        config, log_file = step_1_load_config()
    except (OSError, KeyError, configparser.Error) as e:
        logging.basicConfig(format="%(asctime)s | %(levelname)-7s | %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
        log.error(f"step_1 failed: configuration error -> {e}")
        return 1

    try:
        db, rules = config["mysql"], config["rules"]
        sql_files, paths = config["sql_files"], config["paths"]
        formats = rules["datetime_formats"].split("|")

        step_2_create_tables(db, sql_files)
        conn = create_pool(db).get_connection()
        cursor = conn.cursor(dictionary=True)

        files = step_3_validate_files(config["source_files"], summary)
        step_4_load_day1_baseline(conn, cursor, files["hcp_day1_file"], formats, rejects,
                                  summary)
        step_5_load_day2_incremental(conn, cursor, files["hcp_day2_file"], formats, rejects,
                                     summary)
        step_6_load_products(conn, cursor, files["product_file"], formats, rejects, summary)
        step_7_load_sales(conn, cursor, files["rx_sales_file"], formats,
                          rules.getboolean("allow_zero_nrx"), rejects, summary)
        step_8_verify_load(cursor, summary)

        # Steps 9 to 11 only read the database, in a read-only transaction
        conn.commit()
        conn.start_transaction(readonly=True)
        test_cursor = conn.cursor()
        results = step_9_run_tests(test_cursor, resolve(sql_files["tests_dir"]), summary)
        extracts = step_10_export_evidence(test_cursor, resolve(sql_files["evidence_file"]),
                                           resolve(paths["evidence_dir"]), summary)
        step_11_write_document(results, extracts, config["source_files"]["data_note"], db,
                               conn.server_info, resolve(paths["test_document"]), log_file)
        conn.commit()
        if summary["fail"]:
            status = "FAILED"
            log.error(f"{summary['fail']} test check(s) failed, see the lines marked FAIL")

    except mysql.connector.Error as e:
        status = "FAILED"
        log.error(f"Database error: {e}")
        rollback_connection(conn)
    except (OSError, ValueError, KeyError) as e:
        status = "FAILED"
        log.error(f"Validation failed: {e}. Pipeline terminated.")
        rollback_connection(conn)
    except KeyboardInterrupt:
        status = "FAILED"
        log.error("Stopped with Ctrl+C. Pipeline terminated.")
        rollback_connection(conn)
    except Exception as e:
        status = "FAILED"
        log.exception(f"Unexpected error: {e}. Pipeline terminated.")
        rollback_connection(conn)

    finally:
        if test_cursor is not None:
            test_cursor.close()
        close_connection(conn, cursor)
        summary["rejected"] = len(rejects)
        if rejects:
            try:
                path = write_rejects(rejects, resolve(config["paths"]["output_dir"]))
                log.info(f"    {len(rejects)} rejected row(s) written to {path}")
            except (OSError, KeyError) as e:
                status = "FAILED"
                log.error(f"The rejected rows could not be written: {e}")
        print_summary(summary, status, log_file)

    return 0 if status == "SUCCESS" else 1


if __name__ == "__main__":
    sys.exit(main())


"""
Log File Name: logs/<Scriptname_Timestamp>.log
Example      : logs/pharma_hcp_scd2_load_20261222_163000.log
"""
