"""Bounded condition-local ranking, no model/ACL/identity-policy changes."""
from .v7_ranking import equal_rank_rrf,require

def local_prior(prior,cond,expected,ds,ps,kl,k):
    # Only complete-condition matches in the leading tier. Global top-20
    # truncation otherwise gives many rare-name matches identical zero RRF.
    if not prior or not any(expected) or cond(prior[0])!=expected:return list(prior),k,False
    pool=[d for d in prior if cond(d)==expected]
    if len(pool)<=4:return list(prior),k,False
    scores=equal_rank_rrf(pool,[(ds,1,False),(ps,1,False),(kl,1,True)])
    old={d:i for i,d in enumerate(prior)}
    order=sorted(pool,key=lambda d:(-scores[d],old[d]))
    chosen=set(pool)
    out=order+[d for d in prior if d not in chosen]
    require(len(out)==len(prior) and set(out)==set(prior),"LOCAL_PRIOR_SCOPE")
    return out,min(8,len(pool)),True

def self_test():
    prior=list("abcdefz")
    cond=lambda d:(0,0,int(d!="z"))
    ds=dict(zip(prior,[.4,.5,.6,.7,.8,.9,.99]))
    ps=dict(ds);kl={}
    out,k,changed=local_prior(prior,cond,(0,0,1),ds,ps,kl,4)
    require(out==list("fedcbaz") and k==6 and changed,"LOCAL_PRIOR_TEST")
    require(local_prior(prior[:3],cond,(0,0,1),ds,ps,kl,4)==(prior[:3],4,False),"LOCAL_PRIOR_SHORT")
    require(local_prior(prior,cond,(1,0,1),ds,ps,kl,4)==(prior,4,False),"LOCAL_PRIOR_PARTIAL")
    require(local_prior(prior,cond,(0,0,0),ds,ps,kl,4)==(prior,4,False),"LOCAL_PRIOR_NO_CONDITION")
    print("V7_LOCAL_PRIOR_SELF_TEST_PASS",flush=True)
if __name__=="__main__":self_test()
