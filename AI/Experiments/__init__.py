"""Offline forecasting experiments; not part of the service image."""

import os

# The experiments share a laptop with other work: numeric libraries get four threads unless
# the caller decides otherwise. Must be set before numpy / torch / xgboost are first imported.
MAX_THREADS = 4

for _variable in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_variable, str(MAX_THREADS))
