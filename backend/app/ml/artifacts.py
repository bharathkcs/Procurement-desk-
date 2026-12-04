"""Picklable model wrappers that keep the interface agents already use (predict / predict_proba / classes_)."""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression


class LightGBMTabular:
    """LightGBM classifier on a DataFrame with categorical columns fixed to the training categories."""

    kind = "lightgbm"

    def __init__(self, model, cat_cols: list[str], num_cols: list[str], categories: dict[str, list[str]]):
        self.model, self.cat_cols, self.num_cols, self.categories = model, cat_cols, num_cols, categories
        self.classes_ = getattr(model, "_classes", None)          # set after fit
        self.calibrator_ = None

    def fit(self, X, y):
        self.model.fit(self.frame(X), y)
        self.classes_ = self.model.classes_
        return self

    def frame(self, X) -> pd.DataFrame:
        X = pd.DataFrame(X)
        x = X[self.cat_cols + self.num_cols].copy()
        for c in self.cat_cols:
            x[c] = pd.Categorical(x[c].astype(str), categories=self.categories[c])
        for c in self.num_cols:
            x[c] = pd.to_numeric(x[c], errors="coerce").astype(float)
        return x

    def predict_proba(self, X) -> np.ndarray:
        return self.model.predict_proba(self.frame(X))

    def predict(self, X) -> np.ndarray:
        return self.model.predict(self.frame(X))


class RuleModel:
    """A rule-based 'model' registered so its gate is tracked like any other (e.g. price_anomaly robust z)."""

    kind = "rules"

    def __init__(self, params: dict):
        self.params = params


class SigmoidCalibrator:
    """Platt scaling on the logit of a probability (lives here so pickles never reference __main__)."""

    def __init__(self):
        self.lr = LogisticRegression()

    def fit(self, p, y):
        p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
        self.lr.fit(np.log(p / (1 - p)).reshape(-1, 1), y)
        return self

    def predict(self, p):
        p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
        return self.lr.predict_proba(np.log(p / (1 - p)).reshape(-1, 1))[:, 1]


class ConstantCalibrator:
    """Used when an evaluation set has a single outcome: maps every raw value to the observed accuracy."""

    def __init__(self, value: float):
        self.value = float(value)

    def predict(self, p):
        return np.full(len(np.atleast_1d(p)), self.value)
