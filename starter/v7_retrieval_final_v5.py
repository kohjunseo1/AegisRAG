"""Final bounded ranking experiment. No new model, gold, or identity joins."""
from .v7_ranking import fusion,require
from .v7_selection_ab import fused_slots

def semantic_tail(ranked,dr,kr,*,keep=10,depth=60):
    # Preserve the leading ranked evidence. Expand the tail from existing
    # authorized dense/lexical scores. This is a candidate ranking only;
    # the caller still applies the original evidence selection and cap.
    head=list(ranked[:keep]);seen=set(head)
    scores=fusion([(dr,2),(kr,1)],depth)
    order={d:i for i,d in enumerate(ranked)}
    tail=sorted((set(scores)|set(ranked))-seen,
        key=lambda d:(-scores.get(d,0),order.get(d,10**9),d))
    out=head+tail
    require(len(out)==len(set(out)) and set(ranked)<=set(out)<=set(dr)|set(kr),"SEMANTIC_TAIL_SCOPE")
    return out

def blended_name(prior,prefix,logits,cond):
    # Preserve the leading condition tier and the scored slots. CE evidence
    # is combined with the independent retrieval prior rather than replacing it.
    return fused_slots(prior,prefix,logits,cond,1.0)

def self_test():
    ranked=["b","a","c","d"]
    r=semantic_tail(ranked,list("abcdef"),list("fedcba"),keep=2,depth=6)
    require(r[:2]==ranked[:2] and set(r)==set("abcdef"),"SEMANTIC_TAIL_TEST")
    require(semantic_tail([],[],[])==[],"SEMANTIC_TAIL_EMPTY")
    prior=["a","b","c","z"];cond=lambda d:(int(d!="z"),)
    out=blended_name(prior,prior[:3],dict(a=1,b=3,c=2),cond)
    require(set(out)==set(prior) and out[-1]=="z","BLENDED_NAME_SCOPE")
    print("V7_RETRIEVAL_V5_SELF_TEST_PASS",flush=True)
if __name__=="__main__":self_test()
