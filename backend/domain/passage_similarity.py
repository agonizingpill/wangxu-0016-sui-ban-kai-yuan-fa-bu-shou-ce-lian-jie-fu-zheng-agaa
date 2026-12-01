"""Rank short, multilingual migration passages with character-level TF-IDF."""
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

DEFAULT_PARAMS = {"ngram_min": 2, "ngram_max": 5, "sublinear_tf": True}


def match(context, sections, *, limit=6, params=None):
    if not sections:
        return []
    tuned = {**DEFAULT_PARAMS, **(params or {})}
    documents = [section["heading"] + "\n" + section["passage"] for section in sections]
    indexer = TfidfVectorizer(
        analyzer="char_wb",
        ngram_range=(tuned["ngram_min"], tuned["ngram_max"]),
        sublinear_tf=tuned["sublinear_tf"],
    )
    index = indexer.fit_transform(documents)
    similarities = cosine_similarity(indexer.transform([context]), index)[0]
    candidates = []
    for section, similarity in zip(sections, similarities, strict=True):
        if similarity <= 0:
            continue
        candidates.append({
            "section_id": section["id"], "path": section["path"], "fragment": section["fragment"],
            "heading": section["heading"], "score": round(float(similarity), 7),
            "source_revision": section["source_revision"], "passage_sha256": section["passage_sha256"],
            "document_sha256": section["document_sha256"], "attested": bool(section["checked_by"]),
        })
    return sorted(candidates, key=lambda row: (-row["score"], row["path"], row["fragment"]))[:limit]
