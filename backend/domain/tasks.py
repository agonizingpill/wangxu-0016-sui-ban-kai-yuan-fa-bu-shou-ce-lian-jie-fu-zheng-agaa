"""Dispatch durable offline handbook recommendation tasks."""
from core.errors import DomainError
from domain.model_training import train
from domain.ranking_jobs import rank


def run(conn, kind, payload):
    if kind == "rank_handbook_passages":
        return rank(conn, payload["link_code"])
    if kind == "train_retrieval_model":
        return train(conn, payload["job_id"])
    raise DomainError(422, "Unknown handbook release job")
