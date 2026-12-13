"""The gate requests carry their world, so the promotion gate can resample whole worlds."""

from ontyra.calibration.anchors import gate_requests


def test_gate_requests_name_their_world() -> None:
    requests = gate_requests()
    assert requests and all(r["group"] for r in requests)
    assert len({r["group"] for r in requests}) < len(requests)  # worlds hold several requests
