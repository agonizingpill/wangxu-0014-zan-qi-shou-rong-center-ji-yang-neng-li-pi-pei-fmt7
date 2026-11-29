"""End-to-end domain flows for whole-litter fostering against the in-memory fake."""
import threading

import pytest

from core.errors import DomainError
from domain import (
    custody,
    history,
    homes,
    intake,
    litter,
    litter_eligibility,
    litter_offers,
    litter_reviews,
    offers,
)
from tests.fake_db import FakeUniqueViolation


def seed_history(conn):
    # 复刻 seed.py 的 40 条猫样本，保证决策树可拟合。
    rows = []
    size = 6
    for index in range(40):
        weight = round(size * (.48 + (index % 8) * .07), 2)
        quiet_needed = 3 + (index % 5)
        quiet_offered = 4 + ((index * 7) % 12)
        isolation_needed = index % 3 == 0
        isolation_offered = index % 4 != 2
        completed = (
            quiet_offered - quiet_needed >= 2
            and weight / size < .91
            and (not isolation_needed or isolation_offered)
            and index not in {11, 27}
        )
        rows.append(history.Example(
            code=f"EX-CAT-{index:02}", species="cat", weight_kg=weight, weight_limit=size,
            quiet_needed=quiet_needed, quiet_offered=quiet_offered,
            isolation_required=isolation_needed, isolation_offered=isolation_offered,
            completed=completed,
        ))
    for row in rows:
        history.append(conn, row)


def admit_pair(conn, code_a="CAT-YU", code_b="CAT-YE"):
    for code, weight in ((code_a, 3.2), (code_b, 3.5)):
        intake.admit(conn, intake.Arrival(
            code=code, species="cat", weight_kg=weight, quiet_days=3,
            needs_isolation=False, arrived_on="2026-11-26",
        ))


def register_homes(conn):
    # JIN: 两个空位，两个门槛都过；TAN: 容量 2 但无隔离房；QIN: 容量 1，整窝不够位。
    homes.register(conn, homes.Household(
        code="HOME-JIN", species="cat", max_weight_kg=10, quiet_days=12,
        isolation_room=True, capacity=2))
    homes.register(conn, homes.Household(
        code="HOME-TAN", species="cat", max_weight_kg=6, quiet_days=6,
        isolation_room=False, capacity=2))
    homes.register(conn, homes.Household(
        code="HOME-QIN", species="cat", max_weight_kg=9, quiet_days=10,
        isolation_room=True, capacity=1))


def make_litter(conn):
    admit_pair(conn)
    return litter.register(conn, litter.LitterRequest(animals=("CAT-YU", "CAT-YE")))


# ---------- 窝次登记 -------------------------------------------------------

def test_register_litter_and_roster(conn):
    seed_history(conn)
    record = make_litter(conn)
    assert [m["animal"] for m in record["members"]] == ["CAT-YU", "CAT-YE"]
    assert litter.roster(conn) == [{
        "id": record["id"], "created_at": record["created_at"],
        "animals": ["CAT-YU", "CAT-YE"],
    }]


def test_litter_rejects_duplicate_and_missing_animal(conn):
    make_litter(conn)
    with pytest.raises(DomainError, match="already belongs to a litter"):
        litter.register(conn, litter.LitterRequest(animals=("CAT-YU", "CAT-YE")))
    intake.admit(conn, intake.Arrival(
        code="CAT-NO1", species="cat", weight_kg=3, quiet_days=3,
        needs_isolation=False, arrived_on="2026-11-26"))
    with pytest.raises(DomainError, match="Animal intake not found"):
        litter.register(conn, litter.LitterRequest(animals=("CAT-NO1", "CAT-NO2")))


def test_litter_requires_two_distinct_same_species_animals(conn):
    admit_pair(conn)
    with pytest.raises(DomainError, match="two distinct animals"):
        litter.register(conn, litter.LitterRequest(animals=("CAT-YU", "CAT-YU")))
    intake.admit(conn, intake.Arrival(
        code="DOG-GU", species="dog", weight_kg=17, quiet_days=8,
        needs_isolation=False, arrived_on="2026-11-25"))
    with pytest.raises(DomainError, match="same species"):
        litter.register(conn, litter.LitterRequest(animals=("CAT-YU", "DOG-GU")))


# ---------- 整窝硬约束 ------------------------------------------------------

def test_pair_eligibility_needs_two_free_slots(conn):
    make_litter(conn)
    register_homes(conn)
    animals = [intake.find(conn, code) for code in ("CAT-YU", "CAT-YE")]
    qin = homes.find(conn, "HOME-QIN")
    reasons, per_animal = litter_eligibility.pair_incompatibilities(animals, qin)
    assert "capacity exhausted for two mates" in reasons
    tan = homes.find(conn, "HOME-TAN")
    assert not litter_eligibility.pair_incompatibilities(animals, tan)[0]
    assert per_animal  # 每只的独立门槛判断也被保留
    jin = homes.find(conn, "HOME-JIN")
    assert litter_eligibility.pair_incompatibilities(animals, jin)[0] == []


def test_pair_eligibility_each_mate_keeps_own_bar(conn):
    # 一只超重即整窝出局，即使另一只满足。
    intake.admit(conn, intake.Arrival(
        code="CAT-BIG", species="cat", weight_kg=8.5, quiet_days=3,
        needs_isolation=False, arrived_on="2026-11-26"))
    intake.admit(conn, intake.Arrival(
        code="CAT-SML", species="cat", weight_kg=3, quiet_days=3,
        needs_isolation=False, arrived_on="2026-11-26"))
    litter.register(conn, litter.LitterRequest(animals=("CAT-BIG", "CAT-SML")))
    homes.register(conn, homes.Household(
        code="HOME-TAN", species="cat", max_weight_kg=6, quiet_days=6,
        isolation_room=False, capacity=2))
    animals = [intake.find(conn, "CAT-BIG"), intake.find(conn, "CAT-SML")]
    reasons, _ = litter_eligibility.pair_incompatibilities(animals, homes.find(conn, "HOME-TAN"))
    assert "weight capacity insufficient" in reasons


# ---------- 整窝评估：双模型取较低概率 --------------------------------------

def test_litter_review_ranks_by_lower_probability(conn):
    seed_history(conn)
    make_litter(conn)
    register_homes(conn)
    review = litter_reviews.evaluate(conn, 1)
    ranked = review["recommendations"]["ranked"]
    # QIN 容量 1 被整窝排除；候选只剩 JIN 与 TAN。
    excluded = {row["home"]: row["reasons"] for row in review["recommendations"]["excluded"]}
    assert "HOME-QIN" in excluded
    assert {row["home"] for row in ranked} == {"HOME-JIN", "HOME-TAN"}
    # 排位规则：按两只中的较低完成概率降序、家庭代码升序。
    expected_order = sorted(
        (row["home"] for row in ranked),
        key=lambda home: (-next(r for r in ranked if r["home"] == home)["completion_probability"],
                          home),
    )
    assert [row["home"] for row in ranked] == expected_order
    for row in ranked:
        assert row["completion_probability"] == min(row["per_mate"].values())
        assert set(row["per_mate"]) == {"CAT-YU", "CAT-YE"}
    # 与单只模型口径一致：手工用 ranker 复核 JIN。
    from domain import ranker
    examples = history.training(conn, "cat")
    model, _ = ranker.fit_model(examples)
    jin = homes.find(conn, "HOME-JIN")
    probs = {
        code: ranker.probabilities(model, intake.find(conn, code), [jin])["HOME-JIN"]
        for code in ("CAT-YU", "CAT-YE")
    }
    jin_row = next(row for row in ranked if row["home"] == "HOME-JIN")
    assert jin_row["per_mate"] == probs
    assert jin_row["completion_probability"] == min(probs.values())


# ---------- 整窝邀约与原子回执 ----------------------------------------------

def open_litter_offer(conn):
    record = make_litter(conn)
    register_homes(conn)
    review = litter_reviews.evaluate(conn, record["id"])
    return litter_offers.create(
        conn,
        litter_offers.LitterOfferRequest(litter=record["id"], home="HOME-JIN", review=review["id"]),
        "operator",
    )


def test_litter_offer_creates_two_placements_and_blocks_single_offer(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    placed = litter_offers.placements(conn, offer_row["id"])
    assert len(placed) == 2
    assert {row["animal"] for row in placed} == {"CAT-YU", "CAT-YE"}
    assert all(row["status"] == "offered" and row["review"] is None for row in placed)
    # 同一窝不能并行挂第二个整窝邀约。
    review = litter_reviews.find(conn, offer_row["review"])
    with pytest.raises(DomainError, match="already has an open offer"):
        litter_offers.create(conn, litter_offers.LitterOfferRequest(
            litter=offer_row["litter"], home="HOME-TAN", review=review["id"]), "operator")
    # 窝内成员不能再单独发起邀约。
    with pytest.raises(DomainError, match="must be offered with its mate"):
        offers.create(conn, offers.Offer(animal="CAT-YU", home="HOME-TAN", review=99), "operator")
    # 整窝派生的 placement 不能走单只回执。
    with pytest.raises(DomainError, match="litter offer"):
        offers.reply(conn, placed[0]["id"], offers.Reply(decision="accepted", witness="WIT-HOME"))


def test_litter_reply_accepts_both_or_neither(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    accepted = litter_offers.reply(
        conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    assert accepted["status"] == "accepted"
    for code in ("CAT-YU", "CAT-YE"):
        assert intake.find(conn, code)["status"] == "reserved"
    for row in litter_offers.placements(conn, offer_row["id"]):
        assert row["status"] == "accepted"
    assert homes.find(conn, "HOME-JIN")["occupied"] == 2
    # 重复回执被拒。
    with pytest.raises(DomainError, match="already answered"):
        litter_offers.reply(
            conn, offer_row["id"], litter_offers.LitterReply(decision="declined", witness="WIT-JIN"))


def test_litter_decline_frees_both_without_reservation(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    declined = litter_offers.reply(
        conn, offer_row["id"], litter_offers.LitterReply(decision="declined", witness="WIT-JIN"))
    assert declined["status"] == "declined"
    for code in ("CAT-YU", "CAT-YE"):
        assert intake.find(conn, code)["status"] == "available"
    assert all(row["status"] == "declined"
               for row in litter_offers.placements(conn, offer_row["id"]))


def test_litter_accept_fails_when_mate_reserved_elsewhere(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    # 模拟竞态：另一只在回执到达前已被预留（动物状态 + 活跃 placement）。
    intake.move(conn, "CAT-YE", "reserved")
    db_id = conn.state._next_id("placements")
    conn.state.tables["placements"][db_id] = dict(
        id=db_id, animal="CAT-YE", home="HOME-TAN", review=1, status="accepted",
        home_confirmation=None, offered_by="op", accepted_at=None,
        ended_at=None, litter_offer=None)
    with pytest.raises(DomainError, match="CAT-YE already reserved elsewhere"):
        litter_offers.reply(
            conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    # 整窝一只也不占：两只仍停在邀约态。
    assert all(row["status"] == "offered"
               for row in litter_offers.placements(conn, offer_row["id"]))
    assert intake.find(conn, "CAT-YU")["status"] == "available"


def test_litter_accept_fails_when_capacity_drops_below_two(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    # JIN 容量 2，先占一个名额，整窝需要 2 个空位，回执必须整体失败。
    jin = conn.state.tables["foster_homes"]["HOME-JIN"]
    jin["capacity"] = 1
    with pytest.raises(DomainError, match="capacity exhausted for two mates"):
        litter_offers.reply(
            conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    assert intake.find(conn, "CAT-YU")["status"] == "available"


def test_concurrent_replies_serialize_through_table_lock(db):
    # 模拟两条回执事务同时提交：假库的表级锁等价于 PG 行锁串行化，
    # 第二个回执必须看到第一个的结果并整体失败，一只也不占。
    conn = db.connect()
    seed_history(conn)
    offer_row = open_litter_offer(conn)

    outcomes = []

    def accept():
        try:
            litter_offers.reply(
                db.connect(), offer_row["id"],
                litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
            outcomes.append("ok")
        except DomainError:
            outcomes.append("failed")

    t1 = threading.Thread(target=accept)
    t2 = threading.Thread(target=accept)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sorted(outcomes) == ["failed", "ok"]
    accepted = [r for r in db.tables["placements"].values() if r["status"] == "accepted"]
    assert len(accepted) == 2
    assert all(r["home_confirmation"] == "WIT-JIN" for r in accepted)


def test_storage_blocks_second_active_offer_for_litter_mate(db):
    # 即使绕过领域层，部分唯一索引也保证同一只动物不能同时挂两个活跃邀约。
    conn = db.connect()
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    assert offer_row["status"] == "offered"
    with pytest.raises(FakeUniqueViolation):
        db._insert_placement(
            "INSERT INTO placements(animal,home,review,offered_by) VALUES ",
            ("CAT-YU", "HOME-TAN", 1, "operator"))


# ---------- 整窝交接：双笼封、幂等、单一凭证 -------------------------------

def test_litter_handoff_requires_two_distinct_seals_and_witnesses(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    litter_offers.reply(
        conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    with pytest.raises(DomainError, match="own crate seal"):
        litter_offers.hand_over(conn, offer_row["id"], litter_offers.LitterHandoff(
            crate_seals=("SEAL-1", "SEAL-1"), center_witness="WIT-CTR", home_witness="WIT-JIN"))
    with pytest.raises(DomainError, match="Two distinct witnesses"):
        litter_offers.hand_over(conn, offer_row["id"], litter_offers.LitterHandoff(
            crate_seals=("SEAL-1", "SEAL-2"), center_witness="WIT-JIN", home_witness="WIT-JIN"))
    with pytest.raises(DomainError, match="match the confirmation"):
        litter_offers.hand_over(conn, offer_row["id"], litter_offers.LitterHandoff(
            crate_seals=("SEAL-1", "SEAL-2"), center_witness="WIT-CTR", home_witness="WIT-OTHER"))


def test_litter_handoff_completes_both_and_voucher_is_stable_on_retry(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    litter_offers.reply(
        conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    transfer = litter_offers.LitterHandoff(
        crate_seals=("SEAL-YU", "SEAL-YE"), center_witness="WIT-CTR", home_witness="WIT-JIN")
    first = litter_offers.hand_over(conn, offer_row["id"], transfer)
    assert first["idempotent_replay"] is False
    assert first["handoff_code"] == f"LH-{offer_row['id']:06d}"
    assert first["crate_seals"] == ["SEAL-YU", "SEAL-YE"]
    for code in ("CAT-YU", "CAT-YE"):
        assert intake.find(conn, code)["status"] == "fostered"

    # 重试不重复开单：同一张凭证，笼封记录不增加。
    receipts_before = len(conn.state.tables["handoff_receipts"])
    retry = litter_offers.hand_over(conn, offer_row["id"], transfer)
    assert retry["idempotent_replay"] is True
    assert retry["handoff_code"] == first["handoff_code"]
    assert retry["crate_seals"] == first["crate_seals"]
    assert len(conn.state.tables["handoff_receipts"]) == receipts_before

    # 接口可按邀约和凭证代码两种方式查到同一张整窝交接凭证。
    by_offer = litter_offers.voucher(conn, offer_row["id"])
    by_code = litter_offers.voucher_by_code(conn, first["handoff_code"])
    assert by_offer == by_code == {
        "litter_offer": offer_row["id"],
        "handoff_code": first["handoff_code"],
        "center_witness": "WIT-CTR",
        "home_witness": "WIT-JIN",
        "handed_over_at": first["handed_over_at"],
        "crate_seals": ["SEAL-YU", "SEAL-YE"],
        "placements": first["placements"],
        "idempotent_replay": False,
    }

    # 单只交接/退还端点拒绝整窝 placement。
    placed = litter_offers.placements(conn, offer_row["id"])
    with pytest.raises(DomainError, match="litter offer"):
        custody.hand_over(conn, placed[0]["id"], custody.Handoff(
            crate_seal="SEAL-X", center_witness="WIT-CTR", home_witness="WIT-JIN"))
    with pytest.raises(DomainError, match="litter offer"):
        custody.receive_back(conn, placed[0]["id"],
                             custody.FosterReturn(condition_note="healthy and calm"), "admin")


def test_litter_handoff_rejects_duplicate_seal_across_single_receipt(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    litter_offers.reply(
        conn, offer_row["id"], litter_offers.LitterReply(decision="accepted", witness="WIT-JIN"))
    # 先占用一个笼封（模拟另一张交接凭证）。
    other_id = conn.state._next_id("placements")
    conn.state.tables["placements"][other_id] = dict(
        id=other_id, animal="CAT-MEI", home="HOME-TAN", review=1, status="accepted",
        home_confirmation="WIT-TAN", offered_by="op", accepted_at=None,
        ended_at=None, litter_offer=None)
    conn.state.tables["handoff_receipts"][other_id] = dict(
        placement=other_id, crate_seal="SEAL-YU", center_witness="C",
        home_witness="WIT-TAN", handed_over_at=None)
    with pytest.raises(DomainError, match="SEAL-YU already registered"):
        litter_offers.hand_over(conn, offer_row["id"], litter_offers.LitterHandoff(
            crate_seals=("SEAL-YU", "SEAL-YE"),
            center_witness="WIT-CTR", home_witness="WIT-JIN"))


def test_voucher_not_found_before_handoff(conn):
    seed_history(conn)
    offer_row = open_litter_offer(conn)
    with pytest.raises(DomainError, match="voucher not found"):
        litter_offers.voucher(conn, offer_row["id"])
    with pytest.raises(DomainError, match="voucher not found"):
        litter_offers.voucher_by_code(conn, "LH-999999")


# ---------- 回归：单只流程不受影响 ------------------------------------------

def test_single_animal_flow_still_works(conn):
    seed_history(conn)
    intake.admit(conn, intake.Arrival(
        code="CAT-TAO", species="cat", weight_kg=4.8, quiet_days=5,
        needs_isolation=True, arrived_on="2026-11-23"))
    register_homes(conn)
    from domain import reviews
    review = reviews.evaluate(conn, "CAT-TAO")
    row = offers.create(conn, offers.Offer(
        animal="CAT-TAO", home="HOME-JIN", review=review["id"]), "operator")
    offers.reply(conn, row["id"], offers.Reply(decision="accepted", witness="WIT-JIN"))
    receipt = custody.hand_over(conn, row["id"], custody.Handoff(
        crate_seal="SEAL-TAO", center_witness="WIT-CTR", home_witness="WIT-JIN"))
    assert receipt["status"] == "handed_over"
    assert intake.find(conn, "CAT-TAO")["status"] == "fostered"
