-- Where a candidate was listed: one row per (source, listing), so a bench that several
-- maps list keeps every one of them, including listings merged into an existing candidate.
CREATE TABLE bench_candidate_sources (
    id INTEGER NOT NULL PRIMARY KEY,
    bench_candidate_id INTEGER NOT NULL REFERENCES bench_candidates (id),
    source VARCHAR NOT NULL,
    external_id VARCHAR NOT NULL,
    source_url VARCHAR NOT NULL,
    listing_url VARCHAR,
    name VARCHAR,
    lat FLOAT NOT NULL,
    lng FLOAT NOT NULL,
    distance_m FLOAT NOT NULL,
    created_candidate BOOLEAN NOT NULL,
    raw JSON,
    retrieved_at DATETIME NOT NULL,
    imported_at DATETIME NOT NULL,
    CONSTRAINT uq_candidate_sources_listing UNIQUE (source, external_id)
);
CREATE INDEX ix_bench_candidate_sources_bench_candidate_id
    ON bench_candidate_sources (bench_candidate_id);
