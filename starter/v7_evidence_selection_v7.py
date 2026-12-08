"""Cap-aware evidence ranking: no new model, gold, or identity policy."""
import math
def require(ok,code):
    if not ok:raise RuntimeError(code)

def semantic_rank(prior,dr,kr,prefix,logits,ds,depth=60):
    """Keep the actually CE-scored head, rank the remainder by dense score.
    Both retrieval channels contribute candidates. Existing cutoff, gap and
    20-document evidence budget are applied by the caller, not relaxed."""
    require(len(set(prior))==len(prior) and set(prior)<=set(dr)
        and set(kr)<=set(dr) and set(dr)<=set(ds),"V7_SEMANTIC_SCOPE")
    head=[d for d in prior if d in prefix and d in logits]
    old={d:i for i,d in enumerate(prior)}
    pool=set(prior)|set(dr[:depth])|set(kr[:depth])
    require(all(math.isfinite(ds[d]) for d in pool),"V7_SEMANTIC_FINITE")
    tail=sorted(pool-set(head),key=lambda d:(-ds[d],old.get(d,10**9),d))
    out=head+tail
    require(len(out)==len(pool) and set(out)==pool and out[:len(head)]==head,"V7_SEMANTIC_RANK")
    return out

def name_prune(chosen,ds,local_scores,logits,provisional,rescue,cond,expected):
    """Remove only CE-scored, full-condition candidates with disagreement
    confirmed by an independent dense gap. No imputation for unscored docs.
    Keep rank, prior provisional flags, and the conservative rescue contract."""
    from .v7_retrieval_final_v3 import clear_gap
    if provisional or rescue is not None or not any(expected):return list(chosen)
    scored=[d for d in chosen if d in logits and d in local_scores and cond(d)==expected]
    if len(scored)<3:return list(chosen)
    bad_ce=clear_gap(scored,logits,.5)
    bad_doc=clear_gap(scored,ds,.02)
    bad_local=clear_gap(scored,local_scores,.02)
    # Both semantic representations agree with CE before pruning.
    bad=bad_ce&bad_doc&bad_local
    out=[d for d in chosen if d not in bad]
    return out if out else list(chosen)

def self_test():
    ds=dict(a=.72,b=.70,c=.69,d=.68,e=.67,f=.65)
    r=semantic_rank(["b","a","d"],list("abcdef"),["f","d"],["a","b"],{"a":0,"b":1},ds)
    require(r==list("bacdef"),"V7_SEMANTIC_ORDER")
    require(semantic_rank([],[],[],[],{},{})==[],"V7_SEMANTIC_EMPTY")
    try:semantic_rank(["outside"],list("abc"),[],[],{},ds)
    except RuntimeError as e:require(str(e)=="V7_SEMANTIC_SCOPE","V7_SEMANTIC_FAIL")
    else:raise RuntimeError("V7_SEMANTIC_FAIL")
    d=dict(a=.8,b=.79,c=.5,z=.4);ce=dict(a=3,b=2.9,c=-6)
    cond=lambda _: (0,0,1)
    require(name_prune(list("abcz"),d,d,ce,False,None,cond,(0,0,1))==list("abz"),"V7_NAME_PRUNE")
    require(name_prune(list("abcz"),d,d,ce,True,None,cond,(0,0,1))==list("abcz"),"V7_NAME_PROVISIONAL")
    print("V7_CAP_AWARE_EVIDENCE_SELF_TEST_PASS",flush=True)
if __name__=="__main__":self_test()
