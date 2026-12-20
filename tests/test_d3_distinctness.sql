-- =============================================================================
-- File          : test_d3_distinctness.sql
-- test          : D-3 Primary Natural Key Distinctness Check
-- objective     : No provider has more than one active version and no version windows overlap
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- check: Providers with more than one active version
-- expected: ZERO ROWS
SELECT hcp_id, COUNT(*) AS active_versions
FROM Dim_HCP
WHERE is_current = TRUE
GROUP BY hcp_id
HAVING COUNT(*) > 1;

-- check: Providers without an active version
-- expected: ZERO ROWS
SELECT hcp_id
FROM Dim_HCP
GROUP BY hcp_id
HAVING SUM(is_current = TRUE) = 0;

-- check: Version windows that overlap or leave a gap
-- expected: ZERO ROWS
SELECT hcp_id, eff_start_date, eff_end_date, next_start
FROM (SELECT hcp_id, eff_start_date, eff_end_date,
             LEAD(eff_start_date) OVER (PARTITION BY hcp_id
                                        ORDER BY eff_start_date) AS next_start
      FROM Dim_HCP) v
WHERE next_start IS NOT NULL
  AND next_start <> eff_end_date + INTERVAL 1 SECOND;

-- check: Duplicate product_id in Dim_Product
-- expected: ZERO ROWS
SELECT product_id, COUNT(*) AS product_rows
FROM Dim_Product
GROUP BY product_id
HAVING COUNT(*) > 1;
