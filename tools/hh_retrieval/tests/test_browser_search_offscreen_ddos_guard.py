from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def _content_script_path() -> Path:
    tool_root = Path(__file__).resolve().parents[1]
    return tool_root / "browser_extension" / "phase15_native" / "content.js"


def _run_node_probe(probe: str) -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this verification environment")

    content = _content_script_path().read_text(encoding="utf-8")
    source, separator, _tail = content.rpartition("runPhase15NativeLoop();")
    assert separator, "content script entry point changed unexpectedly"
    script = f"{source}\n{probe}\n"
    result = subprocess.run(
        [node, "-e", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _live_offscreen_sample() -> dict[str, object]:
    return {
        "tag": "span",
        "role": None,
        "aria_live": None,
        "hidden": False,
        "aria_hidden": None,
        "inert": False,
        "display": "inline",
        "visibility": "visible",
        "opacity": "1",
        "position": "static",
        "pointer_events": "auto",
        "client_rect_count": 1,
        "offset_parent_present": True,
        "viewport_intersects": False,
        "below_viewport": True,
        "rect": {
            "x": 80,
            "y": 8042.95,
            "width": 89.36,
            "height": 17,
        },
        "effective_hidden_attr": False,
        "effective_aria_hidden": False,
        "effective_inert": False,
        "effective_display_none": False,
        "effective_visibility_hidden": False,
        "effective_opacity_zero": False,
    }


def test_exact_live_offscreen_ddos_guard_shape_is_proven_benign() -> None:
    sample = json.dumps(_live_offscreen_sample(), ensure_ascii=False)
    probe = f"""
const hit = {{
  marker: "ddos-guard",
  direct_text_hit_count: 1,
  samples: [{sample}],
  truncated: false,
}};
console.log(JSON.stringify({{ benign: ddosGuardIsProvenBenignOffscreen(hit) }}));
"""

    result = _run_node_probe(probe)

    assert result == {"benign": True}


@pytest.mark.parametrize(
    ("mutation", "value"),
    [
        ("viewport_intersects", True),
        ("below_viewport", False),
        ("position", "relative"),
        ("position", "fixed"),
        ("role", "dialog"),
        ("aria_live", "polite"),
        ("client_rect_count", 0),
        ("offset_parent_present", False),
        ("effective_aria_hidden", True),
    ],
)
def test_ddos_guard_filter_stays_fail_closed_when_visibility_proof_is_not_benign(
    mutation: str,
    value: object,
) -> None:
    sample = _live_offscreen_sample()
    sample[mutation] = value
    encoded = json.dumps(sample, ensure_ascii=False)
    probe = f"""
const hit = {{
  marker: "ddos-guard",
  direct_text_hit_count: 1,
  samples: [{encoded}],
  truncated: false,
}};
console.log(JSON.stringify({{ benign: ddosGuardIsProvenBenignOffscreen(hit) }}));
"""

    result = _run_node_probe(probe)

    assert result == {"benign": False}


def test_ddos_guard_filter_stays_fail_closed_for_truncated_or_incomplete_hits() -> None:
    sample = json.dumps(_live_offscreen_sample(), ensure_ascii=False)
    probe = f"""
const truncated = {{
  marker: "ddos-guard",
  direct_text_hit_count: 9,
  samples: Array(8).fill({sample}),
  truncated: true,
}};
const incomplete = {{
  marker: "ddos-guard",
  direct_text_hit_count: 2,
  samples: [{sample}],
  truncated: false,
}};
console.log(JSON.stringify({{
  truncated: ddosGuardIsProvenBenignOffscreen(truncated),
  incomplete: ddosGuardIsProvenBenignOffscreen(incomplete),
}}));
"""

    result = _run_node_probe(probe)

    assert result == {"truncated": False, "incomplete": False}


def test_rendered_evidence_removes_only_proven_offscreen_ddos_guard() -> None:
    sample = json.dumps(_live_offscreen_sample(), ensure_ascii=False)
    probe = f"""
globalThis.document = {{ body: {{ innerText: "ddos-guard captcha_key" }} }};
diagnosticForMarker = (marker) => ({{
  marker,
  direct_text_hit_count: 1,
  samples: [{sample}],
  truncated: false,
}});
const evidence = renderedChallengeEvidence();
const payload = JSON.parse(
  evidence.slice(
    RENDERED_CHALLENGE_EVIDENCE_PREFIX.length,
    evidence.length - 3,
  ),
);
console.log(JSON.stringify(payload));
"""

    result = _run_node_probe(probe)

    assert result == {"version": 1, "markers": ["captcha_key"]}


def test_viewport_intersecting_ddos_guard_remains_challenge_evidence() -> None:
    sample = _live_offscreen_sample()
    sample["viewport_intersects"] = True
    sample["below_viewport"] = False
    encoded = json.dumps(sample, ensure_ascii=False)
    probe = f"""
globalThis.document = {{ body: {{ innerText: "ddos-guard" }} }};
diagnosticForMarker = (marker) => ({{
  marker,
  direct_text_hit_count: 1,
  samples: [{encoded}],
  truncated: false,
}});
const evidence = renderedChallengeEvidence();
const payload = JSON.parse(
  evidence.slice(
    RENDERED_CHALLENGE_EVIDENCE_PREFIX.length,
    evidence.length - 3,
  ),
);
console.log(JSON.stringify(payload));
"""

    result = _run_node_probe(probe)

    assert result == {"version": 1, "markers": ["ddos-guard"]}
