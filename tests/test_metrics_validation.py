from bot.metrics.prometheus_metrics import PrometheusMetrics


def test_metric_name_normalization_allows_dotted_names() -> None:
    m = PrometheusMetrics(enable_http_server=False)
    # Names with '.' should be normalized to '_'
    m.define_counter("made.up.fetch", "count", labels=["endpoint"])
    # Internal registry stores normalized key
    assert any(k.endswith("made_up_fetch") for k in m._counters)
    # Increment using original dotted name should work
    m.increment("made.up.fetch", labels={"endpoint": "widgets"})


def test_metric_label_name_normalization() -> None:
    m = PrometheusMetrics(enable_http_server=False)
    # Label with dash should be normalized
    m.define_counter("made.up.blocked", "blocked", labels=["reason-code"])
    # Ensure counter exists and increment with normalized label name
    m.increment("made.up.blocked", labels={"reason_code": "policy"})
