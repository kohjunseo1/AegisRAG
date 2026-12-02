"""Synthetic append replay against the real A187 RE/ER candidate pipeline.

Fixture spans are supplied, not NER predictions. Fit uses frozen Synth2 only.
Score new F2 rows locally, reuse baseline F2 only with manifest parity, and
recompute the complete RE/ER graph for each scope. No DB writes or serving.
"""
import argparse
from collections import defaultdict
from itertools import combinations
import hashlib
import json
import os
from pathlib import Path
import tempfile
from .v7_er_final_policy import need, pair, atomic_json, row_manifest, resolve, snapshot, transition

def emit(tag,**kw):
    print(tag,json.dumps(kw,ensure_ascii=False,sort_keys=True),flush=True)

def fixtures(rows, token):
    source={d:(t,es) for d,t,es in rows}
    def occurrences(d,lab):
        t,es=source[d]
        return [(e,t[e["start"]:e["end"]]) for e in es if e["label"]==lab]
    def first(d,lab):
        xs=occurrences(d,lab);need(bool(xs),"FIXTURE_SOURCE_"+lab.upper())
        return xs[0]
    # Source selection is TEST construction only. No source IDs are passed
    # to the production decision rules, and no gold IDs are used to build fixtures.
    e,n=first("H0168","person")
    anchor_b=("H0168",e["start"],e["end"])
    norm=token(None,"person",n)[1]
    aa=[e for e,v in occurrences("H0004","person") if token(None,"person",v)[1]==norm]
    need(len(aa)>=1,"FIXTURE_SAME_NAME")
    anchor_a=("H0004",aa[0]["start"],aa[0]["end"])
    _,pa=first("H0004","phone_number");_,pb=first("H0168","phone_number")
    _,ad_a=first("H0045","address");_,ad_b=first("H0168","address")
    need(token(None,"phone_number",pa)[0]!=token(None,"phone_number",pb)[0],"FIXTURE_CONTACT_COLLISION")
    need(token(None,"address",ad_a)[0]!=token(None,"address",ad_b)[0],"FIXTURE_ADDRESS_COLLISION")
    used=defaultdict(set)
    for d,t,es in rows:
        for e in es:used[e["label"]].add(token(None,e["label"],t[e["start"]:e["end"]])[0])
    def unique(lab,options):
        for v in options:
            k=token(None,lab,v)[0]
            if k not in used[lab]:used[lab].add(k);return v
        raise RuntimeError("FIXTURE_NO_UNIQUE_VALUE")
    new_name=unique("person",["차다온","서가람","문해온","윤새봄","박다온"])
    pc=unique("phone_number",[f"010-9876-{i:04d}" for i in range(9000,9999)])
    pd=unique("phone_number",[f"010-9875-{i:04d}" for i in range(9000,9999)])
    ac=unique("address",[f"서울특별시 가상구 모의로 {i}" for i in range(901,999)])
    ad=unique("address",[f"부산광역시 가상구 검증로 {i}" for i in range(901,999)])
    # Identical document templates for distinct people deliberately stress
    # template similarity as an unsafe stand-alone identity criterion.
    specs=[
        ("H9001","existing_a",n,pa,ad_a,anchor_a),
        ("H9002","existing_b",n,pb,ad_b,anchor_b),
        ("H9003","new_unique",new_name,pd,ad,None),
        ("H9004","new_homonym",n,pc,ac,None),
        ("H9005","new_unique",new_name,pd,ad,None),
        ("H9006","new_homonym",n,pc,ac,None),
    ]
    out=[];expected={}
    for i,(did,kind,name,phone,address,anchor) in enumerate(specs):
        need(did not in source,"FIXTURE_ID_COLLISION")
        text="가맹점 정보 변경 요청서\n";es=[]
        for field,lab,val in (("대표자","person",name),("사업장 주소","address",address),
                              ("대표자 연락처","phone_number",phone)):
            text+=field+": ";s=len(text);text+=val
            es.append(dict(label=lab,start=s,end=len(text)));text+="\n"
        text+="변경 사항: 등록 정보 확인 및 갱신\n"
        out.append((did,text,es))
        expected[did]=dict(kind=kind,source_mention=anchor,
                           mention=(did,es[0]["start"],es[0]["end"]))
    return out,expected

def probabilities_by_occurrence(manifest, mapping, probs):
    need(len(probs)==len(mapping),"F2_COUNT")
    result={}
    for v,(i,sig) in manifest.items():
        pp=[float(x) for x in probs[i]]
        need(len(pp)==len(mapping[i][1]) and all(0<=x<=1 for x in pp),"F2_SHAPE")
        result[v]=(sig,pp)
    return result

def select_probs(manifest,mapping,store):
    out=[None]*len(mapping)
    for v,(i,sig) in manifest.items():
        need(v in store and store[v][0]==sig,"F2_SIGNATURE_DRIFT")
        out[i]=store[v][1]
    need(all(x is not None for x in out),"F2_COVERAGE")
    return out

def self_test():
    m=("X","phone_number",10,20);n=("Y","phone_number",10,20)
    a={m:(0,"a"),n:(1,"b")}
    mapping={0:(m,[("X",0,3)],[]),1:(n,[("Y",0,3)],[])}
    store=probabilities_by_occurrence(a,mapping,[[.1],[.9]])
    need(select_probs({n:(0,"b"),m:(1,"a")},mapping,store)==[[.9],[.1]],"REINDEX")
    try:select_probs({m:(0,"changed")},{0:mapping[0]},store)
    except RuntimeError:pass
    else:raise AssertionError("DRIFT_NOT_REJECTED")
    emit("V7_APPEND_SELF_TEST_PASS")

def run(a):
    from . import v7_reer_bridge as J,v7_reer_eval as V
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    import benchmark_a187_finish as Z
    import benchmark_a187_scope as S
    from threadpoolctl import threadpool_limits
    B,H,G,I,F,P,D,C,R,E=S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
    need(V.sha(a.documents)==V.DOC_SHA and C.SHA==J.DATA_SHA and
         J.sha(a.checkpoint/"best.safetensors")==C.CK,"SOURCE_HASH")
    policies=json.loads((a.checkpoint/"policies.json").read_text())
    locked=dict(policies["unique_alias"])
    need(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"LOCKED_POLICIES")
    model={"locked_policies":policies}
    payload=json.loads(J.locate_payload(a.data).read_text())
    need(payload["base_revision"]==J.REV and payload["source_revision"]==E.REV,"PINNED_PAYLOAD")
    rows,key,ready=J.read_detected(a.documents)
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready and
         all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE_DRIFT")
    ref=bundle["candidates"]["rank_guard_holder"]
    rg=[set(map(tuple,g)) for g in ref["groups"]]
    rl={tuple(x["occurrence"]):tuple(sorted(map(tuple,x["mentions"]))) for x in ref["links"]}
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
    from .v7_homonym_audit import audit
    extra,expected=fixtures(rows,token)
    fullrows=sorted(rows+extra,key=lambda x:x[0])
    emit("V7_APPEND_FIXTURES",baseline_docs=len(rows),new_docs=len(extra),
         scenarios=[expected[d]["kind"] for d,_,_ in extra],synthetic_spans=True)
    with threadpool_limits(limits=a.threads):
        fit=J.train_gb(a,payload,model,own,token,refine,nodes_for,t4,suffix,S)
        d,b,docs,mapping=J.build(rows,own,t4,token,refine,nodes_for,suffix,model,B)
        full=row_manifest(docs,mapping)
        fingerprint=hashlib.sha256(json.dumps(dict(rows=sorted((v,sig) for v,(_,sig) in full.items()),
            checkpoint=C.CK,base=J.REV,train=C.SHA,policy=policies,pin=J.PIN,
            source={p.name:J.sha(p) for p in sorted(a.source.glob("*.py"))},bridge=J.sha(Path(J.__file__))),
            ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        cache=json.loads(a.score_cache.read_text())
        need(cache["fingerprint"]==fingerprint,"F2_CACHE_DRIFT")
        store=probabilities_by_occurrence(full,mapping,cache["probabilities"])
        _,_,edocs,emapping=J.build(extra,own,t4,token,refine,nodes_for,suffix,model,B)
        emit("V7_APPEND_F2_START",documents=len(edocs),relation_rows=len(emapping))
        eprobs=B.score(a,payload,edocs)
        newstore=probabilities_by_occurrence(row_manifest(edocs,emapping),emapping,eprobs)
        need(not set(store)&set(newstore),"NEW_OCCURRENCE_COLLISION")
        store.update(newstore)
        emit("V7_APPEND_F2_COMPLETE",new_rows=len(newstore),baseline_rows=len(full))
        def infer(scope, label):
            dd,bb,ds,mp=J.build(scope,own,t4,token,refine,nodes_for,suffix,model,B)
            probs=select_probs(row_manifest(ds,mp),mp,store)
            ranked=B.fill(dd,mp,probs)
            nn,ps,fs=C.design(dd,bb,suffix,"confidence")
            sc=C.scores_for(fit,(nn,ps,fs)) if ps else {}
            _,_,flags=D.repair(dd,ranked,suffix)
            flags["union"].update(set(dd["attrs"])-set(ranked))
            ev=F.Fusion(dd,suffix,flags["union"],nn,sc=sc,t=.3)
            screen=P.local_links(dd,bb,ev)["screened"];best=R.proposals(dd,"best_f1")
            strong,blocked,holder,_=S.occurrence_rules(dd,own,token,refine)
            links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
            h=E.cluster(nn,sc,.5,True);f=H.features(dd);obs=Z.filtered_evidence(dd,links,ev)
            groups,_=Z.graph(nn,sc,h,f,obs,.35,"rank",suffix)
            gs=[set(g) for g in groups.values()]
            ls={v:tuple(sorted(ms)) for v,ms in links.items()}
            V.validate(gs,ls,set(dd["nodes"]),dd["attrs"])
            if label=="baseline":
                need(set(map(frozenset,gs))==set(map(frozenset,rg)) and ls==rl,"FROZEN_PARITY")
            names={};profiles={}
            for did,text,es in scope:
                for e in es:
                    if e["label"]=="person":
                        x,y=e["start"],e["end"];m=(did,x,y)
                        names[m]=token(None,"person",text[x:y])[1]
                        profiles[m]=profile(text,x,y)
            scores={pair(*p):float(v) for p,v in sc.items()}
            core,final=resolve(gs,names,dd["attrs"],ls,scores,V.pairs(dd["local"].values()),scope)
            gg,ll,diag=final
            V.validate(gg,ll,set(names),dd["attrs"])
            rev={did:hashlib.sha256(text.encode()).hexdigest() for did,text,_ in scope}
            need(all(ready[d]==v for d,v in rev.items() if d in ready),"BASE_SOURCE_DRIFT")
            snap=snapshot(key,rev,gs,core,final)
            emit("V7_APPEND_SCOPE_COMPLETE",scope=label,documents=len(scope),groups=len(gg),
                 pending=len(snap["pending"]),f2_recomputed=False,graph_recomputed=True)
            return gg,ll,dd["attrs"],names,profiles,snap
        scopes={
          "baseline":rows,
          "existing_append":sorted(rows+extra[:2],key=lambda x:x[0]),
          "new_people_append":sorted(rows+extra[:4],key=lambda x:x[0]),
          "all_append":fullrows,
          "new_people_first":sorted(rows+extra[2:],key=lambda x:x[0]),
        }
        predictions={label:infer(scope,label) for label,scope in scopes.items()}
    # Freeze all inference before accessing development reference labels.
    prior=json.loads(a.prior.read_text())
    need(prior["snapshot_revision"]==predictions["baseline"][-1]["snapshot_revision"],"PRIOR_SNAPSHOT_DRIFT")
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    need(set(truth)==set(predictions["baseline"][3]),"SPAN_DRIFT")
    ref=json.loads(V.locate_reference(a.reference).read_text())
    need(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REF_SOURCE")
    texts={doc:text for doc,text,_ in fullrows};owner={};gold_attrs={}
    for row in ref["rows"]:
        doc=str(row["doc_id"])
        if doc not in ready:continue
        for e in row["attributes"]:
            v=(doc,e["label"],e["start"],e["end"]);status=e["status"]
            need(status in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REF_STATUS")
            ps={truth[(doc,*m)] for m in e["owner_mentions"]} if status=="PERSON_ASSOCIATED" else set()
            need(status!="PERSON_ASSOCIATED" or len(ps)==1,"REF_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],token(None,v[1],texts[doc][v[2]:v[3]])[0])
    original_truth=dict(truth)
    for did,text,es in extra:
        ex=expected[did];m=ex["mention"]
        pid=truth[ex["source_mention"]] if ex["source_mention"] else "SYNTH_APPEND_"+ex["kind"]
        if ex["source_mention"] is None:need(pid not in original_truth.values(),"TEST_PID_COLLISION")
        truth[m]=pid
        for e in es:
            if e["label"]=="person":continue
            v=(did,e["label"],e["start"],e["end"]);owner[v]=pid
            gold_attrs[v]=(v[1],token(None,v[1],text[v[2]:v[3]])[0])
    need(truth[expected["H9001"]["mention"]]!=truth[expected["H9002"]["mention"]],"TEST_EXISTING_IDENTITIES")
    base=predictions["baseline"];base_pairs=V.pairs(base[0],True)
    base_pending_refs={p["mention_ref"] for p in base[-1]["pending"]}
    base_pending_mentions={(m["document_id"],m["start"],m["end"]) for m in base[-1]["mentions"]
                           if m["mention_ref"] in base_pending_refs}
    results={}
    for label,(gg,ll,attrs,names,profiles,snap) in predictions.items():
        t={m:truth[m] for m in names};ds={d for d,_,_ in scopes[label]}
        o={v:p for v,p in owner.items() if v[0] in ds};ga={v:gold_attrs[v] for v in o}
        z=V.score(gg,ll,t,o,attrs,ga)
        z["homonym"]=audit(names,gg,t,profiles)["same_name_cross_doc_pairs"]
        newpairs=V.pairs(gg,True)
        op={p for p in newpairs if all(m in original_truth for m in p)}
        removed=base_pairs-op;added=op-base_pairs
        old_delta=dict(added_false=sum(original_truth[x]!=original_truth[y] for x,y in added),
                       added_true=sum(original_truth[x]==original_truth[y] for x,y in added),
                       removed_true=sum(original_truth[x]==original_truth[y] for x,y in removed),
                       removed_false=sum(original_truth[x]!=original_truth[y] for x,y in removed))
        loc={m:g for g in gg for m in g};cases=[]
        for did,ex in expected.items():
            m=ex["mention"]
            if m not in t:continue
            g=loc[m];matches={x for x in t if x!=m and t[x]==t[m]}
            wrong={x for x in g if t[x]!=t[m]}
            # No new fixture contains a unique reference to the old ambiguous
            # VOC occurrences. Do not require those mentions to be linked.
            required=matches-base_pending_mentions
            cases.append(dict(doc_id=did,scenario=ex["kind"],correct_links=len((g-{m})&matches),
                              expected_links=len(matches),false_links=len(wrong),
                              required_links=len(required),correct_required_links=len((g-{m})&required),
                              exact_group=not wrong and (g-{m})==matches,
                              attribute_occurrences=sum(v[0]==did for v in attrs),
                              correct_owner_links=sum(v[0]==did and o.get(v)==t[m] and set(ms)=={m} for v,ms in ll.items())))
        # Pending is a snapshot-level status; it is not a confirmed identity.
        pend={x["mention_ref"] for x in snap["pending"]}
        pending_old=sum(x["mention_ref"] in pend and x["document_id"] in ready for x in snap["mentions"])
        delta=transition(base[-1],snap)
        lineage={k:len(v) if isinstance(v,list) else v for k,v in delta.items() if k not in ("from_revision","to_revision")}
        z.update(old_pair_delta=old_delta,new_cases=cases,pending=len(pend),pending_old=pending_old,
                 previously_pending_reclassified=len(base_pending_refs-pend),lineage=lineage)
        results[label]=z
        emit("V7_APPEND_SUMMARY",scope=label,er=z["identity_cross_doc"],homonym=z["homonym"],
             dictionary=z["dictionary_hypothesis_only"],ownership=z["ownership"],mixed_groups=z["mixed_groups"],
             old_pair_delta=old_delta,new_cases=cases,pending=len(pend),pending_old=pending_old,
             previously_pending_reclassified=z["previously_pending_reclassified"])
    strict_pass=all(z["mixed_groups"]==0 and z["old_pair_delta"]["added_false"]==0
                 and z["old_pair_delta"]["removed_true"]==0 and
                 z["previously_pending_reclassified"]==0 and
                 all(x["false_links"]==0 and x["correct_required_links"]==x["required_links"] and
                     x["correct_owner_links"]==x["attribute_occurrences"] for x in z["new_cases"])
                 for label,z in results.items() if label!="baseline")
    # Full recomputations from different prefixes are a replay, not a DB delta writer.
    atomic_json(a.out,dict(scope="A187_PLUS_SYNTHETIC_APPEND",results=results,strict_pass=strict_pass,
             synthetic_spans=True,ner_inference_tested=False,new_f2_inference_tested=True,
             graph_recomputed=True,actual_incremental_db_writer_tested=False,db_writes=False,
             serving_changed=False,external_calls=0,independent_test=False))
    emit("V7_APPEND_RESULT",strict_pass=strict_pass,report=str(a.out),new_docs=len(extra),
         ner_inference_tested=False,actual_incremental_db_writer_tested=False,db_writes=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    home=Path.home();audit=home/"aegis_private_audit"
    p.add_argument("--self-test",action="store_true");p.add_argument("--bundle",type=Path)
    p.add_argument("--source",type=Path,default=home/"Downloads/a187_finish");p.add_argument("--data",type=Path)
    p.add_argument("--documents",type=Path,default=home/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--checkpoint",type=Path,default=audit/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=audit/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=audit/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--score-cache",type=Path,default=audit/"e2e_runtime/incremental_f2_scores_v1.json")
    p.add_argument("--out",type=Path,default=audit/"e2e_runtime/v7_er_append_replay_v1.json")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    p.add_argument("--reference",type=Path)
    p.add_argument("--prior",type=Path,default=audit/"e2e_runtime/v7_er_candidate_snapshot_v1.json")
    a=p.parse_args();self_test()
    if a.self_test:return
    need(a.bundle is not None and all(x.resolve().is_relative_to(audit.resolve()) for x in (a.bundle,a.out,a.score_cache,a.prior))
         and 1<=a.threads<=8 and a.batch>0,"ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    from . import v7_reer_bridge as J
    with tempfile.TemporaryDirectory(prefix="v7-merge-trace-") as td:
        J.install_imports(a.source,Path(td));run(a)

if __name__=="__main__":main()
