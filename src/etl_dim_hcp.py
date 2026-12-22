###############################################################################
# Script Name   : etl_dim_hcp.py
# Objective     : Load the provider files into Dim_HCP: staging, cleansing,
#                 deduplication, watermark filter and SCD Type 2.
# Created By    : Krishna
# Created Date  : 21-12-2026
# Modified Date : 22-12-2026
# Modified By   : Krishna
# Comments      : Day 1 and Day 2 use the same code. Each batch is one
#                 transaction: staging, expired rows, new rows, watermark and
#                 audit row are saved together or not at all.
#                 The change date comes from the source modified_date; no
#                 provider ID or date is hardcoded.
###############################################################################

"""
Pseudocode:
Step 1: Read the watermark of Dim_HCP and lock it.
Step 2: Stage the raw rows, cleanse them and stage the clean rows.
Step 3: Keep rows newer than the watermark and the latest row per provider (ROW_NUMBER).
Step 4: Compare with the active versions: new, changed, in-place update or unchanged.
Step 5: Expire the changed versions and insert the new rows.
Step 6: Advance the watermark, write the audit row and commit.
"""

import logging
import os
from datetime import datetime, time, timedelta

import cleansing as cl
from db_connector import LOGGER_NAME, raw_text, read_csv_rows, reject

log = logging.getLogger(LOGGER_NAME)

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


# =============================================================================
# CLEANSING OF ONE PROVIDER ROW
# =============================================================================
def cleanse_hcp(row, formats):
    """Return the cleansed provider row; ValueError if it cannot be loaded."""
    hcp_id = cl.clean_key(row["hcp_id"], 20, "hcp_id")
    if hcp_id == UNKNOWN_HCP_ID:
        raise ValueError("hcp_id UNKNOWN is reserved for the default member")
    created = cl.parse_datetime(row["created_date"], formats, "created_date")
    modified = cl.parse_datetime(row["modified_date"], formats, "modified_date")
    if created is None and modified is None:
        raise ValueError("created_date and modified_date are both missing")

    return {
        "source_row_no": row["source_row_no"],
        "hcp_id": hcp_id,
        "npi": cl.clean_upper(row["npi"], "UNKNOWN", 15, "npi"),
        "full_name": cl.clean_name(row["full_name"], "Unknown", 100, "full_name"),
        "specialty": cl.clean_upper(row["specialty"], "GENERAL PRACTICE", 50, "specialty"),
        "clinic_city": cl.clean_title(row["clinic_city"], "Unknown", 50, "clinic_city"),
        "territory_code": cl.clean_upper(row["territory_code"], "UNASSIGNED", 20,
                                         "territory_code"),
        "tier": cl.clean_title(row["tier"], "Standard", 20, "tier"),
        "email": cl.clean_email(row["email"]),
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
        if cl.clean_text(row["email"]) and clean["email"] == cl.DEFAULT_EMAIL:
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
