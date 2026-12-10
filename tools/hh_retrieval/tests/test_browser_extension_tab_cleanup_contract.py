from __future__ import annotations

from pathlib import Path


def test_browser_extension_closes_only_accepted_controller_owned_tab() -> None:
    extension_root = Path(__file__).resolve().parents[1] / "browser_extension" / "phase15_native"
    source = (extension_root / "service_worker.js").read_text(encoding="utf-8")

    assert "const ownedWorkTabs = new Set()" in source
    assert 'response.action === "navigate"' in source
    assert "ownedWorkTabs.add(tabId)" in source
    assert 'response.action === "accepted"' in source
    assert "closeAcceptedOwnedTab(tabId)" in source
    assert "!ownedWorkTabs.has(tabId)" in source
    assert "chrome.tabs.remove(tabId" in source
    assert "ownedWorkTabs.delete(tabId)" in source
    assert "lastStatusByTab.delete(tabId)" in source

    # Cleanup stays exact-tab only. No enumeration/mass-close surface is allowed.
    assert "chrome.tabs.query" not in source
    assert "chrome.windows.remove" not in source
