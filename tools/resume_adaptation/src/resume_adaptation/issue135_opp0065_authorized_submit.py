"""Explicit single-OPP 2026-10-08 user-authorized HH send, never a batch submit switch.

Durable intent BEFORE any submit_once. No retries if any intent exists.
Full recruiter-visible snapshot:v2 persisted and resolved before dispatch.
Only exact OPP-0065 / SUB-0021 / 135891040 is authorized.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from jobsync_quality.full_visible_submission_snapshot import FullVisibleSubmissionSnapshotStore

from .batch_execution import BatchSystemicStop, CANONICAL_FINGERPRINT, MASTER_HASH, future_submit_guard
from .batch_live_prepare import _canonical_verified, _read, _root, _write
from .cover_format_gate import CoverFormatError, validate_cover_format
from .cover_editorial_gate import CoverEditorialError, verify_editorial_review
from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface
from .hh_strict_resume import full_visible_payload, verify_vacancy_fork, full_visible_resume_hash
from .runtime_paths import default_state_root
from .issue130_canonical_identity import profile_resume_fingerprints
from .issue130_master_projection import MASTER_REVISION_ID, load_issue130_master_projection
from .issue130_opp0119_live import _read_full_visible

OPP="OPP-0065"
VAC="135891040"
TITLE="Проектный менеджер"
COMPANY="СИНЕРГИЯ"
FP="sha256:cba2744bb52658c9bb9874beb2a344624d1e508d69506ca0862b947da8e1f242"
FULL="sha256:982a4ceb9e2ba19f9ae8b1e4adcbcea5ee057833c3d239ea6b46ae479b0e5e09"
COVER="sha256:bcf6d6bc898af6e237dbb0f0404cf95b412a0fd21781dc2fcebd9c589f263c59"
SUB="SUB-0021"
SPEC_ID="RAS-OPP-0065-TITLE-ONLY-20261008"
AUTH="USER_AUTHORIZED_SUBMIT_EXACT_OPP0065_2026-10-08"
INSTALLED=Path("C:/Users/single/job-search-os/tools/hh_retrieval/browser_extension/phase15_native")
STATE=default_state_root()/"issue135"/"authorized-submit"
FRESH=default_state_root()/"issue135"/"opp0065-fresh-send.json"
COVERS=default_state_root()/"issue135"/"cover4.json"

def _sha(value:bytes)->str:
    return "sha256:"+hashlib.sha256(value).hexdigest()

def _clock()->str:
    return datetime.now(timezone.utc).isoformat()

def _check_local() -> tuple[dict,dict,dict]:
    fresh=json.loads(FRESH.read_text(encoding="utf8"))
    rows=fresh.get("rows",[])
    if len(rows)!=1 or fresh.get("stop_reason") or rows[0].get("opportunity_id")!=OPP or rows[0].get("vacancy_id")!=VAC:
        raise BatchSystemicStop("FRESH_HH_VACANCY_SCOPE_INVALID")
    vac=rows[0]
    if vac.get("evidence_status")!="LIVE" or vac.get("company")!=COMPANY or vac.get("title")!=TITLE or vac.get("url")!="https://hh.ru/vacancy/"+VAC:
        raise BatchSystemicStop("FRESH_HH_VACANCY_NOT_IDENTICAL")
    when=datetime.fromisoformat(str(vac["observed_at"]))
    if abs((datetime.now(timezone.utc)-when).total_seconds())>1800:
        raise BatchSystemicStop("FRESH_HH_VACANCY_TOO_OLD")
    target=_read(_root()/f"{OPP}-{VAC}.json")
    if not target or target.get("mode")!="USER_AUTHORIZED_REASSIGNED_UNSENT" or target.get("fork_fingerprint")!=FP or target.get("title")!=TITLE or target.get("master_hash")!=MASTER_HASH:
        raise BatchSystemicStop("HH_FORK_DURABLE_IDENTITY_DRIFT")
    master=load_issue130_master_projection()
    covers=json.loads(COVERS.read_text(encoding="utf8"))["covers"]
    cover=covers.get(OPP, {})
    text=cover.get("text")
    if not isinstance(text,str) or _sha(text.encode("utf8"))!=COVER or cover.get("sha256")!=COVER:
        raise BatchSystemicStop("COVER_EXACT_PAYLOAD_DRIFT")
    try:
        validate_cover_format(text)
    except CoverFormatError as exc:
        raise BatchSystemicStop(str(exc)) from exc
    try:
        verify_editorial_review(opportunity_id=OPP, vacancy_id=VAC,
                                cover_text=text, review=cover.get("editorial_review"))
    except CoverEditorialError as exc:
        raise BatchSystemicStop(str(exc)) from exc
    if len(cover.get("fact_refs",[]))<2 or any(ref not in master.snapshot.facts for ref in cover["fact_refs"]):
        raise BatchSystemicStop("COVER_FACT_PROVENANCE_INSUFFICIENT")
    STATE.mkdir(parents=True,exist_ok=True)
    return vac,cover,target

def preflight()->dict:
    vac,cover,record=_check_local()
    if (STATE/"dispatch-intent.json").exists() or (STATE/"dispatch-result.json").exists():
        raise BatchSystemicStop("ONE_SHOT_ALREADY_DISPATCHED_OR_AMBIGUOUS")
    master=load_issue130_master_projection()
    with temporary_exact_extension(INSTALLED):
        _canonical_verified(master)
        fp1=profile_resume_fingerprints()
        fp2=profile_resume_fingerprints()
        if FP not in fp1 or fp1!=fp2:
            raise BatchSystemicStop("SENDING_FORK_IDENTITY_UNSTABLE")
        observed,_=_read_full_visible(FP)
        v=verify_vacancy_fork(master=master.resume,fork=observed.resume,current_vacancy_title=TITLE,
                              platform_representation_gaps=observed.platform_representation_gaps,
                              platform_derived_fields=observed.platform_derived_fields)
        if not v.passed or v.full_visible_resume_hash!=FULL or full_visible_resume_hash(observed.resume)!=FULL:
            raise BatchSystemicStop("FULL_VISIBLE_MASTER_PARITY_DRIFT")
        if (len(observed.resume.experience),len(observed.resume.skills),len(observed.resume.courses),
            len(observed.resume.education),len(observed.resume.languages))!=(5,28,4,1,2):
            raise BatchSystemicStop("FULL_VISIBLE_CARDINALITY_DRIFT")
        with BrowserNativeApplicationSurface(timeout_seconds=45) as hh:
            form=hh.inspect_form(url="https://hh.ru/applicant/vacancy_response?vacancyId="+VAC,vacancy_id=VAC)
        if (form.pre_submit_blocker is not None and form.pre_submit_blocker!="APP_FORM_SELECTION_UNPROVEN"):
            # inspect_form may not have selected this resume yet; bind_target must do that.
            if form.already_applied is not False or form.response_allowed is not True or form.response_impossible is not False:
                raise BatchSystemicStop("CURRENT_HH_ALREADY_APPLIED_OR_BLOCKED:"+str(form.pre_submit_blocker))
        if form.vacancy_title!=TITLE or form.already_applied is not False or form.response_allowed is not True or form.response_impossible is not False:
            raise BatchSystemicStop("TARGET_HH_FORM_DRIFT")
        payload=full_visible_payload(observed.resume)
        if payload["target_title"]!=TITLE:
            raise BatchSystemicStop("SNAPSHOT_TARGET_TITLE_DRIFT")
        store=FullVisibleSubmissionSnapshotStore(STATE/"snapshots-v2")
        spec={"opportunity_id":OPP,"vacancy_id":VAC,"title":TITLE,
              "operation":"SET_EXACT_TARGET_TITLE","master_hash":MASTER_HASH,
              "fact_refs":tuple(sorted(master.snapshot.facts))}
        import json as _json
        from .hashing import stable_hash
        spec_digest="sha256:"+stable_hash(spec)
        frozen=store.freeze(opportunity_id=OPP,submission_id=SUB,vacancy_id=VAC,
            source_fork_fingerprint=FP,master_revision=MASTER_REVISION_ID,
            master_hash=MASTER_HASH,canonical_base_fingerprint=CANONICAL_FINGERPRINT,
            adaptation_spec_id=SPEC_ID,adaptation_spec_hash=spec_digest,
            full_visible_payload=payload,full_visible_hash=FULL)
        resolved=store.resolve(frozen.resume_version,expected_opportunity_id=OPP,
                               expected_submission_id=SUB)
        if resolved.content!=_json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf8"):
            raise BatchSystemicStop("SNAPSHOT_V2_RESOLUTION_DRIFT")
        receipt={"schema_version":1,"mode":"PREFLIGHT_ONLY","opportunity_id":OPP,
                 "vacancy_id":VAC,"company":COMPANY,"title":TITLE,
                 "submission_id":SUB,"target_fingerprint":FP,"full_visible_hash":FULL,
                 "master_hash":MASTER_HASH,"cover_sha256":COVER,
                 "resume_version":frozen.resume_version,"snapshot_id":frozen.snapshot_id,
                 "source":"USER_EXPLICIT_SINGLE_OPP_SEND","verified_at":_clock(),
                 "already_applied":False,"response_allowed":True,"response_impossible":False,
                 "application_submits":0}
    _write(STATE/"preflight.json",receipt)
    return receipt


def dispatch(*, authority:str, sheet_verified:bool, app_log_verified:bool)->dict:
    if authority!=AUTH or not sheet_verified or not app_log_verified:
        raise BatchSystemicStop("EXACT_USER_SEND_AUTH_OR_PIPELINE_PRECHECK_MISSING")
    if not (STATE/"preflight.json").is_file() or (STATE/"dispatch-intent.json").exists():
        raise BatchSystemicStop("NO_VALID_UNCONSUMED_SNAPSHOT_OR_ALREADY_ATTEMPTED")
    proof=_read(STATE/"preflight.json")
    if not proof or proof.get("opportunity_id")!=OPP or proof.get("submission_id")!=SUB or proof.get("resume_version","").startswith("resume-snapshot:v2:OPP-0065:") is False:
        raise BatchSystemicStop("PREPARE_SNAPSHOT_V2_INVALID")
    if abs((datetime.now(timezone.utc)-datetime.fromisoformat(proof["verified_at"])).total_seconds())>900:
        raise BatchSystemicStop("PREFLIGHT_TOO_OLD")
    vac,cover,_=_check_local()
    store=FullVisibleSubmissionSnapshotStore(STATE/"snapshots-v2")
    frozen=store.resolve(proof["resume_version"],expected_opportunity_id=OPP,
                         expected_submission_id=SUB)
    if (frozen.source_fork_fingerprint!=FP or frozen.full_visible_hash!=FULL
        or frozen.master_hash!=MASTER_HASH or frozen.vacancy_id!=VAC):
        raise BatchSystemicStop("SNAPSHOT_V2_FORK_PROVENANCE_DRIFT")
    future_submit_guard(opp=OPP,approved_allowlist=frozenset({OPP}),
                        snapshot_reference=frozen.resume_version,
                        exact_fork_verified=True,exact_cover_bound=True,
                        cover_text=cover["text"],
                        vacancy_id=VAC,
                        editorial_review=cover.get("editorial_review"))
    intent={"schema_version":1,"user_authority":AUTH,"opportunity_id":OPP,
            "submission_id":SUB,"vacancy_id":VAC,"fork_fingerprint":FP,
            "snapshot_reference":frozen.resume_version,"cover_sha256":COVER,
            "current_company":COMPANY,"current_title":TITLE,
            "exact_sheet_precheck":sheet_verified,"exact_log_precheck":app_log_verified,
            "dispatched_or_unknown_if_process_stops":True,"created_at":_clock()}
    with temporary_exact_extension(INSTALLED):
        with BrowserNativeApplicationSurface(timeout_seconds=45,accepted_target_fingerprint=FP) as hh:
            # A fresh form inspection must still reject an earlier application.
            form=hh.inspect_form(
                url="https://hh.ru/applicant/vacancy_response?vacancyId="+VAC,
                vacancy_id=VAC)
            if (form.vacancy_title!=TITLE or form.already_applied is not False
                or form.response_allowed is not True or form.response_impossible is not False):
                raise BatchSystemicStop("FINAL_BEFORE_SEND_FORM_DRIFT")
            bound=hh.bind_target(url="https://hh.ru/applicant/vacancy_response?vacancyId="+VAC,
                                 vacancy_id=VAC,target_fingerprint=FP,submission_id=SUB,
                                 cover_text=cover["text"],cover_required=True)
            if (bound.state!="TARGET_BOUND_EXACT" or bound.target_fingerprint!=FP
                or bound.cover_required is not True or bound.cover_state!="BOUND_EXACT"
                or bound.cover_sha256!=COVER or bound.submit_control_count!=1):
                raise BatchSystemicStop("FINAL_TARGET_OR_COVER_BINDING_INVALID")
            intent["bound_at"]=_clock()
            intent["page_token_fingerprint"]=_sha(bound.page_token.encode("utf8"))
            # Atomic exclusive file creation before the first irreversible dispatch.
            path=STATE/"dispatch-intent.json"
            data=json.dumps(intent,ensure_ascii=False,indent=2).encode("utf8")
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            print("ONE_SHOT_INTENT_DURABLE_"+SUB,flush=True)
            result=hh.submit_once(
                url="https://hh.ru/applicant/vacancy_response?vacancyId="+VAC,
                vacancy_id=VAC,target_fingerprint=FP,submission_id=SUB,
                snapshot_reference=frozen.resume_version,cover_text=cover["text"])
    output={"schema_version":1,"opportunity_id":OPP,"vacancy_id":VAC,"submission_id":SUB,
            "result_state":result.state,"dispatch_attempted":result.dispatch_attempted,
            "already_applied":result.already_applied,"target_used":result.target_used,
            "snapshot_reference":frozen.resume_version,"cover_sha256":COVER,
            "fork_fingerprint":FP,"at":_clock(),"retry_allowed":False}
    _write(STATE/"dispatch-result.json",output)
    return output

def main()->int:
    p=argparse.ArgumentParser(description="Single explicitly authorized OPP0065 HH submit, one-shot only")
    p.add_argument("--mode",choices=("preflight","dispatch"),required=True)
    p.add_argument("--authorize",required=True)
    p.add_argument("--sheet-verified",action="store_true")
    p.add_argument("--applicationlog-verified",action="store_true")
    args=p.parse_args()
    try:
        if args.authorize!=AUTH:
            raise BatchSystemicStop("EXACT_OPP_AUTHORIZATION_REQUIRED")
        if args.mode=="preflight":
            result=preflight()
        else:
            result=dispatch(authority=args.authorize,sheet_verified=args.sheet_verified,
                            app_log_verified=args.applicationlog_verified)
        print(json.dumps(result,ensure_ascii=True),flush=True)
        return 0 if args.mode=="preflight" or result.get("result_state")=="SUBMITTED_CONFIRMED" else 2
    except Exception as exc:
        print(json.dumps({"status":"STOPPED_SAFE","error":type(exc).__name__+":"+str(exc)[:270],
                          "submission_attempt_uncertain":(STATE/"dispatch-intent.json").exists()},
                         ensure_ascii=True),flush=True)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
