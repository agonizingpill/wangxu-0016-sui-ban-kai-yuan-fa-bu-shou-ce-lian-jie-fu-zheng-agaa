"""Integration tests for retrieval model training governance."""
import pytest
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain import model_training
from domain.anchor_labels import assign
from domain.contracts import LabelInput
from domain.model_training import activate, active_model, plan_split, train
from domain.passage_similarity import DEFAULT_PARAMS, match
from domain.ranking_jobs import rank


def label(link, section, verdict, path):
    return {"link_code": link, "section_id": section, "verdict": verdict, "path": path}


class TestPlanSplit:
    def test_same_guide_path_merges_links_and_defers(self):
        labels = [
            label("L1", 1, "suitable", "/guide/a.md"),
            label("L2", 2, "suitable", "/guide/a.md"),
        ]
        assert plan_split(labels) is None

    def test_same_link_spans_paths_but_stays_together(self):
        labels = [
            label("L1", 1, "suitable", "/guide/a.md"),
            label("L1", 2, "misrecommended", "/guide/b.md"),
            label("L2", 3, "suitable", "/guide/c.md"),
        ]
        plan = plan_split(labels)
        assert plan is not None
        train_rows, heldout_rows = plan
        sides = {}
        for side, rows in (("train", train_rows), ("heldout", heldout_rows)):
            for row in rows:
                sides.setdefault(row["link_code"], set()).add(side)
        assert sides["L1"] in ({"train"}, {"heldout"})
        assert len(train_rows) + len(heldout_rows) == 3

    def test_path_group_crosses_versions_and_locales(self):
        labels = [
            label("L1", 1, "suitable", "/guide/a.md"),   # 2.4 zh-CN
            label("L2", 2, "suitable", "/guide/a.md"),   # 3.0 en, same path
            label("L3", 3, "suitable", "/guide/b.md"),
        ]
        plan = plan_split(labels)
        assert plan is not None
        train_rows, heldout_rows = plan
        train_links = {row["link_code"] for row in train_rows}
        heldout_links = {row["link_code"] for row in heldout_rows}
        assert not (train_links & heldout_links)
        same_side = train_links if "L1" in train_links else heldout_links
        assert same_side == {"L1", "L2"}

    def test_without_suitable_label_defers(self):
        labels = [
            label("L1", 1, "misrecommended", "/guide/a.md"),
            label("L2", 2, "misrecommended", "/guide/b.md"),
        ]
        assert plan_split(labels) is None

    def test_empty_defers(self):
        assert plan_split([]) is None

    def test_split_is_deterministic(self):
        labels = [
            label("L1", 1, "suitable", "/guide/a.md"),
            label("L2", 2, "suitable", "/guide/b.md"),
        ]
        first = plan_split(labels)
        second = plan_split(list(reversed(labels)))
        assert {row["link_code"] for row in first[0]} == {row["link_code"] for row in second[0]}
        assert {row["link_code"] for row in first[1]} == {row["link_code"] for row in second[1]}


class TestMatchParams:
    SECTION = {
        "id": 7, "path": "/guide/ops/a.md", "fragment": "cursor", "heading": "指南",
        "passage": "甲游标乙丙丁戊己庚辛壬癸子丑", "source_revision": "aaaaaaa",
        "passage_sha256": "p", "document_sha256": "d", "checked_by": None,
    }

    def test_default_params_recover_two_character_context(self):
        candidates = match("游标", [self.SECTION])
        assert [candidate["section_id"] for candidate in candidates] == [7]

    def test_wider_ngrams_drop_short_context(self):
        candidates = match(
            "游标", [self.SECTION],
            params={"ngram_min": 3, "ngram_max": 5, "sublinear_tf": True},
        )
        assert candidates == []


class TestTrainingGovernance:
    def test_defers_without_labels(self, conn):
        result = train(conn, 1)
        assert result["state"] == "deferred"

    def test_validated_model_activates_and_serves_ranking(self, seeded):
        result = train(seeded, 1)
        assert result["state"] == "validated"
        assert result["trained_links"] == 1
        assert result["heldout_links"] == 1
        assert result["candidate_correct"] >= result["baseline_correct"]

        model_id, params = active_model(seeded)
        assert params == DEFAULT_PARAMS

        model = activate(seeded, result["model_id"])
        assert model["state"] == "active"
        states = {row["id"]: row["state"] for row in model_training.list_models(seeded)}
        assert states[1] == "retired"
        assert states[result["model_id"]] == "active"

        outcome = rank(seeded, "OLD-CURSOR")
        assert outcome["model_id"] == result["model_id"]
        assert outcome["candidates"]

    def test_active_model_serves_while_training_queued(self, seeded):
        job = enqueue(seeded, "train_retrieval_model", {})
        assert job["status"] == "queued"
        outcome = rank(seeded, "OLD-CURSOR")
        assert outcome["model_id"] == 1
        assert outcome["candidates"]

    def test_rejudgement_stales_validated_model(self, seeded):
        result = train(seeded, 1)
        assert result["state"] == "validated"
        section = seeded.execute(
            "SELECT s.id FROM guide_sections s JOIN guide_documents d ON d.id=s.document_id "
            "WHERE d.branch='river-2.4' AND d.path='/guide/ops/migration.md' "
            "AND s.fragment='checkpoint-resume'"
        ).fetchone()
        assign(seeded, "OLD-CURSOR",
               LabelInput(section_id=section["id"], verdict="misrecommended"), "admin")
        model = seeded.execute(
            "SELECT state FROM retrieval_models WHERE id=%s", (result["model_id"],)
        ).fetchone()
        assert model["state"] == "stale"
        with pytest.raises(DomainError) as excinfo:
            activate(seeded, result["model_id"])
        assert excinfo.value.status == 409

    def test_activation_rechecks_label_digest(self, seeded):
        result = train(seeded, 1)
        seeded.execute("DELETE FROM anchor_labels WHERE link_code='OLD-BUCKET'")
        with pytest.raises(DomainError) as excinfo:
            activate(seeded, result["model_id"])
        assert excinfo.value.status == 409
        model = seeded.execute(
            "SELECT state FROM retrieval_models WHERE id=%s", (result["model_id"],)
        ).fetchone()
        assert model["state"] == "stale"

    def test_retrain_after_rejudgement_can_activate(self, seeded):
        first = train(seeded, 1)
        assert first["state"] == "validated"
        section = seeded.execute(
            "SELECT s.id FROM guide_sections s JOIN guide_documents d ON d.id=s.document_id "
            "WHERE d.branch='river-2.4' AND d.path='/guide/ops/migration.md' "
            "AND s.fragment='checkpoint-resume'"
        ).fetchone()
        assign(seeded, "OLD-CURSOR",
               LabelInput(section_id=section["id"], verdict="misrecommended"), "admin")
        second = train(seeded, 2)
        assert second["state"] == "validated"
        assert activate(seeded, second["model_id"])["state"] == "active"

    def test_worse_candidate_is_rejected_and_old_model_kept(self, conn, monkeypatch):
        self._install_two_link_dataset(conn)
        monkeypatch.setattr(
            model_training, "GRID",
            [{"ngram_min": 3, "ngram_max": 5, "sublinear_tf": True}],
        )
        result = train(conn, 1)
        assert result["state"] == "rejected"
        assert result["candidate_correct"] < result["baseline_correct"]
        _, params = active_model(conn)
        assert params == DEFAULT_PARAMS
        with pytest.raises(DomainError) as excinfo:
            activate(conn, result["model_id"])
        assert excinfo.value.status == 409

    def test_validation_compares_against_active_not_default_params(self, conn, monkeypatch):
        self._install_two_link_dataset(conn, contexts=("标", "储"))
        conn.execute("UPDATE retrieval_models SET state='retired' WHERE state='active'")
        conn.execute(
            "INSERT INTO retrieval_models(params,state) VALUES (%s,'active')",
            (Jsonb({"ngram_min": 1, "ngram_max": 2, "sublinear_tf": True}),),
        )
        monkeypatch.setattr(
            model_training, "GRID",
            [{"ngram_min": 3, "ngram_max": 5, "sublinear_tf": True}],
        )
        result = train(conn, 1)
        assert result["state"] == "rejected"
        assert result["baseline_correct"] == 1
        assert result["candidate_correct"] == 0
        model_id, params = active_model(conn)
        assert params == {"ngram_min": 1, "ngram_max": 2, "sublinear_tf": True}

    @staticmethod
    def _install_two_link_dataset(conn, contexts=("游标", "存储")):
        conn.execute("INSERT INTO users(username,password,role) VALUES ('admin','x','admin')")
        conn.execute(
            "INSERT INTO handbook_branches(code,product,maintainer) VALUES ('b1','P','admin')"
        )
        conn.execute(
            "INSERT INTO handbook_releases(code,branch,version,created_by) "
            "VALUES ('r1','b1','1.0.0','admin')"
        )
        for code, fragment, context in (("l1", "a", contexts[0]), ("l2", "b", contexts[1])):
            conn.execute(
                "INSERT INTO retired_links(code,release_code,locale,old_path,old_fragment,"
                "context,recorded_by) VALUES (%s,'r1','zh-CN',%s,%s,%s,'admin')",
                (code, f"/guide/legacy/{code}.md", fragment, context),
            )
        for path, fragment, passage in (
            ("/guide/a.md", "s1", "甲游标乙丙丁戊己庚辛壬癸子丑"),
            ("/guide/b.md", "s2", "存储甲乙丙丁戊己庚辛壬癸子丑"),
        ):
            document = conn.execute(
                "INSERT INTO guide_documents(branch,locale,path,source_revision,markdown,"
                "document_sha256) VALUES ('b1','zh-CN',%s,'aaaaaaa','x',%s) RETURNING id",
                (path, path),
            ).fetchone()
            section = conn.execute(
                "INSERT INTO guide_sections(document_id,fragment,heading,passage,line_number,"
                "passage_sha256) VALUES (%s,%s,'h',%s,1,'p') RETURNING id",
                (document["id"], fragment, passage),
            ).fetchone()
            conn.execute(
                "INSERT INTO anchor_labels(link_code,section_id,verdict,labeled_by) "
                "VALUES (%s,%s,'suitable','admin')",
                ("l1" if fragment == "s1" else "l2", section["id"]),
            )
