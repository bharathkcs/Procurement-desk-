"""A6: classifier gates on dataset + re-worded hold-outs (AC-A6.1), single-source cap (AC-A6.2 / AC-11.1), routing (BR-40)."""
import json

import numpy as np
import pandas as pd
import pytest

from app.agents.a6_global_watch.agent import RUBRIC, GlobalWatchAgent, classify, match_location, route_channels
from app.agents.a6_global_watch.providers import DemoFeedProvider
from app.config import REPO_ROOT

ITEMS = [{"code": "TX-02", "route": ["Jebel Ali", "Strait of Hormuz", "Chennai Port"]},
         {"code": "CH-03", "route": ["Port of Hamburg", "Suez Canal", "Bab-el-Mandeb Strait", "Chennai Port"]},
         {"code": "SWG-01", "route": [], "plant_city": "Pune"}]


@pytest.mark.parametrize("rel", ["news_severity/events_SYNTHETIC_NOT_REAL_NEWS.csv", "holdout/news_reworded_SYNTHETIC.csv",
                                 "holdout/news_reworded_B_SYNTHETIC.csv"])
def test_classifier_gate(rel):
    d = pd.read_csv(REPO_ROOT / "datasets" / rel)
    sev = np.array([RUBRIC[classify(f"{h}. {s}", (match_location(f"{h}. {s} {l}") or {}).get("kind"))[0]][0]
                    for h, s, l in zip(d.headline, d.summary, d.location)])
    assert np.mean(np.abs(sev - d.severity.values) <= 1) >= 0.80
    assert np.mean(sev[d.should_alert == 1] >= 8) >= 0.90


@pytest.fixture(scope="module")
def env():
    return GlobalWatchAgent().run(DemoFeedProvider().fetch(["Hormuz", "Bab-el-Mandeb", "Chennai"], None), ITEMS)


def test_corroborated_closure_alerts_with_voice(env):
    e = next(x for x in env.result["events"] if x["location_code"] == "HORMUZ")
    assert e["severity_final"] == 10 and e["sources_count"] == 2 and e["status"] == "confirmed"   # duplicate URL/domain not double-counted
    assert e["alert_channels"] == ["dashboard", "email", "sms", "voice"]
    assert e["affected_items"] == ["TX-02"]
    assert len(e["source_ids"]) == 3 and all(s.get("url") for s in env.sources)


def test_single_source_capped_no_push(env):
    e = next(x for x in env.result["events"] if x["location_code"] == "BAB")
    assert e["severity_raw"] == 9 and e["severity_final"] == 7 and e["capped_single_source"]
    assert e["alert_channels"] == ["dashboard"]                        # AC-A6.2: dashboard only, no push
    assert e["affected_items"] == ["CH-03"]


def test_irrelevant_dropped(env):
    assert not any("festival" in json.dumps(x).lower() for x in env.result["events"])


def test_single_source_severity_10_capped():
    arts = [{"url": "https://only.example.com/x", "source": "Only", "published_at": "2026-12-04T00:00:00Z",
             "title": "Suez Canal closed indefinitely", "description": "All transits stopped."}]
    e = GlobalWatchAgent().run(arts, ITEMS).result["events"][0]
    assert e["severity_raw"] == 10 and e["severity_final"] == 7 and e["alert_channels"] == ["dashboard"]


def test_resolution_clears_alerts():
    arts = [{"url": f"https://s{i}.example.com/x", "source": f"S{i}", "published_at": f"2026-12-04T0{i}:00:00Z",
             "title": t, "description": ""} for i, t in enumerate(["Suez Canal closed indefinitely", "Suez Canal shut to all traffic",
                                                                     "Suez Canal closure lifted; traffic resumes"])]
    e = GlobalWatchAgent().run(arts, ITEMS).result["events"][0]
    assert e["status"] == "resolved" and e["alert_channels"] == []


def test_routing_table():
    assert route_channels(6) == ["dashboard"] and route_channels(8) == ["dashboard", "email", "sms"]
    assert route_channels(10)[-1] == "voice" and route_channels(5) == []
