"""Whole-litter suitability reviews.

Each mate is scored with the existing same-species model; a household is ranked
by the lower of the two completion probabilities, because the pair eats only
when both settle.
"""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain import history, homes, intake, litter, litter_eligibility, ranker


def evaluate(conn, litter_id):
    record = litter.find(conn, litter_id)
    animals = [intake.find(conn, row["animal"], lock=True) for row in record["members"]]
    if any(animal["status"] != "available" for animal in animals):
        raise DomainError(409, "Litter matching requires both mates to remain available")
    candidates, excluded = [], []
    for home in homes.roster(conn):
        reasons, per_animal = litter_eligibility.pair_incompatibilities(animals, home)
        if reasons:
            excluded.append({"home": home["code"], "reasons": reasons, "per_animal": per_animal})
        else:
            candidates.append(home)
    examples = history.training(conn, animals[0]["species"])
    # 同一棵历史决策树分别估两只，家庭按两只中的较低完成概率排位。
    model, depth = ranker.fit_model(examples)
    per_mate = {
        animal["code"]: ranker.probabilities(model, animal, candidates) for animal in animals
    }
    ranked = []
    for home in candidates:
        probs = {code: table[home["code"]] for code, table in per_mate.items()}
        ranked.append(
            {
                "home": home["code"],
                "completion_probability": min(probs.values()),
                "per_mate": probs,
            }
        )
    ranked.sort(key=lambda row: (-row["completion_probability"], row["home"]))
    return conn.execute(
        "INSERT INTO litter_match_reviews(litter,recommendations,training_rows,model_depth) "
        "VALUES (%s,%s,%s,%s) RETURNING id,litter,recommendations,training_rows,model_depth",
        (litter_id, Jsonb({"ranked": ranked, "excluded": excluded}), len(examples), depth),
    ).fetchone()


def find(conn, review_id):
    review = conn.execute("SELECT * FROM litter_match_reviews WHERE id=%s", (review_id,)).fetchone()
    if review is None:
        raise DomainError(404, "Litter matching review not found")
    return review


def require_recommendation(conn, review_id, litter_id, home):
    review = find(conn, review_id)
    if review["litter"] != litter_id:
        raise DomainError(409, "Review belongs to another litter")
    if not any(row["home"] == home for row in review["recommendations"]["ranked"]):
        raise DomainError(409, "Household is absent from this litter review")
