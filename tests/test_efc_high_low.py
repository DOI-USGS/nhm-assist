"""compute_high_low edge cases."""
import numpy as np
import pandas as pd

from assist.common.efc import compute_high_low, efc


def _series(values):
    t = pd.date_range("2000-01-01", periods=len(values), freq="D")
    return pd.Series(values, index=t, dtype=float)


def test_single_valid_last_day_after_gap_does_not_index_past_end():
    # A gap followed by one valid value on the record's final day used to raise
    # IndexError (high_low[cday + 1]) in the gap branch.
    q = _series([5, 6, 7, 8, 9, 10, np.nan, np.nan, 4])
    hl = compute_high_low(q)
    assert len(hl) == len(q)
    assert hl[-1] in (1, 2)


def test_efc_runs_on_record_ending_after_gap():
    df = pd.DataFrame({"discharge": _series([5, 6, 7, 8, 9, 10, np.nan, 20])})
    out = efc(df, flow_col="discharge")
    assert len(out) == len(df)
