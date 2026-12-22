###############################################################################
# Script Name   : etl_dim_product.py
# Objective     : Load the product file into Dim_Product as SCD Type 1.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 21-12-2026
# Modified By   : Krishna
# Comments      : New products are inserted, changed products are overwritten
#                 and product_sk never changes. Money uses Decimal.
###############################################################################

"""
Pseudocode:
Step 1: Read and cleanse the product file; reject rows without a valid price.
Step 2: Compare each product with Dim_Product.
Step 3: Insert new products, update changed products and commit.
"""

import logging
import os

import cleansing as cl
from common import LOGGER_NAME, raw_text, read_csv_rows, reject

log = logging.getLogger(LOGGER_NAME)

PRODUCT_COLUMNS = ["product_id", "brand_name", "therapeutic_area", "unit_price",
                   "rebate_pct", "launch_date"]
COMPARED_COLUMNS = ["brand_name", "therapeutic_area", "unit_price", "rebate_pct",
                    "launch_date", "launch_year"]
MAX_PRICE = cl.Decimal("99999999.99")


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
