"""Semantic-only search discovery. Ranking/evidence remain separate.
No labels, model calls, raw text, identity decisions or authorization changes.
"""
import math

def require(ok,code):
    if not ok:raise RuntimeError(code)

def semantic_discovery(prior,dr,kr,ds,*,keep=20,depth=60,absolute=.30,delta=.08):
    """Preserve the old ranked head and compare broad retrieval strategies
    on the same scores. Adaptive lists use the existing cosine cutoff;
    they are unverified discovery candidates, not LLM evidence."""
    require(len(set(prior))==len(prior) and len(set(dr))==len(dr)
        and len(set(kr))==len(kr),"SEMANTIC_DUPLICATE")
    allowed=set(dr)
    require(set(prior)<=allowed and set(kr)<=allowed and allowed<=set(ds)
        and all(math.isfinite(ds[d]) for d in allowed),"SEMANTIC_SCOPE")
    head=list(prior[:keep]);seen=set(head)
    scores={}
    for rank,weight in ((dr,2),(kr,1)):
        for i,d in enumerate(rank[:depth],1):scores[d]=scores.get(d,0.)+weight/(60+i)
    old={d:i for i,d in enumerate(prior)}
    tail=sorted((set(scores)|set(prior))-seen,
        key=lambda d:(-scores.get(d,0.),old.get(d,10**9),d))
    hybrid=head+tail
    # Dense-first is a shadow alternative, not an automatic fallback for
    # missed or unresolved PII. No extra cross-encoder or embedding call.
    dense=list(dr[:depth])
    hybrid_depth=hybrid[:depth]
    best=max((ds[d] for d in allowed),default=-1.)
    def cutoff(rank):
        return [d for d in rank if ds[d]>=absolute and ds[d]>=best-delta]
    options=dict(dense_rank60=dense,hybrid_rank60=hybrid_depth,
        dense_adaptive=cutoff(dense),hybrid_adaptive=cutoff(hybrid_depth))
    require(hybrid[:len(head)]==head and set(prior)<=set(hybrid)<=allowed
        and all(len(v)<=depth and set(v)<=allowed for v in options.values()),"SEMANTIC_DISCOVERY_SCOPE")
    return hybrid,options

def self_test():
    dr=list("abcdefgh");kr=list("hgfedcba")
    ds=dict(zip(dr,[.8,.79,.78,.77,.76,.75,.50,.29]))
    prior=list("badc")
    rank,opts=semantic_discovery(prior,dr,kr,ds,keep=4,depth=8)
    require(rank[:4]==prior and set(rank)==set(dr),"SEMANTIC_HEAD")
    require(opts["dense_rank60"]==dr and opts["dense_adaptive"]==list("abcdef"),"SEMANTIC_DENSE")
    require(set(opts["hybrid_adaptive"])==set("abcdef"),"SEMANTIC_HYBRID")
    require(semantic_discovery([],[],[],{})==([],dict(dense_rank60=[],hybrid_rank60=[],dense_adaptive=[],hybrid_adaptive=[])),"SEMANTIC_EMPTY")
    try:semantic_discovery(["outside"],dr,kr,ds)
    except RuntimeError as e:require(str(e)=="SEMANTIC_SCOPE","SEMANTIC_SCOPE_TEST")
    else:raise RuntimeError("SEMANTIC_SCOPE_TEST")
    print("V7_SEMANTIC_V6_SELF_TEST_PASS",flush=True)
if __name__=="__main__":self_test()
