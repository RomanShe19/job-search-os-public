"""Actual bounded, serial, strict HH fork preparation for a batch receipt.

Not a submit client. No Pipeline writes here; those require separately verified
Google Sheets connector staging. Fail-closed persistent per-OPP fork identity.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from .runtime_paths import default_state_root
from .batch_execution import (
    BatchItemBlock, BatchSystemicStop, CANONICAL_FINGERPRINT,
    LEGACY_FINGERPRINT, MASTER_HASH, normalize_target_title,
)
from .batch_cover_policy import load_covers, require_cover
from .cover_format_gate import CoverFormatError, validate_cover_format
from .cover_editorial_gate import CoverEditorialError, verify_editorial_review
from .extension_runtime_sync import temporary_exact_extension
from .hh_application_surface import BrowserNativeApplicationSurface, HHApplicationSurfaceError
from .hh_strict_resume import (
    HHStrictResumeError, full_visible_resume_hash, verify_canonical_base_mirror,
    verify_vacancy_fork,
)
from .issue130_canonical_identity import (
    profile_resume_fingerprints, resolve_resume_id_by_fingerprint,
)
from .issue130_master_projection import load_issue130_master_projection
from .issue130_opp0119_live import _read_full_visible
from .hashing import stable_hash

def _root() -> Path:
    root=default_state_root()/"issue135"/"forks"
    root.mkdir(parents=True,exist_ok=True)
    return root

def _write(path: Path, value: dict) -> None:
    blob=json.dumps(value,ensure_ascii=False,indent=2,sort_keys=True).encode("utf8")
    temp=path.with_name(path.name+f".{os.getpid()}.atomic-tmp")
    temp.write_bytes(blob)
    for attempt in range(12):
        try:
            os.replace(temp,path)
            return
        except PermissionError:
            if attempt==11:
                raise
            time.sleep(0.25)

def _read(path: Path) -> dict | None:
    if not path.is_file():
        return None
    obj=json.loads(path.read_text(encoding="utf8"))
    if not isinstance(obj,dict):
        raise BatchSystemicStop("INVALID_FORK_RECEIPT")
    return obj

def _identity(receipt: dict, opp: str, vid: str, title: str) -> str:
    if (
        receipt.get("opportunity_id") != opp
        or receipt.get("vacancy_id") != vid
        or normalize_target_title(str(receipt.get("title"))) != normalize_target_title(title)
        or receipt.get("master_hash") != MASTER_HASH
        or receipt.get("canonical_fingerprint") != CANONICAL_FINGERPRINT
    ):
        raise BatchSystemicStop("DURABLE_FORK_BINDING_DRIFT")
    fingerprint=receipt.get("fork_fingerprint")
    if (not isinstance(fingerprint,str) or not fingerprint.startswith("sha256:")
        or fingerprint in (CANONICAL_FINGERPRINT,LEGACY_FINGERPRINT)):
        raise BatchSystemicStop("DURABLE_FORK_IDENTITY_INVALID")
    resolve_resume_id_by_fingerprint(fingerprint)
    return fingerprint

def _create_or_reuse(opp: str, vid: str, title: str) -> tuple[str,bool,dict]:
    root=_root()
    if any(root.glob(opp+"-"+vid+".reassigned-to-*.json")):
        raise BatchItemBlock("FORK_SOURCE_REASSIGNED_UNSENT_NO_NEW_COPY")
    path=root/(opp+"-"+vid+".json")
    pending=root/(opp+"-"+vid+".pending.json")
    record=_read(path)
    if record is not None:
        fingerprint=_identity(record,opp,vid,title)
        first=profile_resume_fingerprints()
        if fingerprint not in first:
            # Independent second read-only identity proof before any fork mutation.
            # Never redispatch a copy or bypass an authentication/challenge error.
            second=profile_resume_fingerprints()
            if fingerprint not in second:
                raise BatchSystemicStop("BOUND_FORK_MISSING_FROM_LIVE_HH")
        return fingerprint,False,record
    if pending.is_file():
        state=_read(pending)
        if state is None:
            raise BatchSystemicStop("PENDING_FORK_RECEIPT_INVALID")
        if (state.get("opportunity_id"),state.get("vacancy_id"),state.get("title")) != (opp,vid,title):
            raise BatchSystemicStop("PENDING_FORK_WRONG_OPP")
        baseline=set(state["baseline"])
        current=profile_resume_fingerprints()
        delta=current-baseline
        if not delta and len(baseline)==20 and current==baseline:
            # HH's documented per-account max is twenty resumes; this pending
            # mutation did not persist a new fork. Confirm independently.
            if profile_resume_fingerprints()!=baseline:
                raise BatchSystemicStop("PENDING_CAPACITY_READBACK_DRIFT")
            raise BatchItemBlock("HH_PROFILE_CAPACITY_20_NO_FORK_CREATED")
        if len(delta)!=1:
            raise BatchSystemicStop("AMBIGUOUS_FORK_CREATION_NO_RETRY")
        fingerprint=next(iter(delta))
        mode="RECOVERED_AFTER_PENDING"
        created=False
    else:
        baseline=profile_resume_fingerprints()
        if len(baseline)>=20:
            raise BatchItemBlock("HH_PROFILE_CAPACITY_20_NEW_FORK_UNAVAILABLE")
        if CANONICAL_FINGERPRINT not in baseline:
            raise BatchSystemicStop("CANONICAL_SOURCE_NOT_PRESENT")
        state={"opportunity_id":opp,"vacancy_id":vid,"title":title,
               "baseline":sorted(baseline),"created_at":datetime.now(timezone.utc).isoformat()}
        _write(pending,state)
        with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
            observation=surface.commit_verified_canonical_fork_copy()
        delta=set()
        for attempt in range(5):
            current=profile_resume_fingerprints()
            delta=current-baseline
            if len(delta)==1:
                break
            time.sleep(0.8)
        if len(delta)!=1:
            raise BatchSystemicStop("AMBIGUOUS_FORK_CREATION_NO_RETRY")
        fingerprint=next(iter(delta))
        if observation.new_fingerprint is not None and observation.new_fingerprint!=fingerprint:
            raise BatchSystemicStop("FORK_COPY_IDENTITY_MISMATCH")
        mode="CREATED_FROM_CANONICAL"
        created=True
    record={"schema_version":1,"opportunity_id":opp,"vacancy_id":vid,"title":title,
            "master_hash":MASTER_HASH,"canonical_fingerprint":CANONICAL_FINGERPRINT,
            "fork_fingerprint":fingerprint,"created_at":state["created_at"],"mode":mode}
    _identity(record,opp,vid,title)
    _write(path,record)
    pending.unlink(missing_ok=True)
    return fingerprint,created,record

def _canonical_verified(master) -> tuple[object, str]:
    observed, _ = _read_full_visible(CANONICAL_FINGERPRINT)
    verified=verify_canonical_base_mirror(
        master.resume,observed.resume,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields,
    )
    if not verified.passed:
        raise BatchSystemicStop("CANONICAL_LIVE_FULL_VISIBLE_DRIFT")
    return observed, verified.full_visible_resume_hash

def prepare(opp: str, vacancy: dict, form: dict, snapshot_row: dict, canonical: object,
            master: object) -> dict:
    vid=vacancy["vacancy_id"]
    title=normalize_target_title(vacancy["title"])
    if title!=normalize_target_title(form["form"]["vacancy_title"]):
        raise BatchSystemicStop("HH_TITLE_DRIFT")
    if (form["status"]!="ELIGIBLE" or vacancy["evidence_status"]!="LIVE"
        or snapshot_row["url"]!=vacancy["url"]):
        raise BatchItemBlock("CURRENT_HH_NOT_ELIGIBLE")
    response=form["form"]
    if response.get("already_applied") is not False or response.get("response_allowed") is not True:
        raise BatchItemBlock("HH_CANNOT_RESPOND")
    accepted_cover=snapshot_row.get("cover")
    if not isinstance(accepted_cover,str) or not accepted_cover or accepted_cover=="N/A":
        raise BatchItemBlock("COVER_MANDATORY_MISSING")
    try:
        validate_cover_format(accepted_cover)
    except CoverFormatError as exc:
        raise BatchItemBlock(str(exc)) from exc
    try:
        verify_editorial_review(opportunity_id=opp, vacancy_id=vid,
                                cover_text=accepted_cover,
                                review=snapshot_row.get("editorial_review"))
    except CoverEditorialError as exc:
        raise BatchItemBlock(str(exc)) from exc
    if (
        int(response.get("cover_control_count",0)) != 1
        and not (
            int(response.get("cover_control_count",0))==0
            and "vacancy-response-letter-toggle" in response.get("qa_tokens",[])
            and response.get("response_letter_required") is False
        )
    ):
        raise BatchItemBlock("ITEM_BLOCKED_REQUIRED_COVER_UNBINDABLE")
    started=time.monotonic()
    fingerprint,created,identity=_create_or_reuse(opp,vid,title)
    try:
        observed,_=_read_full_visible(fingerprint)
        needs_title=observed.resume.target_title!=title
    except HHStrictResumeError as exc:
        if str(exc)!="HH_VISIBLE_TITLE_MISSING":
            raise
        # A just-copied HH draft can lack a target title before its first edit.
        # Only the exact bound fork may be edited. Full verification follows.
        observed=None
        needs_title=True
    if needs_title:
        raw_id=resolve_resume_id_by_fingerprint(fingerprint)
        with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
            surface.write_batch_exact_title(
                url="https://hh.ru/resume/edit/"+raw_id+"/position",
                title=title,target_fingerprint=fingerprint)
        observed,_=_read_full_visible(fingerprint)
    checked=verify_vacancy_fork(
        master=master.resume,fork=observed.resume,current_vacancy_title=title,
        platform_representation_gaps=observed.platform_representation_gaps,
        platform_derived_fields=observed.platform_derived_fields)
    if not checked.passed:
        raise BatchSystemicStop("FORK_FULL_VISIBLE_MASTER_DRIFT:"+",".join(checked.diffs[:4]))
    if (
        canonical.platform_derived_fields.get("shared_contact_routing_hash") !=
        observed.platform_derived_fields.get("shared_contact_routing_hash")
    ):
        raise BatchSystemicStop("SHARED_CONTACT_PARITY_DRIFT")
    raw_id=resolve_resume_id_by_fingerprint(fingerprint)
    with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
        current=surface.inspect_form(
            url="https://hh.ru/applicant/vacancy_response?vacancyId="+vid,
            vacancy_id=vid)
    available={hashlib.sha256(x.encode()).hexdigest() for x in current.server_resume_ids}
    if fingerprint.removeprefix("sha256:") not in available:
        with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
            surface.advance_batch_verified_fork(
                url="https://hh.ru/profile/resume?resume="+raw_id,
                title=title,target_fingerprint=fingerprint,inspect_only=False)
        reread,_=_read_full_visible(fingerprint)
        reverify=verify_vacancy_fork(
            master=master.resume,fork=reread.resume,current_vacancy_title=title,
            platform_representation_gaps=reread.platform_representation_gaps,
            platform_derived_fields=reread.platform_derived_fields)
        if not reverify.passed or reverify.full_visible_resume_hash!=checked.full_visible_resume_hash:
            raise BatchSystemicStop("FORK_COMPLETION_CHANGED_PROTECTED_FIELDS")
        with BrowserNativeApplicationSurface(timeout_seconds=45) as surface:
            current=surface.inspect_form(
                url="https://hh.ru/applicant/vacancy_response?vacancyId="+vid,
                vacancy_id=vid)
        available={hashlib.sha256(x.encode()).hexdigest() for x in current.server_resume_ids}
    if fingerprint.removeprefix("sha256:") not in available:
        raise BatchItemBlock("VERIFIED_FORK_NOT_AVAILABLE_TO_FORM")
    if current.vacancy_title != title or current.already_applied is not False:
        raise BatchSystemicStop("FINAL_HH_FORM_IDENTITY_DRIFT")
    if current.response_allowed is not True or current.response_impossible is not False:
        raise BatchItemBlock("FINAL_HH_RESPONSE_UNAVAILABLE")
    if current.hidden_server_resume_ids and raw_id in current.hidden_server_resume_ids:
        raise BatchItemBlock("FORK_VISIBILITY_USER_ACTION_REQUIRED")
    with BrowserNativeApplicationSurface(
        timeout_seconds=45, accepted_target_fingerprint=fingerprint
    ) as binding_surface:
        bound=binding_surface.bind_target(
            url="https://hh.ru/applicant/vacancy_response?vacancyId="+vid,
            vacancy_id=vid,
            target_fingerprint=fingerprint,
            submission_id="SUB-9"+opp.split("-")[1],
            cover_text=accepted_cover, cover_required=True,
        )
    expected_cover_hash="sha256:"+hashlib.sha256(accepted_cover.encode("utf8")).hexdigest()
    if (bound.state!="TARGET_BOUND_EXACT" or bound.target_fingerprint!=fingerprint
        or bound.cover_state!="BOUND_EXACT" or bound.cover_sha256!=expected_cover_hash
        or bound.cover_required is not True):
        raise BatchSystemicStop("BATCH_EXACT_COVER_BINDING_READBACK_DRIFT")
    fact_refs=tuple(sorted(master.snapshot.facts))
    spec={"opportunity_id":opp,"vacancy_id":vid,"title":title,"operation":"SET_EXACT_TARGET_TITLE",
          "master_hash":MASTER_HASH,"fact_refs":fact_refs}
    counts={"experience":len(observed.resume.experience),"skills":len(observed.resume.skills),
            "courses":len(observed.resume.courses),"education":len(observed.resume.education),
            "languages":len(observed.resume.languages)}
    report={"opportunity_id":opp,"vacancy_id":vid,"title":title,
            "fingerprint":fingerprint,"full_visible_hash":checked.full_visible_resume_hash,
            "canonical_full_visible_hash":full_visible_resume_hash(canonical.resume),
            "master_hash":MASTER_HASH,"canonical_fingerprint":CANONICAL_FINGERPRINT,
            "fact_refs":fact_refs,"spec_hash":stable_hash(spec),"created":created,
            "counts":counts,"verification":"FULL_VISIBLE_VERIFIED",
             "cover_required":True,"cover":accepted_cover,
            "cover_sha256":expected_cover_hash,
            "cover_binding":"BOUND_EXACT","cover_bindable":True,
            "seconds":round(time.monotonic()-started,3)}
    # Append-only unique proof avoids Windows/AV locks on a previous
    # immutable prepared receipt; never overwrite an earlier proof.
    stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    receipt_path=_root()/(opp+"-"+vid+"-"+stamp+".prepared.json")
    _write(receipt_path,report)
    report["local_receipt_path"]=str(receipt_path)
    return report


def run_from_receipts(*,snapshot_file:Path, freshness_file:Path, forms_file:Path,
                      output_file:Path, installed_root:Path, covers_file:Path,
                      allowed_opps:tuple[str,...], max_ready:int=8) -> dict:
    from .batch_execution import BatchOptions, _local_eligible, exact_vacancy_id, _fresh_date
    BatchOptions(opps=allowed_opps,mode="PREPARE_ONLY",max_ready=max_ready).validate()
    snapshot=json.loads(snapshot_file.read_text(encoding="utf8"))
    freshness=json.loads(freshness_file.read_text(encoding="utf8"))
    forms=json.loads(forms_file.read_text(encoding="utf8"))
    if (
        snapshot.get("source")!="GOOGLE_SHEETS_CONNECTOR_LIVE_READ"
        or snapshot.get("spreadsheet_id")!="EXAMPLE_PIPELINE_SPREADSHEET_ID"
        or snapshot.get("sheet")!="Pipeline"
        or len(freshness.get("rows",[])) != 13
        or freshness.get("stop_reason")
        or len(forms.get("rows",[]))!=13
        or forms.get("stop_reason")
    ):
        raise BatchSystemicStop("UNTRUSTED_OR_INCOMPLETE_RECEIPTS")
    known=[x["opportunity_id"] for x in freshness["rows"]]
    if known != [x["opportunity_id"] for x in forms["rows"]]:
        raise BatchSystemicStop("CURRENT_RECEIPT_SCOPE_DRIFT")
    if not set(allowed_opps).issubset(set(known)):
        raise BatchSystemicStop("OPP_SUBSET_OUTSIDE_AUTHORIZED_CANDIDATES")
    started=time.monotonic()
    result={"schema_version":1,"mode":"PREPARE_ONLY","run_id":"issue135-20261008-p1-repaired",
            "opps":list(allowed_opps),"results":[],"systemic_stop":None,
            "ready":0,"prepared_fork_count":0,"skipped":0,"blocked":0,
            "submits":0,"applicationlog_writes":0,"pipeline_sent_writes":0}
    def checkpoint():
        result["elapsed_seconds"]=round(time.monotonic()-started,3)
        _write(output_file,result)
    row_index={}
    for row in snapshot["records"]:
        row_index.setdefault(row["opportunity_id"],[]).append(row)
    if any(len(row_index.get(opp,[]))!=1 for opp in allowed_opps):
        raise BatchSystemicStop("PIPELINE_ID_NOT_UNIQUE")
    master=load_issue130_master_projection()
    if not master.resume or not master.snapshot.facts:
        raise BatchSystemicStop("MASTER_PROJECTION_INCOMPLETE")
    covers=load_covers(covers_file,freshness=freshness,master=master)
    with temporary_exact_extension(installed_root) as synced:
        print("EXTENSION_SYNC_MATCHED",synced["source_hash"],flush=True)
        try:
            canonical,_=_canonical_verified(master)
            for fresh,form in zip(freshness["rows"],forms["rows"]):
                opp=fresh["opportunity_id"]
                if opp not in allowed_opps:
                    continue
                row=row_index[opp][0]
                began=time.monotonic()
                item={"opportunity_id":opp,"vacancy_id":fresh["vacancy_id"],
                      "status":"BLOCKED_ITEM_LOCAL","reason":"UNCLASSIFIED"}
                try:
                    if opp in snapshot["applicationlog_opportunity_ids"] or row.get("sent_date"):
                        item.update(status="SKIPPED_ALREADY_SUBMITTED",reason="APPLICATIONLOG_OR_SENT_DATE")
                    elif reason:=_local_eligible(row):
                        item.update(status="SKIPPED_NOT_ELIGIBLE",reason=reason)
                    elif exact_vacancy_id(row)!=fresh["vacancy_id"]:
                        raise BatchSystemicStop("LIVE_PIPELINE_VACANCY_MISMATCH")
                    elif fresh.get("evidence_status")!="LIVE":
                        item.update(status="SKIPPED_NOT_ELIGIBLE",reason="VACANCY_NOT_LIVE")
                    elif form.get("status")!="ELIGIBLE":
                        if form.get("status")=="STOPPED_SYSTEMIC":
                            raise BatchSystemicStop("HH_FORM_SYSTEMIC:"+str(form.get("reason")))
                        item.update(status=form.get("status","BLOCKED_ITEM_LOCAL"),
                                    reason=str(form.get("reason")))
                    elif result["prepared_fork_count"]>=max_ready:
                        item.update(status="SKIPPED_NOT_ELIGIBLE",reason="READY_CAP_REACHED")
                    else:
                        _fresh_date(fresh)
                        cover,_=require_cover(opp,row,form,covers)
                        prepared=prepare(opp,fresh,form,{**row,"cover":cover,"editorial_review":covers[opp]["editorial_review"]},canonical,master)
                        item.update(status="FORK_VERIFIED_PENDING_SHEETS",
                                    reason="STRICT_FULL_VISIBLE_PREPARED_NOT_READY",
                                    prepared=prepared)
                        result["prepared_fork_count"]+=1
                except BatchItemBlock as exc:
                    item.update(status="BLOCKED_ITEM_LOCAL",reason=str(exc))
                except HHApplicationSurfaceError as exc:
                    if exc.code.startswith("ITEM_"):
                        item.update(status="BLOCKED_ITEM_LOCAL",reason=exc.code)
                    else:
                        item.update(status="STOPPED_SYSTEMIC",reason=exc.code)
                        result["systemic_stop"]=exc.code
                except BatchSystemicStop as exc:
                    item.update(status="STOPPED_SYSTEMIC",reason=str(exc))
                    result["systemic_stop"]=str(exc)
                except Exception as exc:
                    item.update(status="STOPPED_SYSTEMIC",reason="UNEXPECTED:"+type(exc).__name__+":"+str(exc)[:250])
                    result["systemic_stop"]=item["reason"]
                item["seconds"]=round(time.monotonic()-began,3)
                result["results"].append(item)
                result["skipped"]+=int(item["status"].startswith("SKIPPED"))
                result["blocked"]+=int(item["status"]=="BLOCKED_ITEM_LOCAL")
                checkpoint()
                print(json.dumps({k:v for k,v in item.items() if k!="prepared"},ensure_ascii=True),flush=True)
                if result["systemic_stop"]:
                    break
        finally:
            checkpoint()
    print("EXTENSION_RESTORED_EXACT",flush=True)
    return result

def main()->int:
    p=argparse.ArgumentParser(description="Actual strict HH batch fork preparation; no submission")
    p.add_argument("--mode",choices=("PLAN_ONLY","PREPARE_ONLY"),default="PLAN_ONLY")
    p.add_argument("--snapshot",type=Path,required=True)
    p.add_argument("--freshness",type=Path,required=True)
    p.add_argument("--forms",type=Path,required=True)
    p.add_argument("--covers",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--installed-root",type=Path,required=True)
    p.add_argument("--opps",required=True,help="Exact comma-separated OPP scope")
    p.add_argument("--max-ready",type=int,default=8)
    args=p.parse_args()
    scope=tuple(args.opps.split(","))
    if args.mode=="PLAN_ONLY":
        from .batch_execution import BatchOptions, ReceiptBackend, run_batch
        try:
            result=run_batch(
                BatchOptions(opps=scope,mode="PLAN_ONLY",max_ready=args.max_ready),
                ReceiptBackend(
                    json.loads(args.snapshot.read_text(encoding="utf8")),
                    json.loads(args.freshness.read_text(encoding="utf8")),
                    json.loads(args.forms.read_text(encoding="utf8")),
                ),
            )
            _write(args.output,result)
        except Exception as exc:
            print("STOPPED_SAFE:"+type(exc).__name__+":"+str(exc)[:250],flush=True)
            return 2
        print(json.dumps({k:v for k,v in result.items() if k!="items"},ensure_ascii=True))
        return 0
    try:
        result=run_from_receipts(snapshot_file=args.snapshot,freshness_file=args.freshness,
            forms_file=args.forms,output_file=args.output,
            installed_root=args.installed_root,covers_file=args.covers,
            allowed_opps=scope,max_ready=args.max_ready)
    except Exception as exc:
        print("STOPPED_SAFE:"+type(exc).__name__+":"+str(exc)[:250],flush=True)
        return 2
    print(json.dumps({k:v for k,v in result.items() if k!="results"},ensure_ascii=True))
    return 2 if result["systemic_stop"] else 0

if __name__=="__main__":
    raise SystemExit(main())
