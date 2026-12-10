from __future__ import annotations

from .current_editor_native_identity_probe import _parse_editor_controls


class HHE2EReadbackError(RuntimeError):
    """Exact, case-preserving HH editor read-back could not be proven."""


def _control_score(name: str | None, data_qa: str | None, *, surface: str, tag: str) -> int:
    identity = " ".join(item for item in (name, data_qa) if isinstance(item, str)).casefold()
    tokens = {
        "position": ("position", "title"),
        "about": ("about", "summary", "description"),
        "keySkills": ("keyskill", "key-skill", "skill"),
    }[surface]
    score = sum(4 for token in tokens if token in identity)
    if surface == "about" and tag == "textarea":
        score += 3
    if data_qa:
        score += 1
    return score


def editor_primary_value_exact(html: str, *, surface: str) -> str:
    if surface not in {"position", "about", "keySkills"}:
        raise HHE2EReadbackError(f"E2E_READBACK_SURFACE_INVALID:{surface}")

    controls: list[tuple[object, str, int]] = []
    for control in _parse_editor_controls(html):
        if control.tag not in {"input", "textarea"}:
            continue
        if control.input_type in {"hidden", "checkbox", "radio", "submit", "button"}:
            continue
        value = control.value if isinstance(control.value, str) else ""
        controls.append(
            (
                control,
                value,
                _control_score(
                    control.name,
                    control.data_qa,
                    surface=surface,
                    tag=control.tag,
                ),
            )
        )

    if not controls:
        raise HHE2EReadbackError(f"E2E_PREFLIGHT_CONTROL_NOT_FOUND:{surface}")

    best_score = max(item[2] for item in controls)
    best = [item for item in controls if item[2] == best_score]
    if best_score <= 0:
        if surface == "about":
            textareas = [item for item in controls if item[0].tag == "textarea"]
            if len(textareas) == 1:
                return textareas[0][1]
        if len(controls) == 1:
            return controls[0][1]
        raise HHE2EReadbackError(f"E2E_PREFLIGHT_CONTROL_IDENTITY_UNPROVEN:{surface}")
    if len(best) != 1:
        raise HHE2EReadbackError(f"E2E_PREFLIGHT_CONTROL_AMBIGUOUS:{surface}")
    return best[0][1]


def key_skill_marker_present_exact(html: str, marker: str) -> bool:
    if marker in html:
        return True
    return any(control.value == marker for control in _parse_editor_controls(html))


__all__ = [
    "HHE2EReadbackError",
    "editor_primary_value_exact",
    "key_skill_marker_present_exact",
]
