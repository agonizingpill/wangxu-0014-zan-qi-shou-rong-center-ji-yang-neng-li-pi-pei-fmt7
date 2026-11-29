"""Hard constraints for a whole-litter placement: each mate keeps its own bar, plus two free slots."""
from core.errors import DomainError
from domain import eligibility


def pair_incompatibilities(animals, home):
    reasons = []
    if not home["active"]:
        reasons.append("home inactive")
    if any(animal["species"] != home["species"] for animal in animals):
        reasons.append("different species")
    if any(animal["weight_kg"] > home["max_weight_kg"] for animal in animals):
        reasons.append("weight capacity insufficient")
    if any(animal["quiet_days"] > home["quiet_days"] for animal in animals):
        reasons.append("quiet period too short")
    if any(animal["needs_isolation"] and not home["isolation_room"] for animal in animals):
        reasons.append("isolation room required")
    # 两只同行必须同时占两个空位。
    if home["occupied"] + 2 > home["capacity"]:
        reasons.append("capacity exhausted for two mates")
    per_animal = {
        animal["code"]: eligibility.incompatibilities(animal, home) for animal in animals
    }
    return reasons, per_animal


def require_pair_eligible(animals, home):
    reasons, _ = pair_incompatibilities(animals, home)
    if reasons:
        raise DomainError(409, ", ".join(reasons))
