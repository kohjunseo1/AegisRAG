"""Local query preparation v1. No retrieval, identity approval, or egress.
The caller supplies an ACL-scoped token/region lookup, not global existence.
A local candidate requires downstream condition, ownership and ACL validation.
Never log result.output, candidate keys, raw text, or unexpected exceptions.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import hmac
import os
import re
from .s2_pseudonymizer import (
    READY, REVIEW, BLOCKED, REGION_ALIASES, V7_POLICY, prepare_from_detection,
    pseudonymize_local, make_hmac_token, PseudonymizationError,
    canonicalize_address_v22,
)
from .s2_numeric_recovery import NUMERIC, plans

# Reuse the V6 region hierarchy (province + city/district + optional subdistrict).
_PROVINCES="|".join(re.escape(x) for x in sorted(REGION_ALIASES,key=len,reverse=True))
_REGION=re.compile(rf"(?<![가-힣])(?P<province>{_PROVINCES})\s+(?P<city>[가-힣0-9]{{1,12}}(?:시|군|구))(?=$|\s|[,.(]|에|의|에서|관련|거주)")
_SUB=re.compile(r"\s+(?P<sub>[가-힣0-9]{1,12}(?:구|군))(?=$|\s|[,.(]|에|의|에서|관련|거주)")
RECOVERABLE={"invalid_number_value","invalid_phone_value","invalid_account_value"}
MESSAGES={
    "address":"어떤 지역이나 주소의 정보를 찾으시는지 조금 더 구체적으로 알려주시겠어요?",
    "person":"어떤 분의 정보를 찾으시는지 이름이나 업무 관련 단서를 확인해 주세요.",
    "numeric":"번호의 종류나 입력 형식을 확인해 주세요. 다른 업무 관련 단서를 알려주셔도 됩니다.",
    "generic":"질문의 검색 대상을 정확히 확인하기 어렵습니다. 찾으시는 정보나 업무 조건을 조금 더 구체적으로 알려주세요.",
    "error":"현재 질문을 안전하게 처리하지 못했습니다. 다시 시도해 주세요.",
    "invalid":"질문을 다시 입력해 주세요.",
}
@dataclass(frozen=True,repr=False)
class QueryDecision:
    status:str
    reason:str
    answer:str|None=None
    output:object|None=None
    region_keys:tuple[str,...]=()
    external_transfer_approved:bool=False
    diagnostic_code:str|None=None
    # SEARCH_READY/RECOVERED_LOCAL are NOT retrieval or answer authorization.

def clarify(kind,reason):
    return QueryDecision("CLARIFY",reason,MESSAGES[kind])

def _key(key,path):
    return "region_v1_"+hmac.new(key,b"AEGISRAG:REGION:V1\x00"+path.encode(),hashlib.sha256).hexdigest()[:24]

def region_paths(text):
    out=[]
    for m in _REGION.finditer(text):
        base=REGION_ALIASES[m.group("province")]+"/"+m.group("city")
        sub=_SUB.match(text,m.end()) if m.group("city").endswith("시") else None
        out.append((m.start(),sub.end() if sub else m.end(),base+"/"+sub.group("sub") if sub else base))
    return out

def query_region_paths(text):
    paths=region_paths(text)
    if os.getenv("AEGIS_V7_QUERY_RECOVERY_V8")!="1":return paths
    # An otherwise ambiguous metropolitan abbreviation can be used only
    # with an explicit district suffix, and later an observed scoped key.
    # No standalone city expansion and no change to stored region keys.
    aliases={v.removesuffix("광역시"):v for v in set(REGION_ALIASES.values())
             if v.endswith("광역시") and v.removesuffix("광역시") not in REGION_ALIASES}
    if not aliases:return paths
    pattern="|".join(re.escape(x) for x in sorted(aliases,key=len,reverse=True))
    rx=re.compile(rf"(?<![가-힣])(?P<metro>{pattern})\s+(?P<district>[가-힣0-9]{{1,12}}구)(?=$|\s|[,.(]|에|의|에서|관련|거주)")
    # Never reinterpret a municipality explicitly qualified by a province.
    for m in rx.finditer(text):
        if re.search(r"(?:[가-힣]+도|경기|경남|경북|충남|충북|전남|전북|강원)\s*$",text[:m.start()]):continue
        if any(a<m.end() and m.start()<b for a,b,_ in paths):continue
        paths.append((m.start(),m.end(),aliases[m.group("metro")]+"/"+m.group("district")))
    return sorted(paths)

# Exact, role-marked name recovery from the existing ACL-scoped value index.
# The role is grammatical context only, never proof of identity or ownership.
_ROLE_WORD=r"(?:고객(?:님)?|직원|담당자|신청인|계약자|수취인)"
_NAME_WORD=r"(?P<name>[가-힣]{2,4})"
_ROLE_BEFORE=re.compile(rf"(?<![가-힣]){_ROLE_WORD}[ \t]+{_NAME_WORD}(?![가-힣])")
_ROLE_AFTER=re.compile(rf"(?<![가-힣]){_NAME_WORD}[ \t]+{_ROLE_WORD}(?![가-힣])")

def recover_role_name(text,dec,meta,*,key,lookup):
    if dec.status!="SEARCH_READY" or dec.output is None or dec.region_keys or dec.output.safe_token_manifest:
        return dec
    if meta.get("review_events") or meta.get("unmapped_non_o_uncovered_tokens")!=0 or query_region_paths(text):
        return dec
    # Reject multi-target and mixed identifier-shaped questions rather than
    # silently inventing a single name condition. Do not use gold or raw docs.
    if re.search(r"[0-9@]",text):return dec
    spans={m.span("name") for rx in (_ROLE_BEFORE,_ROLE_AFTER) for m in rx.finditer(text)}
    # Prefix/suffix grammatical patterns can overlap when a role appears
    # between two ordinary words. Require exactly one scoped exact match.
    matches=[]
    for a,b in sorted(spans):
        tok,_=make_hmac_token(key,"person",text[a:b])
        if lookup(tok):matches.append((a,b))
    if len(matches)!=1:return dec
    a,b=matches[0];span=dict(start=a,end=b,label="person")
    jobs=dec.output.replacement_intervals
    if any(overlaps(a,b,j) and not a<=j["start"]<j["end"]<=b for j in jobs):return dec
    # Preserve all prior protections, including role intervals. A previous
    # residual contained in the exact matched name can become a typed token.
    if any(overlaps(a,b,j) and j["kind"]=="role" for j in jobs):return dec
    masks=[dict(start=j["start"],end=j["end"]) for j in jobs]+[dict(start=a,end=b)]
    roles=[dict(start=j["start"],end=j["end"]) for j in jobs if j["kind"]=="role"]
    try:
        output=pseudonymize_local(text,dict(decision=READY,entities=[span],
            entities_for_pseudonymization=[span],mask_intervals=masks,
            redaction_intervals=roles),hmac_key=key,include_vault_records=True)
    except PseudonymizationError:return dec
    return QueryDecision("RECOVERED_LOCAL","observed_role_name",output=output)

def document_region_keys(text,manifest,key):
    out=set()
    for e in manifest:
        if e["label"]!="address":continue
        value=canonicalize_address_v22(text[e["start"]:e["end"]])
        for a,b,p in region_paths(value):
            if a!=0:continue
            out.add(_key(key,p))
            if p.count("/")==2:out.add(_key(key,p.rsplit("/",1)[0]))
    return tuple(sorted(out))

def overlaps(a,b,e):
    return a<e["end"] and e["start"]<b

def _review_kind(events):
    labels={e.get("label") for e in events}
    if labels=={"address"}:return "address"
    if labels=={"person"}:return "person"
    if labels and labels<=set(NUMERIC):return "numeric"
    return "generic"

def _rebuild(text,typed,meta,key):
    # Preserve the entire original protection union. Never fake a new model
    # receipt, unmask an audit span or approve egress.
    from .v7_protection_policy import effective_masks
    return pseudonymize_local(text,dict(decision=READY,entities=typed,
        entities_for_pseudonymization=typed,mask_intervals=effective_masks(text,typed,meta),
        redaction_intervals=[]),hmac_key=key,include_vault_records=True)

def region_recovery(text,typed,meta,key,lookup,region_lookup):
    """Only locally observed region keys; do not silently drop a detailed
    address or other identity condition. Expand protection, never unmask."""
    from .s2_project_projection import has_address_detail
    from .v7_protection_policy import effective_masks
    paths=query_region_paths(text)
    if len(paths)!=1 or meta.get("unmapped_non_o_uncovered_tokens")!=0:return None
    a,b,path=paths[0];k=_key(key,path)
    if not region_lookup(k) or has_address_detail(text[b:]):return None
    events=meta["review_events"]
    if not isinstance(events,list) or any(not isinstance(e,dict) or type(e.get("start")) is not int or type(e.get("end")) is not int for e in events):return None
    if any(e.get("label")!="address" or not a<=e["start"]<e["end"]<=b for e in events):return None
    within=[e for e in typed if overlaps(a,b,e)]
    if any(e["label"]!="address" or not a<=e["start"]<e["end"]<=b for e in within):return None
    if not within and not events:return None
    # An observed exact address token is more specific; preserve it.
    if any(lookup(make_hmac_token(key,"address",text[e["start"]:e["end"]])[0]) for e in within):return None
    retained=[e for e in typed if e not in within]
    if any(e["label"]=="address" or not lookup(make_hmac_token(key,e["label"],text[e["start"]:e["end"]])[0]) for e in retained):return None
    output=pseudonymize_local(text,dict(decision=READY,entities=retained,
        entities_for_pseudonymization=retained,
        mask_intervals=effective_masks(text,typed,meta)+[dict(start=a,end=b)],
        redaction_intervals=[]),hmac_key=key,include_vault_records=True)
    return QueryDecision("RECOVERED_LOCAL","observed_region_condition",output=output,region_keys=(k,))

def _plan(text,typed,meta,key,lookup,region_lookup):
    base=prepare_from_detection(text,typed,meta,hmac_key=key,include_vault_records=True)
    if base.decision==BLOCKED and base.reason not in RECOVERABLE:
        if base.reason in {"invalid_text","reserved_marker_in_input","invalid_email_value"}:
            return QueryDecision("INVALID_INPUT",base.reason,MESSAGES["invalid"])
        return QueryDecision("ERROR",base.reason,MESSAGES["error"])
    if os.getenv("AEGIS_V7_REGION_QUERY_V2")=="1" and (base.decision==READY or base.decision==REVIEW and base.reason=="detector_review"):
        recovery=region_recovery(text,typed,meta,key,lookup,region_lookup)
        if recovery is not None:return recovery
    if base.decision==REVIEW:
        events=meta["review_events"]
        if meta["unmapped_non_o_uncovered_tokens"] or not events:
            return clarify("generic","unmapped_or_unknown_review")
        if any(type(e.get("start")) is not int or type(e.get("end")) is not int
               or not 0<=e["start"]<e["end"]<=len(text) for e in events):
            return QueryDecision("ERROR","bad_review_offsets",MESSAGES["error"])
        if _review_kind(events)=="address":
            # Only an observed full regional hierarchy, exact ACL-scoped key,
            # and all unresolved spans inside that hierarchy. No unmasking.
            paths=query_region_paths(text)
            if len(paths)!=1:
                return clarify("address","ambiguous_region_conditions")
            matches=[(a,b,_key(key,p)) for a,b,p in paths
                     if all(a<=e["start"]<e["end"]<=b for e in events)
                     and not any(overlaps(a,b,e) for e in typed)]
            if len(matches)==1 and region_lookup(matches[0][2]):
                a,b,k=matches[0]
                # Restrict this recovery to a region-only PII condition.
                # Other typed identifiers need the later joint-condition resolver.
                if not typed:
                    output=_rebuild(text,typed,meta,key)
                    return QueryDecision("RECOVERED_LOCAL","region_candidate",output=output,region_keys=(k,))
        return clarify(_review_kind(events),"unresolved_detector_review")
    # Only a validated READY result or a recognized numeric conversion failure
    # can reach the recovery planner. Other failures never bypass the gate.
    ps=plans(text,typed,[],key=key,lookup=lookup)
    if any(p.status=="CLARIFY" for p in ps):
        return clarify("numeric","numeric_condition_unresolved")
    # Fail closed on number shapes outside the planner (masked/foreign etc.)
    # unless an exact typed key exists; no new type inference for those shapes.
    for e in typed:
        if e["label"] not in NUMERIC:continue
        if any(p.start<=e["start"]<e["end"]<=p.end for p in ps):continue
        try:t,_=make_hmac_token(key,e["label"],text[e["start"]:e["end"]])
        except PseudonymizationError:return clarify("numeric","unsupported_numeric_value")
        if not lookup(t):return clarify("numeric","unsupported_numeric_unmatched")
    changes=[p for p in ps if p.status=="CANDIDATE"]
    if changes:
        revised=[e for e in typed if not any(overlaps(p.start,p.end,e) for p in changes)]
        revised.extend(dict(start=p.start,end=p.end,label=p.label) for p in changes)
        # Source union must still cover every character in new spans.
        # pseudonymize_local rejects otherwise, including uncovered separators.
        output=_rebuild(text,sorted(revised,key=lambda e:e["start"]),meta,key)
        return QueryDecision("RECOVERED_LOCAL","numeric_candidate",output=output)
    if base.decision!=READY:return clarify("numeric","numeric_conversion_failed")
    return QueryDecision("SEARCH_READY","local_prepared",output=base.output)

def prepare_query(text,typed,meta,*,key,lookup,region_lookup=lambda _:False):
    try:return _plan(text,typed,meta,key,lookup,region_lookup)
    except PseudonymizationError as exc:
        # Internal fixed error code only, never a raw exception or value.
        code=str(exc)
        safe=code if re.fullmatch(r"[a-z_]{1,80}",code) else "unknown"
        return QueryDecision("CLARIFY","recovery_protection_failed",MESSAGES["generic"],diagnostic_code=safe)
    except Exception:
        return QueryDecision("ERROR","query_processing_failed",MESSAGES["error"])

def from_detector(text,detector,*,key,lookup,region_lookup=lambda _:False):
    if not isinstance(text,str) or not text.strip():
        return QueryDecision("INVALID_INPUT","invalid_text",MESSAGES["invalid"])
    try:typed,meta=detector.detect(text)
    except Exception:return QueryDecision("ERROR","detector_failed",MESSAGES["error"])
    return prepare_query(text,typed,meta,key=key,lookup=lookup,region_lookup=region_lookup)

def self_test():
    key=b"x"*32
    def meta(typed,masks=None,events=None):
        masks=typed if masks is None else masks;events=events or []
        return dict(policy=V7_POLICY,source="v7_context_validated",deployment_approved=False,
                    status=REVIEW if events else READY,review_events=events,review=events,
                    audit_events=[],entities=typed,raw_spans=typed,core_mask_intervals=masks,
                    mask_intervals=masks,uncertainty_candidates=events,unmapped_non_o_uncovered_tokens=0)
    def run(text,typed,md=None,tokens=(),regions=()):
        return prepare_query(text,typed,md or meta(typed),key=key,lookup=set(tokens).__contains__,
                             region_lookup=set(regions).__contains__)
    v="0000000000000";t,_=make_hmac_token(key,"resident_registration_number",v)
    a,_=make_hmac_token(key,"account_number",v)
    typed=[dict(start=0,end=2,label="card_number"),dict(start=2,end=13,label="resident_registration_number")]
    r=run(v,typed,tokens=[t]);assert r.status=="RECOVERED_LOCAL" and r.output.sanitized_text==t
    assert run(v,typed,tokens=[t,a]).status=="CLARIFY"
    assert run(v,typed).status=="CLARIFY"
    assert run(v,typed,meta(typed,[]),tokens=[t]).status=="ERROR"
    assert run("일반 업무 기준",[]).status=="SEARCH_READY"
    assert run("<PERSON_fake>",[]).status=="INVALID_INPUT"
    text="서울 강남구 상담 사례";ev=[dict(start=3,end=6,label="address",source="test")]
    m=meta([],ev,ev);k=_key(key,REGION_ALIASES["서울"]+"/강남구")
    r=run(text,[],m,regions=[k]);assert r.status=="RECOVERED_LOCAL" and "강남구" not in r.output.sanitized_text
    assert run(text,[],m).status=="CLARIFY"
    assert run(text,[],{**m,"unmapped_non_o_uncovered_tokens":1},regions=[k]).status=="CLARIFY"
    assert not r.external_transfer_approved
    # A typed region and its review fragment may be converted only to an
    # existing regional key; a detailed address is never broadened.
    e=dict(start=0,end=6,label="address")
    assert region_recovery(text,[e],meta([e],[e],ev),key,lambda _:False,lambda x:x==k).region_keys==(k,)
    assert region_recovery(text,[e],meta([e],[e],[ev]),key,lambda _:False,lambda x:x==k) is None
    assert region_recovery(text,[],m,key,lambda _:False,lambda _:False) is None
    detail="서울 강남구 가상로 25 상담 사례"
    assert region_recovery(detail,[],m,key,lambda _:False,lambda x:x==k) is None
    # Exact role match is local and only adds protection. No fallback for
    # a bare name-like word, an unknown value or competing name conditions.
    sample="고객 가상인 건만 보여줘";base=run(sample,[])
    tok,_=make_hmac_token(key,"person","가상인")
    r=recover_role_name(sample,base,meta([]),key=key,lookup=lambda t:t==tok)
    assert r.reason=="observed_role_name" and "가상인" not in r.output.sanitized_text
    assert r.output.safe_token_manifest[0]["token"]==tok and not r.external_transfer_approved
    assert recover_role_name(sample,base,meta([]),key=key,lookup=lambda _:False) is base
    sample="가상인 처리 기록";base=run(sample,[])
    assert recover_role_name(sample,base,meta([]),key=key,lookup=lambda t:t==tok) is base
    sample="고객 가상인 직원 다른이";base=run(sample,[])
    other,_=make_hmac_token(key,"person","다른이")
    assert recover_role_name(sample,base,meta([]),key=key,lookup=lambda t:t in (tok,other)) is base
    old=os.environ.get("AEGIS_V7_QUERY_RECOVERY_V8")
    try:
        os.environ["AEGIS_V7_QUERY_RECOVERY_V8"]="1"
        assert query_region_paths("광주 서구 고객")==[(0,5,"광주광역시/서구")]
        assert not query_region_paths("광주 고객")
        assert not query_region_paths("경기 광주 서구 고객")
    finally:
        if old is None:os.environ.pop("AEGIS_V7_QUERY_RECOVERY_V8",None)
        else:os.environ["AEGIS_V7_QUERY_RECOVERY_V8"]=old
    print("QUERY_CONTROLLER_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
