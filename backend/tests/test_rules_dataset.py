"""AC-A4.1: 100% on datasets/submittal_compliance/requirement_checks.csv (360 cases)."""
import pandas as pd
import pytest

from app.config import REPO_ROOT
from app.rules.submittal_rules import decide

DF = pd.read_csv(REPO_ROOT / "datasets/submittal_compliance/requirement_checks.csv")


def _clean(v):
    return None if pd.isna(v) else v


@pytest.mark.parametrize("row", DF.to_dict("records"), ids=lambda r: r["case_id"])
def test_case(row):
    v = decide(row["operator"], _clean(row["spec_value"]), _clean(row["spec_unit"]),
               _clean(row["submittal_value"]), _clean(row["submittal_unit"]))
    assert v.verdict == row["expected_verdict"], (row["case_id"], v, row["rule_explanation"])
