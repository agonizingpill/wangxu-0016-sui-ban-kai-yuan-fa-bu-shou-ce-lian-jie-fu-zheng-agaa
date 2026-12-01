"""Record maintainer verdicts on candidate anchors for retrieval training."""
from core.errors import DomainError
from domain.branch_registry import find_branch, require_maintainer
from domain.guide_index import get_section
from domain.model_training import current_digest
from domain.release_register import get_release
from domain.retired_links import get_link


def assign(conn, link_code, body, actor):
    link = get_link(conn, link_code)
    release = get_release(conn, link["release_code"])
    branch = find_branch(conn, release["branch"], lock=True)
    require_maintainer(branch, actor)
    section = get_section(conn, body.section_id)
    if section["branch"] != release["branch"] or section["locale"] != link["locale"]:
        raise DomainError(409, "Labeled anchor must belong to the link's branch and locale")
    row = conn.execute(
        """
        INSERT INTO anchor_labels(link_code,section_id,verdict,labeled_by)
        VALUES (%s,%s,%s,%s)
        ON CONFLICT (link_code,section_id) DO UPDATE SET
            verdict=excluded.verdict,labeled_by=excluded.labeled_by,labeled_at=now()
        RETURNING *
        """,
        (link_code, body.section_id, body.verdict, actor),
    ).fetchone()
    digest = current_digest(conn)
    conn.execute(
        """
        UPDATE retrieval_models SET state='stale'
        WHERE state='validated' AND label_digest IS DISTINCT FROM %s
        """,
        (digest,),
    )
    return row


def list_for_link(conn, link_code):
    get_link(conn, link_code)
    return conn.execute(
        """
        SELECT l.*,d.path,s.fragment,s.heading
        FROM anchor_labels l
        JOIN guide_sections s ON s.id=l.section_id
        JOIN guide_documents d ON d.id=s.document_id
        WHERE l.link_code=%s ORDER BY l.section_id
        """,
        (link_code,),
    ).fetchall()
