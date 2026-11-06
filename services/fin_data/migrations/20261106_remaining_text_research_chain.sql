-- Explicit operator migration; no query/startup DDL.
-- Run corresponding *worker migrate commands for portable index existence checks.
-- Existing archives need index-backfill checkpoint iteration after migration.

CREATE TABLE IF NOT EXISTS open_announcement_archive(
 version_id VARCHAR(32) PRIMARY KEY,announcement_id BIGINT NOT NULL,guid VARCHAR(64) NOT NULL,
 stock_code VARCHAR(10),published_date VARCHAR(10) NOT NULL,recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,
 body_json LONGTEXT NOT NULL,body_hash VARCHAR(64) NOT NULL,chunk_count INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS open_announcement_chunk(
 version_id VARCHAR(32) NOT NULL,position INTEGER NOT NULL,block_start INTEGER NOT NULL,block_end INTEGER NOT NULL,
 chunk_text LONGTEXT NOT NULL,chunk_hash VARCHAR(64) NOT NULL,vector_norm DOUBLE NOT NULL,PRIMARY KEY(version_id,position));

CREATE TABLE IF NOT EXISTS open_announcement_term(
 term_key VARCHAR(64) NOT NULL,version_id VARCHAR(32) NOT NULL,position INTEGER NOT NULL,term_count INTEGER NOT NULL,
 PRIMARY KEY(term_key,version_id,position));

CREATE TABLE IF NOT EXISTS open_announcement_manifest(
 version_id VARCHAR(32) PRIMARY KEY,posting_count BIGINT NOT NULL,term_mass BIGINT NOT NULL,
 term_square BIGINT NOT NULL,manifest_hash VARCHAR(64) NOT NULL);

CREATE TABLE IF NOT EXISTS open_report_text_archive(
 version_id VARCHAR(32) PRIMARY KEY,report_id VARCHAR(64) NOT NULL,guid VARCHAR(64) NOT NULL,
 stock_code VARCHAR(10),published_date VARCHAR(10) NOT NULL,recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,
 body_json LONGTEXT NOT NULL,body_hash VARCHAR(64) NOT NULL,chunk_count INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS open_report_text_chunk(
 version_id VARCHAR(32) NOT NULL,position INTEGER NOT NULL,block_start INTEGER NOT NULL,block_end INTEGER NOT NULL,
 chunk_text LONGTEXT NOT NULL,chunk_hash VARCHAR(64) NOT NULL,vector_norm DOUBLE NOT NULL,PRIMARY KEY(version_id,position));

CREATE TABLE IF NOT EXISTS open_report_text_term(
 term_key VARCHAR(64) NOT NULL,version_id VARCHAR(32) NOT NULL,position INTEGER NOT NULL,term_count INTEGER NOT NULL,
 PRIMARY KEY(term_key,version_id,position));

CREATE TABLE IF NOT EXISTS open_report_text_manifest(
 version_id VARCHAR(32) PRIMARY KEY,posting_count BIGINT NOT NULL,term_mass BIGINT NOT NULL,
 term_square BIGINT NOT NULL,manifest_hash VARCHAR(64) NOT NULL);

CREATE TABLE IF NOT EXISTS open_research_snapshot(version_id VARCHAR(32) PRIMARY KEY,
 scope_key VARCHAR(20) NOT NULL,window_start VARCHAR(10) NOT NULL,window_end VARCHAR(10) NOT NULL,
 recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,body_json LONGTEXT NOT NULL,
 body_hash VARCHAR(64) NOT NULL,report_count INTEGER NOT NULL,news_count INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS open_research_scope(scope_key VARCHAR(20) PRIMARY KEY,version_id VARCHAR(32));

CREATE TABLE IF NOT EXISTS open_chain_snapshot(version_id VARCHAR(32) PRIMARY KEY,
 document_id VARCHAR(64) NOT NULL,stock_code VARCHAR(10) NOT NULL,published_date VARCHAR(10) NOT NULL,
 period_end VARCHAR(10) NOT NULL,recorded_at DOUBLE NOT NULL,valid_until DOUBLE NOT NULL,
 body_json LONGTEXT NOT NULL,body_hash VARCHAR(64) NOT NULL,product_count INTEGER NOT NULL,relation_count INTEGER NOT NULL);
