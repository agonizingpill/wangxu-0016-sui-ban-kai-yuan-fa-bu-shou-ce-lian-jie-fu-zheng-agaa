"""SQLite-backed fake of the psycopg connection used by domain functions.

The domain layer speaks a small, portable SQL subset. This harness translates
the psycopg placeholders and the few Postgres-only clauses onto an in-memory
SQLite database so the training governance flow can be exercised end to end
without a server.
"""
import json
import sqlite3
import threading
from contextlib import contextmanager

from psycopg.types.json import Jsonb

JSON_COLUMNS = {"params", "payload", "result", "contents"}
LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username text NOT NULL UNIQUE,
    password text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin','operator','viewer')),
    active integer NOT NULL DEFAULT 1
);
CREATE TABLE audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id text NOT NULL UNIQUE,
    actor text,
    method text NOT NULL,
    path text NOT NULL,
    status integer NOT NULL,
    happened_at text NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind text NOT NULL,
    payload text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','succeeded','failed')),
    result text,
    error text,
    created_at text NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at text
);
CREATE TABLE handbook_branches (
    code text PRIMARY KEY,
    product text NOT NULL,
    maintainer text NOT NULL REFERENCES users(username)
);
CREATE TABLE handbook_releases (
    code text PRIMARY KEY,
    branch text NOT NULL REFERENCES handbook_branches(code),
    version text NOT NULL,
    created_by text NOT NULL REFERENCES users(username),
    UNIQUE (branch,version)
);
CREATE TABLE retired_links (
    code text PRIMARY KEY,
    release_code text NOT NULL REFERENCES handbook_releases(code),
    locale text NOT NULL CHECK (locale IN ('zh-CN','en')),
    old_path text NOT NULL,
    old_fragment text NOT NULL,
    context text NOT NULL,
    recorded_by text NOT NULL REFERENCES users(username),
    UNIQUE (release_code,locale,old_path,old_fragment)
);
CREATE TABLE guide_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    branch text NOT NULL REFERENCES handbook_branches(code),
    locale text NOT NULL CHECK (locale IN ('zh-CN','en')),
    path text NOT NULL,
    source_revision text NOT NULL,
    markdown text NOT NULL,
    document_sha256 text NOT NULL,
    UNIQUE(branch,locale,path,source_revision)
);
CREATE TABLE guide_sections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id integer NOT NULL REFERENCES guide_documents(id),
    fragment text NOT NULL,
    heading text NOT NULL,
    passage text NOT NULL,
    line_number integer NOT NULL CHECK (line_number >= 1),
    passage_sha256 text NOT NULL,
    UNIQUE(document_id,fragment)
);
CREATE TABLE anchor_attestations (
    section_id integer PRIMARY KEY REFERENCES guide_sections(id),
    export_ref text NOT NULL,
    confirmed_line integer NOT NULL CHECK (confirmed_line >= 1),
    checked_by text NOT NULL REFERENCES users(username),
    checked_at text NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE link_substitutions (
    link_code text PRIMARY KEY REFERENCES retired_links(code),
    section_id integer NOT NULL REFERENCES guide_sections(id),
    ranking_job integer NOT NULL REFERENCES jobs(id),
    confirmed_by text NOT NULL REFERENCES users(username),
    rationale text NOT NULL,
    confirmed_at text NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE release_manifests (
    release_code text PRIMARY KEY REFERENCES handbook_releases(code),
    contents text NOT NULL,
    sha256 text NOT NULL,
    signed_by text NOT NULL REFERENCES users(username),
    published_at text NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE anchor_labels (
    link_code text NOT NULL REFERENCES retired_links(code),
    section_id integer NOT NULL REFERENCES guide_sections(id),
    verdict text NOT NULL CHECK (verdict IN ('suitable','misrecommended')),
    labeled_by text NOT NULL REFERENCES users(username),
    labeled_at text NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (link_code,section_id)
);
CREATE TABLE retrieval_models (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    params text NOT NULL,
    state text NOT NULL CHECK (state IN ('active','validated','rejected','stale','retired')),
    label_digest text,
    training_job integer REFERENCES jobs(id),
    trained_links integer NOT NULL DEFAULT 0,
    heldout_links integer NOT NULL DEFAULT 0,
    baseline_correct integer,
    candidate_correct integer,
    created_at text NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO retrieval_models(params,state)
VALUES ('{"ngram_min":2,"ngram_max":5,"sublinear_tf":true}', 'active');
"""


def translate(statement):
    statement = statement.replace(" FOR UPDATE SKIP LOCKED", "")
    statement = statement.replace(" FOR UPDATE", "")
    statement = statement.replace("now()", "CURRENT_TIMESTAMP")
    return statement.replace("%s", "?")


class FakeResult:
    def __init__(self, cursor):
        self.cursor = cursor

    @staticmethod
    def _convert(row):
        if row is None:
            return None
        record = dict(row)
        for column in JSON_COLUMNS.intersection(record):
            if isinstance(record[column], str):
                record[column] = json.loads(record[column])
        return record

    def fetchone(self):
        return self._convert(self.cursor.fetchone())

    def fetchall(self):
        return [self._convert(row) for row in self.cursor.fetchall()]


class FakeConn:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, params=()):
        converted = [
            json.dumps(param.obj, ensure_ascii=False) if isinstance(param, Jsonb) else param
            for param in params
        ]
        with LOCK:
            return FakeResult(self.connection.execute(translate(statement), converted))


def connect():
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    with LOCK:
        connection.executescript(SCHEMA)
    return connection


@contextmanager
def fake_transaction(connection):
    yield FakeConn(connection)
    connection.commit()
