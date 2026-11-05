"""Required visual policy gates persisted evidence, independently of model prose."""
import copy
import hashlib

import pytest

from app.micro_research_validation import MAX_SCREENSHOT_BYTES, SCREENSHOT_VIEWPORTS
from app.micro_research_vision import REVIEW_SCOPE, validate_visual_review_report

HTML = "<html><body>Readable research panel</body></html>"
FINGERPRINT = "f" * 64


def report():
    return {"schema_version": 1, "scope": REVIEW_SCOPE, "status": "passed", "ok": True,
            "fingerprint": FINGERPRINT, "html_hash": hashlib.sha256(HTML.encode()).hexdigest(),
            "summary": "Both viewports are legible", "issues": [], "suggestions": [],
            "limitations": ["Screenshots do not verify live quotes"], "errors": [],
            "evidence": [{"name": name, "viewport": {"width": width, "height": height},
                          "mime_type": "image/png", "sha256": str(index + 1) * 64, "bytes": 100}
                         for index, (name, width, height) in enumerate(SCREENSHOT_VIEWPORTS)]}


def test_required_gate_accepts_image_free_closed_receipts_and_does_not_mutate():
    value = report()
    original = copy.deepcopy(value)
    assert validate_visual_review_report(value, fingerprint=FINGERPRINT, html=HTML) is None
    assert value == original


@pytest.mark.parametrize("mutate", [
    lambda value: value.update(status="unverified"),
    lambda value: value.update(ok=1),
    lambda value: value.update(scope="dom_smoke"),
    lambda value: value.update(fingerprint="a" * 64),
    lambda value: value.update(html_hash="invalid"),
    lambda value: value.update(errors=["capture_failed"]),
    lambda value: value.update(evidence=value["evidence"][:1]),
    lambda value: value["evidence"].reverse(),
    lambda value: value["evidence"].__setitem__(1, copy.deepcopy(value["evidence"][0])),
    lambda value: value["evidence"][0].update(viewport={"width": 10000, "height": 720}),
    lambda value: value["evidence"][0].update(bytes=True),
    lambda value: value["evidence"][0].update(bytes=32),
    lambda value: value["evidence"][0].update(bytes=MAX_SCREENSHOT_BYTES + 1),
    lambda value: value["evidence"][0].update(sha256="a" * 63),
    lambda value: value["evidence"][0].update(mime_type="image/jpeg"),
    lambda value: value["evidence"][0].update(image_url="data:image/png;base64,AAAA"),
    lambda value: value.update(summary="data:image/png;base64,AAAA"),
    lambda value: value.update(issues=[{"severity": "major", "viewport": "narrow", "category": "layout", "description": "Primary button clipped", "suggestion": "Wrap controls"}]),
])
def test_required_gate_rejects_unclosed_or_inconsistent_visual_evidence(mutate):
    value = report()
    mutate(value)
    with pytest.raises(ValueError):
        validate_visual_review_report(value, fingerprint=FINGERPRINT, html=HTML)


def test_required_gate_rejects_html_bytes_different_from_the_reviewed_capture():
    with pytest.raises(ValueError, match="artifact_mismatch"):
        validate_visual_review_report(report(), fingerprint=FINGERPRINT, html=HTML + " ")
