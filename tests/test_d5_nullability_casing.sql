-- =============================================================================
-- File          : test_d5_nullability_casing.sql
-- test          : D-5 Nullability and Quality Constraint Check
-- objective     : No NULL, blank, badly cased or badly formatted value passed the cleansing
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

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
