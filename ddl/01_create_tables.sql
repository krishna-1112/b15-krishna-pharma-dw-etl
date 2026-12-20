-- =============================================================================
-- File          : 01_create_tables.sql
-- Objective     : Create the database, the star schema (Dim_HCP, Dim_Product,
--                 Fact_Rx_Sales), control_table, the staging tables and the
--                 batch audit table.
-- Created By    : Krishna
-- Created Date  : 21-12-2026
-- Notes         : Needs MySQL 8.0.16 or later (CHECK constraints, ROW_NUMBER).
--                 Safe to run again: every object uses IF NOT EXISTS.
--                 The requirement says TIMESTAMP for the date-time columns, but a
--                 MySQL TIMESTAMP ends on 2038-01-19 and cannot store
--                 9999-12-31 23:59:59, so DATETIME is used.
--                 The database name must match [mysql] database in config.ini.
-- =============================================================================

CREATE DATABASE IF NOT EXISTS pharma_hcp_dw
    DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;

USE pharma_hcp_dw;

-- -----------------------------------------------------------------------------
-- Dim_HCP: SCD Type 2. Grain: one row per provider per version.
-- hcp_id repeats across versions, so it is unique only with eff_start_date.
-- hcp_sk is signed so that -1 can be the UNKNOWN member.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS Dim_HCP (
    hcp_sk          INT          NOT NULL AUTO_INCREMENT,
    hcp_id          VARCHAR(20)  NOT NULL,
    npi             VARCHAR(15)  NOT NULL DEFAULT 'UNKNOWN',
    full_name       VARCHAR(100) NOT NULL,
    specialty       VARCHAR(50)  NOT NULL DEFAULT 'GENERAL PRACTICE',
    clinic_city     VARCHAR(50)  NOT NULL DEFAULT 'Unknown',
    territory_code  VARCHAR(20)  NOT NULL DEFAULT 'UNASSIGNED',
    tier            VARCHAR(20)  NOT NULL DEFAULT 'Standard',
    email           VARCHAR(100) NOT NULL DEFAULT 'not_provided@unknown.com',
    eff_start_date  DATETIME     NOT NULL,
    eff_end_date    DATETIME     NOT NULL DEFAULT '9999-12-31 23:59:59',
    is_current      BOOLEAN      NOT NULL DEFAULT TRUE,
    created_date    DATETIME     NOT NULL,
    modified_date   DATETIME     NOT NULL,
    load_timestamp  DATETIME     NOT NULL,
    CONSTRAINT pk_dim_hcp PRIMARY KEY (hcp_sk),
    CONSTRAINT uk_dim_hcp_hcp_id_eff_start UNIQUE (hcp_id, eff_start_date),
    CONSTRAINT chk_dim_hcp_window CHECK (eff_end_date >= eff_start_date),
    INDEX ix_dim_hcp_current (hcp_id, is_current)
);

-- -----------------------------------------------------------------------------
-- Dim_Product: SCD Type 1. Grain: one row per product.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS Dim_Product (
    product_sk        INT           NOT NULL AUTO_INCREMENT,
    product_id        VARCHAR(20)   NOT NULL,
    brand_name        VARCHAR(100)  NOT NULL,
    therapeutic_area  VARCHAR(50)   NOT NULL,
    unit_price        DECIMAL(10,2) NOT NULL,
    rebate_pct        DECIMAL(5,2)  NOT NULL DEFAULT 0.00,
    launch_date       DATE          NULL,
    launch_year       INT           NULL,
    load_timestamp    DATETIME      NOT NULL,
    CONSTRAINT pk_dim_product PRIMARY KEY (product_sk),
    CONSTRAINT uk_dim_product_product_id UNIQUE (product_id),
    CONSTRAINT chk_dim_product_price CHECK (unit_price > 0),
    CONSTRAINT chk_dim_product_rebate CHECK (rebate_pct BETWEEN 0 AND 100)
);

-- -----------------------------------------------------------------------------
-- Fact_Rx_Sales. Grain: exactly one row per prescription order transaction.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS Fact_Rx_Sales (
    rx_id            VARCHAR(20)   NOT NULL,
    rx_date          DATE          NOT NULL,
    hcp_sk           INT           NOT NULL DEFAULT -1,
    product_sk       INT           NOT NULL,
    trx_qty          INT           NOT NULL,
    nrx_qty          INT           NOT NULL,
    gross_sales_amt  DECIMAL(12,2) NOT NULL,
    discount_amt     DECIMAL(12,2) NOT NULL,
    net_sales_amt    DECIMAL(12,2) NOT NULL,
    nrx_pct          DECIMAL(5,2)  NULL,
    load_timestamp   DATETIME      NOT NULL,
    CONSTRAINT pk_fact_rx_sales PRIMARY KEY (rx_id),
    CONSTRAINT fk_fact_rx_sales_dim_hcp
        FOREIGN KEY (hcp_sk) REFERENCES Dim_HCP (hcp_sk),
    CONSTRAINT fk_fact_rx_sales_dim_product
        FOREIGN KEY (product_sk) REFERENCES Dim_Product (product_sk),
    CONSTRAINT chk_fact_rx_sales_qty
        CHECK (trx_qty > 0 AND nrx_qty >= 0 AND nrx_qty <= trx_qty)
);

-- -----------------------------------------------------------------------------
-- control_table: high watermarks for the incremental load.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS control_table (
    table_id           VARCHAR(50) NOT NULL,
    max_created_date   DATETIME    NOT NULL,
    max_modified_date  DATETIME    NOT NULL,
    load_timestamp     DATETIME    NOT NULL,
    CONSTRAINT pk_control_table PRIMARY KEY (table_id)
);

-- -----------------------------------------------------------------------------
-- Staging. Reloaded per batch with DELETE (TRUNCATE would commit the
-- transaction).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg_hcp_raw (
    batch_name      VARCHAR(20) NOT NULL,
    source_row_no   INT         NOT NULL,
    hcp_id          TEXT        NULL,
    npi             TEXT        NULL,
    full_name       TEXT        NULL,
    specialty       TEXT        NULL,
    clinic_city     TEXT        NULL,
    territory_code  TEXT        NULL,
    tier            TEXT        NULL,
    email           TEXT        NULL,
    created_date    TEXT        NULL,
    modified_date   TEXT        NULL,
    load_timestamp  DATETIME    NOT NULL,
    CONSTRAINT pk_stg_hcp_raw PRIMARY KEY (batch_name, source_row_no)
);

CREATE TABLE IF NOT EXISTS stg_hcp_clean (
    batch_name      VARCHAR(20)  NOT NULL,
    source_row_no   INT          NOT NULL,
    hcp_id          VARCHAR(20)  NOT NULL,
    npi             VARCHAR(15)  NOT NULL,
    full_name       VARCHAR(100) NOT NULL,
    specialty       VARCHAR(50)  NOT NULL,
    clinic_city     VARCHAR(50)  NOT NULL,
    territory_code  VARCHAR(20)  NOT NULL,
    tier            VARCHAR(20)  NOT NULL,
    email           VARCHAR(100) NOT NULL,
    created_date    DATETIME     NOT NULL,
    modified_date   DATETIME     NOT NULL,
    load_timestamp  DATETIME     NOT NULL,
    CONSTRAINT pk_stg_hcp_clean PRIMARY KEY (batch_name, source_row_no)
);

CREATE TABLE IF NOT EXISTS stg_rx_sales (
    source_row_no   INT         NOT NULL,
    rx_id           VARCHAR(20) NOT NULL,
    rx_date         DATE        NOT NULL,
    hcp_id          VARCHAR(20) NULL,
    product_id      VARCHAR(20) NOT NULL,
    trx_qty         INT         NOT NULL,
    nrx_qty         INT         NOT NULL,
    load_timestamp  DATETIME    NOT NULL,
    CONSTRAINT pk_stg_rx_sales PRIMARY KEY (source_row_no),
    CONSTRAINT uk_stg_rx_sales_rx_id UNIQUE (rx_id)
);

-- -----------------------------------------------------------------------------
-- etl_batch_audit: one row per committed Dim_HCP batch. It keeps the watermark
-- before and after, and the Dim_HCP counts straight after the batch, so that
-- "post Day 1" can still be checked after Day 2 and after re-runs.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS etl_batch_audit (
    audit_id              INT          NOT NULL AUTO_INCREMENT,
    batch_name            VARCHAR(20)  NOT NULL,
    source_file           VARCHAR(255) NOT NULL,
    rows_read             INT          NOT NULL,
    rows_rejected         INT          NOT NULL,
    rows_in_delta         INT          NOT NULL,
    providers_inserted    INT          NOT NULL,
    versions_expired      INT          NOT NULL,
    updated_in_place      INT          NOT NULL,
    max_created_before    DATETIME     NOT NULL,
    max_modified_before   DATETIME     NOT NULL,
    max_created_after     DATETIME     NOT NULL,
    max_modified_after    DATETIME     NOT NULL,
    dim_total_rows        INT          NOT NULL,
    dim_active_rows       INT          NOT NULL,
    dim_expired_rows      INT          NOT NULL,
    dim_default_rows      INT          NOT NULL,
    load_timestamp        DATETIME     NOT NULL,
    CONSTRAINT pk_etl_batch_audit PRIMARY KEY (audit_id)
);
