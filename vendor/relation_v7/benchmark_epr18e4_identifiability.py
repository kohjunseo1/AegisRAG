#!/usr/bin/env python3
"""Development-only identifiability audit and simulated train-name collision ablation.
No raw text, identifiers or gold-derived decisions in output. Gold evidence is oracle diagnostics only.
"""
import argparse, copy, os, random, sys, time, json
from pathlib import Path
from collections import Counter, defaultdict
from itertools import combinations, product
import numpy as np
from threadpoolctl import threadpool_limits
from sklearn.feature_extraction import DictVectorizer
from sklearn.ensemble import HistGradientBoostingClassifier
import benchmark_epr18e2b_ambiguity as B
import benchmark_epr18e3_targeted as T
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18e_stability as S
import benchmark_epr18c3_refit as C
import benchmark_epr18d_audit as D
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A

def emit(tag,**kw):R.emit('EPR18E4_'+tag,**kw)
def evidence(d,links):
    z=defaultdict(set)
    for v,ms in links.items():
        for m in ms:z[m].add(d['attrs'][v])
    return z

def oracle_evidence(d):
    by=defaultdict(list)
    for m,pid in d['truth'].items():by[m[0],pid].append(m)
    return evidence(d,{v:by[v[0],pid] for v,pid in d['owner'].items()})

def ev_signature(x,y):
    common={l for l,v in x&y};lx={l for l,v in x};ly={l for l,v in y};diff={l for l in lx&ly if not ({v for k,v in x if k==l}&{v for k,v in y if k==l})}
    return ('shared' if common else 'no_shared', 'both_have' if x and y else 'one_missing' if x or y else 'both_missing', 'disjoint' if diff else 'no_disjoint', 'rrn_disjoint' if R.RRN in diff else 'no_rrn_disjoint')

def audit_evidence(d,n,old,sc,flags,suffix,t):
    h=E.cluster(n,sc,t,True);pp=T.partition_pairs(h);ev=F.Fusion(d,suffix,flags,n,sc=sc,t=t);F.attach_rules(ev,old);links=P.local_links(d,old,ev);S.restrict(ev,links['screened']);gold=oracle_evidence(d)
    channels={k:evidence(d,links[k]) for k in ('best_f1','p95','screened')};channels['oracle_local_ownership']=gold
    for ch in ('strict','wide','team4','local'):
        channels['gb_'+ch]={m:{(lab,v) for lab,vs in n[m][ch].items() for v in vs} for m in n}
    strata={k:defaultdict(Counter) for k in channels};no_flag=defaultdict(Counter);groups=[]
    for ms in h.values():
        if len({m[0] for m in ms})<2:continue
        _,cnt,pf,_=T.profile(d,n,ev,sc,ms);p=T.partition_pairs({0:ms});fp=sum(d['truth'][a]!=d['truth'][b] for a,b in p);gs=defaultdict(Counter);score=defaultdict(list)
        for a,b in p:
            label='tp' if d['truth'][a]==d['truth'][b] else 'fp';score[label].append(sc[E.edge(a,b)])
            for ch,z in channels.items():
                sig=ev_signature(z.get(a,set()),z.get(b,set()))
                for k in sig:strata[ch][k][label]+=1
                if ch=='oracle_local_ownership':
                    for k in sig:gs[k][label]+=1
                    if not pf.get(E.edge(ev.loc[a],ev.loc[b]),set()):
                        for k in sig:no_flag[k][label]+=1
        def stats(xs):return dict(count=len(xs),min=float(min(xs)),median=float(np.median(xs)),max=float(max(xs))) if xs else dict(count=0)
        groups.append(dict(tp=len(p)-fp,fp=fp,mentions=len(ms),documents=len({m[0] for m in ms}),gold_local_evidence={k:dict(v) for k,v in gs.items()},score={k:stats(v) for k,v in score.items()},observed_flags=dict(cnt)))
    groups.sort(key=lambda x:(-x['fp'],-x['tp'],x['mentions']));return dict(identity=E.pair_score(d['truth'],pp)['cross_doc'],channels={k:{x:dict(y) for x,y in v.items()} for k,v in strata.items()},no_screened_pair_flag_oracle_evidence={k:dict(v) for k,v in no_flag.items()},largest_error_groups=[g for g in groups if g['fp']],ownership={k:R.own_score(d,v) for k,v in links.items()},oracle_is_diagnostic_only=True)

def distribution(d,design,sc):
    n,pairs,fs=design;out=defaultdict(Counter);groups=defaultdict(Counter);exact=defaultdict(Counter)
    for p,f in zip(pairs,fs):
        a,b=p
        if a[0]==b[0]:continue
        y='same' if d['truth'][a]==d['truth'][b] else 'different';name='exact' if f['name_exact'] else 'suffix' if f['name_suffix'] else 'other';shared=any(f.get('strict_'+lab+'_match',0) or f.get('wide_'+lab+'_match',0) or f.get('team4_'+lab+'_match',0) for lab in E.LABELS)
        for k in ('all',name,name+('_shared' if shared else '_no_shared')):out[k][y]+=1
        s=sc[p];groups[name+('_shared' if shared else '_no_shared')][f'{y}_score_bin_{min(9,int(s*10))}']+=1
        # identical feature vectors necessarily receive identical deterministic scores.
        key=tuple(sorted(f.items()));exact[key][y]+=1
    ambiguous=[z for z in exact.values() if z['same'] and z['different']]
    return dict(counts={k:dict(v) for k,v in out.items()},score_hist={k:dict(v) for k,v in groups.items()},exact_feature_collision=dict(vectors=len(ambiguous),same=sum(z['same'] for z in ambiguous),different=sum(z['different'] for z in ambiguous),unavoidable_pair_errors_at_best_binary_assignment=sum(min(z['same'],z['different']) for z in ambiguous)))

def augmented(d,design,suffix,rounds=3):
    # Training only: simulate homonyms by giving two distinct pure name blocks a
    # shared synthetic name in the feature representation. No raw doc or labels
    # modified, no test examples. Preserve both same-person and different-person
    # pairs within the simulated block. This is a feature-level stress augmentation.
    n,pairs,fs=design;by=defaultdict(list)
    for m,z in n.items():by[z['name']].append(m)
    pure=[(name,sorted(ms),d['truth'][ms[0]]) for name,ms in sorted(by.items()) if len({d['truth'][m] for m in ms})==1]
    conf=C.relation_conf(d,R.proposals(d,'best_f1'));features=[];labels=[];counts=Counter()
    for rep in range(rounds):
        rnd=random.Random(9123+rep); pool=pure[:];rnd.shuffle(pool); nn=copy.deepcopy(n);new_pairs=set();used=set()
        while pool:
            name,ms,pid=pool.pop();choices=[i for i,(_,qs,qid) in enumerate(pool) if qid!=pid and pid not in used and qid not in used and not ({m[0] for m in ms}&{m[0] for m in qs})]
            if not choices:continue
            # prefer comparable known roles when available, otherwise random.
            roles={n[m].get('role4') for m in ms}-{None,'unknown',''}
            best=[i for i in choices if roles&{n[m].get('role4') for m in pool[i][1]}]
            other,qs,qid=pool.pop(rnd.choice(best or choices));used.update((pid,qid));counts['blocks']+=1
            alias=f'__SIM_HOMONYM_{rep}_{counts["blocks"]}__'
            for m in ms+qs:nn[m]['name']=alias
            new_pairs.update(E.edge(a,b) for a,b in combinations(ms+qs,2) if a[0]!=b[0])
        E.local_features(nn,suffix);ps=sorted(new_pairs)
        for (a,b),row in zip(ps,E.features(nn,ps,suffix)):
            f=dict(row[2]);f.update(C.confidence_features(conf,a,b));y=int(d['truth'][a]==d['truth'][b]);features.append(f);labels.append(y);counts['positive' if y else 'negative']+=1
    return features,labels,dict(counts)

def fit(fs,y,extra=None,drop=False):
    def transform(rows):return [{k:v for k,v in f.items() if k!='name_doc_logfreq'} for f in rows] if drop else rows
    xx=transform(fs);yy=list(y);weights=[1.]*len(yy)
    if extra is not None:
        ax,ay=extra;xx=xx+transform(ax);yy+=ay;weights += [len(y)/max(1,len(ay))*.5]*len(ay)
    v=DictVectorizer(sparse=False);X=v.fit_transform(xx);m=HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=15,min_samples_leaf=20,l2_regularization=2,early_stopping=False,random_state=9123);m.fit(X,yy,sample_weight=weights);return v,m

def evaluate(d,n,sc,t,own):
    g=E.cluster(n,sc,t,True);r=R.registry_metrics(d,g,own);return dict(threshold=t,identity=r['identity']['cross_doc'],clusters=r['clusters'],dictionary_hypothesis_only=r['dictionary'],pair_only=E.pair_score(d['truth'],{p for p,s in sc.items() if s>=t})['cross_doc'])

def self_test():
    B.self_test();a,b,c,e=[(x,0,1) for x in 'abcd'];n={m:dict(name='A' if m in (a,b) else 'B',role='staff',role4='staff',aff=None,strict={},wide={},team4={}) for m in (a,b,c,e)};d=dict(nodes={m:z['name'] for m,z in n.items()},truth={a:1,b:1,c:2,e:2},queries={},attrs={},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]]]}});E.local_features(n,lambda a,b:False);ps=sorted(E.candidates(n,lambda a,b:False)[2]);fs=[r[2] for r in E.features(n,ps,lambda a,b:False)];before=copy.deepcopy(n);af,ay,counts=augmented(d,(n,ps,fs),lambda a,b:False,1);R.need(n==before and counts=={'blocks':1,'positive':2,'negative':4} and all(f['name_exact']==1 for f in af),'AUGMENT_TEST');R.need(ev_signature({('email','x')},{('email','y')})==('no_shared','both_have','disjoint','no_rrn_disjoint'),'EVIDENCE_TEST');emit('SELF_TEST',passed=True)

def main(a):
    self_test()
    if a.self_test:return
    st=time.perf_counter();R.need(C.sha(a.data)==C.SHA,'DATA_HASH');p=json.loads(a.data.read_text());man,_,models=A.load(a.scores);model=models[R.MODEL];R.need(man['data_sha256']==C.SHA and model['checkpoint_sha256']==C.CK and p['source_revision']==E.REV,'PINNED_INPUT')
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    import secrets
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    old={s:E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,s=='synth2') for s in ('synth2','synth3')};orig={s:E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]) for s in old};a.eval_only=True;probs=C.score_all(a,p,model);data={};base={};ranked={}
    for k in C.SCOPES:
        s='synth3' if k=='synth3_original' else 'synth2';data[k],base[k]=C.join_scope(p['sets'][k],orig[s],old[s],probs[k],token,model);ranked[k]=D.relation_candidates(data[k],p['sets'][k],probs[k]);emit('SCOPE',scope=k,docs=len(data[k]['inputs']))
    tr,va,te=C.SCOPES;R.need(not(set(data[tr]['inputs'])&set(data[va]['inputs'])) and not((set(data[tr]['truth'].values())|set(data[tr]['owner'].values()))&(set(data[va]['truth'].values())|set(data[va]['owner'].values()))),'SPLIT_LEAK')
    designs={k:C.design(data[k],base[k],suffix,'confidence') for k in C.SCOPES};y=[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]];baseline=C.fit_model(designs[tr][2],y,'GB');bs={k:C.scores_for(baseline,designs[k]) for k in C.SCOPES};opts,_=C.select(data[va],designs[va][0],bs[va]);bt=opts['best_f1']['threshold'];r=dict(development_only=True,gold_spans=True,training_relation_scores_in_sample=True,source_revision=E.REV,data_sha256=C.SHA,checkpoint_sha256=C.CK,distribution={k:distribution(data[k],designs[k],bs[k]) for k in C.SCOPES},evidence={},models={})
    owns={}
    for k in (va,te):
        d=data[k];_,_,flags=D.repair(d,ranked[k],suffix);flags=flags['union'];ev=F.Fusion(d,suffix,flags,designs[k][0],sc=bs[k],t=bt);owns[k]=P.local_links(d,base[k],ev)['screened'];r['evidence'][k]=audit_evidence(d,designs[k][0],base[k],bs[k],flags,suffix,bt);emit('EVIDENCE',scope=k,identity=r['evidence'][k]['identity'],no_flag_oracle=r['evidence'][k]['no_screened_pair_flag_oracle_evidence'])
    R.need((r['evidence'][te]['identity']['tp'],r['evidence'][te]['identity']['fp'])==(2733,400),'BASELINE_DRIFT')
    af,ay,counts=augmented(data[tr],designs[tr],suffix);R.need(bool(af) and set(ay)=={0,1},'AUGMENT_EMPTY');r['augmentation']=counts;emit('AUGMENT',**counts)
    for label,fitobj in [('baseline',baseline),('drop_name_frequency',fit(designs[tr][2],y,drop=True)),('simulated_homonym',fit(designs[tr][2],y,extra=(af,ay))),('simulated_homonym_drop_frequency',fit(designs[tr][2],y,extra=(af,ay),drop=True))]:
        ss={k:C.scores_for(fitobj,designs[k]) for k in (va,te)};op,grid=C.select(data[va],designs[va][0],ss[va]);ts={'fixed_03':.3,'fixed_05':.5,'val_best_f1':op['best_f1']['threshold']};r['models'][label]=dict(validation_grid=grid,selected=op,results={k:{nm:evaluate(data[k],designs[k][0],ss[k],t,owns[k]) for nm,t in ts.items()} for k in (va,te)},test_distribution=distribution(data[te],designs[te],ss[te]));emit('MODEL',model=label,results={nm:m['identity'] for nm,m in r['models'][label]['results'][te].items()})
    r.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,weak_links_authorized=False);C.save(a.out,r);emit('COMPLETE',output=str(a.out),seconds=r['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
