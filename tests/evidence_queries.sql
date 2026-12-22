-- =============================================================================
-- File          : evidence_queries.sql
-- Objective     : Extracts for DEL-06. The result of each query is written to
--                 docs/evidence/<extract name>.csv by src/pharma_hcp_scd2_load.py (step 10).
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- Notes         : etl_batch_audit stores the control_table values that the
--                 pipeline read before and wrote after each batch, in the same
--                 transaction, so the "before" state stays available.
-- =============================================================================

USE pharma_hcp_dw;

-- extract: 01_control_table_before_day2
SELECT 'Dim_HCP' AS table_id, max_created_before AS max_created_date,
       max_modified_before AS max_modified_date, load_timestamp AS captured_at
FROM etl_batch_audit
WHERE batch_name = 'DAY2'
ORDER BY audit_id
LIMIT 1;

-- extract: 02_control_table_after_day2
SELECT 'Dim_HCP' AS table_id, max_created_after AS max_created_date,
       max_modified_after AS max_modified_date, load_timestamp AS captured_at
FROM etl_batch_audit
WHERE batch_name = 'DAY2'
ORDER BY audit_id
LIMIT 1;

-- extract: 03_control_table_current
SELECT table_id, max_created_date, max_modified_date, load_timestamp
FROM control_table;

-- extract: 04_dim_hcp_hcp001_hcp003_versions
SELECT hcp_sk, hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier, email,
       eff_start_date, eff_end_date, is_current, created_date, modified_date, load_timestamp
FROM Dim_HCP
WHERE hcp_id IN ('HCP-001', 'HCP-003')
ORDER BY hcp_id, eff_start_date;

-- extract: 05_fact_rx1001_rx1009_rx1011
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

-- extract: 06_dim_hcp_all_rows
SELECT hcp_sk, hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier, email,
       eff_start_date, eff_end_date, is_current, created_date, modified_date, load_timestamp
FROM Dim_HCP
ORDER BY hcp_sk;

-- extract: 07_batch_audit
SELECT audit_id, batch_name, source_file, rows_read, rows_rejected, rows_in_delta,
       providers_inserted, versions_expired, updated_in_place, max_created_before,
       max_modified_before, max_created_after, max_modified_after, dim_total_rows,
       dim_active_rows, dim_expired_rows, dim_default_rows, load_timestamp
FROM etl_batch_audit
ORDER BY audit_id;
