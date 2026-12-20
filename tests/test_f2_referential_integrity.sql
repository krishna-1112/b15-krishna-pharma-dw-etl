-- =============================================================================
-- File          : test_f2_referential_integrity.sql
-- test          : F-2 Referential Integrity and SCD2 Attribution Audit
-- objective     : Every sale joins to its dimensions and to the provider version valid on the sale date
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- check: Sales without a matching dimension row (outer joins)
-- expected: ZERO ROWS
SELECT f.rx_id, f.hcp_sk, f.product_sk
FROM Fact_Rx_Sales f
LEFT JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
LEFT JOIN Dim_Product p ON p.product_sk = f.product_sk
WHERE d.hcp_sk IS NULL OR p.product_sk IS NULL;

-- check: RX-1011 (unknown provider HCP-999) uses the default member
-- expected: RX-1011 | HCP-999 | -1 | UNKNOWN
SELECT f.rx_id, s.hcp_id AS source_hcp_id, f.hcp_sk, d.hcp_id
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
WHERE f.rx_id = 'RX-1011';

-- check: RX-1009 uses the new HCP-001 version
-- expected: RX-1009 | 2026-12-06 | HCP-001 | SOUTH-T3 | Platinum | 1
SELECT f.rx_id, f.rx_date, d.hcp_id, d.territory_code, d.tier, d.is_current
FROM Fact_Rx_Sales f
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
WHERE f.rx_id = 'RX-1009';

-- check: HCP-001 sales before 2026-12-06 that are not on SOUTH-T1 / Gold
-- expected: ZERO ROWS
SELECT f.rx_id, f.rx_date, d.territory_code, d.tier
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
WHERE s.hcp_id = 'HCP-001' AND f.rx_date < '2026-12-06'
  AND NOT (d.hcp_id = 'HCP-001' AND d.territory_code = 'SOUTH-T1' AND d.tier = 'Gold');

-- check: Sales on a wrong provider or on a version not valid on the sale date
-- expected: ZERO ROWS
SELECT f.rx_id, f.rx_date, s.hcp_id AS source_hcp_id, d.hcp_id, d.eff_start_date, d.eff_end_date
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
WHERE f.hcp_sk <> -1
  AND (d.hcp_id <> s.hcp_id
       OR f.rx_date NOT BETWEEN DATE(d.eff_start_date) AND DATE(d.eff_end_date));

-- check: Sales on hcp_sk = -1 although a valid provider version exists
-- expected: ZERO ROWS
SELECT f.rx_id, s.hcp_id, f.rx_date
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_HCP d ON d.hcp_id = s.hcp_id AND d.hcp_sk <> -1
              AND f.rx_date BETWEEN DATE(d.eff_start_date) AND DATE(d.eff_end_date)
WHERE f.hcp_sk = -1;

-- check: Staged sales that are missing from the fact table
-- expected: ZERO ROWS
SELECT s.rx_id, s.product_id
FROM stg_rx_sales s
LEFT JOIN Fact_Rx_Sales f ON f.rx_id = s.rx_id
WHERE f.rx_id IS NULL;

-- check: Sales by territory on the sale date (keeps SOUTH-T1 history)
-- expected: INFO
SELECT d.territory_code, COUNT(*) AS sales, SUM(f.trx_qty) AS trx, SUM(f.net_sales_amt) AS net
FROM Fact_Rx_Sales f
JOIN Dim_HCP d ON d.hcp_sk = f.hcp_sk
GROUP BY d.territory_code
ORDER BY d.territory_code;
