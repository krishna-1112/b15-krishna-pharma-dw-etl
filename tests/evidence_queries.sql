-- =============================================================================
-- File          : evidence_queries.sql
-- Objective     : Extracts for DEL-06. The result of each query is drawn as a
--                 snapshot docs/evidence/<evidence_prefix><extract name>.png by
--                 tests/run_etl_tests.py (evidence_prefix is set in config.ini).
--                 "-- title:" and "-- note:" lines are printed on the snapshot.
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- Notes         : etl_batch_audit stores the control_table values that the
--                 pipeline read before and wrote after each batch, in the same
--                 transaction, so the "before" state stays available.
-- =============================================================================

USE pharma_hcp_dw;

-- extract: ControlTable_BeforeDay2
-- title: control_table BEFORE the Day 2 load
-- note: Watermark after Day 1 = 2026-12-04 16:00:00 (latest created/modified date in the Day 1 file).
-- note: The 'before' value comes from etl_batch_audit, which records the watermark the pipeline read before the DAY2 batch.
SELECT 'Dim_HCP' AS table_id, max_created_before AS max_created_date,
       max_modified_before AS max_modified_date, load_timestamp AS captured_at
FROM etl_batch_audit
WHERE batch_name = 'DAY2'
ORDER BY audit_id
LIMIT 1;

-- extract: ControlTable_Day2
-- title: control_table AFTER the Day 2 load
-- note: Watermark moved forward to 2026-12-06 14:00:00 (latest date in the Day 2 file).
-- note: Only Day 2 rows newer than 2026-12-04 16:00:00 were processed (4 of 10 rows in the delta).
SELECT 'Dim_HCP' AS table_id, max_created_after AS max_created_date,
       max_modified_after AS max_modified_date, load_timestamp AS captured_at
FROM etl_batch_audit
WHERE batch_name = 'DAY2'
ORDER BY audit_id
LIMIT 1;

-- extract: ControlTable_Current
-- title: control_table: current watermark
-- note: The watermark stays at 2026-12-06 14:00:00 after re-runs: it never moves back.
SELECT table_id, max_created_date, max_modified_date, load_timestamp
FROM control_table;

-- extract: DimHCP_SCD2
-- title: Dim_HCP: SCD Type 2 history for HCP-001 and HCP-003
-- note: HCP-001: SOUTH-T1 / Gold version expired 2026-12-05 23:59:59 (is_current = 0); new SOUTH-T3 / Platinum version from 2026-12-06.
-- note: HCP-003: WEST-T1 version expired 2026-12-05 23:59:59; new WEST-T2 version from 2026-12-06 (is_current = 1).
-- note: Green = current version, grey = expired version. Each provider has exactly one current row and no overlapping periods.
SELECT hcp_sk, hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier, email,
       eff_start_date, eff_end_date, is_current, created_date, modified_date, load_timestamp
FROM Dim_HCP
WHERE hcp_id IN ('HCP-001', 'HCP-003')
ORDER BY hcp_id, eff_start_date;

-- extract: FactRx_SCD2_Orphan
-- title: Fact_Rx_Sales: point-in-time key lookup for RX-1001, RX-1009, RX-1011
-- note: RX-1001 (2026-12-01) -> hcp_sk 1 = HCP-001 SOUTH-T1 / Gold, the version valid on the Rx date (now expired).
-- note: RX-1009 (2026-12-06) -> hcp_sk 9 = HCP-001 SOUTH-T3 / Platinum, the version valid after the realignment.
-- note: RX-1011 -> source HCP-999 is not in Dim_HCP, so it maps to the UNKNOWN member (hcp_sk = -1); the sale is kept (orange).
SELECT f.rx_id, f.rx_date, s.hcp_id AS source_hcp_id, f.hcp_sk, d.hcp_id AS dim_hcp_id,
       d.territory_code, d.tier, d.is_current, d.eff_start_date, d.eff_end_date,
       p.product_id, f.product_sk, f.trx_qty, f.nrx_qty, f.gross_sales_amt,
       f.discount_amt, f.net_sales_amt, f.nrx_pct, f.load_timestamp
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
JOIN Dim_Product p ON p.product_sk = f.product_sk
WHERE f.rx_id IN ('RX-1001', 'RX-1009', 'RX-1011')
ORDER BY f.rx_id;

-- extract: DimHCP_AllRows
-- title: Dim_HCP: all rows
-- note: 13 rows: 1 UNKNOWN default member (hcp_sk -1), 10 providers with one current version each, 2 expired versions.
-- note: Green = current version, grey = expired version, orange = UNKNOWN default member.
SELECT hcp_sk, hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier, email,
       eff_start_date, eff_end_date, is_current, created_date, modified_date, load_timestamp
FROM Dim_HCP
ORDER BY hcp_sk;

-- extract: BatchAudit
-- title: etl_batch_audit: one row per batch
-- note: DAY1: 9 rows read, 8 new providers (duplicate HCP-001 removed by ROW_NUMBER). DAY2: 4 rows in the delta -> 2 new providers, 2 versions expired, watermark 2026-12-04 16:00:00 -> 2026-12-06 14:00:00.
-- note: Later batches are re-runs: 0 rows in the delta and the Dim_HCP counts stay the same, so re-runs create no duplicates.
SELECT audit_id, batch_name, source_file, rows_read, rows_rejected, rows_in_delta,
       providers_inserted, versions_expired, updated_in_place, max_created_before,
       max_modified_before, max_created_after, max_modified_after, dim_total_rows,
       dim_active_rows, dim_expired_rows, dim_default_rows, load_timestamp
FROM etl_batch_audit
ORDER BY audit_id;
