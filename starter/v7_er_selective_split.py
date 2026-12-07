"""Selective competing-anchor split, not proof of distinct identities.
Reuse frozen A187 candidate bundle; no model inference or DB writes.
All predictions fixed before Gold access. No name/ID-specific exceptions.
"""
import argparse
from collections import defaultdict
from itertools import combinations
import json,os,time
from pathlib import Path

TYPES={'resident_registration_number','phone_number','email'}

def partition(g,anchors,names,mode):
    parent={m:m for m in g}
    def root(m):
        while parent[m]!=m:
            parent[m]=parent[parent[m]];m=parent[m]
        return m
    def join(x,y):
        x,y=root(x),root(y)
        if x!=y:parent[max(x,y)]=min(x,y)
    idx=defaultdict(list)
    for m in sorted(g):
        for a in anchors.get(m,()):idx[names[m],a].append(m)
    for ms in idx.values():
        for m in ms[1:]:join(ms[0],m)
    comps=defaultdict(set)
    for m in g:comps[root(m)].add(m)
    cc=list(comps.values())
    support=[set().union(*(anchors.get(m,set()) for m in c)) for c in cc]
    # Distinct values are not proof of distinct people: a person can have
    # multiple contacts. This trigger only proposes a provisional split.
    risky=False
    for x,y in combinations(range(len(cc)),2):
        if not ({names[m] for m in cc[x]} & {names[m] for m in cc[y]}):continue
        both=0
        for t in TYPES:
            a={v for k,v in support[x] if k==t};b={v for k,v in support[y] if k==t}
            if a and b and a.isdisjoint(b):both+=1
        if both >= (2 if mode=='two_types' else 1):risky=True
    return (cc if risky else [g]),risky

def refine(groups,links,anchors,names,mode):
    out=[];flag=0
    for g in groups:
        gs,risk=partition(g,anchors,names,mode);out.extend(gs);flag+=risk
    lookup={m:i for i,g in enumerate(out) for m in g}
    keep={v:ms for v,ms in links.items() if len({lookup[m] for m in ms})==1}
    return out,keep,flag

def self_test():
    a,b,c,d=('a',0,1),('b',0,1),('c',0,1),('d',0,1)
    n=dict.fromkeys((a,b,c,d),'same');g={a,b,c,d}
    anchors={a:{('phone_number','1')},b:{('phone_number','1')},c:{('phone_number','2')}}
    assert set(map(frozenset,partition(g,anchors,n,'one_type')[0]))=={frozenset({a,b}),frozenset({c}),frozenset({d})}
    assert partition(g,anchors,n,'two_types')==([g],False)
    assert partition(g,{a:{('phone_number','1')},b:{('email','2')}},n,'one_type')==([g],False)
    v=('a','email',2,3);assert refine([g],{v:(a,b)},anchors,n,'one_type')[1]=={v:(a,b)}
    assert partition(g,{},n,'one_type')==([g],False)
    print('V7_ER_SELECTIVE_SPLIT_SELF_TEST_PASS',flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bundle',type=Path)
    p.add_argument('--reference',type=Path)
    p.add_argument('--self-test',action='store_true')
    a=p.parse_args();self_test()
    if a.self_test:return
    from . import v7_reer_eval as E
    from .v7_reer_bridge import read_detected
    from .v7_person_profile import profile
    from .v7_homonym_audit import audit
    from .s2_pseudonymizer import make_hmac_token
    os.umask(0o077);start=time.perf_counter()
    E.require(a.bundle is not None and a.bundle.resolve().is_relative_to(E.AUDIT.resolve()),'BUNDLE_PATH')
    docs=E.EVAL/'holdout_labeled.jsonl'
    E.require(E.sha(docs)==E.DOC_SHA,'SOURCE_HASH')
    rows,key,ready=read_detected(docs)
    z=json.loads(a.bundle.read_text())
    E.require(z['schema']=='v7_a187_comparison_v1' and z['document_hashes']==ready and all(z[k] is False for k in ('db_writes','restore_authorized','external_transfer_approved')),'BUNDLE')
    c=z['candidates']['rank_guard_holder']
    gs=[set(map(tuple,g)) for g in c['groups']]
    ls={tuple(x['occurrence']):tuple(map(tuple,x['mentions'])) for x in c['links']}
    names={};profiles={};attrs={};texts={}
    for d,t,es in rows:
        texts[d]=t
        for e in es:
            l,s,b=e['label'],e['start'],e['end'];tok,norm=make_hmac_token(key,l,t[s:b])
            if l=='person':
                m=(d,s,b);names[m]=norm;profiles[m]=profile(t,s,b)
            else:attrs[d,l,s,b]=(l,tok)
    E.validate(gs,ls,set(names),attrs)
    E.require(len(ls)==len(c['links']) and all(x['status']=='PROVISIONAL' and attrs[tuple(x['occurrence'])]==(x['occurrence'][1],x['value_token']) for x in c['links']),'LINK_DRIFT')
    anchors=defaultdict(set)
    for v,ms in ls.items():
        if len(ms)==1 and v[1] in TYPES:anchors[ms[0]].add(attrs[v])
    variants={'baseline':(gs,ls,0)}
    for mode in ('two_types','one_type'):
        variants[mode]=refine(gs,ls,anchors,names,mode)
    for g,l,_ in variants.values():E.validate(g,l,set(names),attrs)
    # Gold access only after predictions frozen.
    persons=E.EVAL/'holdout_persons_gold.jsonl'
    E.require(E.sha(persons)==E.PERSON_SHA,'PERSON_HASH')
    pg={str(x['id']):x['persons'] for x in E.jsonl(persons)}
    truth={(d,e['start'],e['end']):e['person_id'] for d in ready for e in pg[d]}
    E.require(set(truth)==set(names),'SPAN_DRIFT')
    ref=json.loads(E.locate_reference(a.reference).read_text())
    E.require(ref['document_sha256']==E.DOC_SHA and ref['person_gold_sha256']==E.PERSON_SHA,'REFERENCE_SOURCE')
    refs={str(x['doc_id']):x['attributes'] for x in ref['rows']}
    owner={};gold_attrs={}
    for d in ready:
        local={(e['start'],e['end']):e['person_id'] for e in pg[d]}
        for e in refs[d]:
            v=(d,e['label'],e['start'],e['end']);st=e['status']
            E.require(st in ('PERSON_ASSOCIATED','EVENT_OR_ORG','UNCERTAIN'),'REFERENCE_STATUS')
            ps={local[tuple(m)] for m in e['owner_mentions']} if st=='PERSON_ASSOCIATED' else set()
            E.require(st!='PERSON_ASSOCIATED' or len(ps)==1,'REFERENCE_OWNER')
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],make_hmac_token(key,v[1],texts[d][v[2]:v[3]])[0])
    out={}
    base_pairs=E.pairs(gs,True)
    for mode,(g,l,n) in variants.items():
        r=E.score(g,l,truth,owner,attrs,gold_attrs)
        h=audit(names,g,truth,profiles)
        r['homonym']=h['same_name_cross_doc_pairs']
        r['flagged_groups']=n
        removed=base_pairs-E.pairs(g,True)
        r['removed_correct_pairs']=sum(truth[x]==truth[y] for x,y in removed)
        r['removed_false_pairs']=sum(truth[x]!=truth[y] for x,y in removed)
        r['deferred_ownership']=len(set(ls)-set(l))
        out[mode]=r
    print('V7_ER_SELECTIVE_SPLIT_RESULT',json.dumps(dict(documents=len(ready),results=out,
        scope='A187_development_selective_split_candidate_not_authority',ownership_reference='provisional',
        independent_test=False,db_writes=False,external_calls=0,model_forward_calls=0,
        serving_changed=False,seconds=round(time.perf_counter()-start,3)),ensure_ascii=False),flush=True)

if __name__=='__main__':main()
