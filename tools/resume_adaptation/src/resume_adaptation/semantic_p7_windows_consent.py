"""Windows-only, user-local interactive HH send approval.

No CLI/env/packet switch can approve a send. A modal with an explicit button
creates the host-owned SendAuthority; the callable is bound to that exact
object and to the active Windows logon session. It is valid only within the
context manager and expires after 15 minutes. No HH or Sheets I/O here.
"""
from __future__ import annotations

import ctypes
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator

from .semantic_authorized_submit import ApprovedTarget, P7Stop, SendAuthority


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _interactive_windows_session() -> tuple[str, int]:
    """Read user identity and active terminal session from Windows APIs."""
    if sys.platform != "win32":
        raise P7Stop("P7_WINDOWS_INTERACTIVE_SESSION_REQUIRED")
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.ProcessIdToSessionId.restype = wintypes.BOOL
    session_id = wintypes.DWORD()
    if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)):
        raise P7Stop("P7_WINDOWS_SESSION_UNVERIFIED")
    # WTSConnectState=8; WTSActive=0. RDP and local console sessions work.
    wts.WTSQuerySessionInformationW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
    ]
    wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    state_ptr = ctypes.c_void_p()
    length = wintypes.DWORD()
    if not wts.WTSQuerySessionInformationW(
        None, session_id, 8, ctypes.byref(state_ptr), ctypes.byref(length)
    ):
        raise P7Stop("P7_WINDOWS_SESSION_STATE_UNVERIFIED")
    try:
        if length.value < ctypes.sizeof(ctypes.c_int) or not state_ptr.value:
            raise P7Stop("P7_WINDOWS_SESSION_STATE_UNVERIFIED")
        state = ctypes.cast(state_ptr, ctypes.POINTER(ctypes.c_int)).contents.value
        if state != 0:
            raise P7Stop("P7_WINDOWS_SESSION_NOT_ACTIVE")
    finally:
        if state_ptr.value:
            wts.WTSFreeMemory(state_ptr)
    advapi.GetUserNameW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetUserNameW.restype = wintypes.BOOL
    username = ctypes.create_unicode_buffer(257)
    size = wintypes.DWORD(len(username))
    if not advapi.GetUserNameW(username, ctypes.byref(size)) or not username.value:
        raise P7Stop("P7_WINDOWS_LOGON_USER_UNVERIFIED")
    return username.value, session_id.value


def _show_approval_dialog(targets: tuple[ApprovedTarget, ...], max_sends: int) -> bool:
    """Only the explicit confirm-button handler yields True; all exits deny."""
    try:
        import tkinter as tk
        from tkinter import scrolledtext
        window = tk.Tk()
    except (ImportError, RuntimeError, OSError) as exc:
        raise P7Stop("P7_WINDOWS_CONSENT_UI_UNAVAILABLE") from exc
    confirmed = False
    try:
        window.title("Job Search OS — HH send consent")
        window.geometry("800x490")
        window.resizable(True, True)
        window.protocol("WM_DELETE_WINDOW", window.destroy)
        tk.Label(window, text="НЕОБРАТИМАЯ ОТПРАВКА ОТКЛИКОВ HH",
                 font=("Segoe UI", 13, "bold")).pack(pady=(12, 4))
        tk.Label(window,
                 text=f"Разрешено не более {max_sends} попыток из {len(targets)} вакансий. "
                      "Закрытие окна = отказ.",
                 wraplength=760).pack(pady=(0, 8))
        area = scrolledtext.ScrolledText(window, width=92, height=17, wrap="word")
        area.pack(fill="both", expand=True, padx=14, pady=6)
        for number, target in enumerate(targets, 1):
            area.insert("end", f"{number}. {target.opportunity_id} | "
                                 f"HH vacancy {target.vacancy_id}\n"
                                 f"   {target.company} — {target.vacancy_title}\n\n")
        area.configure(state="disabled")
        def approve() -> None:
            nonlocal confirmed
            confirmed = True
            window.destroy()
        controls = tk.Frame(window)
        controls.pack(fill="x", padx=14, pady=12)
        tk.Button(controls, text="Отмена", command=window.destroy).pack(side="left")
        tk.Button(controls, text=f"Подтвердить до {max_sends} откликов",
                  command=approve).pack(side="right")
        window.lift()
        window.focus_force()
        window.mainloop()
    except Exception as exc:
        raise P7Stop("P7_WINDOWS_CONSENT_UI_FAILED") from exc
    finally:
        try:
            if window.winfo_exists():
                window.destroy()
        except Exception:
            pass
    return confirmed


@contextmanager
def windows_send_authority(
    targets: tuple[ApprovedTarget, ...], max_sends: int,
) -> Iterator[tuple[SendAuthority, Callable[[SendAuthority], bool]] | None]:
    """Create and own ephemeral user approval. No approval => yield None."""
    if (not isinstance(targets, tuple) or not 1 <= len(targets) <= 13
        or type(max_sends) is not int or not 1 <= max_sends <= len(targets)):
        raise P7Stop("P7_CONSENT_SCOPE_INVALID")
    for target in targets:
        if not isinstance(target, ApprovedTarget):
            raise P7Stop("P7_CONSENT_TARGET_INVALID")
        target.validate()
    if (len({target.opportunity_id for target in targets}) != len(targets)
        or len({target.vacancy_id for target in targets}) != len(targets)):
        raise P7Stop("P7_CONSENT_DUPLICATE_TARGET")
    session = _interactive_windows_session()
    presented = _utc_now()
    if not _show_approval_dialog(targets, max_sends):
        yield None
        return
    approved = _utc_now()
    if approved <= presented or _interactive_windows_session() != session:
        raise P7Stop("P7_CONSENT_SESSION_OR_TIME_DRIFT")
    record = SendAuthority(
        targets=targets,
        presented_at=presented.isoformat(), approved_at=approved.isoformat(),
        expires_at=(approved + timedelta(minutes=15)).isoformat(),
        source="WINDOWS_INTERACTIVE_USER_CLICK",
        intent="IRREVERSIBLE_HH_SUBMIT", max_sends=max_sends,
    )
    live = True

    def decision(candidate: SendAuthority) -> bool:
        return bool(
            live and candidate is record
            and _utc_now() < approved + timedelta(minutes=15)
            and _interactive_windows_session() == session
        )

    try:
        yield record, decision
    finally:
        live = False


def run_windows_interactive_p7(
    *, packet: dict[str, object], port: object,
    installed_root: object, state_root: object,
    targets: tuple[ApprovedTarget, ...], max_sends: int,
) -> dict[str, object]:
    """Host entrypoint: only a verified Windows click permits run_trusted_p7.

    The caller's target list is candidate data, NEVER a consent flag. Do not
    invoke this without the independently authenticated connected Sheets host.
    """
    from .semantic_p7_connected_backend import run_trusted_p7

    if not isinstance(packet.get("items"), dict) or not isinstance(targets, tuple) or (
        set(packet["items"]) != {target.opportunity_id for target in targets}
    ):
        raise P7Stop("P7_PACKET_NOT_EXACT_APPROVED_ALLOWLIST")
    with windows_send_authority(targets, max_sends) as approved:
        if approved is None:
            return {"status": "AUTHORIZATION_PENDING", "items": [],
                    "submit_attempts": 0, "submitted_confirmed": 0}
        authority, decision = approved
        return run_trusted_p7(
            packet=packet, port=port, installed_root=installed_root,
            state_root=state_root, authority=authority,
            trusted_user_decision=decision,
        )
