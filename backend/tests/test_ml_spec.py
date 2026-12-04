"""ML per spec 13 and calibration per 12.5: registry and gates, dataset checks, calibrators, monitoring, A5 SHAP drivers.

Registry tests write to a temporary MODEL_REGISTRY_DIR, never to the repository's models/ folder. Tests marked
"repo models" read the committed artifacts produced by `make train` / `make eval`."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from app.config import REPO_ROOT, get_settings
from app.ml import calibrate, monitor, registry
from app.ml.artifacts import ConstantCalibrator, RuleModel
from app.ml.validate import DatasetError, check

REPO_MODELS = REPO_ROOT / "models"


@pytest.fixture
def reg(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_REGISTRY_DIR", str(tmp_path / "models"))
    get_settings.cache_clear()
    registry._CACHE.clear()
    yield tmp_path / "models"
    get_settings.cache_clear()
    registry._CACHE.clear()


def _card(passed=True, **metrics):
    return {"task": "test", "algorithm": "rules", "baseline": "none", "metrics": metrics or {"x": 1.0},
            "gates": {"x >= 1": passed}, "passed_gate": passed, "features": [], "data_hash": "abc", "limitations": "test only"}


def _row(name, version):
    from sqlalchemy.orm import sessionmaker

    from app.db import get_engine
    from app.models import MlModel
    with sessionmaker(get_engine())() as db:
        return db.scalar(select(MlModel).where(MlModel.name == name, MlModel.version == version))


# ------------------------------------------------------------------ registry
def test_passing_model_is_saved_versioned_registered_and_loadable(reg):
    card = registry.save("t_pass", "1.0.0", RuleModel({"z": 3.5}), _card(True))
    assert card["active"] and card["artifact_key"] == "t_pass/1.0.0/model.pkl" and "scikit-learn" in card["library_versions"]
    assert (reg / "t_pass/1.0.0/model.pkl").exists() and (reg / "t_pass/model_card.json").exists()
    model, c = registry.load_model("t_pass")
    assert model.params == {"z": 3.5} and c["version"] == "1.0.0"
    row = _row("t_pass", "1.0.0")
    assert row is not None and row.active and row.passed_gate and row.dataset_hash == "abc"


def test_failed_gate_model_is_inactive_refused_and_cannot_be_activated(reg):
    card = registry.save("t_fail", "1.0.0", RuleModel({}), _card(False))
    assert not card["active"]
    model, c = registry.load_model("t_fail")
    assert model is None and c["passed_gate"] is False
    with pytest.raises(ValueError, match="failed its acceptance gate"):
        registry.set_active("t_fail", True)
    assert _row("t_fail", "1.0.0").active is False


def test_newer_failing_version_keeps_older_passing_one_current(reg):
    registry.save("t_ver", "1.0.0", RuleModel({"v": 1}), _card(True))
    registry.save("t_ver", "2.0.0", RuleModel({"v": 2}), _card(False))
    assert registry.versions("t_ver") == ["1.0.0", "2.0.0"]
    model, c = registry.load_model("t_ver")
    assert c["version"] == "1.0.0" and model.params == {"v": 1}
    assert _row("t_ver", "1.0.0").active and not _row("t_ver", "2.0.0").active


def test_resaving_current_version_replaces_a_stale_card(reg):
    registry.save("t_same", "1.0.0", RuleModel({}), _card(True))
    registry.save("t_same", "1.0.0", RuleModel({}), _card(False))     # retrained, now fails: the live card must say so
    assert registry.current_card("t_same")["passed_gate"] is False
    assert registry.load_model("t_same")[0] is None


def test_disabled_row_or_deactivation_stops_loading(reg):
    registry.save("t_off", "1.0.0", RuleModel({}), _card(True))
    card = registry.set_active("t_off", False, "manual test")
    assert card["deactivated_reason"] == "manual test" and registry.load_model("t_off")[0] is None
    registry.set_active("t_off", True)
    assert registry.load_model("t_off")[0] is not None
    from sqlalchemy.orm import sessionmaker

    from app.db import get_engine
    from app.models import MlModel
    with sessionmaker(get_engine())() as db:                         # the ml_models row alone can also switch it off
        db.scalar(select(MlModel).where(MlModel.name == "t_off")).active = False
        db.commit()
    assert registry.load_model("t_off")[0] is None


def test_gate_not_enforced_allows_a_failed_model(reg, monkeypatch):
    monkeypatch.setenv("ML_GATE_ENFORCE", "false")
    get_settings.cache_clear()
    card = registry.save("t_noenf", "1.0.0", RuleModel({}), _card(False))
    assert card["active"] and card["gate_enforced"] is False


# ------------------------------------------------------------------ dataset checks
def _lt_frame():
    return pd.read_csv(REPO_ROOT / "datasets/lead_time/lead_time_history.csv")


def test_dataset_checks_accept_the_real_files():
    check(_lt_frame(), "lead_time")
    check(pd.read_csv(REPO_ROOT / "datasets/vendor_risk/vendors.csv"), "vendor_risk_rank")


@pytest.mark.parametrize("mutate, message", [
    (lambda d: d.drop(columns=["vendor_quoted_weeks"]), "missing columns"),
    (lambda d: d.assign(actual_lead_time_weeks=d.actual_lead_time_weeks.where(d.index != 3)), "NaN value"),
    (lambda d: d.assign(customization=d.customization.where(d.index != 0, "bespoke")), "unknown categories"),
    (lambda d: d.assign(split=d.split.where(d.index != 0, "holdout")), "split must be"),
    (lambda d: d[d.split != "val"], "split 'val' has no rows"),
    (lambda d: d.assign(vendor_on_time_rate=d.vendor_on_time_rate.where(d.index != 0, 1.7)), "above 1"),
])
def test_dataset_checks_fail_loudly(mutate, message):
    with pytest.raises(DatasetError, match=message):
        check(mutate(_lt_frame()), "lead_time", "lead_time_history.csv")


# ------------------------------------------------------------------ calibration
def test_ece_and_reliability():
    p = np.array([0.9] * 10 + [0.2] * 10)
    y = np.array([1] * 9 + [0] + [0] * 8 + [1] * 2)
    assert calibrate.ece(p, y) == pytest.approx(0.0, abs=1e-9)
    assert calibrate.ece(np.full(10, 0.9), np.zeros(10)) == pytest.approx(0.9)
    rel = calibrate.reliability(p, y)
    assert [b["bin"] for b in rel] == ["0.2-0.3", "0.9-1.0"] and rel[1]["accuracy"] == pytest.approx(0.9)


def test_isotonic_calibration_reduces_ece_cross_fitted():
    rng = np.random.default_rng(0)
    p = rng.uniform(0.5, 1.0, 600)
    y = (rng.uniform(size=600) < (p - 0.4)).astype(int)                # over-confident by 0.4
    ac = calibrate.AgentCalibration("T", "synthetic", list(p), list(y))
    res = ac.fit()
    assert res["ece_raw"] > 0.3 and res["ece_calibrated"] < 0.08 and res["passed_gate"] and res["calibrator"] == "isotonic"


def test_single_outcome_is_reported_as_degenerate():
    res = calibrate.AgentCalibration("T", "s", [0.8, 0.9, 0.95], [1, 1, 1]).fit()
    assert res["status"].startswith("degenerate") and isinstance(res["_model"], ConstantCalibrator)
    assert list(res["_model"].predict([0.1, 0.5])) == [1.0, 1.0]


def test_constant_isotonic_output_is_flagged():
    res = calibrate.AgentCalibration("T", "s", [0.85] * 20, [1] * 15 + [0] * 5).fit()
    assert "constant" in res["status"] and "single value" in res["note"]


def test_agent_code_normalisation():
    assert calibrate.agent_code("A3_bid_leveling") == "A3" and calibrate.agent_code("ask_why") == "ASK"


def test_calibrators_registered_in_repo_and_used_by_trust():
    """Repo models: `make eval` registered one calibrator per agent; trust.confidence maps raw values through it."""
    for code in calibrate.COLLECTORS:
        card = json.loads((REPO_MODELS / f"calibrator_{code}/model_card.json").read_text())
        assert "ece_raw" in card["metrics"] and card["gates"]
    cal = calibrate.load_calibrator("A5_lead_time")
    assert cal is not None and 0.0 <= float(cal.predict([0.85])[0]) <= 1.0
    report = (REPO_ROOT / "reports/calibration.md").read_text(encoding="utf-8")
    assert "ECE raw" in report and "Reliability (raw)" in report


# ------------------------------------------------------------------ monitoring
def test_psi():
    rng = np.random.default_rng(1)
    a = rng.normal(0, 1, 5000)
    assert monitor.psi(a, rng.normal(0, 1, 5000)) < 0.02
    shifted = monitor.psi(a, rng.normal(1.5, 1, 5000))
    assert shifted > monitor.PSI_ALERT and monitor.drift_level(shifted) == "alert"


def _lt_case(inside: bool):
    return {"p10": 50, "p50": 60, "p90": 70, "actual": 62 if inside else 95}


def test_live_check_deactivates_and_banners(reg):
    registry.save("lead_time", "9.0.0", RuleModel({}), _card(True))
    few = monitor.check_and_deactivate("lead_time", [_lt_case(False)] * 10)
    assert few["checked"] is False and registry.load_model("lead_time")[0] is not None
    good = [_lt_case(True)] * 40 + [_lt_case(False)] * 10           # 80% inside, 80% P50 within 20%
    assert monitor.check_and_deactivate("lead_time", good)["deactivated"] is False
    bad = [_lt_case(True)] * 30 + [_lt_case(False)] * 20 + [_lt_case(False)] * 50  # last 50 all outside
    out = monitor.check_and_deactivate("lead_time", bad)
    assert out["deactivated"] and out["n"] == 50 and registry.load_model("lead_time")[0] is None
    assert _row("lead_time", "9.0.0").active is False
    registry.save("t_failed", "1.0.0", RuleModel({}), _card(False))
    banners = {b["model"]: b["message"] for b in monitor.model_banners()}
    assert "switched off" in banners["lead_time"] and "coverage" in banners["lead_time"]
    assert "did not pass its quality gate" in banners["t_failed"]


# ------------------------------------------------------------------ repo models: gates as trained
def _repo(name):
    return json.loads((REPO_MODELS / name / "model_card.json").read_text())


def test_repo_gates_and_inactive_failures():
    lt, vr, pa = _repo("lead_time"), _repo("vendor_risk_rank"), _repo("price_anomaly")
    assert lt["active"] and lt["passed_gate"] and 0.75 <= lt["metrics"]["coverage_p10_p90"] <= 0.88
    assert lt["metrics"]["mae_weeks"] < lt["metrics"]["mae_quote_weeks"] and "qhat" in lt
    assert vr["metrics"]["high_risk_recall"] >= 0.90 and vr["metrics"]["high_risk_precision"] >= 0.80 and vr["metrics"]["accuracy"] >= 0.80
    assert pa["passed_gate"] and "isolation_forest_variant" in pa["metrics"]
    for name in ("event_severity", "clause_classifier", "item_matcher"):
        c = _repo(name)
        assert c["active"] == c["passed_gate"], name                    # nothing failing is live
        assert registry.version_card(name, c["version"])["passed_gate"] == c["passed_gate"]
    for name in ("lead_time", "vendor_risk_rank", "event_severity", "item_matcher", "price_anomaly", "clause_classifier"):
        c = _repo(name)
        for k in ("task", "data_hash", "features", "baseline", "metrics", "gates", "passed_gate", "limitations", "library_versions", "version"):
            assert k in c, f"{name} card lacks {k}"


def test_a5_drivers_are_shap_sentences():
    from app.agents.a5_lead_time.agent import LeadTimeAgent
    e = LeadTimeAgent().run(item_code="SWG-01", category="MV switchgear", rating_class="15kV", vendor_quote_weeks=62,
                            manufacturer_region="India", order_date=date(2026, 8, 10), today=date(2026, 12, 4))
    r = e.result
    if r["method"] != "ml" or not r.get("model_version", "").startswith("lead_time@2"):
        pytest.skip("LightGBM lead_time model is not the active version")
    w = r["weeks"]
    assert w["p10"] < w["p50"] < w["p90"]
    ml = [d for d in r["drivers"] if d.get("method") == "shap"]
    assert 1 <= len(ml) <= 3 and all(d["text"][0].isupper() and "week" in d["text"] for d in ml)
    assert r["drivers"][0]["feature"] == "quote_bias"
    assert e.confidence in (0.85, 0.7, 0.5)
