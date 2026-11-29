"""Worker entry point for reproducible foster suitability reviews."""
from core.errors import DomainError
from domain import litter_reviews, reviews


def run(conn, kind, payload):
    if kind == "rank_homes":
        return reviews.evaluate(conn, payload["animal"])
    if kind == "rank_litter_homes":
        return litter_reviews.evaluate(conn, payload["litter"])
    raise DomainError(422, "Unknown foster matching job")
