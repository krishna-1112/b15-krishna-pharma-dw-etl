###############################################################################
# Script Name   : run_etl_tests.py
# Objective     : Run the validation suite (D-1 to D-5, F-1 and F-2), compare
#                 the actual rows with the expected rows, export the evidence
#                 CSV files and write the test execution document.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 22-12-2026
# Modified By   : Krishna
# Comments      : Run it after src/run_pipeline.py. The queries and expected
#                 results are in tests/validation_*.sql. The database is only read.
#                 Settings are read from config/config.ini (or --config <path>).
#                 Log -> logs/run_etl_tests_<YYYYMMDD_HHMMSS>.log
###############################################################################

"""
Pseudocode:
Step 1: Read config.ini and start the timestamped log file.
Step 2: Run every check of the test files and compare actual with expected.
Step 3: Export the evidence queries to CSV files.
Step 4: Write the test execution document and print the execution summary.
"""

import configparser
import csv
import glob
import logging
import os
import sys
from datetime import datetime

import mysql.connector
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT_NAME = os.path.splitext(os.path.basename(__file__))[0]
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import db_connector  # noqa: E402  (needs the src folder in sys.path)
from common import (LOGGER_NAME, now_text, read_config, read_sql_statements,  # noqa: E402
                    resolve, setup_logging)

log = logging.getLogger(LOGGER_NAME)

ZERO_ROWS = "ZERO ROWS"
INFO_ONLY = "INFO"
MAX_LOGGED_ROWS = 15

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
STATUS_FILL = {"PASS": PatternFill("solid", fgColor="C6EFCE"),
               "FAIL": PatternFill("solid", fgColor="FFC7CE"),
               "INFO": PatternFill("solid", fgColor="DDEBF7")}
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


# =============================================================================
# HELPER FUNCTIONS (used by the steps)
# =============================================================================
def read_test_file(path):
    """Return the tests of a file: [{title, objective, checks (title, expected, query)}]."""
    tests, test, check = [], None, None
    with open(path, encoding="utf-8") as f:
        for line in f:
            text = line.strip()
            if text.startswith("-- test "):
                test = {"title": text.split(":", 1)[1].strip(), "objective": "", "checks": []}
                tests.append(test)
                check = None
            elif text.startswith("-- objective ") and test is not None:
                test["objective"] = text.split(":", 1)[1].strip()
            elif text.startswith("-- check:"):
                if test is None:
                    raise ValueError(f"{os.path.basename(path)}: a check comes before "
                                     f"the first '-- test' line")
                check = {"title": text.split(":", 1)[1].strip(), "expected": [], "query": ""}
                test["checks"].append(check)
            elif text.startswith("-- expected:"):
                check["expected"].append(text.split(":", 1)[1].strip())
            elif text.startswith("--"):
                # A comment line between check and expected continues the check title
                if check is not None and not check["expected"]:
                    check["title"] += " " + text[2:].strip()
            elif check is not None:
                check["query"] += line
    for test in tests:
        for check in test["checks"]:
            check["query"] = check["query"].strip()
            if not check["expected"] or not check["query"]:
                raise ValueError(f"{os.path.basename(path)}: '{check['title']}' has no "
                                 f"expected result or no query")
    return tests


def row_text(row):
    """Join the values of a result row into one text."""
    return " | ".join("NULL" if value is None else str(value) for value in row)


# =============================================================================
# STEP 1: READ CONFIG.INI AND START LOGGING
# =============================================================================
def step_1_load_config():
    """Read the config file, start the log file and return (config, log file)."""
    config, config_path = read_config("Pharma HCP SCD Type 2 validation suite")
    log_file = setup_logging(resolve(config["paths"]["log_dir"]), SCRIPT_NAME)

    log.info(f"{SCRIPT_NAME}.py started at {now_text()}")
    log.info("step_1: Read configuration started")
    log.info(f"step_1 completed: configuration loaded from {os.path.basename(config_path)}")
    return config, log_file


# =============================================================================
# STEP 2: RUN THE CHECKS
# =============================================================================
def step_2_run_tests(cursor, tests_dir, pattern, summary):
    """Run every check of the test files (pattern from config.ini) and return the results."""
    log.info("step_2: Validation suite started")
    files = sorted(glob.glob(os.path.join(tests_dir, pattern)))
    if not files:
        raise FileNotFoundError(f"no {pattern} files in {tests_dir}")
    results = []

    for path in files:
        log.info(f"    {os.path.basename(path)}")
        for test in read_test_file(path):
            title, objective, checks = test["title"], test["objective"], test["checks"]
            log.info(f"        {title}")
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
                        f"            {status}: {check['title']}")
                if status == "FAIL":
                    failed += 1
                    log.error(f"                Expected: {'; '.join(check['expected'])}")
                if status != "PASS":
                    for row in (actual or [ZERO_ROWS])[:MAX_LOGGED_ROWS]:
                        log.info(f"                {'Actual: ' if status == 'FAIL' else ''}{row}")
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
            log.info(f"            Result: {'FAIL' if failed else 'PASS'}")

    log.info(f"step_2 completed: {summary['pass']} check(s) passed, {summary['fail']} failed")
    return results


# =============================================================================
# STEP 3: EXPORT THE EVIDENCE
# =============================================================================
def step_3_export_evidence(cursor, evidence_file, evidence_dir, prefix, summary):
    """Write each evidence query to <prefix><extract name>.csv and return the file names."""
    log.info("step_3: Evidence export started")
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
        path = os.path.join(evidence_dir, f"{prefix}{name}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(cursor.column_names)
            writer.writerows(rows)
        files.append((os.path.basename(path), len(rows)))
        summary["extracts"] += 1
        log.info(f"    {prefix}{name}.csv: {len(rows)} row(s)")
    log.info("step_3 completed successfully")
    return files


# =============================================================================
# STEP 4: WRITE THE TEST EXECUTION DOCUMENT
# =============================================================================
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


def step_4_write_document(results, extracts, data_note, db, server_version, path, log_file,
                          prefix):
    """Write the summary, the executed checks, the queries and the evidence list to Excel."""
    log.info("step_4: Test execution document started")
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
         "Extracts ControlTable_BeforeDay2 and ControlTable_Day2 of tests/evidence_queries.sql",
         f"{prefix}ControlTable_Day2.png"),
        ("Dim_HCP: expired and active rows of HCP-001 and HCP-003",
         "Extract DimHCP_SCD2 of tests/evidence_queries.sql", f"{prefix}DimHCP_SCD2.png"),
        ("Fact_Rx_Sales: RX-1001, RX-1009 and RX-1011 (RX-1011 = orphan, hcp_sk -1)",
         "Extract FactRx_SCD2_Orphan of tests/evidence_queries.sql",
         f"{prefix}FactRx_Orphan.png"),
        ("run_pipeline.py: terminal with the execution summary", "src/run_pipeline.py",
         f"{prefix}Pipeline_Run.png"),
        ("run_etl_tests.py: terminal with the PASS lines", "tests/run_etl_tests.py",
         f"{prefix}Tests_Run.png")]
    write_table(sheet, len(extracts) + 4,
                ["Screenshot to take (not included yet)", "Run this", "Save it as"],
                screenshots, [60, 60, 45])

    os.makedirs(os.path.dirname(path), exist_ok=True)
    book.save(path)
    log.info(f"    {path}")
    log.info("step_4 completed successfully")


# =============================================================================
# EXECUTION SUMMARY
# =============================================================================
def print_summary(summary, status, log_file):
    """Write the execution summary block at the end of the log."""
    line = "=" * 50
    log.info(line)
    log.info("ETL TEST EXECUTION SUMMARY")
    log.info(line)
    log.info(f"{'Tests Run':<31}: {summary['tests']}")
    log.info(f"{'Tests Failed':<31}: {summary['tests_failed']}")
    log.info("-" * 50)
    log.info(f"{'Checks Passed':<31}: {summary['pass']}")
    log.info(f"{'Checks Failed':<31}: {summary['fail']}")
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
    """Run the steps in order and return 0 (all tests passed) or 1."""
    conn = None
    cursor = None
    status = "SUCCESS"
    summary = {"tests": 0, "tests_failed": 0, "pass": 0, "fail": 0, "info": 0, "extracts": 0}

    # Step 1 runs first on its own: the log is not ready until it finishes
    try:
        config, log_file = step_1_load_config()
    except (OSError, KeyError, configparser.Error) as e:
        logging.basicConfig(format="%(asctime)s | %(levelname)-7s | %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
        log.error(f"step_1 failed: configuration error -> {e}")
        return 1

    try:
        db, sql_files, paths = config["mysql"], config["sql_files"], config["paths"]
        conn = db_connector.create_pool(db).get_connection()
        conn.start_transaction(readonly=True)
        cursor = conn.cursor()

        results = step_2_run_tests(cursor, resolve(sql_files["tests_dir"]),
                                   sql_files["test_file_pattern"], summary)
        extracts = step_3_export_evidence(cursor, resolve(sql_files["evidence_file"]),
                                          resolve(paths["evidence_dir"]),
                                          paths["evidence_prefix"], summary)
        step_4_write_document(results, extracts, config["source_files"]["data_note"], db,
                              conn.server_info, resolve(paths["test_document"]), log_file,
                              paths["evidence_prefix"])
        if summary["fail"]:
            status = "FAILED"

    except mysql.connector.Error as e:
        status = "FAILED"
        log.error(f"Database error: {e}")
        db_connector.rollback(conn)
    except Exception as e:
        status = "FAILED"
        log.error(f"Test run failed: {e}")
        db_connector.rollback(conn)

    finally:
        db_connector.close(conn, cursor)
        print_summary(summary, status, log_file)

    return 0 if status == "SUCCESS" else 1


if __name__ == "__main__":
    sys.exit(main())


"""
Log File Name: logs/<Scriptname_Timestamp>.log
Example      : logs/run_etl_tests_20261221_163000.log
"""
