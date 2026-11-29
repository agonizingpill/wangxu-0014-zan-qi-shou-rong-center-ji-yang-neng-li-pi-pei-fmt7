"""Reproducible shallow decision tree for ranking homes which meet hard requirements."""
from sklearn.tree import DecisionTreeClassifier

from core.errors import DomainError
from domain import history


def fit_model(sample):
    labels = [row["completed"] for row in sample]
    if len(sample) < 18 or min(sum(labels), len(labels) - sum(labels)) < 4:
        raise DomainError(409, "At least 18 same-species examples with both outcomes are required")
    model = DecisionTreeClassifier(max_depth=3, min_samples_leaf=4, random_state=29)
    model.fit([history.from_example(row) for row in sample], labels)
    if model.get_depth() == 0:
        raise DomainError(409, "History does not yield a reproducible split")
    return model, model.get_depth()


def probabilities(model, animal, candidates):
    if not candidates:
        return {}
    predicted = model.predict_proba([history.from_intake(animal, home) for home in candidates])
    positive = list(model.classes_).index(True)
    return {
        home["code"]: round(float(probs[positive]), 4)
        for home, probs in zip(candidates, predicted, strict=True)
    }


def rank(animal, candidates, sample):
    model, depth = fit_model(sample)
    probs = probabilities(model, animal, candidates)
    rows = [
        {"home": home["code"], "completion_probability": probs[home["code"]]}
        for home in candidates
    ]
    return sorted(rows, key=lambda row: (-row["completion_probability"], row["home"])), depth


def model_depth(sample):
    _, depth = fit_model(sample)
    return depth
