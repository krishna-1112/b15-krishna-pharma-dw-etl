###############################################################################
# Script Name   : run_pipeline.py
# Objective     : Run the whole HCP territory realignment pipeline: create the
#                 star schema, load Dim_HCP (incremental + SCD Type 2),
#                 Dim_Product and Fact_Rx_Sales, then print the summary.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 21-12-2026
# Modified By   : Krishna
# Comments      : This is the script to run; the other modules are imported.
#                 MySQL details and file paths are read from config/config.ini.
#                 Another config file can be given with --config <path> or the
#                 environment variable PHARMA_ETL_CONFIG.
#                 Log -> logs/run_pipeline_<YYYYMMDD_HHMMSS>.log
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
Step 8: Verify the loaded tables and print the execution summary.
"""

import configparser
import csv
import logging
import os
import sys

import mysql.connector

import db_connector
from common import (LOGGER_NAME, now_text, read_config, read_sql_statements, resolve,
                    setup_logging, write_rejects)
from etl_dim_hcp import (HCP_COLUMNS, UNKNOWN_HCP_SK, step_4_load_day1_baseline,
                         step_5_load_day2_incremental)
from etl_dim_product import PRODUCT_COLUMNS, step_6_load_products
from etl_fact_sales import RX_COLUMNS, step_7_load_sales

SCRIPT_NAME = os.path.splitext(os.path.basename(__file__))[0]

log = logging.getLogger(LOGGER_NAME)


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
        conn = db_connector.connect_server(db)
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
        db_connector.rollback(conn)
        raise
    finally:
        db_connector.close(conn, cursor)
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
    status = "SUCCESS"
    rejects = []
    summary = {"files_read": 0, "rows_read": 0, "rejected": 0, "hcp_new": 0,
               "hcp_changed": 0, "hcp_in_place": 0, "hcp_skipped": 0,
               "product_inserted": 0, "product_updated": 0, "fact_inserted": 0,
               "fact_updated": 0, "fact_orphans": 0, "hcp_rows": "not checked",
               "product_rows": "not checked", "fact_rows": "not checked"}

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
        formats = rules["datetime_formats"].split("|")

        step_2_create_tables(db, config["sql_files"])
        conn = db_connector.create_pool(db).get_connection()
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

    except mysql.connector.Error as e:
        status = "FAILED"
        log.error(f"Database error: {e}")
        db_connector.rollback(conn)
    except (OSError, ValueError, KeyError) as e:
        status = "FAILED"
        log.error(f"Validation failed: {e}. Pipeline terminated.")
        db_connector.rollback(conn)
    except KeyboardInterrupt:
        status = "FAILED"
        log.error("Stopped with Ctrl+C. Pipeline terminated.")
        db_connector.rollback(conn)
    except Exception as e:
        status = "FAILED"
        log.exception(f"Unexpected error: {e}. Pipeline terminated.")
        db_connector.rollback(conn)

    finally:
        db_connector.close(conn, cursor)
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
Example      : logs/run_pipeline_20261221_163000.log
"""
