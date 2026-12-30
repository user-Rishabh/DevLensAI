-- Migration: Create cochange table for file-level co-change coupling analysis
-- Target: Supabase Postgres

CREATE TABLE IF NOT EXISTS cochange (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id TEXT NOT NULL,
    file_a TEXT NOT NULL,
    file_b TEXT NOT NULL,
    together INTEGER NOT NULL,
    commits_a INTEGER NOT NULL,
    confidence FLOAT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    CONSTRAINT cochange_unique_pair UNIQUE (repo_id, file_a, file_b)
);

-- Indexes for fast directional lookup by file
CREATE INDEX IF NOT EXISTS idx_cochange_repo_file_a ON cochange (repo_id, file_a);
CREATE INDEX IF NOT EXISTS idx_cochange_repo_file_b ON cochange (repo_id, file_b);
CREATE INDEX IF NOT EXISTS idx_cochange_repo_confidence ON cochange (repo_id, confidence DESC);
