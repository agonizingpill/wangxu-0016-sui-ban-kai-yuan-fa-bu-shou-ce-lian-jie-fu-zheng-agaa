"""Train and validate retrieval parameters from maintainer anchor labels.

Labels for one retired link, and labels touching one guide path across every
branch revision and locale, form indivisible groups: a group is assigned to
either the training side or the held-out validation side, never split. When
the labels cannot be divided that way, training is deferred. A candidate
model is enabled only if it recovers at least as many suitable anchors as the
active model on the same held-out links and candidate passages, and only
while no label has been re-judged since its validation.
"""
from hashlib import sha256

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.guide_index import current_sections
from domain.passage_similarity import DEFAULT_PARAMS, match
from domain.release_register import get_release
from domain.retired_links import retired_targets

GRID = [
    {"ngram_min": 2, "ngram_max": 5, "sublinear_tf": True},
    {"ngram_min": 2, "ngram_max": 4, "sublinear_tf": True},
    {"ngram_min": 3, "ngram_max": 5, "sublinear_tf": True},
    {"ngram_min": 2, "ngram_max": 5, "sublinear_tf": False},
    {"ngram_min": 3, "ngram_max": 5, "sublinear_tf": False},
    {"ngram_min": 2, "ngram_max": 4, "sublinear_tf": False},
]


def load_labels(conn):
    return conn.execute(
        """
        SELECT l.link_code,l.section_id,l.verdict,d.path
        FROM anchor_labels l
        JOIN guide_sections s ON s.id=l.section_id
        JOIN guide_documents d ON d.id=s.document_id
        ORDER BY l.link_code,l.section_id
        """
    ).fetchall()


def labels_digest(rows):
    content = "\n".join(
        f"{row['link_code']}:{row['section_id']}:{row['verdict']}" for row in rows
    )
    return sha256(content.encode("utf-8")).hexdigest()


def current_digest(conn):
    return labels_digest(load_labels(conn))


def plan_split(labels):
    """Group labels by retired link and by guide path; defer if inseparable."""
    parent = {}

    def find(node):
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    for row in labels:
        link_node, path_node = ("link", row["link_code"]), ("path", row["path"])
        parent[find(link_node)] = find(path_node)
    groups = {}
    for row in labels:
        groups.setdefault(find(("link", row["link_code"])), []).append(row)
    components = list(groups.values())
    if len(components) < 2:
        return None
    suitable = [group for group in components
                if any(row["verdict"] == "suitable" for row in group)]
    if not suitable:
        return None
    heldout = min(suitable, key=lambda group: (len(group), sorted({row["link_code"] for row in group})))
    train = [row for group in components if group is not heldout for row in group]
    return train, heldout


def _by_link(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row["link_code"], []).append(row)
    return grouped


def evaluate(conn, grouped, params):
    """Count suitable and misrecommended anchors recovered in the shortlists."""
    correct = misplaced = 0
    for link_code, rows in sorted(grouped.items()):
        link = conn.execute(
            "SELECT * FROM retired_links WHERE code=%s", (link_code,)
        ).fetchone()
        release = get_release(conn, link["release_code"])
        retired = retired_targets(conn, release["code"], link["locale"])
        sections = [
            section
            for section in current_sections(conn, release["branch"], link["locale"])
            if (section["path"], section["fragment"]) not in retired
        ]
        suitable = {row["section_id"] for row in rows if row["verdict"] == "suitable"}
        wrong = {row["section_id"] for row in rows if row["verdict"] == "misrecommended"}
        for candidate in match(link["context"], sections, params=params):
            if candidate["section_id"] in suitable:
                correct += 1
            elif candidate["section_id"] in wrong:
                misplaced += 1
    return correct, misplaced


def train(conn, job_id):
    labels = load_labels(conn)
    digest = labels_digest(labels)
    plan = plan_split(labels)
    if plan is None:
        return {
            "state": "deferred", "label_digest": digest,
            "labeled_links": len({row["link_code"] for row in labels}),
            "detail": "Labels cannot be split without dividing a retired link or a guide path",
        }
    train_rows, heldout_rows = plan
    train_links, heldout_links = _by_link(train_rows), _by_link(heldout_rows)
    best = None
    for index, params in enumerate(GRID):
        correct, misplaced = evaluate(conn, train_links, params)
        score = (correct, -misplaced, -index)
        if best is None or score > best[0]:
            best = (score, params)
    params = best[1]
    _, baseline_params = active_model(conn)
    baseline_correct, _ = evaluate(conn, heldout_links, baseline_params)
    candidate_correct, _ = evaluate(conn, heldout_links, params)
    state = "validated" if candidate_correct >= baseline_correct else "rejected"
    model = conn.execute(
        """
        INSERT INTO retrieval_models(params,state,label_digest,training_job,trained_links,
                                     heldout_links,baseline_correct,candidate_correct)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """,
        (Jsonb(params), state, digest, job_id, len(train_links), len(heldout_links),
         baseline_correct, candidate_correct),
    ).fetchone()
    return {
        "state": state, "model_id": model["id"], "params": params, "label_digest": digest,
        "trained_links": len(train_links), "heldout_links": len(heldout_links),
        "baseline_correct": baseline_correct, "candidate_correct": candidate_correct,
    }


def active_model(conn):
    row = conn.execute(
        "SELECT id,params FROM retrieval_models WHERE state='active' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None, DEFAULT_PARAMS
    return row["id"], row["params"]


def list_models(conn):
    return conn.execute("SELECT * FROM retrieval_models ORDER BY id DESC LIMIT 50").fetchall()


def activate(conn, model_id):
    model = conn.execute(
        "SELECT * FROM retrieval_models WHERE id=%s FOR UPDATE", (model_id,)
    ).fetchone()
    if model is None:
        raise DomainError(404, "Retrieval model not found")
    if model["state"] != "validated":
        raise DomainError(409, "Only a validated model awaiting activation can be enabled")
    if model["label_digest"] != current_digest(conn):
        conn.execute("UPDATE retrieval_models SET state='stale' WHERE id=%s", (model_id,))
        raise DomainError(
            409, "Anchor labels were re-judged after validation; retrain and revalidate first"
        )
    conn.execute("UPDATE retrieval_models SET state='retired' WHERE state='active'")
    return conn.execute(
        "UPDATE retrieval_models SET state='active' WHERE id=%s RETURNING *", (model_id,)
    ).fetchone()
