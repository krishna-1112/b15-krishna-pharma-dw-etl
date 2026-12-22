-- =============================================================================
-- File          : 02_seed_control_and_defaults.sql
-- Objective     : Seed the UNKNOWN provider (hcp_sk = -1) and the starting
--                 watermark of control_table.
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- Notes         : Run after 01_create_tables.sql. Safe to run again: a row is
--                 added only if it is missing, and an advanced watermark is
--                 never reset.
-- =============================================================================

USE pharma_hcp_dw;

INSERT INTO Dim_HCP
    (hcp_sk, hcp_id, npi, full_name, specialty, clinic_city, territory_code, tier,
     email, eff_start_date, eff_end_date, is_current, created_date, modified_date,
     load_timestamp)
SELECT -1, 'UNKNOWN', 'UNKNOWN', 'UNKNOWN', 'GENERAL PRACTICE', 'Unknown', 'UNASSIGNED',
       'Standard', 'not_provided@unknown.com', '1900-01-01 00:00:00',
       '9999-12-31 23:59:59', TRUE, '1900-01-01 00:00:00', '1900-01-01 00:00:00', NOW()
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM Dim_HCP WHERE hcp_sk = -1);

INSERT INTO control_table (table_id, max_created_date, max_modified_date, load_timestamp)
SELECT 'Dim_HCP', '1900-01-01 00:00:00', '1900-01-01 00:00:00', NOW()
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM control_table WHERE table_id = 'Dim_HCP');
