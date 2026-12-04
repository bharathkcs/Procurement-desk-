"""A5 Lead Time (spec section 9, A5). Method: ml -> benchmark_prior -> quote_only.
Never a single date: always P10/P50/P90 with the method shown (TT-15)."""
from __future__ import annotations

import time
from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.agents.base import BaseAgent, Envelope, RunMeta, SourceBook, band
from app.config import REPO_ROOT, load_yaml
from app.ml.train import LT_CAT, LT_NUM, load_model

# features whose value is a property of the order (not the quote itself) and can be explained in plain words
_EXPLAINABLE = ["vendor_on_time_rate", "market_tightness_index", "tariff_exposure", "expedite_requested", "customization",
                "manufacturer_region", "category", "rating_class", "order_quarter", "quantity"]

_FEATURE_TEXT = {
    "vendor_on_time_rate": "Vendor's past on-time delivery rate",
    "market_tightness_index": "Market tightness for this category",
    "manufacturer_region": "Manufacturer region",
    "customization": "Degree of customisation",
    "category": "Equipment category",
    "rating_class": "Rating class",
    "tariff_exposure": "Tariff exposure",
    "expedite_requested": "Expedite requested",
    "order_quarter": "Order quarter",
    "quantity": "Quantity",
    "vendor_quoted_weeks": "Vendor's quoted weeks",
}


def benchmarks() -> pd.DataFrame:
    return pd.read_csv(REPO_ROOT / "datasets/lead_time/public_benchmarks.csv")


def benchmark_for(category: str, rating: str | None) -> dict | None:
    b = benchmarks()
    b = b[(b.category.str.lower() == category.lower()) & b.low_weeks.notna() & b.high_weeks.notna()]
    if rating is not None and (b.rating.str.lower() == rating.lower()).any():
        b = b[b.rating.str.lower() == rating.lower()]
    return None if b.empty else b.iloc[0].to_dict()


def quarter(d: date) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


class LeadTimeAgent(BaseAgent):
    code, name, version = "A5", "lead_time", "1.0.0"

    def run(self, item_code: str, category: str, rating_class: str | None = None, vendor_quote_weeks: float | None = None,
            manufacturer_region: str | None = None, order_date: date | None = None, release_date: date | None = None,
            release_basis: str = "actual", features: dict | None = None, today: date | None = None,
            est_resubmittal_days: int = 0) -> Envelope:
        t0 = time.perf_counter()
        cfg = load_yaml("risk.yaml")
        book = SourceBook()
        warnings: list[str] = []
        today = today or date.today()
        order_date = order_date or today
        model, card = load_model("lead_time")
        drivers: list[dict] = []
        n_comp = 0
        if vendor_quote_weeks is None:
            return self._out(item_code, "insufficient_data", None, None, None, [], warnings + ["Vendor quote missing."], book, t0, 0.0,
                             "Vendor quote is missing; ask the vendor for a quoted lead time.", None, release_date, release_basis)

        n_comp = int(card["category_counts"].get(category, 0)) if card else 0
        method = None
        if model is not None and n_comp >= 30 and manufacturer_region:
            d = cfg["lead_time_defaults"]
            feats = {"category": category, "rating_class": rating_class or "", "manufacturer_region": manufacturer_region,
                     "customization": d["customization"], "order_quarter": quarter(order_date), "quantity": d["quantity"],
                     "market_tightness_index": d["market_tightness_index"], "tariff_exposure": d["tariff_exposure"],
                     "expedite_requested": d["expedite_requested"], "vendor_on_time_rate": d["vendor_on_time_rate"],
                     "vendor_quoted_weeks": vendor_quote_weeks, **(features or {})}
            defaulted = [k for k in ("market_tightness_index", "vendor_on_time_rate", "customization") if k not in (features or {})]
            if defaulted:
                warnings.append(f"Default values used for: {', '.join(defaulted)} (set them on the item to sharpen the range).")
            X = pd.DataFrame([feats])[LT_CAT + LT_NUM]
            qp = model.predict_quantiles(X)
            q = {k: float(v[0]) for k, v in qp.items()}
            qhat = model.qhat
            weeks = {"p10": vendor_quote_weeks * np.exp(q[0.1] - qhat), "p50": vendor_quote_weeks * np.exp(q[0.5]),
                     "p90": vendor_quote_weeks * np.exp(q[0.9] + qhat)}
            method = "ml"
            drivers = self._drivers(model, X, feats, weeks["p50"], vendor_quote_weeks, q[0.5])
            sid = book.add({"type": "model", "description": f"lead_time@{card['version']} model card", "metrics": card["metrics"]})
            for dr in drivers:
                dr["source_ids"] = [sid]
            optimism = weeks["p50"] / vendor_quote_weeks - 1
            drivers.insert(0, {"feature": "quote_bias", "delta_weeks": round(weeks["p50"] - vendor_quote_weeks, 1), "source_ids": [sid],
                               "text": f"Comparable orders arrived {abs(optimism) * 100:.0f}% {'later' if optimism > 0 else 'earlier'} than quoted"})
        bm = benchmark_for(category, rating_class)
        if method is None and bm is not None:
            method = "benchmark_prior"
            p50 = max(vendor_quote_weeks * cfg["quote_optimism"], bm["low_weeks"])
            weeks = {"p10": bm["low_weeks"], "p50": p50, "p90": max(bm["high_weeks"], p50)}
        if method is None:
            method = "quote_only"
            qo = cfg["quote_only"]
            weeks = {k: vendor_quote_weeks * qo[k] for k in ("p10", "p50", "p90")}
        if bm is not None:
            sid = book.add({"type": "benchmark", "description": f"{bm['benchmark_id']}: {bm['category']} {bm['rating']} "
                            f"{bm['low_weeks']:g}-{bm['high_weeks']:g} weeks ({bm['period']}, {bm['source_org']})", "url": bm["source_url"]})
            drivers.append({"feature": "market", "text": f"Market for {rating_class or ''} {category} reported at "
                            f"{bm['low_weeks']:g}-{bm['high_weeks']:g} weeks ({bm['period']})", "source_ids": [sid]})
        weeks = {k: round(float(v), 1) for k, v in weeks.items()}

        if release_date is None:
            release_date = today + timedelta(days=est_resubmittal_days)
            release_basis = "projected (resubmittal pending)" if est_resubmittal_days else "projected (today)"
        dates = {k: (release_date + timedelta(days=round(w * 7))).isoformat() for k, w in weeks.items()}
        if method == "ml" and weeks["p90"] / weeks["p50"] <= 1.35 and n_comp >= 30:
            conf = 0.85
        elif method in ("ml", "benchmark_prior"):
            conf = 0.7
        else:
            conf = 0.5
        result = {"item_code": item_code, "method": method, "model_version": f"lead_time@{card['version']}" if method == "ml" else None,
                  "weeks": weeks, "dates": dates, "vendor_quote_weeks": vendor_quote_weeks, "release_date": release_date.isoformat(),
                  "release_date_basis": release_basis, "drivers": drivers, "n_comparables": n_comp,
                  "note": "A range, not a promise: plan to P50, protect against P90."}
        summ = f"{item_code}: {weeks['p10']:.0f}-{weeks['p90']:.0f} weeks (most likely {weeks['p50']:.0f}) after release, method {method}."
        return self._out(item_code, "ok" if method != "quote_only" else "needs_human", result, summ, conf, [], warnings, book, t0, conf,
                         None if method != "quote_only" else "Only the vendor quote is available; rough estimate.", card, release_date, release_basis)

    @staticmethod
    def _drivers(model, X, feats: dict, p50_weeks: float, quote: float, r50: float) -> list[dict]:
        """Spec A5 step 5: SHAP values (LightGBM pred_contrib) on the P50 model; the top 3 become plain sentences with
        their effect in weeks. A model without SHAP values falls back to one-feature-at-a-time attribution."""
        out: list[dict] = []
        contrib = model.contributions(X) if hasattr(model, "contributions") else None
        if contrib:
            c = contrib[0]
            for f in _EXPLAINABLE:
                delta = p50_weeks - quote * np.exp(r50 - c.get(f, 0.0))          # P50 with vs without this feature's contribution
                if abs(delta) >= 0.5:
                    out.append({"feature": f, "delta_weeks": round(float(delta), 1), "shap_log_ratio": round(c.get(f, 0.0), 4), "method": "shap",
                                "text": f"{_FEATURE_TEXT[f]} ({feats[f]}) {'adds' if delta > 0 else 'removes'} about {abs(delta):.0f} "
                                        f"week{'' if round(abs(delta)) == 1 else 's'}"})
        else:
            base = {"vendor_on_time_rate": 0.85, "market_tightness_index": 1.0, "tariff_exposure": 0, "expedite_requested": 0,
                    "customization": "standard", "manufacturer_region": "India"}
            for f, v in base.items():
                if feats.get(f) == v:
                    continue
                X2 = X.copy()
                X2[f] = v
                delta = p50_weeks - quote * np.exp(float(model.predict_quantiles(X2)[0.5][0]))
                if abs(delta) >= 0.5:
                    out.append({"feature": f, "delta_weeks": round(float(delta), 1), "method": "perturbation",
                                "text": f"{_FEATURE_TEXT[f]} ({feats[f]}) {'adds' if delta > 0 else 'removes'} about {abs(delta):.0f} "
                                        f"week{'' if round(abs(delta)) == 1 else 's'}"})
        out.sort(key=lambda x: -abs(x["delta_weeks"]))
        return out[:3]

    def _out(self, item_code, status, result, summary, conf, _unused, warnings, book, t0, conf2, handoff, card, *_):
        conf = conf2 if conf is None else conf
        return Envelope(agent=self.agent_id, agent_version=self.version, run_id=self.new_run_id(),
                        subject={"type": "item", "id": item_code, "code": item_code}, status=status,
                        summary=summary or f"{item_code}: insufficient data for a lead-time range.", result=result or {"item_code": item_code},
                        confidence=conf, confidence_band=band(conf), handoff_reason=handoff, sources=book.items, warnings=warnings,
                        run_meta=RunMeta(models=[result["model_version"]] if result and result.get("method") == "ml" else [],
                                         latency_ms=int((time.perf_counter() - t0) * 1000)))
