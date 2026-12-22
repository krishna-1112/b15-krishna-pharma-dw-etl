###############################################################################
# Script Name   : etl_fact_sales.py
# Objective     : Load the prescription sales into Fact_Rx_Sales with the
#                 provider version that was valid on the prescription date.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 21-12-2026
# Modified By   : Krishna
# Comments      : rx_date is a DATE, so it is compared with the DATE part of
#                 eff_start_date and eff_end_date. A sale on the first day of a
#                 version matches, whatever the time of day in eff_start_date.
#                 Money uses Decimal, rounded half up to 2 places.
###############################################################################

"""
Pseudocode:
Step 1: Read and cleanse the sales file; reject rows that break a business rule.
Step 2: Stage the clean sales.
Step 3: Left join Dim_HCP (by date) and Dim_Product to find the surrogate keys.
Step 4: Use hcp_sk = -1 for an unmatched provider; reject an unknown product.
Step 5: Calculate gross, discount, net and NRx percentage.
Step 6: Insert new sales, update changed sales and commit.
"""

import logging
import os

import cleansing as cl
from common import LOGGER_NAME, raw_text, read_csv_rows, reject
from etl_dim_hcp import UNKNOWN_HCP_SK

log = logging.getLogger(LOGGER_NAME)

RX_COLUMNS = ["rx_id", "rx_date", "hcp_id", "product_id", "trx_qty", "nrx_qty"]
FACT_COLUMNS = ["rx_date", "hcp_sk", "product_sk", "trx_qty", "nrx_qty", "gross_sales_amt",
                "discount_amt", "net_sales_amt", "nrx_pct"]
HUNDRED = cl.Decimal("100")
MAX_AMOUNT = cl.Decimal("9999999999.99")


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
