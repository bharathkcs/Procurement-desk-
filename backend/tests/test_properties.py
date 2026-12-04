"""Property-based unit tests (spec 19.1: hypothesis) for the deterministic cores: unit-aware rules engine,
operators, Indian number parsing, token hashing, safe unzip, Monte Carlo arithmetic, verifiers."""
import io
import zipfile

import numpy as np
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.agents.a1_intake.files import UploadRejected, check_files
from app.agents.a1_intake.tokens import hash_token, new_token
from app.agents.a7_delivery_risk.agent import fab_from_quantiles, tri
from app.rules.submittal_rules import COMPLIES, DEVIATES, MISSING, NEEDS_REVIEW, decide, overall
from app.rules.units import compare
from app.trust.confidence import raw_confidence
from app.trust.fabrication import unsupported_tokens
from app.trust.numbers import numbers_in, parse_amount

pos = st.floats(min_value=0.01, max_value=1e6, allow_nan=False, allow_infinity=False)
FAST = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# (unit, factor to its sibling unit, sibling) - the same quantity written two ways
PAIRS = [("kV", 1000.0, "V"), ("kA", 1000.0, "A"), ("MVA", 1000.0, "kVA"), ("MW", 1000.0, "kW"), ("years", 12.0, "months"),
         ("t", 1000.0, "kg"), ("m", 1000.0, "mm")]


@FAST
@given(spec=pos, ratio=st.floats(min_value=0.2, max_value=5.0), pair=st.sampled_from(PAIRS))
def test_min_max_are_unit_invariant_and_monotone(spec, ratio, pair):
    """BR-32: the verdict depends on the quantity, not on how it is written; higher satisfies min, lower satisfies max."""
    big, k, small = pair
    sub = spec * ratio
    a = decide("min", spec, big, sub, big).verdict
    b = decide("min", spec, big, sub * k, small).verdict                  # same submittal value in the smaller unit
    assert a == b
    if ratio > 1.001:
        assert a == COMPLIES and decide("max", spec, big, sub, big).verdict == DEVIATES
    if ratio < 0.999:
        assert a == DEVIATES and decide("max", spec, big, sub, big).verdict == COMPLIES


@FAST
@given(v=pos, pair=st.sampled_from(PAIRS))
def test_equal_quantities_comply_with_every_operator(v, pair):
    big, k, small = pair
    for op in ("min", "max", "equals"):
        assert decide(op, v, big, v * k, small).verdict == COMPLIES


@FAST
@given(spec=pos)
def test_temperature_conversion(spec):
    c = min(spec, 200.0)
    assert decide("max", c, "C", c * 9 / 5 + 32, "F").verdict == COMPLIES


@FAST
@given(v=pos)
def test_incompatible_units_need_review(v):
    assert decide("min", v, "kV", v, "kA").verdict == NEEDS_REVIEW


@FAST
@given(phrase=st.sampled_from(["to follow", "TBD", "will be submitted", "", None]), spec=pos)
def test_not_provided_is_missing(phrase, spec):
    assert decide("min", spec, "kV", phrase, "kV").verdict == MISSING                # BR-31


@FAST
@given(vs=st.lists(st.sampled_from([COMPLIES, DEVIATES, MISSING, NEEDS_REVIEW]), min_size=1, max_size=12))
def test_overall_br30(vs):
    o = overall(vs)
    if DEVIATES in vs or MISSING in vs:
        assert o == "REVISE_AND_RESUBMIT"
    elif NEEDS_REVIEW in vs:
        assert o == "APPROVED_AS_NOTED"
    else:
        assert o == "APPROVED"


@FAST
@given(spec=pos, pair=st.sampled_from(PAIRS))
def test_compare_base_values_consistent(spec, pair):
    big, k, small = pair
    c = compare(spec, big, spec * k, small)
    assert abs(c.spec_base - c.sub_base) <= 1e-6 * max(1.0, abs(c.spec_base))


@FAST
@given(rupees=st.integers(min_value=1, max_value=10**10))
def test_indian_grouping_lakh_crore(rupees):
    """12.3: '4,20,00,000' == 42000000 == '4.2 crore'; '18 lakh' == 1800000."""
    s = str(rupees)
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    indian = ",".join(([head] if head else []) + groups + [tail]) if len(s) > 3 else s
    assert parse_amount(indian) == rupees
    assert parse_amount(f"{rupees / 1e5:.5f} lakh") == np.float64(rupees).round(0) or abs(parse_amount(f"{rupees / 1e5:.5f} lakh") - rupees) < 1
    assert abs(parse_amount(f"{rupees / 1e7:.7f} crore") - rupees) < 1


@settings(max_examples=50, deadline=None)
@given(st.integers(min_value=0, max_value=10))
def test_tokens_are_32_bytes_and_only_hash_matches(_):
    tok, h = new_token()
    assert len(tok) == 43 and set(tok) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert hash_token(tok) == h and len(h) == 64 and tok not in h
    assert hash_token(tok + "x") != h


@settings(max_examples=40, deadline=None)
@given(name=st.text(alphabet="abcdefghij/._", min_size=1, max_size=20))
def test_zip_never_escapes(name):
    """AC-A1.2: any member path that climbs out of the archive is rejected."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../" + name, b"%PDF-1.4\n%%EOF")
    try:
        check_files([("bid.zip", buf.getvalue())])
        accepted = True
    except UploadRejected:
        accepted = False
    assert not accepted


@FAST
@given(a=st.floats(0, 100), w1=st.floats(0, 50), w2=st.floats(0, 50), u=st.lists(st.floats(0, 1), min_size=1, max_size=50))
def test_triangular_inverse_cdf_in_range(a, w1, w2, u):
    c, b = a + w1, a + w1 + w2
    x = tri(np.array(u), a, c, b)
    assert np.all(x >= a - 1e-9) and np.all(x <= b + 1e-9)
    if b > a:
        assert np.all(np.diff(tri(np.sort(np.array(u)), a, c, b)) >= -1e-9)           # monotone in u


@FAST
@given(p10=st.floats(5, 100), r1=st.floats(1.0, 2.0), r2=st.floats(1.0, 2.0))
def test_fabrication_quantiles_hit_their_knots_and_stay_clipped(p10, r1, r2):
    p50, p90 = p10 * r1, p10 * r1 * r2
    x = fab_from_quantiles(np.array([0.1, 0.5, 0.9]), p10, p50, p90)
    assert np.allclose(x, [p10, p50, p90], rtol=1e-6)
    tails = fab_from_quantiles(np.array([0.0, 1.0]), p10, p50, p90)
    assert tails[0] >= 0.5 * p10 - 1e-9 and tails[1] <= 2 * p90 + 1e-9


@FAST
@given(st.lists(st.floats(0, 1), min_size=5, max_size=5))
def test_raw_confidence_is_a_weighted_mean(sig):
    v = raw_confidence(*sig)
    assert min(sig) - 1e-4 <= v <= max(sig) + 1e-4                      # rounded to 4 dp by design


@FAST
@given(code=st.from_regex(r"[A-Z]{2}[0-9]{3}-[A-Z0-9]{2}", fullmatch=True))
def test_invented_model_numbers_are_caught(code):
    corpus = "Vendor C offers switchgear type KX-12 rated 17.5 kV."
    assert code in unsupported_tokens(f"We recommend model {code}.", corpus)
    assert unsupported_tokens("Type KX-12 is rated 17.5 kV.", corpus) == []


@FAST
@given(n=st.integers(1, 10**9))
def test_numbers_in_roundtrip(n):
    assert n in [int(x) for x in numbers_in(f"total {n:,} only")]
