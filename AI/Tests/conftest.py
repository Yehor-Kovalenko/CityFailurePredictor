import pytest


@pytest.fixture(autouse=True)
def forecast_monitor_never_fails_silently(caplog):
    """
    ForecastMonitor.observe() logs its own failures instead of raising them, so
    without this check a broken monitor would pass every pipeline test.
    """
    yield

    failures = [record for record in caplog.get_records("call") if "Forecast monitor failed" in record.getMessage()]

    assert not failures, failures[0].exc_text or failures[0].getMessage()
