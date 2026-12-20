-- =============================================================================
-- File          : test_d4_cleansing.sql
-- test          : D-4 Pre-Transformation vs. Post-Transformation Spot Check
-- objective     : Raw Day 1 values of HCP-001, HCP-002 and HCP-004 against the cleansed Dim_HCP values
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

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
