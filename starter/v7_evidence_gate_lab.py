"""V7 evidence gate: local read-only replay of frozen V3 handoff.
Document relevance, local occurrence provenance and identity attribution are
separate decisions. No external inference, restoration or live ACL approval.
Gold is read only after the gate packet is frozen.
"""
import argparse, hashlib, json, os, time, gc
from pathlib import Path
from collections import Counter, defaultdict
from .v7_retrieval_final_v3 import (Registry, Corpus, supplement_regions, review_audit,
    make_hmac_token, canonicalize, from_detector, project, marked_view, cov, suffix,
    require, emit, timing_summary)
from .v7_er_final_policy import scoped
from .v7_rank_metrics_replay import aggregate

def validate_handoff(packet,ready,revision,qids):
    require(packet["schema"]=="v7_retrieval_handoff_v1" and
            packet["policy"]=="v7_hybrid_passage_route_v3_candidate" and
            packet["scope"]=="offline_all_READY_not_live_ACL","HANDOFF_SCHEMA")
    require(packet["registry_revision"]==revision and packet["source_index"]==ready,"HANDOFF_SOURCE_DRIFT")
    require(set(packet["queries"])==set(qids),"HANDOFF_QUERY_SCOPE")
    require(all(packet[k] is False for k in ("db_writes","runtime_enabled","external_transfer_approved","restore_authorized")),"HANDOFF_FLAGS")
    for q,r in packet["queries"].items():
        require(not r["restore_authorized"] and not r["external_transfer_approved"],"QUERY_FLAGS")
        rank=r["ranked_document_ids"];sel=r["selected"];reserve=r.get("reserve",[])
        ids=[e["document_id"] for e in sel+reserve]
        require(len(ids)==len(set(ids)) and len(rank)==len(set(rank)) and set(ids)<=set(rank)<=set(ready),"HANDOFF_RANK_SCOPE")
        for e in sel+reserve:
            require(e["source_hash"]==ready[e["document_id"]],"HANDOFF_DOCUMENT_HASH")
        require(all(e["status"] in ("RETRIEVED_UNVERIFIED","PROVISIONAL_ONLY") for e in sel)
            and all(e["status"]=="RESERVE_UNVERIFIED" for e in reserve),"HANDOFF_STATUS")

def occurrence_index(snapshot,detected,key,ready):
    """Registry constructor has already validated membership and source hashes."""
    loc={m:g["group_revision"] for g in snapshot["groups"] for m in g["mention_refs"]}
    owned={e["occurrence_ref"]:e for e in snapshot["ownership"]}
    mentions=defaultdict(list);attrs=defaultdict(list)
    for d,raw,spans in detected:
        for e in spans:
            l,a,b=e["label"],e["start"],e["end"]
            token,norm=make_hmac_token(key,l,raw[a:b])
            if l=="person":
                ref=scoped(key,"mention",[d,ready[d],a,b])
                mentions[d].append(dict(ref=ref,group=loc[ref],name=norm,token=token))
            else:
                ref=scoped(key,"attribute_occurrence",[d,ready[d],l,a,b])
                owner=owned.get(ref)
                attrs[d].append(dict(ref=ref,label=l,token=token,group=owner["group_revision"] if owner else None,
                                     mention_refs=owner["mention_refs"] if owner else []))
    return mentions,attrs

def identity_context(reg,names,manifest,mentions,attrs,allowed):
    """Global registry ambiguity is retained; ACL scope never proves uniqueness.
    Even an exact owner match is a hypothesis and not restoration authority.
    Address is not used as a unique person anchor.
    """
    names=list(dict.fromkeys(names))
    tokens=set(e["token"] for e in manifest if e["label"] not in ("person","address"))
    all_groups=set()
    if len(names)==1:
        all_groups={g for n,gs in reg.by_name.items() if n==names[0] or suffix(n,names[0]) for g in gs}
    elif not names and tokens:
        all_groups=set().union(*(reg.by_attr.get(t,set()) for t in tokens))
    elif len(names)>1:
        return "MULTI_SUBJECT",None,set()
    if tokens:
        # An unowned occurrence or a competing owner means a token cannot
        # independently disambiguate. Do not hide global conflicts with ACL.
        owners={t:{a["group"] for aa in attrs.values() for a in aa if a["token"]==t} for t in tokens}
        good={g for g in all_groups if g not in reg.pending and
              all(owners[t]=={g} and bool(reg.direct[g,t]&allowed) for t in tokens)}
        if len(good)==1:return "OWNER_ANCHORED_HYPOTHESIS",next(iter(good)),all_groups
        return "AMBIGUOUS_OR_UNOWNED_ANCHOR",None,all_groups
    if len(all_groups)==1 and not (all_groups&reg.pending):
        g=next(iter(all_groups))
        if reg.docs[g]&allowed:return "NAME_ONLY_HYPOTHESIS",g,all_groups
    if all_groups:return "AMBIGUOUS_OR_PENDING_NAME",None,all_groups
    return ("NAME_NOT_RESOLVED" if names else "NO_SUBJECT_CONDITION"),None,all_groups

def gate_query(row,req,ns,rs,names,manifest,reg,mentions,attrs,allowed):
    expected=(len(req),len(rs),len(ns))
    require(tuple(row["expected_condition"])==expected,"CONDITION_SCHEMA_DRIFT")
    state,g,groups=identity_context(reg,names,manifest,mentions,attrs,allowed)
    decisions=[];primary=[];reserve=[];strict=[];local_candidates=0
    for e in row["selected"]+row.get("reserve",[]):
        d=e["document_id"];c=(cov(d,req),cov(d,rs),cov(d,ns))
        require(d in allowed and tuple(e["condition"])==c,"CONDITION_REPLAY_DRIFT")
        is_reserve=e["status"]=="RESERVE_UNVERIFIED"
        partial=c!=expected
        require(not partial or e["status"]=="PROVISIONAL_ONLY","UNMARKED_PARTIAL_CONDITION")
        # A document may be relevant without proving the target's identity.
        # No raw value, raw text or deterministic HMAC token goes to packet.
        ms=mentions.get(d,[]);doc_groups={m["group"] for m in ms}
        matching={m["group"] for m in ms if any(m["name"]==n or suffix(m["name"],n) for n in names)}
        direct=[a for a in attrs.get(d,[]) if a["group"] is not None and a["group"] in doc_groups and
                a["group"] not in reg.pending]
        # For name-only hypotheses, local claims remain local, with explicit
        # mention provenance; never inherit attributes or confirm a person.
        local=[dict(occurrence_ref=a["ref"],label=a["label"],mention_refs=a["mention_refs"],group_revision=a["group"])
               for a in direct if g is not None and a["group"]==g and not partial]
        local_candidates+=len(local)
        wrong_group=(state=="OWNER_ANCHORED_HYPOTHESIS" and bool(matching) and g not in matching and g not in doc_groups)
        status=("RESERVE_DOCUMENT_ONLY" if is_reserve else "PARTIAL_DOCUMENT_ONLY" if partial else
                "DOCUMENT_ONLY" if g is None or g not in doc_groups else "LOCAL_ATTRIBUTION_CANDIDATE")
        if wrong_group:status="CONFLICTING_SUBJECT_DOCUMENT_ONLY"
        if is_reserve:
            # Keep as a search reference, never automatically expand payload.
            reserve.append(d);local=[]
        else:
            primary.append(d)
            if not wrong_group:strict.append(d)
        decisions.append(dict(document_id=d,source_hash=e["source_hash"],condition=list(c),
            tier="RESERVE" if is_reserve else "PRIMARY",status=status,
            partial_condition=partial,matching_group_count=len(matching),
            local_claim_candidates=local,restore_authorized=False,external_transfer_approved=False))
    return dict(identity_state=state,competing_groups=len(groups),subject_group_hypothesis=g,
                document_candidates=primary,reserve_candidates=reserve,
                strict_subject_ablation=strict,decisions=decisions,
                local_claim_candidate_count=sum(len(e["local_claim_candidates"]) for e in decisions),
                cross_document_attribution_authorized=False,restore_authorized=False,
                external_transfer_approved=False)

def gate_self_test():
    from types import SimpleNamespace
    r=SimpleNamespace(by_name={"가상민":{"A","B"}},by_attr={"x":{"A"}},
        pending=set(),direct=defaultdict(set,{("A","x"):{"a"}}),docs={"A":{"a"},"B":{"b"}})
    m={"a":[dict(name="가상민",group="A")],"b":[dict(name="가상민",group="B")]}
    a={"a":[dict(group="A",token="x",ref="x1",label="phone_number",mention_refs=["m1"])],"b":[]}
    require(identity_context(r,["가상민"],[],m,a,{"a"})[:2]==("AMBIGUOUS_OR_PENDING_NAME",None),"HIDDEN_AMBIGUITY")
    man=[dict(label="phone_number",token="x")]
    require(identity_context(r,["가상민"],man,m,a,{"a","b"})[:2]==("OWNER_ANCHORED_HYPOTHESIS","A"),"ANCHOR")
    a["b"]=[dict(group=None,token="x")]
    require(identity_context(r,["가상민"],man,m,a,{"a","b"})[1] is None,"UNOWNED_CONFLICT")
    a["b"]=[]
    row=dict(expected_condition=[0,0,1],selected=[dict(document_id="a",source_hash="a",condition=[0,0,1],status="RETRIEVED_UNVERIFIED")],
             reserve=[dict(document_id="b",source_hash="b",condition=[0,0,1],status="RESERVE_UNVERIFIED")])
    out=gate_query(row,[],[{"a","b"}],[],["가상민"],[],r,m,a,{"a","b"})
    require(out["document_candidates"]==["a"] and out["reserve_candidates"]==["b"] and not out["local_claim_candidate_count"],"AMBIGUOUS_DOCUMENT_PRESERVE")
    require(not out["restore_authorized"] and not out["external_transfer_approved"],"NO_AUTH")
    print("V7_EVIDENCE_GATE_SELF_TEST_PASS",flush=True)



def audit_local_claims(decisions,detected,key,ready,reference,persons):
    """Occurrence ownership evaluation, not query subject or answer accuracy.
    Reference was developed on A187; evaluate only after decisions are frozen."""
    from . import v7_reer_eval as V
    require(V.sha(persons)==V.PERSON_SHA,"PERSON_GOLD_HASH")
    ref=json.loads(V.locate_reference(reference).read_text())
    require(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REFERENCE_SOURCE")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(persons)}
    truth={scoped(key,"mention",[d,ready[d],e["start"],e["end"]]):e["person_id"]
           for d in ready for e in pg[d]}
    owner={}
    for row in ref["rows"]:
        d=str(row["doc_id"])
        if d not in ready:continue
        local={(e["start"],e["end"]):e["person_id"] for e in pg[d]}
        for e in row["attributes"]:
            v=scoped(key,"attribute_occurrence",[d,ready[d],e["label"],e["start"],e["end"]])
            ps={local[tuple(m)] for m in e["owner_mentions"]} if e["status"]=="PERSON_ASSOCIATED" else set()
            require(len(ps)==1 if e["status"]=="PERSON_ASSOCIATED" else not ps,"REFERENCE_OWNER")
            owner[v]=next(iter(ps)) if ps else None
    counts=Counter();bad=[]
    for q,r in decisions.items():
        for d in r["decisions"]:
            for c in d["local_claim_candidates"]:
                v=c["occurrence_ref"];pid=owner.get(v)
                correct=pid is not None and all(truth.get(m)==pid for m in c["mention_refs"])
                counts["correct" if correct else "incorrect"]+=1
                if not correct:bad.append(dict(query=q,document_id=d["document_id"],label=c["label"]))
    n=sum(counts.values())
    return dict(evaluated_claim_occurrences=n,correct=counts["correct"],incorrect=counts["incorrect"],
                precision=counts["correct"]/n if n else None,incorrect_locators=bad,
                ownership_reference="A187_PROVISIONAL",query_subject_gold_tested=False)

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path);p.add_argument('--batch',type=int,default=4);p.add_argument('--threads',type=int,default=4);p.add_argument('--model-dir',type=Path);p.add_argument('--snapshot',type=Path,default=Path.home()/'aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json');p.add_argument('--documents',type=Path,default=Path.home()/'AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl');p.add_argument('--self-test',action='store_true');p.add_argument('--handoff',type=Path);p.add_argument('--reference',type=Path);a=p.parse_args();gate_self_test()
    if a.self_test:return
    require(a.handoff and a.handoff.is_file(),'HANDOFF_REQUIRED')
    require(a.out and not a.out.exists() and a.out.resolve().is_relative_to((Path.home()/'aegis_private_audit').resolve()),'OUTPUT_REQUIRED_OR_EXISTS');require(a.batch>0 and a.threads>0,'BAD_ARGS');os.umask(0o077)
    from dotenv import dotenv_values
    from . import config
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    import psycopg
    env=dotenv_values(Path.cwd()/'.env');require(Path.cwd().name=='privacy-rag-e2e' and config.DB_HOST==env.get('DB_HOST')=='127.0.0.1' and config.DB_PORT==5545 and env.get('DB_PORT')=='5545' and config.DB_NAME==env.get('POSTGRES_DB')=='aegisrag_v7_e2e' and config.DATA_VERSION=='v1' and config.EMBED_DIM==1024,'DB_TARGET_GUARD');key=bytes.fromhex(config.HMAC_KEY);require(len(key)==32 and config.HMAC_KEY==env.get('HMAC_KEY'),'KEY_GUARD')
    from . import v7_reer_eval as V
    require(V.sha(a.documents)==V.DOC_SHA,'DOCUMENT_HASH')
    detected,dk,ready=V.read_detected(a.documents);require(dk==key and len(ready)==185,'READY_SCOPE')
    t0=time.perf_counter();registry=Registry(json.loads(a.snapshot.read_text()),detected,key,ready);registry_init=time.perf_counter()-t0
    def connect():return psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5)
    def guard(cur):
        cur.execute('SELECT version_num FROM public.alembic_version');require(cur.fetchall()==[('0008',)],'MIGRATION_GUARD');cur.execute("SELECT status FROM auth.data_version WHERE version='v1'");require(cur.fetchall()==[('BUILDING',)],'NOT_BUILDING')
    def read(cur):
        cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id,c.chunk_idx");return cur.fetchall()
    with connect() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==ready,"DB_READY_DRIFT")
        status_counts=review_audit(cur,ready)
        rows=read(cur);allowed={r[1] for r in rows};require(allowed==set(ready),"A187_READY_SCOPE")
        ts=sorted({t for r in rows for t in r[4] if not t.startswith('region_v1_')})
        cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,))
        mapping={t:(l,n) for t,l,n in cur.fetchall()};require(set(mapping)==set(ts),"MAPPING_SCOPE")
        bydoc=defaultdict(set)
        for _,did,_,_,tokens in rows:bydoc[did].update(t for t in tokens if not t.startswith('region_v1_'))
        require(all(registry.doc_tokens[d]==bydoc[d] for d in allowed),"REGISTRY_CHUNK_TOKEN_DRIFT")
    corpus=Corpus(rows,mapping,registry.group_rows,key,allowed)
    region_update=supplement_regions(corpus,detected,ready,key)
    emit('V7_REGION_SUPPLEMENT',**region_update)
    dids=sorted(corpus.plain)
    emit("V7_PERSON_CORPUS_READY",docs=len(dids),chunks=len(rows),registry=registry.counts,scope="offline_all_READY_not_live_ACL")
    root=Path.home()/'AegisRAG/step2_privacy_rag/local_eval';qp=root/'holdout_retrieval_queries.jsonl';gp=root/'holdout_retrieval_queries_gold.jsonl';qs=[]
    for line in qp.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():continue
        r=json.loads(line);v=[r[k] for k in ('query','question','text') if isinstance(r.get(k),str)];require(v and len(set(v))==1,'QUERY_FORMAT');qs.append((r['qid'],v[0]))
    require(len(qs)==len({q for q,_ in qs})==88,'QUERY_COUNT')
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',PII_SPANS_CACHE='',PII_SPANS_FALLBACK='0',PII_SPANS_FILTER='0',PII_NUM_THREADS=str(a.threads))
    manifest=read_manifest(Path.cwd()/'models/v7_model_release.json');require(manifest['revision']=='8ff10e86137c4abb2f402a0fd91264b7c02f6404','V7_REVISION')
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:
        from huggingface_hub import snapshot_download
        folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(m['repo_id'],revision=m['revision'],allow_patterns=sorted(m['sha256']),local_files_only=True,token=False))
    t0=time.perf_counter();detector=ContextValidatedOnepass(folder);ner_init=time.perf_counter()-t0;prepared={};states=Counter();query_prep={}
    class Capture:
        def detect(self,text):self.typed,self.meta=detector.detect(text);return self.typed,self.meta
    for i,(qid,text) in enumerate(qs,1):
        t0=time.perf_counter();cap=Capture();dec=from_detector(text,cap,key=key,lookup=corpus.index.__contains__,region_lookup=corpus.regions.__contains__);states[dec.status]+=1
        if dec.output is not None and dec.status in ('SEARCH_READY','RECOVERED_LOCAL'):
            require(dec.external_transfer_approved is False,'QUERY_EGRESS');m=dec.output.safe_token_manifest;names=list(dict.fromkeys(canonicalize('person',text[e['start']:e['end']]) for e in m if e['label']=='person'))
            proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=corpus.regions.__contains__);regions=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)));mask=cap.meta['mask_intervals'];record={'mask_intervals':mask,'entities':cap.typed};qplain=' '.join(''.join(' ' if any(e['start']<=j<e['end'] for e in mask) else ch for j,ch in enumerate(text)).split());prepared[qid]=(qplain,marked_view(text,record,names),m,names,regions)
        query_prep[qid]=time.perf_counter()-t0
        if i==1 or i%10==0 or i==88:emit('V7_QUERY_PROGRESS',done=i,total=88,states=dict(states))
    del detector,cap;gc.collect()
    packet=json.loads(a.handoff.read_text());validate_handoff(packet,ready,registry.revision,[q for q,_ in qs])
    snap=json.loads(a.snapshot.read_text());mentions,attrs=occurrence_index(snap,detected,key,ready)
    decisions={};times={}
    for q,_ in qs:
        t0=time.perf_counter();row=packet["queries"][q]
        if q not in prepared:
            require(row["route"]=="DEFERRED" and not row["selected"],"DEFERRED_DRIFT")
            decisions[q]=dict(identity_state="DEFERRED",document_candidates=[],reserve_candidates=[],
                strict_subject_ablation=[],decisions=[],local_claim_candidate_count=0,
                restore_authorized=False,external_transfer_approved=False)
        else:
            _,_,man,names,regions=prepared[q];req,ns,_,rs,route=corpus.conditions(man,names,regions)
            require(route==row["route"],"ROUTE_DRIFT")
            decisions[q]=gate_query(row,req,ns,rs,names,man,registry,mentions,attrs,allowed)
        times[q]=time.perf_counter()-t0
    gate_path=a.out.with_name(a.out.stem+"_gate.json")
    require(not gate_path.exists(),"GATE_EXISTS")
    gate=dict(schema="v7_local_evidence_gate_v1",policy="occurrence_scoped_document_preservation_v1",
              source_index=ready,registry_revision=registry.revision,
              retrieval_handoff_sha256=hashlib.sha256(a.handoff.read_bytes()).hexdigest(),
              scope="offline_all_READY_not_live_ACL",queries=decisions,
              external_transfer_approved=False,restore_authorized=False,db_writes=False)
    with gate_path.open("x") as f:json.dump(gate,f,indent=2)
    # Gold after predictions; never use it to choose a subject or reserve.
    trace={}
    for line in gp.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            r=json.loads(line);trace[r["qid"]]=dict(relevant_doc_ids=r["relevant_doc_ids"],confusable_doc_ids=r.get("confusable_doc_ids",[]))
    require(set(trace)==set(decisions),"GOLD_SCOPE")
    before={q:[e["document_id"] for e in r["selected"]] for q,r in packet["queries"].items()}
    after={q:r["document_candidates"] for q,r in decisions.items()}
    strict={q:r["strict_subject_ablation"] for q,r in decisions.items()}
    union={q:after[q]+r["reserve_candidates"] for q,r in decisions.items()}
    require(before==after,"DOCUMENT_PRESERVATION")
    status=Counter(e["status"] for r in decisions.values() for e in r["decisions"])
    by_state=Counter(r["identity_state"] for r in decisions.values())
    provisional={q:[e["document_id"] for e in r["decisions"] if e["tier"]=="PRIMARY" and e["partial_condition"]] for q,r in decisions.items()}
    lost={q:sorted((set(before[q])-set(strict[q]))&set(trace[q]["relevant_doc_ids"])) for q in before}
    try:
        claim_audit=audit_local_claims(decisions,detected,key,ready,a.reference,root/'holdout_persons_gold.jsonl')
    except RuntimeError as e:
        if str(e)!="OWNERSHIP_REFERENCE_NOT_FOUND_USE_REFERENCE":raise
        claim_audit=dict(tested=False,reason="OWNERSHIP_REFERENCE_NOT_FOUND")
    result=dict(local_claim_ownership_audit=claim_audit,development_only=True,db_writes=False,external_model_calls=False,live_acl_tested=False,
        semantic_relevance_gate_tested=False,answer_quality_tested=False,restore_tested=False,multi_turn_tested=False,
        document_status=status_counts,document_preserved=before==after,
        before=aggregate(before,trace),after=aggregate(after,trace),
        strict_subject_diagnostic=aggregate(strict,trace),strict_gold_losses={q:v for q,v in lost.items() if v},
        reserve_discovery_only=aggregate(union,trace),
        identity_states=dict(by_state),evidence_status=dict(status),
        local_claim_candidates=sum(r["local_claim_candidate_count"] for r in decisions.values()),
        partial_primary_count=sum(map(len,provisional.values())),
        gate_latency=timing_summary(list(times.values())),query_reanalysis_latency=timing_summary(list(query_prep.values())),
        gate_file=str(gate_path))
    with a.out.open("x") as f:json.dump(result,f,indent=2)
    emit("V7_EVIDENCE_GATE_COMPLETE",**result)

if __name__=="__main__":
    main()
