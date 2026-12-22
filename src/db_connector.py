###############################################################################
# Script Name   : db_connector.py
# Objective     : Shared helpers and the MySQL connection: config file, log
#                 file, paths, SQL and CSV readers, connection pool, rollback
#                 and close.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 22-12-2026
# Modified By   : Krishna
# Comments      : Imported by the other modules, not run on its own.
#                 Connection details come from the [mysql] section of
#                 config.ini. Every connection has autocommit switched off.
#                 All modules write to the one log file of the script that was
#                 started.
###############################################################################

"""
Pseudocode:
Step 1: Find and read config.ini (--config, PHARMA_ETL_CONFIG or config/config.ini).
Step 2: Start the log file named after the script that was started.
Step 3: Read SQL files as separate statements and CSV files as text; collect rejected rows.
Step 4: Open a plain connection without a database (used to run the DDL).
Step 5: Create a connection pool on the project database.
Step 6: Roll back and close connections safely.
"""

import argparse
import configparser
import csv
import logging
import os
import sys
from datetime import datetime

import mysql.connector
import pandas as pd
from mysql.connector import pooling

# Project root = one folder above src/ (works from any terminal folder)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGGER_NAME = "pharma_etl"
CONFIG_ENV_VARIABLE = "PHARMA_ETL_CONFIG"

log = logging.getLogger(LOGGER_NAME)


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
# MYSQL CONNECTION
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


def rollback(conn):
    """Undo the open transaction, if there is a connection."""
    if conn is not None and conn.is_connected():
        conn.rollback()
        log.warning("    ROLLBACK: changes since the last commit were undone")


def close(conn, cursor):
    """Close the cursor and the connection (a pooled connection goes back to the pool)."""
    if cursor is not None:
        cursor.close()
    if conn is not None and conn.is_connected():
        conn.close()
        log.info("    MySQL connection closed")
