-- =============================================================================
-- File          : validation_dim_checks.sql
-- Objective     : Dimension checks D-1 to D-5 (Dim_HCP, Dim_Product, control_table).
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- Modified Date : 22-12-2026
-- How to read   : each "-- test" line starts a test. Each "check" is one query.
--                 "expected" lists the rows it must return (one line per row,
--                 columns joined with " | "). ZERO ROWS = any returned row is
--                 an error. INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- =============================================================================
-- test          : D-1 Comprehensive Row Count Audit
-- objective     : Baseline, deduplication, inserts and SCD2 versions match the target counts
-- =============================================================================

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

-- =============================================================================
-- test          : D-2 Dimension Distribution Audit (GROUP BY)
-- objective     : Active and expired rows are in the right territory after the realignment
-- =============================================================================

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

-- =============================================================================
-- test          : D-3 Primary Natural Key Distinctness Check
-- objective     : No provider has more than one active version and no version windows overlap
-- =============================================================================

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

-- =============================================================================
-- test          : D-4 Pre-Transformation vs. Post-Transformation Spot Check
-- objective     : Raw Day 1 values of HCP-001, HCP-002 and HCP-004 against the cleansed Dim_HCP values
-- =============================================================================

-- check: Raw and cleansed values side by side ([ ] shows the spaces)
-- expected: INFO
WITH picked AS (
    SELECT c.hcp_id, c.source_row_no,
           ROW_NUMBER() OVER (PARTITION BY c.hcp_id
                              ORDER BY c.modified_date DESC, c.created_date DESC,
                                       c.source_row_no DESC) AS rn
    FROM stg_hcp_clean c
    WHERE c.batch_name = 'DAY1' AND c.hcp_id IN ('HCP-001', 'HCP-002', 'HCP-004')
), first_version AS (
    SELECT d.*, ROW_NUMBER() OVER (PARTITION BY d.hcp_id ORDER BY d.eff_start_date) AS vn
    FROM Dim_HCP d
)
SELECT d.hcp_id,
       CONCAT('[', COALESCE(r.full_name, 'NULL'), '] -> ', d.full_name) AS full_name,
       CONCAT('[', COALESCE(r.specialty, 'NULL'), '] -> ', d.specialty) AS specialty,
       CONCAT('[', COALESCE(r.clinic_city, 'NULL'), '] -> ', d.clinic_city) AS clinic_city,
       CONCAT('[', COALESCE(r.territory_code, 'NULL'), '] -> ', d.territory_code) AS territory,
       CONCAT('[', COALESCE(r.tier, 'NULL'), '] -> ', d.tier) AS tier,
       CONCAT('[', COALESCE(r.email, 'NULL'), '] -> ', d.email) AS email
FROM picked p
JOIN stg_hcp_raw r ON r.batch_name = 'DAY1' AND r.source_row_no = p.source_row_no
JOIN first_version d ON d.hcp_id = p.hcp_id AND d.vn = 1
WHERE p.rn = 1
ORDER BY d.hcp_id;

-- check: Cleansed values match the rules, recalculated in SQL from the raw values
--        (provider, name, specialty, city, territory, tier, email)
-- expected: HCP-001 | OK | OK | OK | OK | OK | OK
-- expected: HCP-002 | OK | OK | OK | OK | OK | OK
-- expected: HCP-004 | OK | OK | OK | OK | OK | OK
WITH picked AS (
    SELECT c.hcp_id, c.source_row_no,
           ROW_NUMBER() OVER (PARTITION BY c.hcp_id
                              ORDER BY c.modified_date DESC, c.created_date DESC,
                                       c.source_row_no DESC) AS rn
    FROM stg_hcp_clean c
    WHERE c.batch_name = 'DAY1' AND c.hcp_id IN ('HCP-001', 'HCP-002', 'HCP-004')
), raw_values AS (
    SELECT p.hcp_id,
           REGEXP_REPLACE(TRIM(REGEXP_REPLACE(COALESCE(r.full_name, ''), '[[:space:]]+', ' ')),
                          '[[:space:].,;:!_/-]+$', '') AS full_name,
           TRIM(REGEXP_REPLACE(COALESCE(r.specialty, ''), '[[:space:]]+', ' ')) AS specialty,
           TRIM(REGEXP_REPLACE(COALESCE(r.clinic_city, ''), '[[:space:]]+', ' ')) AS clinic_city,
           TRIM(REGEXP_REPLACE(COALESCE(r.territory_code, ''), '[[:space:]]+', ' ')) AS territory,
           TRIM(REGEXP_REPLACE(COALESCE(r.tier, ''), '[[:space:]]+', ' ')) AS tier,
           LOWER(TRIM(COALESCE(r.email, ''))) AS email
    FROM picked p
    JOIN stg_hcp_raw r ON r.batch_name = 'DAY1' AND r.source_row_no = p.source_row_no
    WHERE p.rn = 1
), first_version AS (
    SELECT d.*, ROW_NUMBER() OVER (PARTITION BY d.hcp_id ORDER BY d.eff_start_date) AS vn
    FROM Dim_HCP d
)
SELECT d.hcp_id,
       IF(LOWER(d.full_name) = LOWER(r.full_name)
          AND NOT REGEXP_LIKE(d.full_name, '(^| )[a-z]|[A-Z]{2}', 'c'), 'OK', 'WRONG') AS full_name,
       IF(BINARY d.specialty = BINARY IF(r.specialty = '', 'GENERAL PRACTICE',
                                         UPPER(r.specialty)), 'OK', 'WRONG') AS specialty,
       IF(LOWER(d.clinic_city) = IF(r.clinic_city = '', 'unknown', LOWER(r.clinic_city))
          AND NOT REGEXP_LIKE(d.clinic_city, '(^| )[a-z]|[A-Z]{2}', 'c'), 'OK', 'WRONG') AS city,
       IF(BINARY d.territory_code = BINARY IF(r.territory = '', 'UNASSIGNED',
                                              UPPER(r.territory)), 'OK', 'WRONG') AS territory,
       IF(LOWER(d.tier) = IF(r.tier = '', 'standard', LOWER(r.tier))
          AND NOT REGEXP_LIKE(d.tier, '(^| )[a-z]|[A-Z]{2}', 'c'), 'OK', 'WRONG') AS tier,
       IF(BINARY d.email = BINARY IF(
              REGEXP_LIKE(r.email, '^[a-z0-9._%+''-]+@([a-z0-9-]+[.])+[a-z]{2,}$', 'c'),
              r.email, 'not_provided@unknown.com'), 'OK', 'WRONG') AS email
FROM raw_values r
JOIN first_version d ON d.hcp_id = r.hcp_id AND d.vn = 1
ORDER BY d.hcp_id;

-- =============================================================================
-- test          : D-5 Nullability and Quality Constraint Check
-- objective     : No NULL, blank, badly cased or badly formatted value passed the cleansing
-- =============================================================================

-- check: NULL or blank values in mandatory columns of Dim_HCP
-- expected: ZERO ROWS
SELECT hcp_sk, hcp_id
FROM Dim_HCP
WHERE COALESCE(TRIM(hcp_id), '') = '' OR COALESCE(TRIM(npi), '') = ''
   OR COALESCE(TRIM(full_name), '') = '' OR COALESCE(TRIM(specialty), '') = ''
   OR COALESCE(TRIM(clinic_city), '') = '' OR COALESCE(TRIM(territory_code), '') = ''
   OR COALESCE(TRIM(tier), '') = '' OR COALESCE(TRIM(email), '') = ''
   OR eff_start_date IS NULL OR eff_end_date IS NULL OR is_current IS NULL
   OR created_date IS NULL OR modified_date IS NULL;

-- check: Wrong casing, extra spaces or an invalid email in Dim_HCP
-- expected: ZERO ROWS
SELECT hcp_sk, hcp_id, full_name, specialty, clinic_city, territory_code, tier, email
FROM Dim_HCP
WHERE hcp_sk <> -1
  AND (BINARY hcp_id <> BINARY UPPER(hcp_id)
       OR BINARY npi <> BINARY UPPER(npi)
       OR BINARY specialty <> BINARY UPPER(specialty)
       OR BINARY territory_code <> BINARY UPPER(territory_code)
       OR BINARY email <> BINARY LOWER(email)
       OR REGEXP_LIKE(full_name, '(^| )[a-z]', 'c')
       OR REGEXP_LIKE(clinic_city, '(^| )[a-z]', 'c')
       OR REGEXP_LIKE(tier, '(^| )[a-z]', 'c')
       OR REGEXP_LIKE(CONCAT_WS('#', hcp_id, npi, full_name, specialty, clinic_city,
                                territory_code, tier, email),
                      '[[:space:]]{2}|(^|#)[[:space:]]|[[:space:]](#|$)')
       OR NOT REGEXP_LIKE(email, '^[a-z0-9._%+''-]+@([a-z0-9-]+[.])+[a-z]{2,}$', 'c'));

-- check: is_current does not agree with eff_end_date
-- expected: ZERO ROWS
SELECT hcp_sk, hcp_id, eff_start_date, eff_end_date, is_current
FROM Dim_HCP
WHERE is_current <> (eff_end_date = '9999-12-31 23:59:59')
   OR eff_end_date < eff_start_date;

-- check: NULL, badly cased or invalid values in Dim_Product
-- expected: ZERO ROWS
SELECT product_sk, product_id, brand_name, therapeutic_area, unit_price, rebate_pct
FROM Dim_Product
WHERE COALESCE(TRIM(product_id), '') = '' OR COALESCE(TRIM(brand_name), '') = ''
   OR COALESCE(TRIM(therapeutic_area), '') = ''
   OR unit_price IS NULL OR unit_price <= 0
   OR rebate_pct IS NULL OR rebate_pct NOT BETWEEN 0 AND 100
   OR BINARY therapeutic_area <> BINARY UPPER(therapeutic_area)
   OR REGEXP_LIKE(brand_name, '(^| )[a-z]|[[:space:]]{2}', 'c')
   OR NOT (launch_year <=> YEAR(launch_date));

-- check: PRD-103 missing rebate was zero-filled
-- expected: PRD-103 | 0.00
SELECT product_id, rebate_pct
FROM Dim_Product
WHERE product_id = 'PRD-103';
