#!/usr/bin/env python3
"""EPR5: masked lexical relation features vs structural ownership.
Local diagnostic only, no external inference or registry writes.
Requires the original EPR3 and EPR4 scripts next to this file.
"""
import argparse, re, sys, time, math
from pathlib import Path
from collections import Counter
import benchmark_epr4_ownership as o
import benchmark_epr3_matching as b

old_features = o.features

def masked_segment(text, records, lo, hi, person, attr):
    # Never use literal gold entity values as lexical features.
    out=[]; pos=lo
    for e in sorted(records,key=lambda x:(x["start"],x["end"])):
        a,z=e["start"],e["end"]
        if z<=lo or a>=hi: continue
        if max(lo,a)<pos: continue
        out.append(text[pos:max(lo,a)])
        marker=(" TARGET_PERSON " if e is person else " TARGET_VALUE " if e is attr
                else " OTHER_PERSON " if e["label"]=="person" else " OTHER_VALUE ")
        # The person dict may be a copy from the resolver; compare offsets.
        if (a,z,e["label"])==(person["start"],person["end"],"person"): marker=" TARGET_PERSON "
        if (a,z,e["label"])==(attr["start"],attr["end"],attr["label"]): marker=" TARGET_VALUE "
        out.append(marker);pos=min(z,hi)
    out.append(text[pos:hi])
    return re.sub(r"\s+"," ",re.sub(r"\d+","0","".join(out))).strip().lower()

def lexical_features(text,rec,person,attr,role,strict,wide):
    f,g=old_features(text,rec,person,attr,role,strict,wide)
    a,z=person["start"],person["end"]; c,d=attr["start"],attr["end"]
    # Fixed character windows, not document/template-type switches.
    spans={"p":(max(0,a-48),min(len(text),z+48)),
           "v":(max(0,c-48),min(len(text),d+48)),
           "between":(min(z,d),max(a,c))}
    lex={}
    for prefix,(lo,hi) in spans.items():
        if hi<=lo:continue
        s=masked_segment(text,rec,lo,hi,person,attr)
        if len(s)>240:s=s[:120]+" BOUNDARY "+s[-120:]
        grams={s[i:i+n] for n in (2,3,4) for i in range(max(0,len(s)-n+1))}
        scale=1/math.sqrt(max(1,len(grams)))
        lex.update({f"lex:{prefix}:{k}":scale for k in grams})
    return f,dict(g,**lex)

def fit(rows,mode):
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.feature_selection import VarianceThreshold
    def pick(pair):
        f,g=pair
        if mode=="context_only":return {k:v for k,v in g.items() if k.startswith("lex:")}
        if mode=="context_structure":return {k:v for k,v in g.items() if k.startswith("lex:") or k in f}
        return g
    fs=[pick(x) for r in rows for x in r["features"]]
    y=[int(z) for r in rows for z in r["gold"]]
    b.need(set(y)=={0,1},"TRAIN_CLASSES")
    # Train-only vocabulary. Suppress features observed in fewer than 2 pairs.
    counts=Counter(k for f in fs for k in f)
    fs=[{k:v for k,v in f.items() if counts[k]>=2} for f in fs]
    v=DictVectorizer();X=v.fit_transform(fs)
    m=LogisticRegression(C=10,max_iter=1500,random_state=0)
    m.fit(X,y)
    b.emit("EPR5_FIT",mode=mode,features=len(v.feature_names_),pairs=len(y))
    return pick,v,m

def scores(rows,model):
    pick,v,m=model
    fs=[pick(x) for r in rows for x in r["features"]]
    flat=m.predict_proba(v.transform(fs))[:,1] if fs else []
    out=[];i=0
    for r in rows:
        n=len(r["features"]);out.append(list(map(float,flat[i:i+n])));i+=n
    return out

def policy(rows,s,t,margin,hybrid):
    p=o.select(s,t,margin)
    return [r["explicit"] if hybrid and r["explicit"] is not None else x for r,x in zip(rows,p)]

def tune(rows,s,hybrid):
    grid=[]
    for t in o.GRID:
        for margin in o.MARGINS:
            v,_=o.metric(rows,policy(rows,s,t,margin,hybrid))
            grid.append((t,margin,v))
    best=max(grid,key=lambda x:(x[2]["f1_all"] or 0,x[2]["precision"] or 0,x[0],x[1]))
    ok=[x for x in grid if (x[2]["precision"] or 0)>=.99 and x[2]["correct"]>0]
    # If no policy meets the target, report no selected p99 policy.
    return best,max(ok,key=lambda x:(x[2]["recall_all"],x[2]["precision"],x[0],x[1])) if ok else None

def report(scope,mode,rows,p,**kw):
    m,by=o.metric(rows,p)
    absent=Counter()
    for r,x in zip(rows,p):
        if not any(r["gold"]):absent["total"]+=1;absent["false_assignment"]+=x is not None
    b.emit("EPR5_RESULT",scope=scope,mode=mode,metrics=m,by_label=by,owner_absent=dict(absent),**kw)

def nearest(r,before):
    fs=[x[0] for x in r["features"]]
    ix=[i for i,f in enumerate(fs) if not before or f["person_before"]]
    if not ix:return None
    return min(ix,key=lambda i:(fs[i]["distance_log"],i))

def evaluate(scope,rows,models):
    for label,k in [("O4_explicit","explicit"),("O4_candidate","wide")]:
        report(scope,label,rows,[r[k] for r in rows])
    for before in (False,True):
        report(scope,"nearest_before" if before else "nearest",rows,[nearest(r,before) for r in rows])
    for mode,model,fn,policies in models:
        s=fn(rows,model)
        for hybrid,opts in policies:
            for label,option in zip(("best_f1","p99"),opts):
                if option is None:continue
                t,margin,_=option
                report(scope,mode+"_"+label+("_explicit_first" if hybrid else ""),rows,policy(rows,s,t,margin,hybrid),threshold=t,margin=margin)

def selftest():
    text="김민수 연락처 1234. 이영희 담당."
    p=dict(label="person",start=0,end=3)
    a=dict(label="phone_number",start=8,end=12)
    q=dict(label="person",start=14,end=17)
    rec=[p,a,q]
    s=masked_segment(text,rec,0,len(text),p,a)
    assert "김민수" not in s and "이영희" not in s and "1234" not in s
    assert "target_person" in s and "target_value" in s
    rows=[dict(label="phone_number",gold=[True,False],explicit=0,wide=0,
               features=[({"distance_log":1,"person_before":1},{"distance_log":1,"person_before":1,"lex:positive":1}),
                         ({"distance_log":5,"person_before":0},{"distance_log":5,"person_before":0,"lex:negative":1})])]*20
    for mode in ("context_only","context_structure","context_evidence"):
        m=fit(rows,mode);s=scores(rows,m);assert len(s)==20 and s[0][0]>s[0][1]
        assert tune(rows,s,False)[0][2]["correct"]==20
    assert nearest(rows[0],True)==0
    b.emit("EPR5_SELF_TEST",passed=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=Path.home()/"aegis_private_audit/external_datasets/team4"/b.REV)
    p.add_argument("--fetch-team",action="store_true");p.add_argument("--fetch-team4",action="store_true")
    p.add_argument("--self-test",action="store_true");a=p.parse_args()
    selftest()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    t=time.perf_counter()
    own=team_source(a.fetch_team)
    t4=b.team4_source(Path.home()/"aegis_private_audit/source_cache/team4"/b.REV,a.fetch_team4)
    b.emit("EPR5_START",policy="gold spans; development transfer; no authorization; no raw feature logs")
    with threadpool_limits(limits=4):
        d=b.prepare("synth2",a.root,own,make_hmac_token,refine,nodes_for,t4,suffix,True)
        tr,va=b.score_partition(d["truth"],d["pairs"])
        tp={d["truth"][m] for m in tr};vp={d["truth"][m] for m in va}
        o.features=lexical_features
        ds=o.prepare("synth2",a.root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v["pids"] and v["pids"]<=tp}
        val={k:v for k,v in ds.items() if v["pids"] and v["pids"]<=vp}
        b.need(not tp&vp and not set(train)&set(val),"SPLIT_OVERLAP")
        rtr,rva=o.flatten(train),o.flatten(val)
        b.need(len(train)==516 and len(val)==84 and len(rtr)==763 and len(rva)==123,"EPR4_SPLIT_PARITY")
        b.emit("EPR5_PARTITION",train_docs=len(train),val_docs=len(val),train_attrs=len(rtr),val_attrs=len(rva))
        # EPR4 feature view: remove newly added lexical keys.
        def structural(rows):
            return [dict(r,features=[(f,{k:v for k,v in g.items() if not k.startswith("lex:")}) for f,g in r["features"]]) for r in rows]
        models=[]
        for mode in ("LR_structure","LR_evidence","GB_evidence","context_only","context_structure","context_evidence"):
            if mode.startswith("context"):
                model=fit(rtr,mode);fn=scores
            else:
                model=o.fit(structural(rtr),mode)
                fn=lambda rows,m:o.predict_scores(structural(rows),m)
            s=fn(rva,model);pol=[]
            for hybrid in (False,True):
                opts=tune(rva,s,hybrid);pol.append((hybrid,opts))
                b.emit("EPR5_SELECTED",mode=mode,explicit_first=hybrid,best_f1=opts[0],p99=opts[1])
            models.append((mode,model,fn,pol))
        evaluate("synth2_validation_whole_docs",rva,models)
        for clean in (True,False):
            ds=o.prepare("synth3",a.root,own,make_hmac_token,refine,clean)
            evaluate("synth3_clean" if clean else "synth3_original",o.flatten(ds),models)
    b.emit("EPR5_COMPLETE",seconds=time.perf_counter()-t,db_writes=False,external_model_calls=False,holdout2_accessed=False,production_registry_written=False)

if __name__=="__main__":main()
