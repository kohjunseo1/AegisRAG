"""Screen local mention-context role inference using existing synthetic data.
Weak labels from explicit observations, never truth for naturally unknown roles.
Train Synth2, evaluate Synth3 with explicit role/title vocabulary hidden.
Optional existing A187 DB/cached ranking replay: relevance proxy, no authority.
No encoder forward, HCX, DB writes, or serving change.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import time
import os
from .v7_person_profile import profile,TITLES

CUES=re.compile("|".join(map(re.escape,sorted(set(TITLES+[
    "고객","회원","직원","임직원","담당자","담당","작성자","신청인","신청자",
    "요청자","처리 담당","응대 직원","고객명","성명","이름","외부자","외부 담당자"
]),key=len,reverse=True))))
ROLES=("customer","staff")
THRESHOLD=.9

def context(text,entities,target,window=100):
    """Mask all annotated/detected entities and numeric strings. Retain target
    position; do not put name, entity values, explicit title or role in features.
    Left/right windows are independently bounded to preserve direction."""
    a,b=target
    left=max(0,a-window);right=min(len(text),b+window)
    spans=sorted((e["start"],e["end"]) for e in entities)
    def side(l,r):
        parts=[];cursor=l
        for s,t in spans:
            s,t=max(l,s),min(r,t)
            if s>=t or t<=cursor:continue
            s=max(s,cursor)
            parts.extend((text[cursor:s]," [OTHER] "))
            cursor=t
        parts.append(text[cursor:r])
        x=CUES.sub(" ","".join(parts))
        return " ".join(re.sub(r"\d+"," ",x).split())
    return side(left,a)+" [TARGET] "+side(b,right)

def examples(rows):
    for d,text,es in rows:
        for e in es:
            if e["label"]!="person":continue
            a,b=e["start"],e["end"]
            obs=profile(text,a,b)
            label=obs["role"][0] if len(obs["role"])==1 else None
            yield (d,a,b),context(text,es,(a,b)),label

def read(path):
    seen=set();rows=[]
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():continue
        x=json.loads(line);d=str(x["id"]);t=x["text"];es=x["entities"]
        if d in seen:raise ValueError("DUP_DOC")
        seen.add(d)
        if not all(type(e["start"]) is int and type(e["end"]) is int and
                   0<=e["start"]<e["end"]<=len(t) for e in es):raise ValueError("BAD_SPAN")
        rows.append((d,t,es))
    return rows

def prediction(model,x):
    probs=model.predict_proba(x)
    return [(str(model.classes_[int(p.argmax())]),float(p.max())) for p in probs]

def evaluate(rows,pred):
    c=Counter();by={r:Counter() for r in ROLES}
    for (_,_,truth),(role,p) in zip(rows,pred):
        if truth not in ROLES:continue
        chosen=role if p>=THRESHOLD else None
        c["labelled"]+=1;c["accepted"]+=chosen is not None
        c["correct"]+=chosen==truth
        c["wrong"]+=chosen is not None and chosen!=truth
        c["abstained"]+=chosen is None
        for r in ROLES:
            by[r]["tp"]+=chosen==r and truth==r
            by[r]["fp"]+=chosen==r and truth!=r
            by[r]["fn"]+=chosen!=r and truth==r
    def scores(v):
        tp,fp,fn=(v[k] for k in ("tp","fp","fn"))
        return dict(v,precision=tp/(tp+fp) if tp+fp else None,
          recall=tp/(tp+fn) if tp+fn else None,
          f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)
    return dict(c,coverage=c["accepted"]/c["labelled"] if c["labelled"] else None,
        accepted_accuracy=c["correct"]/c["accepted"] if c["accepted"] else None,
        per_role={r:scores(v) for r,v in by.items()})

def compatible_after_ml(mentions,desired):
    """Hypothesis for candidate rejection only. Unknown/mixed/low-confidence
    records stay candidates. Never promote inferred role to verified evidence."""
    opposite="staff" if desired=="customer" else "customer"
    return any((obs!=opposite if obs else not (pred==opposite and p>=THRESHOLD))
               for obs,pred,p in mentions)

def self_test():
    t="직원 가상민이 처리했습니다. 고객 가상진에게 연락했습니다."
    a=t.index("가상민");b=t.index("가상진")
    es=[dict(start=a,end=a+3,label="person"),dict(start=b,end=b+3,label="person")]
    x=context(t,es,(a,a+3))
    assert "가상민" not in x and "가상진" not in x and "직원" not in x and "고객" not in x
    assert "[TARGET]" in x and "[OTHER]" in x and "처리했습니다" in x
    assert compatible_after_ml([(None,"staff",.91)],"customer") is False
    assert compatible_after_ml([(None,"staff",.89)],"customer")
    assert compatible_after_ml([("customer","staff",.99)],"customer")
    assert compatible_after_ml([(None,"staff",.99),(None,"customer",.51)],"customer")
    print("V7_CONTEXT_ROLE_SELF_TEST_PASS",flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    root=Path.home()/"aegis_private_audit/external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47"
    p.add_argument("--synth2",type=Path,default=root/"synth2/synth2_labeled.jsonl")
    p.add_argument("--synth3",type=Path,default=root/"synth3/synth3_labeled.jsonl")
    p.add_argument("--report",type=Path,default=Path.home()/"aegis_private_audit/e2e_runtime/role_rank_1796207875161615000.json")
    p.add_argument("--synthetic-only",action="store_true")
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    from sklearn.pipeline import make_pipeline
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    start=time.perf_counter()
    tr=list(examples(read(a.synth2)));te=list(examples(read(a.synth3)))
    labelled=[r for r in tr if r[2] in ROLES]
    # Remove identical anonymized test contexts from training (including
    # synthetic duplicate templates). Test is still a weak-label diagnostic.
    test_contexts={r[1] for r in te}
    clean=[r for r in labelled if r[1] not in test_contexts]
    labels=Counter(r[2] for r in clean)
    if min(labels.get(r,0) for r in ROLES)<20:
        print("V7_CONTEXT_ROLE_INSUFFICIENT_LABELS",json.dumps(dict(labels=labels)),flush=True);return
    model=make_pipeline(TfidfVectorizer(analyzer="char",ngram_range=(2,5),min_df=2,sublinear_tf=True),
                        LogisticRegression(C=1.,max_iter=1000,class_weight="balanced",random_state=9123))
    model.fit([r[1] for r in clean],[r[2] for r in clean])
    tp=prediction(model,[r[1] for r in te])
    out=dict(scope="weak_explicit_role_labels_not_natural_unknown_gold",
             train_labels=dict(labels),removed_duplicate_contexts=len(labelled)-len(clean),
             synth2_sha256=hashlib.sha256(a.synth2.read_bytes()).hexdigest(),
             synth3_sha256=hashlib.sha256(a.synth3.read_bytes()).hexdigest(),
             threshold=THRESHOLD,synth3_hidden_cue=evaluate(te,tp),
             unknown_synth3_predictions=dict(Counter(role for (_,_,y),(role,p) in zip(te,tp) if y is None and p>=THRESHOLD)),
             db_writes=False,external_calls=0,serving_changed=False)
    print("V7_CONTEXT_ROLE_SYNTH_RESULT",json.dumps(out,ensure_ascii=False),flush=True)
    if a.synthetic_only:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .s2_pseudonymizer import make_hmac_token
    from .v7_conversation import known_subjects,person_request_scope
    from .v7_mention_binding_eval import score
    documents=E.EVAL/"holdout_labeled.jsonl"
    E.require(E.sha(documents)==E.DOC_SHA,"SOURCE_HASH")
    rows,key,ready=read_detected(documents)
    aa=list(examples(rows));ap=prediction(model,[r[1] for r in aa])
    named=defaultdict(list)
    names={}
    for d,t,es in rows:
        for e in es:
            if e["label"]=="person":
                s,b=e["start"],e["end"];names[d,s,b]=make_hmac_token(key,"person",t[s:b])[1]
    for (m,_,obs),(pred,prob) in zip(aa,ap):
        named[names[m]].append((m[0],obs,pred,prob))
    report=json.loads(a.report.read_text())
    E.require(report["schema"]=="v7_role_rank_eval_v1" and report["prepared"]==report["evaluated"],"CACHE_SCHEMA")
    baseline=report["ranks"]["compatible_role_LR"];candidate={};diag=Counter()
    for r in E.jsonl(E.EVAL/"holdout_retrieval_queries.jsonl"):
        q=r["qid"]
        if q not in baseline:continue
        text=next(r[k] for k in ("query","question","text") if isinstance(r.get(k),str))
        ns=known_subjects(text,set(named));E.require(len(ns)==1,"NAME_DRIFT")
        name=next(iter(ns));role,_=person_request_scope([text],[name])
        E.require(bool(role),"ROLE_DRIFT")
        by=defaultdict(list)
        for d,obs,pred,prob in named[name]:by[d].append((obs,pred,prob))
        E.require(set(baseline[q])<=set(ready) and all(by[d] for d in baseline[q]),"CACHE_SCOPE")
        candidate[q]=[d for d in baseline[q] if compatible_after_ml(by[d],role)]
        diag["removed_docs"]+=len(baseline[q])-len(candidate[q])
    E.require(set(candidate)==set(baseline),"COHORT")
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in E.jsonl(E.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    out.update(a187_hidden_cue=evaluate(aa,ap),
        a187_unknown_high_confidence=dict(Counter(role for (_,_,y),(role,p) in zip(aa,ap) if y is None and p>=THRESHOLD)),
        a187_relevance_proxy={"cached_R2_LR":score(baseline,gold,set(ready)),
                             "context_filter_candidate":score(candidate,gold,set(ready))},
        diagnostics=dict(diag),independent_test=False,seconds=round(time.perf_counter()-start,3))
    print("V7_CONTEXT_ROLE_RESULT",json.dumps(out,ensure_ascii=False),flush=True)

if __name__=="__main__":main()
