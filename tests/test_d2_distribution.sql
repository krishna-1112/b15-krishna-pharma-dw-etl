-- =============================================================================
-- File          : test_d2_distribution.sql
-- test          : D-2 Dimension Distribution Audit (GROUP BY)
-- objective     : Active and expired rows are in the right territory after the realignment
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- check: Rows per territory and status
-- expected: INFO
SELECT territory_code,
       SUM(is_current = TRUE) AS active_rows,
       SUM(is_current = FALSE) AS expired_rows,
       COUNT(*) AS total_rows
FROM Dim_HCP
WHERE hcp_sk <> -1
GROUP BY territory_code
ORDER BY territory_code;

-- check: HCP-001 active rows (in SOUTH-T1, in SOUTH-T3)
-- expected: 0 | 1
SELECT SUM(territory_code = 'SOUTH-T1') AS active_in_south_t1,
       SUM(territory_code = 'SOUTH-T3') AS active_in_south_t3
FROM Dim_HCP
WHERE hcp_id = 'HCP-001' AND is_current = TRUE;

-- check: HCP-003 active rows (in WEST-T1, in WEST-T2)
-- expected: 0 | 1
SELECT SUM(territory_code = 'WEST-T1') AS active_in_west_t1,
       SUM(territory_code = 'WEST-T2') AS active_in_west_t2
FROM Dim_HCP
WHERE hcp_id = 'HCP-003' AND is_current = TRUE;

-- check: Version history of the two realigned providers
-- expected: HCP-001 | SOUTH-T1 | Gold | 0 | 2026-12-05 23:59:59
-- expected: HCP-001 | SOUTH-T3 | Platinum | 1 | 9999-12-31 23:59:59
-- expected: HCP-003 | WEST-T1 | 0 | 2026-12-05 23:59:59
-- expected: HCP-003 | WEST-T2 | 1 | 9999-12-31 23:59:59
SELECT version_row
FROM (SELECT hcp_id, eff_start_date,
             CONCAT_WS(' | ', hcp_id, territory_code,
                       IF(hcp_id = 'HCP-001', tier, NULL), is_current,
                       eff_end_date) AS version_row
      FROM Dim_HCP
      WHERE hcp_id IN ('HCP-001', 'HCP-003')) v
ORDER BY hcp_id, eff_start_date;

-- check: New versions start on the realignment date (provider, start)
-- expected: HCP-001 | 2026-12-06 00:00:00
-- expected: HCP-003 | 2026-12-06 00:00:00
SELECT hcp_id, eff_start_date
FROM Dim_HCP
WHERE hcp_id IN ('HCP-001', 'HCP-003') AND is_current = TRUE
ORDER BY hcp_id;
