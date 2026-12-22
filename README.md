# pharma_hcp_scd2_etl

Batch 15 case study: **HCP Territory Realignment and Rx Revenue Attribution**.

The pipeline loads healthcare providers (HCPs), products and prescription sales into a MySQL star
schema. When a provider moves to another territory, the old version is kept (SCD Type 2), so a
sale always counts for the territory the provider had on the day of the sale.

> **The data in `data/` is the official Batch 15 source data** (`commercial_pharma_source_files.zip`).
> `src_rx_sales.csv` also has `unit_price`, `discount_amt` and `created_date` columns. The pipeline
> does not use them: amounts are calculated from `Dim_Product`, as the STTM requires. For RX-1011
> the file has a discount of 0.00, but the calculated discount is 337.50 (15% of 2250.00).

## Architecture

```
src_hcp_master_day1.csv --+
src_hcp_master_day2.csv --+-> stg_hcp_raw -> stg_hcp_clean -> Dim_HCP (SCD2) --+
                              (as received)  (cleansed)          |             |
                                                     control_table (watermark) |
                                                                               v
src_product_master.csv -----> cleansing ------------> Dim_Product (SCD1) -> Fact_Rx_Sales
src_rx_sales.csv -----------> cleansing -> stg_rx_sales (key lookup) ----------^
```

The data model is in `docs/B15_Krishna_Pharma_LDM_v1.0.docx` (logical) and
`docs/B15_Krishna_Pharma_PDM_v1.0.docx` (physical). Every column is mapped in
`docs/B15_Krishna_Pharma_STTM_Dimension_v1.0.xlsx` and `docs/B15_Krishna_Pharma_STTM_Fact_v1.0.xlsx`.

## Batch 15 deliverables

Files are named as in *Batch 15 Case Study — Deliverable Naming Standards*
(`B15_<FirstName>_Pharma_<DeliverableCode>_v<Major.Minor>.<ext>`).

| Deliverable | File / location |
|---|---|
| DEL-01 STTM | `docs/B15_Krishna_Pharma_STTM_Dimension_v1.0.xlsx`, `docs/B15_Krishna_Pharma_STTM_Fact_v1.0.xlsx` |
| DEL-02 LDM & PDM | Diagrams `docs/B15_Krishna_Pharma_LDM_v1.0.png`, `docs/B15_Krishna_Pharma_PDM_v1.0.png`, `docs/B15_Krishna_Pharma_StarSchema_v1.0.png`; documents `docs/B15_Krishna_Pharma_LDM_v1.0.docx`, `docs/B15_Krishna_Pharma_PDM_v1.0.docx` |
| DEL-03 Python codebase | `src/`: `db_connector.py`, `cleansing.py`, `etl_dim_hcp.py`, `etl_fact_sales.py` |
| DEL-04 SQL DDL & seed | `ddl/01_create_tables.sql`, `ddl/02_seed_control_and_defaults.sql` (run in this order) |
| DEL-05 ETL testing | `docs/B15_Krishna_Pharma_ETL_TestReport_v1.0.xlsx`; queries in `tests/validation_dim_checks.sql`, `tests/validation_fact_checks.sql` |
| DEL-06 Execution evidence | `docs/evidence/`: screenshots of the queries run in the mysql client (ControlTable_BeforeDay2, ControlTable_AfterDay2, DimHCP_SCD2, FactRx_SCD2_Orphan); queries in `tests/evidence_screenshot_queries.sql` |
| DEL-07 GitHub repository | `b15-krishna-pharma-dw-etl` (private) |

## Project structure

```
pharma_hcp_scd2_etl/
├── .gitignore
├── README.md
├── requirements.txt
├── config/config.ini                # real values (ignored by Git)
├── config/config.example.ini        # placeholders
├── data/                            # the 4 official source files
├── ddl/01_create_tables.sql         # database, star schema, control_table, staging, audit
├── ddl/02_seed_control_and_defaults.sql  # UNKNOWN provider (-1) and starting watermark
├── src/db_connector.py              # config, log file, CSV / SQL readers, MySQL connection pool
├── src/cleansing.py                 # whitespace, casing, defaults, email, dates, money
├── src/etl_dim_hcp.py               # Dim_HCP: watermark, deduplication, SCD Type 2 (steps 4-5)
├── src/etl_fact_sales.py            # the script to run: steps 1-8, Dim_Product (SCD 1), Fact_Rx_Sales
├── tests/run_etl_tests.py           # runs the tests, writes the test document and evidence
├── tests/validation_dim_checks.sql  # tests D-1 to D-5: queries and expected results
├── tests/validation_fact_checks.sql # tests F-1 and F-2: queries and expected results
├── tests/evidence_queries.sql       # extracts drawn by run_etl_tests.py into extra/evidence
├── tests/evidence_screenshot_queries.sql # queries behind the screenshots in docs/evidence
├── docs/B15_Krishna_Pharma_STTM_Dimension_v1.0.xlsx    # DEL-01 STTM: Dim_HCP, Dim_Product, control_table
├── docs/B15_Krishna_Pharma_STTM_Fact_v1.0.xlsx         # DEL-01 STTM: Fact_Rx_Sales
├── docs/B15_Krishna_Pharma_LDM_v1.0.png / .docx        # DEL-02 logical data model (diagram / document)
├── docs/B15_Krishna_Pharma_PDM_v1.0.png / .docx        # DEL-02 physical data model (diagram / document)
├── docs/B15_Krishna_Pharma_StarSchema_v1.0.png         # DEL-02 star schema diagram
├── docs/B15_Krishna_Pharma_ETL_TestReport_v1.0.xlsx   # DEL-05 RCT / RRC / DRC / CLC / STRAT / RI / SCD2
├── docs/evidence/                   # DEL-06 B15_Krishna_Evidence_<CheckName>.png screenshots
├── output/                          # rejected_records_<timestamp>.csv (only if rows are rejected)
└── logs/                            # <script>_<YYYYMMDD_HHMMSS>.log
```

## How to run

You need MySQL 8.0.16 or later and Python 3.10.

1. Put your MySQL password in `config/config.ini` (replace `your_password`). If the file is
   missing, copy `config/config.example.ini` to `config/config.ini` and fill it in.
2. `pip3.10 install -r requirements.txt`
3. From the project folder:

```
python3.10 src/etl_fact_sales.py
python3.10 tests/run_etl_tests.py
```

Both scripts return 0 on success and 1 on failure. To use another config file, add
`--config <path>` or set the environment variable `PHARMA_ETL_CONFIG`.

### Replacing the source files

1. Copy the new files over the files in `data/` (same names).
2. Change `data_note` in `config/config.ini`. This text is printed in the test document.
3. Remove the old data from MySQL: `DROP DATABASE pharma_hcp_dw;`. Otherwise the watermark
   of the old data hides the new rows.
4. Run both scripts again. They replace the test document and the generated snapshots in `extra/evidence/`; the screenshots in `docs/evidence/` are not changed.

If an official file has other column names, the pipeline stops and names the missing columns.

## Pipeline steps

| Step | Requirement | What happens |
|---|---|---|
| 1 | - | Read config.ini and start the timestamped log file |
| 2 | Step 1 | Create the database and tables, seed the UNKNOWN provider and the watermark |
| 3 | - | Validate the 4 CSV files |
| 4 | Step 2 | Load Day 1 into Dim_HCP and advance the watermark |
| 5 | Step 3 | Load Day 2 into Dim_HCP with SCD Type 2 and advance the watermark |
| 6 | Step 4 | Load Dim_Product (SCD Type 1) |
| 7 | Step 4 | Load Fact_Rx_Sales with the provider version valid on the sale date |
| 8 | - | Count the rows, check the active versions and print the summary |

## Expected result

| Table | Rows |
|---|---|
| Dim_HCP after Day 1 | 9 (8 active + 1 default) |
| Dim_HCP after Day 2 | 13 (10 active + 2 expired + 1 default) |
| Dim_Product | 5 |
| Fact_Rx_Sales | 11 |

| Provider | Territory | Tier | Valid from | Valid to | Current |
|---|---|---|---|---|---|
| HCP-001 | SOUTH-T1 | Gold | 2026-12-01 09:00:00 | 2026-12-05 23:59:59 | No |
| HCP-001 | SOUTH-T3 | Platinum | 2026-12-06 00:00:00 | 9999-12-31 23:59:59 | Yes |
| HCP-003 | WEST-T1 | Silver | 2026-12-02 11:00:00 | 2026-12-05 23:59:59 | No |
| HCP-003 | WEST-T2 | Silver | 2026-12-06 00:00:00 | 9999-12-31 23:59:59 | Yes |

RX-1009 (6 December, HCP-001) uses the SOUTH-T3 version. RX-1011 (HCP-999) uses `hcp_sk = -1`.
Running the pipeline again changes nothing: same row counts and same surrogate keys.

## Tests

| Test | Checks |
|---|---|
| D-1 | Row counts after Day 1 and after Day 2 |
| D-2 | Rows per territory and status |
| D-3 | One active version per provider, no overlapping versions |
| D-4 | Raw and cleansed values side by side for HCP-001, HCP-002 and HCP-004 |
| D-5 | No NULL, blank, badly cased or invalid values |
| F-1 | Amounts and net sales bands (< 1K, 1K - 3K, > 3K) |
| F-2 | No unlinked keys, RX-1009 and RX-1011, right version for every sale |

## Design decisions

- **DATETIME instead of TIMESTAMP:** a MySQL TIMESTAMP ends in 2038 and cannot store 9999-12-31.
- **No hardcoded realignment date:** a new version starts at midnight of the source
  `modified_date`. The old version ends one second earlier.
- **Date comparison for sales:** `rx_date` has no time, so it is compared with the date part of
  the version dates. A sale on the first day of a version matches.
- **Tracked columns:** territory_code, tier, specialty and clinic_city create a new version. A
  change in only full_name, npi or email updates the active version in place.
- **Second change on the same day:** the active version is updated in place, so versions never
  overlap.
- **Transactions:** expiring, inserting and the watermark are one transaction per file. If
  anything fails, the whole file is rolled back.
- **Post Day 1 count:** `etl_batch_audit` stores the row counts and the watermark of each batch,
  so test D-1 can still check the Day 1 result later.
- **Rejected rows:** an unknown product, an invalid price, quantities that are not positive, and
  NRx above TRx are logged as WARNING and written to `output/`. The run continues.
- **Zero NRx:** rejected, because the requirement says "positive integer". Set
  `allow_zero_nrx = true` in `config.ini` to accept it.
- **Price changes:** Dim_Product keeps only the latest price. If a price changes and the sales
  file is loaded again, the amounts of those sales are recalculated with the new price.
- **Database name:** to change it, change `config.ini`, both files in `ddl/` and the `USE` line
  in the files in `tests/`.
