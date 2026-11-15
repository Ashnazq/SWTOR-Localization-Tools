PRAGMA foreign_keys=ON;
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sources(id INTEGER PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT NOT NULL, kind TEXT NOT NULL);
CREATE TABLE assets(id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources,
 sh INTEGER NOT NULL, ph INTEGER NOT NULL, data_offset INTEGER NOT NULL,
 compressed_size INTEGER NOT NULL, uncompressed_size INTEGER NOT NULL,
 content_sha256 TEXT NOT NULL, internal_path TEXT, path_evidence TEXT,
 UNIQUE(source_id,sh,ph));
CREATE TABLE texts(sha256 TEXT PRIMARY KEY, text TEXT NOT NULL, protected_json TEXT NOT NULL);
CREATE TABLE occurrences(id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL,
 asset_id INTEGER NOT NULL REFERENCES assets, ordinal INTEGER NOT NULL,
 k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, variant INTEGER NOT NULL, flag INTEGER NOT NULL,
 text_sha256 TEXT NOT NULL REFERENCES texts, byte_offset INTEGER NOT NULL, byte_length INTEGER NOT NULL,
 UNIQUE(asset_id,ordinal));
CREATE TABLE entities(id INTEGER PRIMARY KEY, asset_id INTEGER NOT NULL REFERENCES assets,
 object_offset INTEGER NOT NULL, guid TEXT NOT NULL, fqn TEXT NOT NULL, namespace TEXT NOT NULL,
 payload_sha256 TEXT NOT NULL, payload_scope TEXT NOT NULL, UNIQUE(asset_id,object_offset));
CREATE TABLE string_refs(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities,
 payload_offset INTEGER NOT NULL, physical_ordinal INTEGER NOT NULL,
 k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, table_fqn TEXT NOT NULL,
 target_asset_id INTEGER REFERENCES assets, status TEXT NOT NULL,
 evidence_hex TEXT NOT NULL, confidence TEXT NOT NULL DEFAULT 'binary_reference',
 UNIQUE(entity_id,payload_offset));
CREATE TABLE ref_occurrences(ref_id INTEGER NOT NULL REFERENCES string_refs,
 occurrence_id INTEGER NOT NULL REFERENCES occurrences, PRIMARY KEY(ref_id,occurrence_id));
CREATE TABLE actor_candidates(ref_id INTEGER NOT NULL REFERENCES string_refs,
 payload_offset INTEGER NOT NULL, guid TEXT NOT NULL,
 PRIMARY KEY(ref_id,payload_offset));
CREATE TABLE mentions(id INTEGER PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES entities,
 payload_offset INTEGER NOT NULL, target_fqn TEXT NOT NULL,
 UNIQUE(entity_id,payload_offset));
CREATE TABLE facts(id INTEGER PRIMARY KEY, occurrence_id INTEGER NOT NULL REFERENCES occurrences,
 field TEXT NOT NULL, value_json TEXT NOT NULL, confidence TEXT NOT NULL,
 evidence TEXT NOT NULL, source_text_sha256 TEXT NOT NULL, UNIQUE(occurrence_id,field,value_json,evidence));
CREATE TABLE translations(id INTEGER PRIMARY KEY, occurrence_id INTEGER NOT NULL REFERENCES occurrences,
 source_text_sha256 TEXT NOT NULL, context_sha256 TEXT, target_text TEXT NOT NULL,
 status TEXT NOT NULL, origin TEXT NOT NULL,
 UNIQUE(occurrence_id,source_text_sha256,origin));
CREATE TABLE issues(id INTEGER PRIMARY KEY, stage TEXT NOT NULL, asset_id INTEGER REFERENCES assets,
 payload_offset INTEGER, message TEXT NOT NULL);
CREATE INDEX occurrence_lookup ON occurrences(asset_id,k1,k2,variant,flag);
CREATE INDEX occurrence_text ON occurrences(text_sha256);
CREATE INDEX ref_target ON string_refs(target_asset_id,k1,k2);
CREATE INDEX ref_by_occurrence ON ref_occurrences(occurrence_id);
CREATE INDEX entity_guid ON entities(guid);
CREATE INDEX entity_actor_identity ON entities(guid,namespace,fqn);
CREATE INDEX entity_fqn ON entities(fqn);
CREATE INDEX mention_target ON mentions(target_fqn);
CREATE VIRTUAL TABLE text_search USING fts5(text, content='texts', content_rowid='rowid', tokenize='unicode61');
