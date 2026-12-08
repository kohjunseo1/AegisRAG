#!/usr/bin/env python3
"""EPR18-B: replay legacy identity ML, swap relation evidence at inference only.
Offline development diagnostics; no encoder training, no DB, no Holdout2.
Gold ownership is diagnostic only. No tuning on Synth3.
"""
import argparse, copy, json, os, secrets, sys, time
from pathlib import Path
from collections import defaultdict, Counter
from itertools import combinations
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E


def gold_local_links(d):
    # Preserve observed local groups. If several pure groups contain the true
    # owner, choose nearest (same one-group output contract as F2).
    by_doc=defaultdict(list)
    for ms in d['local'].values(): by_doc[next(iter(ms))[0]].append(tuple(sorted(ms)))
    out={}; missing=multi=0
    for v,p in d['owner'].items():
        gs=[ms for ms in by_doc[v[0]] if all(d['truth'][m]==p for m in ms)]
        if not gs:
            missing+=int(any(m[0]==v[0] and x==p for m,x in d['truth'].items()));continue
        multi+=len(gs)>1
        out[v]=min(gs,key=lambda ms:(min(abs(m[1]-v[2]) for m in ms),ms))
    return out,dict(visible_without_pure_group=missing,multiple_gold_groups=multi)


def evidence_map(d,links):
    result=defaultdict(lambda:defaultdict(set))
    for v,ms in links.items():
        lab,tok=d['attrs'][v]
        for m in ms: result[m][lab].add(tok)
    return {m:dict(a) for m,a in result.items()}


def modified_nodes(old,d,strict,wide,suffix,mode):
    nodes=copy.deepcopy(old['nodes']);R.need(set(nodes)==set(d['nodes']),'MENTION_JOIN')
    s,w=evidence_map(d,strict),evidence_map(d,wide)
    for m,n in nodes.items():
        if mode=='replace':
            n['strict']=s.get(m,{});n['wide']=w.get(m,{})
        elif mode=='augment':
            # Do not add F2 to the old hard RRN conflict channel.
            n['wide']=E.merge_attrs(n['wide'],w.get(m,{}))
        else:raise ValueError(mode)
    E.local_features(nodes,suffix)
    _,_,cand=E.candidates(nodes,suffix)
    pairs=sorted(cand);fs=E.features(nodes,pairs,suffix)
    return nodes,pairs,fs


def report_candidates(truth,pairs):
    return E.pair_score(truth,{E.edge(a,b) for a,b in pairs})['cross_doc']


def coverage(d,links,suffix):
    ev=evidence_map(d,links);names=d['nodes'];truth=d['truth'];out=defaultdict(set)
    for a,b in combinations(sorted(names),2):
        if a[0]==b[0]:continue
        k=E.edge(a,b);compatible=names[a]==names[b] or suffix(names[a],names[b]);
        if names[a]==names[b]:out['exact_name'].add(k)
        if compatible:out['name_or_suffix'].add(k)
        la,lb=ev.get(a,{}),ev.get(b,{})
        shared={lab for lab in E.LABELS if la.get(lab,set())&lb.get(lab,set())}
        for lab in shared:out['shared_'+lab].add(k)
        if shared:out['any_shared_attribute'].add(k)
        if shared & R.CONTACT:out['shared_contact'].add(k)
        if compatible and shared & R.CONTACT:out['name_and_contact'].add(k)
        if compatible and (R.RRN in shared or R.CONTACT<=shared):out['name_and_strong'].add(k)
    keys=['exact_name','name_or_suffix','any_shared_attribute','shared_contact','name_and_contact','name_and_strong']+['shared_'+x for x in E.LABELS]
    return {k:report_candidates(truth,out[k]) for k in keys}


def run_model(d,nodes,pairs,fs,model,links):
    name,j,vec,clf,t,strict=model
    probs=clf.predict_proba(vec.transform([f[j] for f in fs]))[:,1]
    scores=dict(zip(pairs,map(float,probs)))
    groups=E.cluster(nodes,scores,strict,True)
    result=R.registry_metrics(d,groups,links)
    result['threshold']=strict;result['candidate_threshold']=t
    result['candidate_coverage']=report_candidates(d['truth'],pairs)
    result['accepted_pair_only']=report_candidates(d['truth'],[p for p,v in scores.items() if v>=t])
    return result


def self_test():
    R.self_test();E.self_test()
    a=('a',0,1);b=('b',0,1);c=('c',0,1);v=('a','phone_number',2,3);w=('b','phone_number',2,3);x=('c','phone_number',2,3)
    d=dict(nodes={a:'가상민',b:'가상민',c:'가상민'},truth={a:'1',b:'1',c:'2'},attrs={v:('phone_number','x'),w:('phone_number','x'),x:('phone_number','y')},owner={v:'1',w:'1',x:'2'},local={m:{m} for m in (a,b,c)})
    links,diag=gold_local_links(d);R.need(len(links)==3 and not diag['visible_without_pure_group'],'GOLD_LINK_TEST')
    cov=coverage(d,links,lambda x,y:False);R.need(cov['name_and_contact']['tp']==1 and cov['name_and_contact']['fp']==0,'COVERAGE_TEST')
    old={'nodes':{m:dict(name='가상민',role=None,role4=None,aff=None,strict={},wide={},team4={}) for m in (a,b,c)}}
    n,p,f=modified_nodes(old,d,links,links,lambda x,y:False,'replace');R.need(n[a]['strict']['phone_number']=={'x'} and not old['nodes'][a]['strict'] and len(p)==len(f)==3,'REPLACE_TEST')
    R.emit('EPR18B_SELF_TEST',passed=True)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data',type=Path);p.add_argument('--scores',type=Path);p.add_argument('--out',type=Path);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--self-test',action='store_true');a=p.parse_args();self_test()
    if a.self_test:return
    R.need(a.data and a.scores and a.out,'REQUIRED_ARGUMENTS');sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    start=time.perf_counter();secret=secrets.token_bytes(32)
    # Same ephemeral HMAC domain for all evidence channels. No literal identifiers in output.
    def token(_secret,lab,value):return make_hmac_token(secret,lab,value)
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False)
    train=E.prepare('synth2',a.root,own,token,refine,nodes_for,t4,suffix,True);tr,va=E.score_partition(train['truth'],train['pairs']);models=E.train_models(train,tr,va);model=next(m for m in models if m[0]=='F2_local_frequency');del train,models
    R.emit('EPR18B_FROZEN',legacy_model=model[0],candidate_threshold=model[4],guarded_threshold=model[5])
    d=R.load_inputs(a.root,a.data,a.scores,token);old=E.prepare('synth3',a.root,own,token,refine,nodes_for,t4,suffix,False);R.need(d['truth']==old['truth'],'LEGACY_GOLD_PARITY')
    best=R.proposals(d,'best_f1');p95=R.proposals(d,'p95');o=R.own_score(d,best);R.need((o['tp'],o['fp'],o['negative_false_link'])==(683,58,8),'F2_REPLAY');gold,diag=gold_local_links(d)
    result=dict(development_only=True,gold_spans=True,source_revision=E.REV,data_sha256=d['manifest']['data_sha256'],gold_ownership_diagnostic=diag,ownership={},coverage={},results={})
    for name,links in [('F2_best',best),('F2_p95',p95),('gold_local_diagnostic',gold)]:
        result['ownership'][name]=R.own_score(d,links);result['coverage'][name]=coverage(d,links,suffix);R.emit('EPR18B_EVIDENCE',mode=name,ownership=result['ownership'][name],coverage=result['coverage'][name])
        for mode in ('single_contact','strong_guarded'):
            g,extra=R.identity_groups(d,links,suffix,mode)
            # Fixed F2 propagation input across identity variants, even gold-anchor diagnostic.
            r=R.registry_metrics(d,g,best);r.update(extra);result['results'][name+'/'+mode]=r;R.emit('EPR18B_RESULT',mode=name+'/'+mode,**r)
    for name in ('legacy_exact','F2_replace','F2_augment','gold_replace_diagnostic'):
        if name=='legacy_exact':nodes,pairs,fs=old['nodes'],old['pairs'],old['features']
        else:nodes,pairs,fs=modified_nodes(old,d,gold if name.startswith('gold') else p95,gold if name.startswith('gold') else best,suffix,'augment' if name=='F2_augment' else 'replace')
        r=run_model(d,nodes,pairs,fs,model,best);result['results'][name]=r;R.emit('EPR18B_RESULT',mode=name,**r)
        if name=='legacy_exact':
            m=r['identity']['cross_doc'];R.need((m['tp'],m['fp'],m['fn'])==(2550,516,485),'LEGACY_PARITY_FAILED: inspect environment/source before interpreting substitutions')
    result.update(seconds=time.perf_counter()-start,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,transfer_only_diagnostic=True)
    a.out.parent.mkdir(parents=True,exist_ok=True);tmp=a.out.with_suffix('.tmp');tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False));tmp.replace(a.out);R.emit('EPR18B_COMPLETE',output=str(a.out),seconds=result['seconds'])
if __name__=='__main__':os.umask(0o077);main()
