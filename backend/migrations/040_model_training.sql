CREATE TABLE anchor_labels (
    link_code text NOT NULL REFERENCES retired_links(code),
    section_id bigint NOT NULL REFERENCES guide_sections(id),
    verdict text NOT NULL CHECK (verdict IN ('suitable','misrecommended')),
    labeled_by text NOT NULL REFERENCES users(username),
    labeled_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (link_code,section_id)
);

CREATE TABLE retrieval_models (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    params jsonb NOT NULL,
    state text NOT NULL CHECK (state IN ('active','validated','rejected','stale','retired')),
    label_digest text,
    training_job bigint REFERENCES jobs(id),
    trained_links integer NOT NULL DEFAULT 0,
    heldout_links integer NOT NULL DEFAULT 0,
    baseline_correct integer,
    candidate_correct integer,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX retrieval_models_active ON retrieval_models(id) WHERE state = 'active';

INSERT INTO retrieval_models(params,state)
VALUES ('{"ngram_min":2,"ngram_max":5,"sublinear_tf":true}', 'active');
