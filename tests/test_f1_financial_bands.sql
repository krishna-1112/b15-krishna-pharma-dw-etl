-- =============================================================================
-- File          : test_f1_financial_bands.sql
-- test          : F-1 Financial Metric Stratification Test
-- objective     : Amounts are calculated correctly and sales fall into the right net sales band
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- How to read   : each "check" is one query. "expected" lists the rows it must
--                 return (one line per row, columns joined with " | ").
--                 ZERO ROWS = any returned row is an error.
--                 INFO = shown in the document only, no PASS / FAIL.
-- =============================================================================

USE pharma_hcp_dw;

-- check: Sales per net sales band (band, sales, TRx, NRx, gross, discount, net)
-- expected: INFO
SELECT CASE WHEN net_sales_amt < 1000 THEN '< 1K'
            WHEN net_sales_amt <= 3000 THEN '1K - 3K'
            ELSE '> 3K' END AS band,
       COUNT(*) AS sales, SUM(trx_qty) AS trx, SUM(nrx_qty) AS nrx,
       SUM(gross_sales_amt) AS gross, SUM(discount_amt) AS discount,
       SUM(net_sales_amt) AS net
FROM Fact_Rx_Sales
GROUP BY band
ORDER BY MIN(net_sales_amt);

-- check: Total sales and number of bands that have sales
-- expected: 11 | 3
SELECT COUNT(*) AS sales,
       COUNT(DISTINCT CASE WHEN net_sales_amt < 1000 THEN 1
                           WHEN net_sales_amt <= 3000 THEN 2 ELSE 3 END) AS bands
FROM Fact_Rx_Sales;

-- check: Stored amounts that differ from the formulas, recalculated from source and catalog
-- expected: ZERO ROWS
SELECT f.rx_id, f.gross_sales_amt, f.discount_amt, f.net_sales_amt, f.nrx_pct
FROM Fact_Rx_Sales f
JOIN stg_rx_sales s ON s.rx_id = f.rx_id
JOIN Dim_Product p ON p.product_id = s.product_id
WHERE f.trx_qty <> s.trx_qty
   OR f.nrx_qty <> s.nrx_qty
   OR f.gross_sales_amt <> ROUND(s.trx_qty * p.unit_price, 2)
   OR f.discount_amt <> ROUND(s.trx_qty * p.unit_price * p.rebate_pct / 100.0, 2)
   OR f.net_sales_amt <> ROUND(s.trx_qty * p.unit_price, 2)
                         - ROUND(s.trx_qty * p.unit_price * p.rebate_pct / 100.0, 2)
   OR NOT (f.nrx_pct <=> ROUND((s.nrx_qty * 100.0) / NULLIF(s.trx_qty, 0), 2));

-- check: Sales whose band differs from the band of the recalculated net amount
-- expected: ZERO ROWS
SELECT b.rx_id, b.stored_band, b.recalculated_band
FROM (SELECT f.rx_id,
             CASE WHEN f.net_sales_amt < 1000 THEN '< 1K'
                  WHEN f.net_sales_amt <= 3000 THEN '1K - 3K' ELSE '> 3K' END AS stored_band,
             CASE WHEN ROUND(s.trx_qty * p.unit_price, 2)
                       - ROUND(s.trx_qty * p.unit_price * p.rebate_pct / 100.0, 2) < 1000
                       THEN '< 1K'
                  WHEN ROUND(s.trx_qty * p.unit_price, 2)
                       - ROUND(s.trx_qty * p.unit_price * p.rebate_pct / 100.0, 2) <= 3000
                       THEN '1K - 3K'
                  ELSE '> 3K' END AS recalculated_band
      FROM Fact_Rx_Sales f
      JOIN stg_rx_sales s ON s.rx_id = f.rx_id
      JOIN Dim_Product p ON p.product_id = s.product_id) b
WHERE b.stored_band <> b.recalculated_band;

-- check: Quantities that break the rules (TRx positive, NRx between 0 and TRx)
-- expected: ZERO ROWS
SELECT rx_id, trx_qty, nrx_qty
FROM Fact_Rx_Sales
WHERE trx_qty <= 0 OR nrx_qty < 0 OR nrx_qty > trx_qty;
