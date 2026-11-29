"""Atomic whole-litter offers, confirmations and the single handoff voucher."""
from typing import Literal

from pydantic import BaseModel, Field

from core.errors import DomainError
from domain import homes, intake, litter, litter_eligibility, litter_reviews

ACTIVE_PLACEMENT_STATES = ("offered", "accepted", "handed_over")


class LitterOfferRequest(BaseModel):
    litter: int = Field(gt=0)
    home: str = Field(min_length=3, max_length=28)
    review: int = Field(gt=0)


class LitterReply(BaseModel):
    decision: Literal["accepted", "declined"]
    witness: str = Field(pattern=r"^[A-Z0-9-]{3,36}$")


class LitterHandoff(BaseModel):
    crate_seals: tuple[str, str] = Field(min_length=2, max_length=2)
    center_witness: str = Field(pattern=r"^[A-Z0-9-]{3,36}$")
    home_witness: str = Field(pattern=r"^[A-Z0-9-]{3,36}$")


def find(conn, offer_id, *, lock=False):
    sql = "SELECT * FROM litter_offers WHERE id=%s"
    row = conn.execute(sql + (" FOR UPDATE" if lock else ""), (offer_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Litter offer not found")
    return row


def placements(conn, offer_id, *, lock=False):
    sql = (
        "SELECT p.* FROM placements p JOIN litter_members m ON m.animal = p.animal "
        "WHERE p.litter_offer=%s ORDER BY m.ordinal"
    )
    rows = conn.execute(sql + (" FOR UPDATE" if lock else ""), (offer_id,)).fetchall()
    if len(rows) != 2:
        raise DomainError(409, "Litter offer must hold exactly two placements")
    return rows


def _mate_animals(conn, litter_id, *, lock=False):
    member_rows = litter.members(conn, litter_id)
    return [intake.find(conn, row["animal"], lock=lock) for row in member_rows]


def create(conn, request, coordinator):
    animals = _mate_animals(conn, request.litter)
    existing = conn.execute(
        "SELECT id FROM litter_offers WHERE litter=%s "
        "AND status IN ('offered','accepted','handed_over') LIMIT 1",
        (request.litter,),
    ).fetchone()
    if existing is not None:
        raise DomainError(409, "Litter already has an open offer")
    # 固定加锁顺序，避免与单只回执争用时死锁。
    for animal in sorted(animals, key=lambda row: row["code"]):
        if animal["status"] != "available":
            raise DomainError(409, f"Animal {animal['code']} already has a placement")
        active = conn.execute(
            "SELECT 1 FROM placements WHERE animal=%s AND status IN %s LIMIT 1",
            (animal["code"], ACTIVE_PLACEMENT_STATES),
        ).fetchone()
        if active is not None:
            raise DomainError(409, f"Animal {animal['code']} already has an open offer")
    home = homes.find(conn, request.home, lock=True)
    litter_eligibility.require_pair_eligible(animals, home)
    litter_reviews.require_recommendation(conn, request.review, request.litter, request.home)
    offer_row = conn.execute(
        "INSERT INTO litter_offers(litter,home,review,offered_by) VALUES (%s,%s,%s,%s) RETURNING *",
        (request.litter, request.home, request.review, coordinator),
    ).fetchone()
    for animal in animals:
        conn.execute(
            "INSERT INTO placements(animal,home,litter_offer,offered_by) VALUES (%s,%s,%s,%s)",
            (animal["code"], request.home, offer_row["id"], coordinator),
        )
    return offer_row


def reply(conn, offer_id, response):
    offer_row = find(conn, offer_id, lock=True)
    if offer_row["status"] != "offered":
        raise DomainError(409, "Litter offer already answered")
    rows = placements(conn, offer_id, lock=True)
    if response.decision == "declined":
        for row in rows:
            conn.execute(
                "UPDATE placements SET status='declined',home_confirmation=%s,ended_at=now() "
                "WHERE id=%s",
                (response.witness, row["id"]),
            )
        return conn.execute(
            "UPDATE litter_offers SET status='declined',home_confirmation=%s,ended_at=now() "
            "WHERE id=%s RETURNING *",
            (response.witness, offer_id),
        ).fetchone()

    # 接受：整窝和单只回执同时提交的竞态在此串行判定。
    animals = _mate_animals(conn, offer_row["litter"], lock=True)
    for animal in animals:
        if animal["status"] != "available":
            raise DomainError(409, f"Animal {animal['code']} already reserved elsewhere")
    home = homes.find(conn, offer_row["home"], lock=True)
    litter_eligibility.require_pair_eligible(animals, home)
    for animal in animals:
        intake.move(conn, animal["code"], "reserved")
    for row in rows:
        conn.execute(
            "UPDATE placements SET status='accepted',home_confirmation=%s,accepted_at=now() "
            "WHERE id=%s",
            (response.witness, row["id"]),
        )
    return conn.execute(
        "UPDATE litter_offers SET status='accepted',home_confirmation=%s,accepted_at=now() "
        "WHERE id=%s RETURNING *",
        (response.witness, offer_id),
    ).fetchone()


def _handoff_code(offer_id):
    return f"LH-{offer_id:06d}"


def hand_over(conn, offer_id, transfer):
    offer_row = find(conn, offer_id, lock=True)
    if offer_row["status"] not in ("accepted", "handed_over"):
        raise DomainError(409, "Accepted litter confirmation required")
    if transfer.home_witness != offer_row["home_confirmation"]:
        raise DomainError(409, "Household witness must match the confirmation")
    if transfer.home_witness == transfer.center_witness:
        raise DomainError(409, "Two distinct witnesses are required")
    seals = transfer.crate_seals
    if seals[0] == seals[1]:
        raise DomainError(422, "Each mate needs its own crate seal")

    existing = conn.execute(
        "SELECT * FROM litter_handoff_receipts WHERE litter_offer=%s", (offer_id,)
    ).fetchone()
    if existing is not None:
        # 重试不重复开单：同一张整窝交接凭证原样返回。
        return _voucher_view(conn, offer_id, existing, idempotent=True)

    rows = placements(conn, offer_id, lock=True)
    if any(row["status"] != "accepted" for row in rows):
        raise DomainError(409, "Both mate placements must be accepted")
    # 所有笼封（单只与整窝）都落在 handoff_receipts，唯一约束兜底；先给清晰报错。
    for seal in seals:
        clash = conn.execute(
            "SELECT 1 FROM handoff_receipts WHERE crate_seal=%s LIMIT 1", (seal,)
        ).fetchone()
        if clash is not None:
            raise DomainError(409, f"Crate seal {seal} already registered")
    member_rows = litter.members(conn, offer_row["litter"])
    for member, row, seal in zip(member_rows, rows, seals, strict=True):
        conn.execute(
            "INSERT INTO handoff_receipts(placement,crate_seal,center_witness,home_witness) "
            "VALUES (%s,%s,%s,%s)",
            (row["id"], seal, transfer.center_witness, transfer.home_witness),
        )
        conn.execute("UPDATE placements SET status='handed_over' WHERE id=%s", (row["id"],))
        intake.move(conn, member["animal"], "fostered")
    code = _handoff_code(offer_id)
    receipt = conn.execute(
        "INSERT INTO litter_handoff_receipts(litter_offer,handoff_code,center_witness,home_witness) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (offer_id, code, transfer.center_witness, transfer.home_witness),
    ).fetchone()
    conn.execute(
        "UPDATE litter_offers SET status='handed_over',handoff_code=%s,handed_over_at=now() "
        "WHERE id=%s",
        (code, offer_id),
    )
    return _voucher_view(conn, offer_id, receipt, idempotent=False)


def _voucher_view(conn, offer_id, receipt, *, idempotent):
    rows = placements(conn, offer_id)
    seals = [
        conn.execute(
            "SELECT crate_seal FROM handoff_receipts WHERE placement=%s", (row["id"],)
        ).fetchone()["crate_seal"]
        for row in rows
    ]
    return {
        "litter_offer": offer_id,
        "handoff_code": receipt["handoff_code"],
        "center_witness": receipt["center_witness"],
        "home_witness": receipt["home_witness"],
        "handed_over_at": receipt["handed_over_at"],
        "crate_seals": seals,
        "placements": [row["id"] for row in rows],
        "idempotent_replay": idempotent,
    }


def voucher(conn, offer_id):
    receipt = conn.execute(
        "SELECT * FROM litter_handoff_receipts WHERE litter_offer=%s", (offer_id,)
    ).fetchone()
    if receipt is None:
        raise DomainError(404, "Litter handoff voucher not found")
    return _voucher_view(conn, offer_id, receipt, idempotent=False)


def voucher_by_code(conn, code):
    receipt = conn.execute(
        "SELECT * FROM litter_handoff_receipts WHERE handoff_code=%s", (code,)
    ).fetchone()
    if receipt is None:
        raise DomainError(404, "Litter handoff voucher not found")
    return _voucher_view(conn, receipt["litter_offer"], receipt, idempotent=False)


def timeline(conn, offer_id):
    offer_row = find(conn, offer_id)
    rows = placements(conn, offer_id)
    detail = []
    for row in rows:
        handoff = conn.execute(
            "SELECT * FROM handoff_receipts WHERE placement=%s", (row["id"],)
        ).fetchone()
        detail.append({"placement": row["id"], "animal": row["animal"], "handoff": handoff})
    receipt = conn.execute(
        "SELECT * FROM litter_handoff_receipts WHERE litter_offer=%s", (offer_id,)
    ).fetchone()
    return {"offer": offer_row, "placements": detail, "voucher": receipt}
