"""Label candidate anchors and govern retrieval model training runs."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.jobs import enqueue
from domain import anchor_labels, model_training
from domain.contracts import LabelInput

router = APIRouter(tags=["检索模型训练"])


@router.post("/retirements/{link_code}/labels", status_code=201)
def assign_label(link_code: str, body: LabelInput, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return anchor_labels.assign(conn, link_code, body, actor["username"])


@router.get("/retirements/{link_code}/labels")
def list_labels(link_code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return {"labels": anchor_labels.list_for_link(conn, link_code)}


@router.post("/models/training", status_code=202)
def request_training(_actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return enqueue(conn, "train_retrieval_model", {})


@router.get("/models")
def list_models(_actor=Depends(allow())):
    with transaction() as conn:
        return {"models": model_training.list_models(conn)}


@router.post("/models/{model_id}/activation")
def activate_model(model_id: int, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return model_training.activate(conn, model_id)
