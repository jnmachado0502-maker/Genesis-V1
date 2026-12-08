"""Adaptive BTC research lab (simulation only)."""
import os

# Most predictions are single rows; OpenMP thread pools add only spin-wait overhead there and can stall badly on
# busy machines. One thread also keeps runs predictable. Override by setting OMP_NUM_THREADS yourself.
os.environ.setdefault("OMP_NUM_THREADS", "1")
