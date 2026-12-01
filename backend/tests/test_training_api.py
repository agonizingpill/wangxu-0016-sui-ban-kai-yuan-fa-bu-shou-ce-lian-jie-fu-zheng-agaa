"""HTTP-level tests for the training governance endpoints."""
from psycopg.types.json import Jsonb

from core.passwords import encode_password
from domain.tasks import run


def login(http, username, password):
    response = http.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def work_off(conn, job_id):
    job = conn.execute("SELECT kind,payload FROM jobs WHERE id=%s", (job_id,)).fetchone()
    result = run(conn, job["kind"], {**job["payload"], "job_id": job_id})
    conn.execute(
        "UPDATE jobs SET status='succeeded', result=%s, completed_at=now() WHERE id=%s",
        (Jsonb(result), job_id),
    )
    return result


def test_full_governance_cycle(api):
    admin = login(api.http, "admin", "admin-wangxu-demo")

    labels = api.http.get("/retirements/OLD-CURSOR/labels", headers=admin)
    assert labels.status_code == 200
    assert {row["verdict"] for row in labels.json()["labels"]} == {"suitable", "misrecommended"}

    queued = api.http.post("/models/training", headers=admin)
    assert queued.status_code == 202
    result = work_off(api.conn, queued.json()["id"])
    assert result["state"] == "validated"

    job = api.http.get(f"/jobs/{queued.json()['id']}", headers=admin)
    assert job.status_code == 200
    assert job.json()["result"]["state"] == "validated"

    models = api.http.get("/models", headers=admin).json()["models"]
    validated = [model for model in models if model["state"] == "validated"]
    assert len(validated) == 1

    first_label = labels.json()["labels"][0]
    flip = "misrecommended" if first_label["verdict"] == "suitable" else "suitable"
    rejudged = api.http.post(
        "/retirements/OLD-CURSOR/labels",
        json={"section_id": first_label["section_id"], "verdict": flip},
        headers=admin,
    )
    assert rejudged.status_code == 201

    blocked = api.http.post(f"/models/{validated[0]['id']}/activation", headers=admin)
    assert blocked.status_code == 409

    queued = api.http.post("/models/training", headers=admin)
    result = work_off(api.conn, queued.json()["id"])
    assert result["state"] == "validated"
    activated = api.http.post(f"/models/{result['model_id']}/activation", headers=admin)
    assert activated.status_code == 200
    assert activated.json()["state"] == "active"

    ranking = api.http.post("/retirements/OLD-CURSOR/ranking", headers=admin)
    assert ranking.status_code == 202
    outcome = work_off(api.conn, ranking.json()["id"])
    assert outcome["model_id"] == result["model_id"]
    assert outcome["candidates"]


def test_label_and_training_permissions(api):
    viewer = login(api.http, "viewer", "viewer-wangxu-demo")
    operator = login(api.http, "operator", "operator-wangxu-demo")

    denied = api.http.post(
        "/retirements/OLD-CURSOR/labels",
        json={"section_id": 1, "verdict": "suitable"}, headers=viewer,
    )
    assert denied.status_code == 403
    denied = api.http.post(
        "/retirements/OLD-CURSOR/labels",
        json={"section_id": 1, "verdict": "suitable"}, headers=operator,
    )
    assert denied.status_code == 403
    denied = api.http.post("/models/training", headers=viewer)
    assert denied.status_code == 403

    api.conn.execute(
        "INSERT INTO users(username,password,role) VALUES (%s,%s,'admin')",
        ("admin2", encode_password("admin2-wangxu-demo")),
    )
    other = login(api.http, "admin2", "admin2-wangxu-demo")
    denied = api.http.post(
        "/retirements/OLD-CURSOR/labels",
        json={"section_id": 1, "verdict": "suitable"}, headers=other,
    )
    assert denied.status_code == 403


def test_label_rejects_foreign_branch_section(api):
    admin = login(api.http, "admin", "admin-wangxu-demo")
    section = api.conn.execute(
        "SELECT s.id FROM guide_sections s JOIN guide_documents d ON d.id=s.document_id "
        "WHERE d.branch='river-3.0' LIMIT 1"
    ).fetchone()
    response = api.http.post(
        "/retirements/OLD-CURSOR/labels",
        json={"section_id": section["id"], "verdict": "suitable"}, headers=admin,
    )
    assert response.status_code == 409
