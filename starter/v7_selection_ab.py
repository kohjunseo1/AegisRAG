"""Development-only ablation; reuse one query forward and identical candidate scores.

No Gold in variants. No changes to live candidate ordering, ACL, or evidence.
CE4 is a replay of the first four already scored pairs, not measured latency.
"""
from .v7_retrieval_final_v3 import (
    provisional_selection,clear_gap,rescue_top1,rank_with_ce,equal_ranks,require,emit)
from .v7_final_live_smoke import relevance_rejected

FLOORS=(.25,.30,.35,.40,.45,.50)
DELTAS=(.05,.08,.10)
NAME_MODES=("NAME_PRIOR","NAME_RRF_CE05","NAME_RRF_CE10","NAME_RRF_CE20","NAME_CE4_REPLAY")

def select(rank,ds,cond,expected,route,ps,absolute,delta):
    chosen,prov=provisional_selection(rank,ds,cond,expected,route,absolute=absolute,delta=delta)
    if route=="semantic" and not prov:
        rejected=clear_gap(chosen,ds,.02)
        chosen=[d for d in chosen if d not in rejected]
    if ps is not None:
        chosen,_=rescue_top1(rank,chosen,cond,expected,ps,prov,absolute=absolute,delta=delta)
    return chosen

def fused_slots(prior,prefix,logits,cond,weight):
    # Same leading condition tier and same scored slots as baseline.
    # Unscored documents never get silently promoted or assigned a fake CE score.
    out=list(prior);pos={d:i for i,d in enumerate(prior,1)}
    scored=[d for d in prefix if d in logits]
    cr=equal_ranks(scored,logits)
    for tier in {cond(d) for d in scored}:
        ix=[i for i,d in enumerate(prior) if d in cr and cond(d)==tier]
        order=sorted((prior[i] for i in ix),key=lambda d:(
            -(1/(60+pos[d])+weight/(60+cr[d])),pos[d]))
        for i,d in zip(ix,order):out[i]=d
    return out

def variants(route,rank,ds,cond,expected,ps,prior,prefix,logits,chosen,signals):
    require(select(rank,ds,cond,expected,route,ps,.30,.08)==chosen,"SELECTION_AB_BASELINE_DRIFT")
    out={}
    for a in FLOORS:
        for d in DELTAS:
            key=f"S{a:.2f}_D{d:.2f}"
            out[key]=dict(selected_ids=select(rank,ds,cond,expected,route,ps,a,d))
    if route=="name" and prior is not None:
        ranks={"NAME_PRIOR":list(prior)}
        for w,k in ((.5,"NAME_RRF_CE05"),(1.,"NAME_RRF_CE10"),(2.,"NAME_RRF_CE20")):
            ranks[k]=fused_slots(prior,prefix,logits,cond,w)
        first=prefix[:4]
        ranks["NAME_CE4_REPLAY"]=rank_with_ce(prior,first,{d:logits[d] for d in first if d in logits},cond)
        for k,r in ranks.items():
            require(set(r)==set(rank) and len(r)==len(rank),"SELECTION_AB_RANK_SCOPE")
            pairs=0 if k=="NAME_PRIOR" else min(4,len(logits)) if k=="NAME_CE4_REPLAY" else len(logits)
            out[k]=dict(ranked_ids=r,selected_ids=select(r,ds,cond,expected,route,ps,.30,.08),estimated_ce_pairs=pairs)
    return out

def self_test():
    ds={"a":.65,"b":.61,"c":.52};cond=lambda d:(0,0,0)
    rank=["a","b","c"]
    require(select(rank,ds,cond,(0,0,0),"semantic",None,.30,.08)==["a","b"],"SELECTION_AB_CUTOFF")
    require(select(rank,ds,cond,(0,0,0),"semantic",None,.66,.08)==[],"SELECTION_AB_EMPTY")
    require(fused_slots(rank,["a","c"],{"a":0.,"c":1.},cond,0.)==rank,"SELECTION_AB_FUSION_ZERO")
    require(fused_slots(rank,["a","c"],{"a":0.,"c":1.},cond,100.)==["c","b","a"],"SELECTION_AB_FUSION_SLOTS")
    print("V7_SELECTION_AB_SELF_TEST_PASS",flush=True)

def report(results,neg,gold,metrics):
    def variant(rows,key):
        return {q:{**d,**d.get("selection_ab",{}).get(key,{})} for q,d in rows.items()}
    def gate(rows):
        return {q for q,d in rows.items() if relevance_rejected(d["route"],d.get("relevance_signals"))}
    def rejected(rows,discard):
        return sum(q in discard or not d.get("selected_ids",[]) for q,d in rows.items())
    def summary(rows,discard):
        m=metrics(rows,gold,discard);p=m["selected_precision"];r=m["selected_recall"]
        m["selected_f1"]=2*p*r/(p+r) if p is not None and r is not None and p+r else 0.
        m["empty_positive_queries"]=rejected(rows,discard)
        return m
    gpos=gate(results);gneg=gate(neg)
    base=summary(results,set())
    emit("V7_SELECTION_AB_BASELINE",selected=base,negative_rejected=rejected(neg,set()),
         gate_negative_rejected=rejected(neg,gneg),gate_positive_rejected=len(gpos))
    for a in FLOORS:
        for d in DELTAS:
            key=f"S{a:.2f}_D{d:.2f}";pos=variant(results,key);negative=variant(neg,key)
            emit("V7_SELECTION_AB_RESULT",absolute=a,delta=d,selected=summary(pos,set()),
                 with_gate=summary(pos,gpos),negative_rejected=rejected(negative,set()),
                 negative_rejected_with_gate=rejected(negative,gneg),negative_total=len(negative),
                 lost_selected_hit1=sorted(q for q,g in gold.items() if results[q].get("selected_ids",[])[:1]
                     and results[q]["selected_ids"][0] in g and not set(pos[q].get("selected_ids",[])[:1])&g),
                 production_enabled=False)
    for mode in NAME_MODES:
        pos=variant(results,mode)
        old_pairs=sum(d.get("ce_pairs",0) for d in results.values() if d["route"]=="name")
        new_pairs=sum(d.get("estimated_ce_pairs",d.get("ce_pairs",0)) for d in pos.values() if d["route"]=="name")
        lost=[];gained=[]
        for q,g in gold.items():
            b=bool(set(results[q].get("ranked_ids",[])[:1])&g)
            n=bool(set(pos[q].get("ranked_ids",[])[:1])&g)
            if b and not n:lost.append(q)
            if n and not b:gained.append(q)
        emit("V7_SELECTION_NAME_RANK_RESULT",mode=mode,rank=metrics(pos,gold,set(),"ranked_ids"),
             selected=summary(pos,set()),lost_hit1=lost,gained_hit1=gained,
             baseline_name_ce_pairs=old_pairs,estimated_name_ce_pairs=new_pairs,
             latency_measured=False,production_enabled=False)
    emit("V7_SELECTION_AB_COMPLETE",threshold_combinations=len(FLOORS)*len(DELTAS),name_modes=len(NAME_MODES),
         queries=len(results),negatives=len(neg),extra_model_inference=False,db_writes=False,holdout2_accessed=False)
