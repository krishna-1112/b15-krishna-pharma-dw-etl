###############################################################################
# Script Name   : etl_fact_sales.py
# Objective     : Run the HCP territory realignment pipeline: create the star
#                 schema, load Dim_HCP (incremental + SCD Type 2, from
#                 etl_dim_hcp.py), Dim_Product (SCD Type 1) and Fact_Rx_Sales
#                 with the provider version valid on the prescription date.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 22-12-2026
# Modified By   : Krishna
# Comments      : This is the script to run; the other modules are imported.
#                 MySQL details and file paths are read from config/config.ini.
#                 Another config file can be given with --config <path> or the
#                 environment variable PHARMA_ETL_CONFIG.
#                 rx_date is a DATE, so it is compared with the DATE part of
#                 eff_start_date and eff_end_date. Money uses Decimal, rounded
#                 half up to 2 places.
#                 Log -> logs/etl_fact_sales_<YYYYMMDD_HHMMSS>.log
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

import cleansing as cl
import db_connector
from db_connector import (LOGGER_NAME, now_text, raw_text, read_config, read_csv_rows,
                          read_sql_statements, reject, resolve, setup_logging, write_rejects)
from etl_dim_hcp import (HCP_COLUMNS, UNKNOWN_HCP_SK, step_4_load_day1_baseline,
                         step_5_load_day2_incremental)

SCRIPT_NAME = os.path.splitext(os.path.basename(__file__))[0]

log = logging.getLogger(LOGGER_NAME)

PRODUCT_COLUMNS = ["product_id", "brand_name", "therapeutic_area", "unit_price",
                   "rebate_pct", "launch_date"]
COMPARED_COLUMNS = ["brand_name", "therapeutic_area", "unit_price", "rebate_pct",
                    "launch_date", "launch_year"]
MAX_PRICE = cl.Decimal("99999999.99")

RX_COLUMNS = ["rx_id", "rx_date", "hcp_id", "product_id", "trx_qty", "nrx_qty"]
FACT_COLUMNS = ["rx_date", "hcp_sk", "product_sk", "trx_qty", "nrx_qty", "gross_sales_amt",
                "discount_amt", "net_sales_amt", "nrx_pct"]
HUNDRED = cl.Decimal("100")
MAX_AMOUNT = cl.Decimal("9999999999.99")


# =============================================================================
# CLEANSING OF ONE PRODUCT ROW
# =============================================================================
def cleanse_product(row, formats):
    """Return the cleansed product row; ValueError if it cannot be loaded."""
    product_id = cl.clean_key(row["product_id"], 20, "product_id")
    price = cl.parse_decimal(row["unit_price"], "unit_price")
    if price is None or not 0 < price <= MAX_PRICE:
        raise ValueError(f"unit_price '{row['unit_price'].strip()}' is not a positive price")
    rebate = cl.parse_decimal(row["rebate_pct"], "rebate_pct")
    if rebate is None:
        rebate = cl.Decimal("0.00")
        log.info(f"    {product_id}: rebate_pct is missing, set to {rebate}")
    if not 0 <= rebate <= 100:
        raise ValueError(f"rebate_pct {rebate} is not between 0 and 100")
    launch_date = cl.parse_date(row["launch_date"], formats, "launch_date")

    return {
        "product_id": product_id,
        "brand_name": cl.clean_title(row["brand_name"], "Unknown", 100, "brand_name"),
        "therapeutic_area": cl.clean_upper(row["therapeutic_area"], "UNKNOWN", 50,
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
    rx_id = cl.clean_key(row["rx_id"], 20, "rx_id")
    rx_date = cl.parse_date(row["rx_date"], formats, "rx_date")
    if rx_date is None:
        raise ValueError("rx_date is missing")
    product_id = cl.clean_key(row["product_id"], 20, "product_id")
    trx_qty = cl.parse_quantity(row["trx_qty"], "trx_qty")
    nrx_qty = cl.parse_quantity(row["nrx_qty"], "nrx_qty")
    if trx_qty <= 0:
        raise ValueError(f"trx_qty {trx_qty} is not positive")
    if nrx_qty < 0 or (nrx_qty == 0 and not allow_zero_nrx):
        raise ValueError(f"nrx_qty {nrx_qty} is not positive")
    if nrx_qty > trx_qty:
        raise ValueError(f"nrx_qty {nrx_qty} is more than trx_qty {trx_qty}")

    return {"source_row_no": row["source_row_no"], "rx_id": rx_id, "rx_date": rx_date,
            "hcp_id": cl.clean_upper(row["hcp_id"], None, 20, "hcp_id"),
            "product_id": product_id, "trx_qty": trx_qty, "nrx_qty": nrx_qty}


def calculate_amounts(trx_qty, nrx_qty, unit_price, rebate_pct):
    """Return gross, discount, net and NRx percentage as Decimals."""
    gross = cl.round_money(trx_qty * unit_price)
    if gross > MAX_AMOUNT:
        raise ValueError(f"gross_sales_amt {gross} is too large")
    discount = cl.round_money(gross * rebate_pct / HUNDRED)
    nrx_pct = cl.round_money(nrx_qty * HUNDRED / trx_qty) if trx_qty else None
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
Example      : logs/etl_fact_sales_20261222_163000.log
"""
