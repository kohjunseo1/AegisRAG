"""Inspect residual A187 dictionary errors and new relational evidence.
No encoder, training, DB writes or serving changes. Gold is evaluation-only.
Only counts are emitted. Local review packet is sensitive even with masks.
"""
import argparse
from collections import defaultdict,Counter
from itertools import combinations
import json,os,re,time
from pathlib import Path
from .v7_er_context_pair_audit import context,auc

def features(x,y,neighbors,attrs,profiles):
    a,b=neighbors[x],neighbors[y]
    p,q=profiles[x],profiles[y]
    return dict(shared_other_names=len(a&b),
                other_name_jaccard=len(a&b)/len(a|b) if a|b else 0.,
                shared_anchor=len(attrs[x]&attrs[y]),
                shared_role=int(bool(set(p["role"])&set(q["role"]))),
                shared_rank=int(bool(set(p["rank"])&set(q["rank"]))),
                shared_org=int(bool(set(p.get("org",()))&set(q.get("org",())))),
                role_conflict=int(bool(p["role"] and q["role"] and not set(p["role"])&set(q["role"]))),
                rank_conflict=int(bool(p["rank"] and q["rank"] and not set(p["rank"])&set(q["rank"]))))

def summarize(rows):
    if not rows:return {}
    out={}
    for k in rows[0][1]:
        vals=[(same,f[k]) for same,f in rows]
        out[k]=dict(auc=auc(vals,1),
                    same_nonzero=sum(y==1 and s!=0 for y,s in vals),
                    different_nonzero=sum(y==0 and s!=0 for y,s in vals))
    return out

def self_test():
    a,b,c=("A",0,1),("B",0,1),("C",0,1)
    ns={a:{"other"},b:{"other"},c:{"new"}}
    at={a:{("email","x")},b:{("email","x")},c:set()}
    p={a:{"role":["staff"],"rank":["과장"],"org":[]},
       b:{"role":["staff"],"rank":["과장"],"org":[]},
       c:{"role":["customer"],"rank":[],"org":[]}}
    f=features(a,b,ns,at,p);g=features(a,c,ns,at,p)
    assert f["other_name_jaccard"]==1 and g["other_name_jaccard"]==0
    assert f["shared_anchor"]==1 and g["role_conflict"]==1
    assert summarize([(1,f),(0,g)])["other_name_jaccard"]["auc"]==1
    print("V7_ER_RESIDUAL_EVIDENCE_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",type=Path)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    start=time.perf_counter();os.umask(0o077)
    E.require(a.bundle is not None and a.bundle.resolve().is_relative_to(E.AUDIT.resolve()),"BUNDLE_PATH")
    docs=E.EVAL/"holdout_labeled.jsonl"
    E.require(E.sha(docs)==E.DOC_SHA,"SOURCE_HASH")
    rows,key,ready=read_detected(docs)
    z=json.loads(a.bundle.read_text())
    E.require(z["schema"]=="v7_a187_comparison_v1" and z["document_hashes"]==ready and all(z[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE")
    c=z["candidates"]["rank_guard_holder"]
    gs=[set(map(tuple,g)) for g in c["groups"]]
    ls={tuple(x["occurrence"]):tuple(map(tuple,x["mentions"])) for x in c["links"]}
    names={};profiles={};ctx={};attrs={};by_doc=defaultdict(set);by_name=defaultdict(list)
    for d,t,es in rows:
        for e in es:
            l,s,b=e["label"],e["start"],e["end"];tok,norm=make_hmac_token(key,l,t[s:b])
            if l=="person":
                m=(d,s,b);names[m]=tok;profiles[m]=profile(t,s,b)
                ctx[m]=context(t,es,(s,b));by_doc[d].add(tok);by_name[tok].append(m)
            else:attrs[d,l,s,b]=(l,tok)
    membership=E.validate(gs,ls,set(names),attrs)
    E.require(len(ls)==len(c["links"]) and all(x["status"]=="PROVISIONAL" and attrs[tuple(x["occurrence"])]==(x["occurrence"][1],x["value_token"]) for x in c["links"]),"LINK_DRIFT")
    neighbors={m:by_doc[m[0]]-{n} for m,n in names.items()}
    anchors=defaultdict(set)
    for v,ms in ls.items():
        if len(ms)==1 and v[1] in ("resident_registration_number","email","phone_number","account_number","card_number"):
            anchors[ms[0]].add(attrs[v])
    # All features fixed before reading Person Gold.
    pairs={}
    for block in by_name.values():
        for x,y in combinations(sorted(block),2):
            if x[0]!=y[0]:pairs[x,y]=features(x,y,neighbors,anchors,profiles)
    persons=E.EVAL/"holdout_persons_gold.jsonl"
    E.require(E.sha(persons)==E.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in E.jsonl(persons)}
    truth={(d,e["start"],e["end"]):e["person_id"] for d in ready for e in pg[d]}
    E.require(set(truth)==set(names),"SPAN_DRIFT")
    gold_groups=defaultdict(set)
    for m,g in truth.items():gold_groups[g].add(m)
    predicted=E.pairs(gs,True);gold=E.pairs(gold_groups.values(),True)
    fp=predicted-gold;fn=gold-predicted
    all_rows=[(int(truth[x]==truth[y]),f) for (x,y),f in pairs.items()]
    hom_names={n for n,ms in by_name.items() if len({truth[m] for m in ms})>1}
    hom=[(int(truth[x]==truth[y]),f) for (x,y),f in pairs.items() if names[x] in hom_names]
    errors={"same_name_fp":sum(names[x]==names[y] for x,y in fp),
            "different_name_fp":sum(names[x]!=names[y] for x,y in fp),
            "same_name_fn":sum(names[x]==names[y] for x,y in fn),
            "different_name_fn":sum(names[x]!=names[y] for x,y in fn)}
    local=[];mixed=[]
    for i,g in enumerate(gs):
        if len({truth[m] for m in g})<2:continue
        ms=sorted(g);pids={p:j+1 for j,p in enumerate(sorted({truth[m] for m in ms}))}
        nn={n:j+1 for j,n in enumerate(sorted({names[m] for m in ms}))}
        local.append(dict(group=i+1,mentions=[dict(local_id=j+1,reference_person=pids[truth[m]],name_class=nn[names[m]],
                     role=profiles[m]["role"],rank=profiles[m]["rank"],context=ctx[m])
                    for j,m in enumerate(ms)]))
        bad=[(x,y) for x,y in fp if x in g and y in g]
        good=[(x,y) for x,y in gold&predicted if x in g and y in g]
        frows=[(int((x,y) in gold),features(x,y,neighbors,anchors,profiles)) for x,y in good+bad]
        mixed.append(dict(group=i+1,mentions=len(g),gold_people=len(pids),false_pairs=len(bad),true_pairs=len(good),signals=summarize(frows)))
    out=E.AUDIT/"e2e_runtime"/("er_residual_review_"+str(time.time_ns())+".json")
    fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w") as f:json.dump(dict(scope="LOCAL_SENSITIVE_REVIEW_ONLY_NOT_FOR_UPLOAD",mixed_groups=local),f,ensure_ascii=False,indent=2)
    report=dict(documents=len(ready),cross_doc_fp=len(fp),cross_doc_fn=len(fn),errors=errors,
        all_same_name_signals=summarize(all_rows),homonym_signals=summarize(hom),
        mixed_groups=mixed,private_review=str(out),seconds=round(time.perf_counter()-start,3),
        scope="A187_development_diagnostic_not_new_graph",db_writes=False,external_calls=0,model_forward_calls=0,serving_changed=False)
    print("V7_ER_RESIDUAL_EVIDENCE_RESULT",json.dumps(report,ensure_ascii=False),flush=True)

if __name__=="__main__":main()
