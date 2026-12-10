from __future__ import annotations

import a48_lifecycle_preflight as base

_COMPAT_PROFILE_NAME = "F0_DIRECT_TAB_A0869051"
_COMPAT_PROFILE: dict[str, str] = {
    "manifest.json": "1de9ead690b61cdbd6392ec9a1c2f2d0be21cd86",
    "service_worker.js": "6a5ee314bf68d3f66a6082a1b01f31b153d78651",
    "content.js": "976ba9e8fd650a93d806345a8c8390156f04a970",
    "e2e_content.js": "2c5a31ff52bede898efbe662131ebafa0e223c55",
    "m23_reload.html": "1c0bdd784fd6fdd69c097f723cd771e19080e689",
    "m23_reload.js": "6b1e24eec91072e70f742d3d368d16744f5fbdb1",
    "m23_wake.html": "196d52d74f734337d4f0ca24e3abf2dd4f302d36",
    "m23_wake.js": "7e87a9f1c9aa26b020d684cc08a483bb31dccb5c",
    "service_worker_m48_compat.js": "fb865472f13ae7401d641fcf94899e1ca801d1f3",
}

base._APPROVED_PROFILES[_COMPAT_PROFILE_NAME] = dict(_COMPAT_PROFILE)


if __name__ == "__main__":
    raise SystemExit(base.main())
