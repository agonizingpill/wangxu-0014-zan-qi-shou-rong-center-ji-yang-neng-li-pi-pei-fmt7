"""In-memory stand-in for the PostgreSQL connection used by the domain layer.

The sandbox has no PostgreSQL server binary, so domain transactions are
exercised against a small table-backed fake that reproduces the constraints the
migrations declare (uniqueness, partial active-placement index, row locks).
"""
import threading
from datetime import datetime, timezone


class Jsonb:
    """Mimics psycopg's Jsonb wrapper while staying a plain dict on read-back."""

    def __init__(self, value):
        self.obj = value

    def __getitem__(self, key):
        return self.obj[key]

    def __iter__(self):
        return iter(self.obj)


class FakeUniqueViolation(Exception):
    pass


class Row(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - test harness
            raise AttributeError(name) from exc


def now():
    return datetime.now(timezone.utc)


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, state):
        self.state = state

    def execute(self, sql, params=None):
        return self.state.execute(sql, params or ())

    def transaction(self):
        return self.state


class FakeDB:
    def __init__(self):
        self.lock = threading.RLock()
        self.tables = {
            "animals": {},
            "foster_homes": {},
            "placement_examples": {},
            "match_reviews": {},
            "placements": {},
            "handoff_receipts": {},
            "foster_returns": {},
            "litters": {},
            "litter_members": {},
            "litter_match_reviews": {},
            "litter_offers": {},
            "litter_handoff_receipts": {},
            "jobs": {},
        }
        self.sequences = {name: 0 for name in self.tables}
        self.identity_cols = {
            "match_reviews": "id",
            "placements": "id",
            "litters": "id",
            "litter_match_reviews": "id",
            "litter_offers": "id",
            "jobs": "id",
        }

    def connect(self):
        return FakeConn(self)

    # --- helpers -------------------------------------------------------
    def _next_id(self, table):
        self.sequences[table] += 1
        return self.sequences[table]

    def _insert(self, table, key, row):
        store = self.tables[table]
        if key in store:
            raise FakeUniqueViolation(f"{table} key {key}")
        store[key] = row
        return Row(dict(row))

    def execute(self, sql, params):
        s = " ".join(sql.split())
        params = tuple(p.obj if type(p).__name__ == "Jsonb" else p for p in params)
        with self.lock:
            return self._dispatch(s, params)

    def _dispatch(self, s, p):
        if s.startswith("SELECT * FROM animals WHERE code="):
            return FakeResult([self._animals()[p[0]]] if p[0] in self._animals() else [])
        if s.startswith("SELECT litter FROM litter_members WHERE animal="):
            hit = [r for r in self.tables["litter_members"].values() if r["animal"] == p[0]]
            return FakeResult([Row(litter=hit[0]["litter"])] if hit else [])
        if s.startswith("SELECT animal, ordinal FROM litter_members WHERE litter="):
            rows = sorted(
                (Row(dict(r)) for r in self.tables["litter_members"].values() if r["litter"] == p[0]),
                key=lambda r: r["ordinal"],
            )
            return FakeResult(rows)
        if s.startswith("SELECT l.id, l.created_at, m.animal, m.ordinal FROM litters l"):
            joined = []
            for m in self.tables["litter_members"].values():
                litter_row = self.tables["litters"][m["litter"]]
                joined.append(Row(id=litter_row["id"], created_at=litter_row["created_at"],
                                  animal=m["animal"], ordinal=m["ordinal"]))
            return FakeResult(sorted(joined, key=lambda r: (r["id"], r["ordinal"])))
        if s.startswith("SELECT * FROM litters WHERE id="):
            row = self.tables["litters"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT h.*, count(p.id) AS occupied FROM foster_homes h"):
            return FakeResult(self._roster())
        if s.startswith("SELECT * FROM foster_homes WHERE code="):
            row = self.tables["foster_homes"].get(p[0])
            if row is None:
                return FakeResult([])
            out = dict(row)
            out["occupied"] = self._occupied(p[0])
            return FakeResult([Row(out)])
        if s.startswith("SELECT count(*) AS n FROM placements WHERE home="):
            return FakeResult([Row(n=self._occupied(p[0]))])
        if s.startswith("SELECT * FROM placement_examples WHERE species="):
            rows = [Row(dict(r)) for r in self.tables["placement_examples"].values()
                    if r["species"] == p[0]]
            return FakeResult(sorted(rows, key=lambda r: r["code"]))
        if s.startswith("SELECT 1 FROM placements WHERE animal=") and "LIMIT 1" in s:
            states = p[1]
            hit = any(r["animal"] == p[0] and r["status"] in states
                      for r in self.tables["placements"].values())
            return FakeResult([Row({"?column?": 1})] if hit else [])
        if s.startswith("SELECT * FROM placements WHERE id="):
            row = self.tables["placements"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT p.* FROM placements p JOIN litter_members m"):
            rows = [
                Row(dict(r)) for r in self.tables["placements"].values()
                if r["litter_offer"] == p[0]
            ]
            return FakeResult(sorted(rows, key=lambda r: r["id"]))
        if s.startswith("SELECT * FROM match_reviews WHERE id="):
            row = self.tables["match_reviews"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT * FROM litter_match_reviews WHERE id="):
            row = self.tables["litter_match_reviews"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT id FROM litter_offers WHERE litter="):
            states = ("offered", "accepted", "handed_over")
            hit = next((r["id"] for r in self.tables["litter_offers"].values()
                        if r["litter"] == p[0] and r["status"] in states), None)
            return FakeResult([Row(id=hit)] if hit is not None else [])
        if s.startswith("SELECT * FROM litter_offers WHERE id="):
            row = self.tables["litter_offers"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT * FROM handoff_receipts WHERE placement="):
            row = next((r for r in self.tables["handoff_receipts"].values()
                        if r["placement"] == p[0]), None)
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT crate_seal FROM handoff_receipts WHERE placement="):
            row = next((r for r in self.tables["handoff_receipts"].values()
                        if r["placement"] == p[0]), None)
            return FakeResult([Row(crate_seal=row["crate_seal"])] if row else [])
        if s.startswith("SELECT 1 FROM handoff_receipts WHERE crate_seal="):
            hit = any(r["crate_seal"] == p[0] for r in self.tables["handoff_receipts"].values())
            return FakeResult([Row({"?column?": 1})] if hit else [])
        if s.startswith("SELECT * FROM litter_handoff_receipts WHERE litter_offer="):
            row = self.tables["litter_handoff_receipts"].get(p[0])
            return FakeResult([Row(dict(row))] if row else [])
        if s.startswith("SELECT * FROM litter_handoff_receipts WHERE handoff_code="):
            row = next((r for r in self.tables["litter_handoff_receipts"].values()
                        if r["handoff_code"] == p[0]), None)
            return FakeResult([Row(dict(row))] if row else [])
        return self._writes(s, p)

    def _writes(self, s, p):
        if s.startswith("INSERT INTO animals("):
            code = p[0]
            row = Row(code=code, species=p[1], weight_kg=p[2], quiet_days=p[3],
                      needs_isolation=p[4], arrived_on=p[5], status="available")
            return FakeResult([self._insert("animals", code, row)])
        if s.startswith("INSERT INTO foster_homes("):
            row = Row(code=p[0], species=p[1], max_weight_kg=p[2], quiet_days=p[3],
                      isolation_room=p[4], capacity=p[5], active=True)
            return FakeResult([self._insert("foster_homes", p[0], row)])
        if s.startswith("INSERT INTO placement_examples("):
            row = Row(code=p[0], species=p[1], weight_kg=p[2], weight_limit=p[3],
                      quiet_needed=p[4], quiet_offered=p[5], isolation_required=p[6],
                      isolation_offered=p[7], completed=p[8])
            return FakeResult([self._insert("placement_examples", p[0], row)])
        if s.startswith("INSERT INTO litters DEFAULT VALUES"):
            new_id = self._next_id("litters")
            row = Row(id=new_id, created_at=now())
            self.tables["litters"][new_id] = row
            return FakeResult([Row(dict(row))])
        if s.startswith("INSERT INTO litter_members("):
            if any(r["animal"] == p[1] for r in self.tables["litter_members"].values()):
                raise FakeUniqueViolation("litter_members animal")
            key = (p[0], p[2])
            self.tables["litter_members"][key] = Row(litter=p[0], animal=p[1], ordinal=p[2])
            return FakeResult([])
        if s.startswith("INSERT INTO match_reviews("):
            new_id = self._next_id("match_reviews")
            row = Row(id=new_id, animal=p[0], recommendations=p[1],
                      training_rows=p[2], model_depth=p[3], created_at=now())
            self.tables["match_reviews"][new_id] = row
            return FakeResult([Row(id=new_id, animal=p[0], recommendations=p[1],
                                   training_rows=p[2], model_depth=p[3])])
        if s.startswith("INSERT INTO litter_match_reviews("):
            new_id = self._next_id("litter_match_reviews")
            row = Row(id=new_id, litter=p[0], recommendations=p[1],
                      training_rows=p[2], model_depth=p[3], created_at=now())
            self.tables["litter_match_reviews"][new_id] = row
            return FakeResult([Row(id=new_id, litter=p[0], recommendations=p[1],
                                   training_rows=p[2], model_depth=p[3])])
        if s.startswith("INSERT INTO litter_offers("):
            new_id = self._next_id("litter_offers")
            row = Row(id=new_id, litter=p[0], home=p[1], review=p[2], status="offered",
                      home_confirmation=None, offered_by=p[3], accepted_at=None,
                      ended_at=None, handoff_code=None, handed_over_at=None)
            self.tables["litter_offers"][new_id] = row
            return FakeResult([Row(dict(row))])
        if s.startswith("INSERT INTO placements("):
            self._insert_placement(s, p)
            return FakeResult([Row(dict(self.tables["placements"][self.sequences["placements"]]))])
        if s.startswith("INSERT INTO handoff_receipts("):
            if any(r["crate_seal"] == p[1] for r in self.tables["handoff_receipts"].values()):
                raise FakeUniqueViolation("crate_seal")
            placement = p[0]
            self.tables["handoff_receipts"][placement] = Row(
                placement=placement, crate_seal=p[1], center_witness=p[2],
                home_witness=p[3], handed_over_at=now(),
            )
            return FakeResult([Row(dict(self.tables["handoff_receipts"][placement]))])
        if s.startswith("INSERT INTO litter_handoff_receipts("):
            if p[1] in {r["handoff_code"] for r in self.tables["litter_handoff_receipts"].values()}:
                raise FakeUniqueViolation("handoff_code")
            row = Row(litter_offer=p[0], handoff_code=p[1], center_witness=p[2],
                      home_witness=p[3], handed_over_at=now())
            self.tables["litter_handoff_receipts"][p[0]] = row
            return FakeResult([Row(dict(row))])
        if s.startswith("INSERT INTO foster_returns("):
            self.tables["foster_returns"][p[0]] = Row(
                placement=p[0], condition_note=p[1], received_by=p[2], returned_at=now())
            return FakeResult([Row(dict(self.tables["foster_returns"][p[0]]))])
        if s.startswith("UPDATE animals SET status="):
            self._animals()[p[1]]["status"] = p[0]
            return FakeResult([])
        if s.startswith("UPDATE placements SET status='declined'"):
            row = self.tables["placements"][p[1]]
            row.update(status="declined", home_confirmation=p[0], ended_at=now())
            return FakeResult([Row(dict(row))])
        if s.startswith("UPDATE placements SET status='accepted'"):
            row = self.tables["placements"][p[1]]
            row.update(status="accepted", home_confirmation=p[0], accepted_at=now())
            return FakeResult([Row(dict(row))])
        if s.startswith("UPDATE placements SET status='handed_over' WHERE id="):
            self.tables["placements"][p[0]]["status"] = "handed_over"
            return FakeResult([])
        if s.startswith("UPDATE placements SET status='returned'"):
            row = self.tables["placements"][p[0]]
            row.update(status="returned", ended_at=now())
            return FakeResult([Row(dict(row))])
        if s.startswith("UPDATE litter_offers SET status='declined'"):
            row = self.tables["litter_offers"][p[1]]
            row.update(status="declined", home_confirmation=p[0], ended_at=now())
            return FakeResult([Row(dict(row))])
        if s.startswith("UPDATE litter_offers SET status='accepted'"):
            row = self.tables["litter_offers"][p[1]]
            row.update(status="accepted", home_confirmation=p[0], accepted_at=now())
            return FakeResult([Row(dict(row))])
        if s.startswith("UPDATE litter_offers SET status='handed_over'"):
            row = self.tables["litter_offers"][p[1]]
            row.update(status="handed_over", handoff_code=p[0], handed_over_at=now())
            return FakeResult([])
        raise AssertionError(f"unhandled SQL: {s}")

    # --- modelled constraints -----------------------------------------
    def _animals(self):
        return self.tables["animals"]

    def _occupied(self, home):
        return sum(1 for r in self.tables["placements"].values()
                   if r["home"] == home and r["status"] in ("accepted", "handed_over"))

    def _roster(self):
        out = []
        for row in self.tables["foster_homes"].values():
            data = dict(row)
            data["occupied"] = self._occupied(row["code"])
            out.append(Row(data))
        return sorted(out, key=lambda r: r["code"])

    def _insert_placement(self, s, p):
        # 单只: (animal,home,review,offered_by)；整窝: (animal,home,litter_offer,offered_by)
        if "litter_offer" in s:
            animal, home, litter_offer, offered_by = p
            review = None
        else:
            animal, home, review, offered_by = p
            litter_offer = None
        active_states = ("offered", "accepted", "handed_over")
        if any(r["animal"] == animal and r["status"] in active_states
               for r in self.tables["placements"].values()):
            raise FakeUniqueViolation("one_active_foster_placement")
        new_id = self._next_id("placements")
        self.tables["placements"][new_id] = Row(
            id=new_id, animal=animal, home=home, review=review, status="offered",
            home_confirmation=None, offered_by=offered_by, accepted_at=None,
            ended_at=None, litter_offer=litter_offer,
        )
