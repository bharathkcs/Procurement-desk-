"""Live integration providers (spec 14, A2 registry adapters, A6 news/RSS/weather) against respx mocks.
No real network: respx intercepts every httpx call; an unmocked call fails the test."""
from datetime import datetime, timezone

import httpx
import pytest
import respx

from app.agents.a2_vendor_trust import providers as a2p
from app.agents.a2_vendor_trust.agent import MockRegistryProvider, VendorTrustAgent
from app.agents.a6_global_watch import providers as a6p

ATOM = """<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Advisories</title>
<entry><title>Port of Chennai closed for 72 hours</title><link href="https://adv.example.com/chennai"/>
<summary>Cyclone warning: all berths suspended.</summary><updated>2026-12-04T02:00:00Z</updated></entry>
<entry><title>Unrelated notice</title><link href="https://adv.example.com/other"/><summary>Office closed Friday.</summary>
<updated>2026-12-04T02:00:00Z</updated></entry></feed>"""
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Maritime</title>
<item><title>Strike announced at Nhava Sheva</title><link>https://m.example.org/jnpt</link>
<description>Dock workers to strike Monday.</description><pubDate>Fri, 04 Dec 2026 01:00:00 GMT</pubDate></item></channel></rss>"""


# ------------------------------------------------------------------ A2: registry adapters
def _csv(tmp_path, text, name="list.csv"):
    (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_debarment_csvs_need_source_and_date(tmp_path):
    d = _csv(tmp_path, "name,source,date,url\nBad Actor Pvt Ltd (synthetic),World Bank debarred firms,2026-11-30,https://example.org/wb\n"
                       "No Source Ltd,,2026-11-30,\n")
    out = a2p.load_debarment_csvs(d)
    assert out["names"] == ["Bad Actor Pvt Ltd (synthetic)"]
    assert out["source"] == "World Bank debarred firms (snapshot 2026-11-30)"
    assert a2p.load_debarment_csvs(tmp_path / "missing")["names"] == []


@respx.mock
def test_sam_exclusions_query_and_fuzzy_match():
    route = respx.get(a2p.SAM_URL).mock(return_value=httpx.Response(200, json={"excludedEntity": [
        {"exclusionIdentification": {"entityName": "ACME SWITCHGEAR LLC"}, "exclusionDetails": {"exclusionType": "Ineligible"}},
        {"exclusionIdentification": {"entityName": "Completely Different Corp"}}]}))
    hits = a2p.sam_exclusions("Acme Switchgear LLC", "test-key", httpx.Client())
    assert hits == [{"name": "ACME SWITCHGEAR LLC", "type": "Ineligible"}]
    q = route.calls[0].request.url.params
    assert q["api_key"] == "test-key" and q["exclusionName"] == "Acme Switchgear LLC"


@respx.mock
def test_rdap_domain_age():
    respx.get("https://rdap.org/domain/new-vendor.example").mock(return_value=httpx.Response(200, json={"events": [
        {"eventAction": "last changed", "eventDate": "2026-11-01T00:00:00Z"},
        {"eventAction": "registration", "eventDate": "2026-10-05T00:00:00Z"}]}))
    respx.get("https://rdap.org/domain/unknown.example").mock(return_value=httpx.Response(404))
    today = datetime(2026, 12, 4, tzinfo=timezone.utc)
    assert a2p.rdap_domain_age_days("new-vendor.example", httpx.Client(), today) == 60
    assert a2p.rdap_domain_age_days("unknown.example", httpx.Client(), today) is None


@pytest.mark.parametrize("identity,dom", [({"website": "https://www.vendor-c.example/about"}, "vendor-c.example"),
                                          ({"email": "sales@vendor-b.example"}, "vendor-b.example"),
                                          ({"email": "someone@gmail.com"}, None), ({}, None)])
def test_domain_of(identity, dom):
    assert a2p._domain_of(identity) == dom


@respx.mock
def test_live_provider_drives_vendor_trust(tmp_path):
    """SAM hit -> debarment fail with SAM named as a source; young RDAP domain -> domain_age fail; provider 'live'."""
    d = _csv(tmp_path, "name,source,date\nSomeone Else Ltd,State blacklist,2026-11-01\n")
    respx.get(a2p.SAM_URL).mock(return_value=httpx.Response(200, json={"excludedEntity": [
        {"exclusionIdentification": {"entityName": "Vendor Z Power (synthetic)"}}]}))
    respx.get("https://rdap.org/domain/vendor-z.example").mock(return_value=httpx.Response(200, json={"events": [
        {"eventAction": "registration", "eventDate": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}]}))
    prov = a2p.LiveRegistryProvider(debarment_dir=str(d), sam_api_key="k", whois_enabled=True, client=httpx.Client())
    env = VendorTrustAgent(prov).run("Vendor Z Power (synthetic)", form={"website": "https://vendor-z.example"})
    checks = {c["type"]: c for c in env.result["checks"]}
    assert checks["debarment"]["result"] == "fail" and "SAM.gov" in checks["debarment"]["source_name"]
    assert checks["domain_age"]["result"] == "fail" and checks["domain_age"]["value"]["age_days"] < 180
    assert env.result["label"] == "HIGH_RISK"


@respx.mock
def test_live_provider_failures_degrade_to_not_checked(tmp_path):
    respx.get(a2p.SAM_URL).mock(return_value=httpx.Response(500))
    respx.get("https://rdap.org/domain/vendor-y.example").mock(side_effect=httpx.ConnectError("down"))
    prov = a2p.LiveRegistryProvider(debarment_dir=str(tmp_path), sam_api_key="k", whois_enabled=True, client=httpx.Client())
    env = VendorTrustAgent(prov).run("Vendor Y (synthetic)", form={"website": "vendor-y.example"})
    checks = {c["type"]: c for c in env.result["checks"]}
    assert checks["domain_age"]["result"] == "not_checked"
    assert all(c["result"] != "pass" for t, c in checks.items() if t in ("gst", "company_registration", "court_cases"))  # never "pass"


def test_whois_off_makes_no_call(tmp_path):
    with respx.mock(assert_all_called=False) as m:
        rd = m.get(url__startswith="https://rdap.org/")
        a2p.LiveRegistryProvider(debarment_dir=str(tmp_path), sam_api_key="", whois_enabled=False).lookup({"website": "x.example"})
        assert not rd.called


def test_make_provider_honours_registry_mode(monkeypatch):
    monkeypatch.delenv("REGISTRY_MODE", raising=False)
    assert isinstance(a2p.make_provider(), MockRegistryProvider)
    monkeypatch.setenv("REGISTRY_MODE", "live")
    assert isinstance(a2p.make_provider(), a2p.LiveRegistryProvider)
    assert VendorTrustAgent().provider.name == "live"


# ------------------------------------------------------------------ A6: news, RSS/Atom, weather
def test_rss_and_atom_parsing():
    atom = a6p.RSSProvider._parse(ATOM, "https://adv.example.com/feed")
    rss = a6p.RSSProvider._parse(RSS, "https://m.example.org/rss")
    assert atom[0]["url"] == "https://adv.example.com/chennai" and atom[0]["published_at"].startswith("2026-12-04")
    assert rss[0]["title"] == "Strike announced at Nhava Sheva" and rss[0]["published_at"] == "2026-12-04T01:00:00+00:00"


@respx.mock
def test_rss_provider_filters_by_alias():
    respx.get("https://adv.example.com/feed").mock(return_value=httpx.Response(200, text=ATOM))
    respx.get("https://m.example.org/rss").mock(return_value=httpx.Response(200, text=RSS))
    arts = a6p.RSSProvider(["https://adv.example.com/feed", "https://m.example.org/rss"]).fetch(["Chennai", "Nhava Sheva"], None)
    assert sorted(a["url"] for a in arts) == ["https://adv.example.com/chennai", "https://m.example.org/jnpt"]


@respx.mock
def test_newsapi_uses_configured_keywords_and_base(monkeypatch):
    monkeypatch.setenv("NEWSAPI_KEY", "k")
    monkeypatch.setenv("NEWSAPI_BASE_URL", "https://news.internal.example/v2/")
    monkeypatch.setattr(a6p, "_watch_cfg", lambda: {"risk_keywords": ["sabotage", "embargo"]})
    route = respx.get("https://news.internal.example/v2/everything").mock(return_value=httpx.Response(200, json={"articles": []}))
    assert a6p.NewsAPIProvider().fetch(["Suez"], datetime(2026, 12, 4)) == []
    assert route.calls[0].request.url.params["q"] == '("Suez") AND (sabotage OR embargo)'


@respx.mock
def test_open_meteo_uses_admin_thresholds(monkeypatch):
    monkeypatch.setattr(a6p, "_watch_cfg", lambda: {"weather": {"gust_kmh_severity_6": 50, "gust_kmh_severity_8": 70, "forecast_days": 3}})
    route = respx.get("https://api.open-meteo.com/v1/forecast").mock(
        return_value=httpx.Response(200, json={"hourly": {"wind_gusts_10m": [20, 60]}}))
    ev = a6p.OpenMeteoProvider().events_for({"name": "Mundra Port", "lat": 22.7, "lon": 69.7})
    assert ev[0]["forecast_severity"] == 6 and route.calls[0].request.url.params["forecast_days"] == "3"


def test_live_providers_selection(monkeypatch):
    monkeypatch.setenv("FEATURE_OFFLINE_MODE", "true")
    assert a6p.live_providers() == []                                                     # NFR-13
    monkeypatch.setenv("FEATURE_OFFLINE_MODE", "false")
    monkeypatch.delenv("NEWSAPI_KEY", raising=False)
    monkeypatch.setenv("GDELT_ENABLED", "false")
    monkeypatch.setenv("WATCH_EXTRA_RSS_FEEDS", "https://m.example.org/rss")
    assert [p.name for p in a6p.live_providers()] == ["rss"]
    monkeypatch.setenv("NEWSAPI_KEY", "k")
    monkeypatch.setenv("GDELT_ENABLED", "true")
    assert [p.name for p in a6p.live_providers()] == ["newsapi", "gdelt", "rss"]
