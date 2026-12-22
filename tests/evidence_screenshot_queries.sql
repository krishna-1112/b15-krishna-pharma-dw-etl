-- =============================================================================
-- File          : evidence_screenshot_queries.sql
-- Objective     : The queries behind the DEL-06 screenshots in docs/evidence/.
--                 Each one was run in the mysql client (mysql -t -vvv) on
--                 pharma_hcp_dw and the terminal window was captured.
-- Created By    : Krishna
-- Created Date  : 22-12-2026
-- Notes         : B15_Krishna_Evidence_ControlTable_BeforeDay2.png was taken
--                 after loading only the Day 1 file (steps 1-4); the other
--                 three after the full run of src/etl_fact_sales.py.
-- =============================================================================

USE pharma_hcp_dw;

-- screenshot: B15_Krishna_Evidence_ControlTable_BeforeDay2.png (Day 1 loaded only)
-- screenshot: B15_Krishna_Evidence_ControlTable_AfterDay2.png (after the full run)
SELECT table_id, max_created_date, max_modified_date, load_timestamp
FROM control_table;

-- screenshot: B15_Krishna_Evidence_DimHCP_SCD2.png
SELECT hcp_sk, hcp_id, territory_code, tier, specialty,
       eff_start_date, eff_end_date, is_current
FROM Dim_HCP
WHERE hcp_id IN ('HCP-001', 'HCP-003')
ORDER BY hcp_id, eff_start_date;

-- screenshot: B15_Krishna_Evidence_FactRx_SCD2_Orphan.png
SELECT f.rx_id, f.rx_date, s.hcp_id AS source_hcp_id, f.hcp_sk,
       d.territory_code, d.tier, d.eff_start_date, d.is_current,
       p.product_id, f.net_sales_amt
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
JOIN Dim_Product p ON p.product_sk = f.product_sk
WHERE f.rx_id IN ('RX-1001', 'RX-1009', 'RX-1011')
ORDER BY f.rx_id;
