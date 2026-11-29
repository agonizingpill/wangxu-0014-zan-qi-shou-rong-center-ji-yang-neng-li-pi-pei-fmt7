"""Litter desk: register litters, rank pair-capable homes, and confirm whole litters atomically."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.jobs import enqueue
from domain import litter, litter_offers, litter_reviews

router = APIRouter(prefix="/litters", tags=["Litter desk"])


@router.post("", status_code=201)
def register(body: litter.LitterRequest, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return litter.register(conn, body)


@router.get("")
def roster(_actor=Depends(allow())):
    with transaction() as conn:
        return litter.roster(conn)


@router.get("/{litter_id}")
def detail(litter_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return litter.find(conn, litter_id)


@router.post("/{litter_id}/matching-reviews", status_code=202)
def request_review(litter_id: int, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        litter.find(conn, litter_id)
        return enqueue(conn, "rank_litter_homes", {"litter": litter_id})


@router.get("/matching-reviews/{review_id}")
def review(review_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return litter_reviews.find(conn, review_id)


@router.post("/offers", status_code=201)
def offer(body: litter_offers.LitterOfferRequest, actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return litter_offers.create(conn, body, actor["username"])


@router.post("/offers/{offer_id}/reply")
def reply(offer_id: int, body: litter_offers.LitterReply, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return litter_offers.reply(conn, offer_id, body)


@router.post("/offers/{offer_id}/handoff", status_code=201)
def handoff(offer_id: int, body: litter_offers.LitterHandoff, _actor=Depends(allow("admin", "operator"))):
    with transaction() as conn:
        return litter_offers.hand_over(conn, offer_id, body)


@router.get("/offers/{offer_id}")
def timeline(offer_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return litter_offers.timeline(conn, offer_id)


@router.get("/offers/{offer_id}/voucher")
def voucher(offer_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return litter_offers.voucher(conn, offer_id)


@router.get("/handoff-vouchers/{code}")
def voucher_by_code(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return litter_offers.voucher_by_code(conn, code)
