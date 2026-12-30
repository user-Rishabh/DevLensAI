-- Migration: Create edges table for file-to-file import relationships
-- Target: Supabase Postgres

CREATE TABLE IF NOT EXISTS edges (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repo_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    target_file TEXT NOT NULL,
    edge_type TEXT NOT NULL DEFAULT 'import',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    CONSTRAINT edges_unique_pair UNIQUE (repo_id, source_file, target_file)
);

-- Directional lookup indexes
CREATE INDEX IF NOT EXISTS idx_edges_repo_source ON edges (repo_id, source_file);
CREATE INDEX IF NOT EXISTS idx_edges_repo_target ON edges (repo_id, target_file);
CREATE INDEX IF NOT EXISTS idx_edges_repo_edge_type ON edges (repo_id, edge_type);
