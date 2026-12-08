import numpy as np
import pandas as pd
import pytest

from adaptive_lab import data


def frame(n=10, start="2024-01-01"):
    idx = pd.date_range(start, periods=n, freq="1min", tz="UTC")
    c = np.linspace(100, 101, n)
    return pd.DataFrame(dict(open=c, high=c + 0.5, low=c - 0.5, close=c, volume=1.0), index=idx)


def test_gaps_are_filled_flat_and_flagged_stale():
    d = frame(10).drop(frame(10).index[[3, 4]])
    v = data.validate(d)
    assert len(v) == 10
    assert v.stale.tolist() == [False] * 3 + [True, True] + [False] * 5
    # forward fill only: the gap takes the LAST known close, never a future value
    assert v.close.iloc[3] == v.close.iloc[2] and v.close.iloc[4] == v.close.iloc[2]
    assert v.volume.iloc[3] == 0


def test_bad_rows_and_duplicates_removed():
    d = frame(6)
    d.iloc[1, d.columns.get_loc("close")] = -5            # negative price
    d.iloc[2, d.columns.get_loc("high")] = 10              # high below open/close
    d = pd.concat([d, d.iloc[[5]]])                         # duplicate timestamp
    v = data.validate(d, fill_gaps=False)
    assert len(v) == 4 and v.index.is_unique and v.index.is_monotonic_increasing


def test_timestamp_column_in_seconds():
    d = frame(5).reset_index(drop=True)
    d["timestamp"] = 1704067200 + 60 * np.arange(5)          # 2024-01-01 00:00 UTC, epoch seconds
    v = data.validate(d)
    assert str(v.index[0]) == "2024-01-01 00:00:00+00:00"


@pytest.mark.parametrize("bad", [pd.DataFrame(), frame(3).drop(columns=["close"])])
def test_invalid_input_raises(bad):
    with pytest.raises(data.DataError):
        data.validate(bad)


def test_missing_file_raises(tmp_path):
    with pytest.raises(data.DataError):
        data.load_csv(tmp_path / "nope.csv")


def test_coinbase_is_opt_in():
    with pytest.raises(data.DataError, match="accept_terms"):
        data.load_coinbase_recent(accept_terms=False)


def test_sources_document_licences():
    for k, s in data.SOURCES.items():
        assert s.licence and s.url, k


def test_existing_stale_flags_survive_revalidation():
    """A file that was already gap-filled must keep its flags (re-validating a full grid finds no new gaps)."""
    d = frame(10).drop(frame(10).index[[3, 4]])
    v = data.validate(d)
    v2 = data.validate(v)
    assert v2.stale.tolist() == v.stale.tolist() and v2.stale.sum() == 2
    v3 = data.validate(v, fill_gaps=False)
    assert v3.stale.sum() == 2
