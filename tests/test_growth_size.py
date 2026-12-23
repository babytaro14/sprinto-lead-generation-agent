"""The growth points for size reach further than the size that rules a company out."""
import pytest

from leadengine import rubric
from leadengine.graded import read_company


@pytest.mark.parametrize("size, points", [(9, 0), (10, 3), (19, 3), (500, 3), (1000, 3), (1001, 0), (None, 0)])
def test_growth_points_for_size(size, points):
    ev = read_company(100, True, "not stated")
    ev["company_size"]["min"] = size
    parts = rubric.score(ev, "Series A")[1]["growth_momentum"]["parts"]
    assert next(p["points"] for p in parts if p["dim"] == "company_size") == points
