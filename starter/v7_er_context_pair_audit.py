"""A187 context signal audit. No identity training or graph changes.
BGE-M3 locally encodes masked mention-centered context once per repeated-name
mention. Person Gold is accessed only after feature computation.
Tests separability within same-name blocks, not document relevance or role truth.
"""
import argparse
from collections import defaultdict,Counter
from itertools import combinations
import json,os,re,time
from pathlib import Path
import numpy as np

def context(text,es,target,radius=100):
    a,b=target;lo=max(0,a-radius);hi=min(len(text),b+radius)
    parts=[];cursor=lo
    for e in sorted(es,key=lambda e:(e["start"],e["end"])):
        s,t=e["start"],e["end"]
        if t<=lo or s>=hi:continue
        s,t=max(s,lo),min(t,hi)
        if s<cursor:raise ValueError("OVERLAP")
        parts.extend([text[cursor:s]," [TARGET] " if (e["start"],e["end"])==target and e["label"]=="person" else " ["+e["label"].upper()+"] "])
        cursor=t
    parts.append(text[cursor:hi])
    return " ".join(re.sub(r"\d+"," [NUM] ","".join(parts)).split())

def auc(rows,idx):
    from sklearn.metrics import roc_auc_score
    y=[r[0] for r in rows]
    return float(roc_auc_score(y,[r[idx] for r in rows])) if len(set(y))==2 else None

def stats(rows):
    out={}
    for name,idx in (("context_cosine",1),("direct_shared_anchor",2),("existing_same_group",3)):
        out[name]={"auc":auc(rows,idx)}
        for label,k in ((1,"same_person"),(0,"different_person")):
            v=[r[idx] for r in rows if r[0]==label]
            out[name][k]=dict(n=len(v),quantiles=np.quantile(v,[0,.25,.5,.75,1]).tolist() if v else [])
    return out

def self_test():
    t="직원 가상민이 승인하고 고객 가상진에게 123을 안내"
    a=t.index("가상민");b=t.index("가상진")
    es=[dict(label="person",start=a,end=a+3),dict(label="person",start=b,end=b+3)]
    x=context(t,es,(a,a+3))
    assert "[TARGET]" in x and "[PERSON]" in x and "승인" in x and "고객" in x
    assert "가상민" not in x and "가상진" not in x and "123" not in x
    assert auc([(1,.9,1,1),(0,.2,0,1)],1)==1
    print("V7_ER_CONTEXT_PAIR_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",type=Path,required=False)
    p.add_argument("--threads",type=int,default=4)
    p.add_argument("--batch",type=int,default=8)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    from .v7_db_retrieval import Dense
    E.require(a.bundle is not None and a.bundle.resolve().is_relative_to(E.AUDIT.resolve()) and 1<=a.threads<=8 and a.batch>0,"ARGS")
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    start=time.perf_counter()
    docs=E.EVAL/"holdout_labeled.jsonl"
    E.require(E.sha(docs)==E.DOC_SHA,"SOURCE_HASH")
    rows,key,ready=read_detected(docs)
    bundle=json.loads(a.bundle.read_text())
    E.require(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready and all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE")
    c=bundle["candidates"]["rank_guard_holder"]
    groups=[set(map(tuple,g)) for g in c["groups"]]
    links={tuple(x["occurrence"]):tuple(map(tuple,x["mentions"])) for x in c["links"]}
    names={};contexts={};attrs={};by_name=defaultdict(list)
    for d,t,es in rows:
        for e in es:
            l,s,b=e["label"],e["start"],e["end"]
            tok,norm=make_hmac_token(key,l,t[s:b])
            if l=="person":
                m=(d,s,b);names[m]=norm;contexts[m]=context(t,es,(s,b));by_name[norm].append(m)
            else:attrs[d,l,s,b]=(l,tok)
    membership=E.validate(groups,links,set(names),attrs)
    E.require(len(links)==len(c["links"]) and all(x["status"]=="PROVISIONAL" and attrs[tuple(x["occurrence"])]==(x["occurrence"][1],x["value_token"]) for x in c["links"]),"LINK_DRIFT")
    anchors=defaultdict(set)
    for v,ms in links.items():
        if len(ms)==1 and v[1] in ("resident_registration_number","email","phone_number","card_number","account_number"):
            anchors[ms[0]].add(attrs[v])
    blocks=[sorted(ms) for ms in by_name.values() if len({m[0] for m in ms})>1]
    mentions=sorted({m for ms in blocks for m in ms})
    E.require(bool(mentions),"NO_REPEATED_NAMES")
    print("V7_ER_CONTEXT_PAIR_START",json.dumps(dict(mentions=len(mentions),repeated_name_blocks=len(blocks)),ensure_ascii=False),flush=True)
    dense=Dense(a.batch,a.threads)
    vectors=dense.encode([contexts[m] for m in mentions],"mention_context")
    em=dict(zip(mentions,vectors));del dense
    features=[]
    for i,ms in enumerate(blocks):
        for x,y in combinations(ms,2):
            if x[0]==y[0]:continue
            features.append((i,x,y,float(np.dot(em[x],em[y])),int(bool(anchors[x]&anchors[y])),int(membership[x]==membership[y])))
    # No Gold until all feature values are fixed.
    persons=E.EVAL/"holdout_persons_gold.jsonl"
    E.require(E.sha(persons)==E.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in E.jsonl(persons)}
    truth={(d,e["start"],e["end"]):e["person_id"] for d in ready for e in pg[d]}
    E.require(set(truth)==set(names),"MENTION_SPAN_DRIFT")
    all_rows=[];by=defaultdict(list)
    for i,x,y,s,h,g in features:
        row=(int(truth[x]==truth[y]),s,h,g);all_rows.append(row);by[i].append(row)
    hom=[rr for rr in by.values() if len({r[0] for r in rr})==2 or all(r[0]==0 for r in rr)]
    flat=[r for rr in hom for r in rr]
    errors=Counter()
    for same,s,h,g in flat:
        errors["false_merge" if g and not same else "false_split" if same and not g else "correct"]+=1
    case=[]
    for i,rr in enumerate(hom,1):
        case.append(dict(case=i,metrics=stats(rr),baseline_fp=sum(not r[0] and r[3] for r in rr),baseline_fn=sum(r[0] and not r[3] for r in rr)))
    within=[auc(rr,1) for rr in hom];within=[v for v in within if v is not None]
    print("V7_ER_CONTEXT_PAIR_RESULT",json.dumps(dict(
        documents=len(ready),encoded_mentions=len(mentions),all_same_name=stats(all_rows),
        homonym_only=stats(flat),homonym_blocks=len(hom),macro_within_name_context_auc=float(np.mean(within)) if within else None,
        homonym_baseline_errors=dict(errors),cases=case,
        seconds=round(time.perf_counter()-start,3),scope="A187_development_pair_signal_audit_not_graph_improvement",
        db_writes=False,external_calls=0,serving_changed=False,independent_test=False),ensure_ascii=False),flush=True)

if __name__=="__main__":main()
