CREATE TABLE workbench_combinations (
    name TEXT PRIMARY KEY,
    configuration TEXT NOT NULL CHECK (json_valid(configuration))
) WITHOUT ROWID;

CREATE TABLE sense_annotations (
    sense_id TEXT PRIMARY KEY,
    corrected_gloss TEXT NOT NULL DEFAULT '',
    labels TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(labels)),
    favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0, 1))
) WITHOUT ROWID;

CREATE TABLE personal_correspondences (
    from_sense_id TEXT NOT NULL,
    to_sense_id TEXT NOT NULL,
    PRIMARY KEY (from_sense_id, to_sense_id),
    CHECK (from_sense_id < to_sense_id)
) WITHOUT ROWID;
CREATE INDEX personal_correspondences_to ON personal_correspondences(to_sense_id);

CREATE TABLE recent_senses (
    sense_id TEXT PRIMARY KEY,
    visited_at INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX recent_senses_order ON recent_senses(visited_at DESC, sense_id);
