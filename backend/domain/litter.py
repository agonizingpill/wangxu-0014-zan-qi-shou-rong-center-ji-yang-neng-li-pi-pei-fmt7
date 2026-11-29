"""Litter records: same-nest kittens must be fostered together."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain import intake

ACTIVE_PLACEMENT_STATES = ("offered", "accepted", "handed_over")


class LitterRequest(BaseModel):
    animals: tuple[str, str] = Field(min_length=2, max_length=2)


def members(conn, litter_id):
    rows = conn.execute(
        "SELECT animal, ordinal FROM litter_members WHERE litter=%s ORDER BY ordinal",
        (litter_id,),
    ).fetchall()
    if not rows:
        raise DomainError(404, "Litter not found")
    return rows


def find(conn, litter_id):
    row = conn.execute("SELECT * FROM litters WHERE id=%s", (litter_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Litter not found")
    return dict(row, members=members(conn, litter_id))


def animal_litter(conn, animal):
    return conn.execute(
        "SELECT litter FROM litter_members WHERE animal=%s", (animal,)
    ).fetchone()


def _ensure_free(conn, code):
    animal = intake.find(conn, code, lock=True)
    if animal["status"] != "available":
        raise DomainError(409, f"Animal {code} already has a placement")
    active = conn.execute(
        "SELECT 1 FROM placements WHERE animal=%s AND status IN %s LIMIT 1",
        (code, ACTIVE_PLACEMENT_STATES),
    ).fetchone()
    if active is not None:
        raise DomainError(409, f"Animal {code} already has an open offer")
    if animal_litter(conn, code) is not None:
        raise DomainError(409, f"Animal {code} already belongs to a litter")
    return animal


def register(conn, request):
    first, second = request.animals
    if first == second:
        raise DomainError(422, "A litter needs two distinct animals")
    # 固定加锁顺序，避免并发登记时相互等待。
    codes = sorted((first, second))
    animals = {code: _ensure_free(conn, code) for code in codes}
    if animals[first]["species"] != animals[second]["species"]:
        raise DomainError(422, "Litter mates must share the same species")
    litter = conn.execute("INSERT INTO litters DEFAULT VALUES RETURNING *").fetchone()
    for ordinal, code in enumerate((first, second), start=1):
        conn.execute(
            "INSERT INTO litter_members(litter,animal,ordinal) VALUES (%s,%s,%s)",
            (litter["id"], code, ordinal),
        )
    return find(conn, litter["id"])


def roster(conn):
    rows = conn.execute(
        "SELECT l.id, l.created_at, m.animal, m.ordinal FROM litters l "
        "JOIN litter_members m ON m.litter = l.id ORDER BY l.id, m.ordinal"
    ).fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["id"], {"id": row["id"], "created_at": row["created_at"], "animals": []})
        grouped[row["id"]]["animals"].append(row["animal"])
    return [grouped[key] for key in sorted(grouped)]
