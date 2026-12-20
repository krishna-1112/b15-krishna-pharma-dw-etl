-- =============================================================================
-- File          : test_d1_row_counts.sql
-- test          : D-1 Comprehensive Row Count Audit
-- objective     : Baseline, deduplication, inserts and SCD2 versions match the target counts
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- check: Post Day 1, measured when Day 1 was committed (total, active, expired, default)
-- expected: 9 | 8 | 0 | 1
SELECT dim_total_rows, dim_active_rows, dim_expired_rows, dim_default_rows
FROM etl_batch_audit
WHERE batch_name = 'DAY1'
ORDER BY audit_id
LIMIT 1;

-- check: Post Day 1, rebuilt from Dim_HCP (versions that started by the Day 1 watermark)
-- expected: 9
SELECT COUNT(*) AS rows_as_of_day1
FROM Dim_HCP d
JOIN (SELECT max_created_after
      FROM etl_batch_audit
      WHERE batch_name = 'DAY1'
      ORDER BY audit_id
      LIMIT 1) a
  ON d.eff_start_date <= a.max_created_after;

-- check: Post Day 2, Dim_HCP now (total, active, expired, default)
-- expected: 13 | 10 | 2 | 1
SELECT COUNT(*) AS total_rows,
       SUM(is_current = TRUE AND hcp_sk <> -1) AS active_rows,
       SUM(is_current = FALSE) AS expired_rows,
       SUM(hcp_sk = -1) AS default_rows
FROM Dim_HCP;

-- check: Duplicate suppression (batch, raw rows, distinct providers)
-- expected: DAY1 | 9 | 8
-- expected: DAY2 | 10 | 10
SELECT batch_name, COUNT(*) AS raw_rows, COUNT(DISTINCT UPPER(TRIM(hcp_id))) AS providers
FROM stg_hcp_raw
GROUP BY batch_name
ORDER BY batch_name;

-- check: Dim_Product row count (total, distinct products)
-- expected: 5 | 5
SELECT COUNT(*) AS total_rows, COUNT(DISTINCT product_id) AS products
FROM Dim_Product;
