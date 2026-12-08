#!/usr/bin/env python3
"""E5: fixed baseline refit, signed partition optimization, local masked error audit.
No new data/training policy, encoder inference, DB, external model, or authorization.
Gold is used only for baseline supervised fit, validation selection and diagnostics.
"""
import argparse, json, math, os, secrets, sys, time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
import numpy as np
from threadpoolctl import threadpool_limits
import benchmark_epr18e4_identifiability as I
import benchmark_epr18e3_targeted as T
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A

def emit(tag,**kw):R.emit('EPR18E5_'+tag,**kw)

def partition_value(parts,w):return sum(w[E.edge(a,b)] for ms in parts for a,b in combinations(sorted(ms),2))
def valid(parts,vs,w):
    flat=[x for ms in parts for x in ms]
    return len(flat)==len(set(flat))==len(vs) and set(flat)==set(vs) and all(E.edge(a,b) in w for ms in parts for a,b in combinations(sorted(ms),2))
def canonical(parts):return sorted([set(ms) for ms in parts if ms],key=lambda ms:min(ms))

def improve(parts,w):
    # Strictly improving whole-cluster merges and one-vertex moves; deterministic.
    parts=canonical(parts)
    for iteration in range(200):
        best=1e-9; action=None
        for i,j in combinations(range(len(parts)),2):
            es=[E.edge(a,b) for a in sorted(parts[i]) for b in sorted(parts[j])]
            if all(e in w for e in es):
                gain=sum(w[e] for e in es)
                if gain>best:best=gain;action=('merge',i,j,None)
        for i,ms in enumerate(parts):
            for a in sorted(ms):
                loss=sum(w[E.edge(a,b)] for b in sorted(ms-{a}))
                for j,ns in enumerate(parts+[set()]):
                    if j==i or (not ns and len(ms)==1):continue
                    es=[E.edge(a,b) for b in sorted(ns)]
                    if all(e in w for e in es):
                        gain=sum(w[e] for e in es)-loss
                        if gain>best:best=gain;action=('move',i,j,a)
        if action is None:break
        mode,i,j,a=action
        if mode=='merge':parts[i]|=parts[j];parts[j]=set()
        else:
            parts[i].remove(a)
            if j==len(parts):parts.append({a})
            else:parts[j].add(a)
        parts=canonical(parts)
    return parts

def exact_partition(vs,w,seconds):
    # Binary x_ab=1 means same cluster. Triangle inequalities enforce transitivity.
    from scipy.optimize import milp, Bounds, LinearConstraint
    from scipy.sparse import coo_matrix
    es=list(combinations(vs,2));ix={p:i for i,p in enumerate(es)};rr=[];cc=[];vv=[];row=0
    for a,b,c in combinations(vs,3):
        tri=[ix[a,b],ix[a,c],ix[b,c]]
        for j in range(3):
            rr.extend([row]*3);cc.extend(tri);vv.extend([-1 if k==j else 1 for k in range(3)]);row+=1
    constraint=LinearConstraint(coo_matrix((vv,(rr,cc)),shape=(row,len(es))).tocsc(),-np.inf,1) if row else None
    res=milp(c=-np.array([w.get(e,0.) for e in es]),integrality=np.ones(len(es)),bounds=Bounds(0,np.array([int(e in w) for e in es])),constraints=constraint,options={'time_limit':seconds})
    if res.x is None:return None,int(res.status)
    g=E.Groups(vs)
    for e,x in zip(es,res.x):
        if x>.5:g.join(*e)
    p=canonical(g.members.values()); chosen={E.edge(a,b) for ms in p for a,b in combinations(sorted(ms),2)}
    if not valid(p,vs,w) or chosen!={e for e,x in zip(es,res.x) if x>.5}:return None,int(res.status)
    return p,int(res.status)

def optimize(n,sc,baseline,own_evidence,t,mode,exact_max=24,exact_seconds=.75):
    w={};blocks=E.Groups(n)
    for (a,b),s in sorted(sc.items()):
        if E.rrn_conflict(n[a],n[b]):continue
        if mode=='logit':
            logit=lambda x:math.log(max(1e-5,min(1-1e-5,x))/(1-max(1e-5,min(1-1e-5,x))))
            v=logit(s)-logit(t)
        else:v=s-t
        if mode=='evidence':
            # Same-type disjoint values are soft negative evidence, not absolute conflicts.
            # Missing information is neutral; all six types use equal increments.
            x=own_evidence.get(a,set());y=own_evidence.get(b,set());match={l for l,_ in x&y};diff={l for l,_ in x}&{l for l,_ in y}-match
            v+=.20*min(2,len(match))-.20*min(2,len(diff))
        w[a,b]=v
        if v>0:blocks.join(a,b)
    out={};stats=Counter();base_lookup=R.index_groups(baseline)
    for ms in sorted(blocks.members.values(),key=lambda x:min(x)):
        vs=sorted(ms);stats['blocks']+=1;stats['largest_block']=max(stats['largest_block'],len(vs))
        if len(vs)==1:out[vs[0]]=set(vs);continue
        bw={E.edge(a,b):w[E.edge(a,b)] for a,b in combinations(vs,2) if E.edge(a,b) in w}
        bp=defaultdict(set)
        for m in vs:bp[base_lookup[m]].add(m)
        starts=[[{m} for m in vs],list(bp.values())]
        choices=[improve(p,bw) for p in starts if valid(p,vs,bw)]
        best=max(choices,key=lambda p:partition_value(p,bw));stats['heuristic_blocks']+=1
        if len(vs)<=exact_max:
            try:
                ex,status=exact_partition(vs,bw,exact_seconds);stats['solver_status_'+str(status)]+=1
                if ex is not None and partition_value(ex,bw)>=partition_value(best,bw)-1e-8:
                    best=ex;stats['solver_used']+=1;stats['optimal_blocks']+=int(status==0)
            except ImportError:stats['solver_unavailable']+=1
        else:stats['over_exact_cap']+=1
        R.need(valid(best,vs,bw),'PARTITION_INVALID')
        for p in best:out[min(p)]=p
    R.need(valid(list(out.values()),n,w),'GLOBAL_PARTITION_INVALID')
    stats['objective']=partition_value(out.values(),w);return out,dict(stats)

def report(d,g,own,baseline):
    r=R.registry_metrics(d,g,own);p=T.partition_pairs(g);b=T.partition_pairs(baseline)
    def counts(ps):
        tp=sum(d['truth'][a]==d['truth'][z] for a,z in ps);return dict(tp=tp,fp=len(ps)-tp)
    return dict(identity=r['identity']['cross_doc'],identity_all=r['identity']['all'],clusters=r['clusters'],dictionary_hypothesis_only=r['dictionary'],unrestricted_transfer_diagnostic_only=r['cross_doc_new_attribute'],removed=counts(b-p),added=counts(p-b))

def audit(d,n,sc,groups,own,local_path):
    # Gold-selected error cases are for diagnosis, NEVER passed to optimize().
    # Mask all labeled spans in local report; unlabeled personal data may remain.
    gold=I.oracle_evidence(d);obs=I.evidence(d,own);rank=[]
    for ms in groups.values():
        pairs=T.partition_pairs({0:ms});fp=sum(d['truth'][a]!=d['truth'][b] for a,b in pairs)
        if pairs:rank.append((fp,len(pairs)-fp,ms))
    rank.sort(key=lambda x:(-x[0],-x[1],min(x[2])))
    bad=[x for x in rank if x[0]];good=[x for x in rank if not x[0]];controls=[]
    for _,_,ms in bad[:4]:
        if good:
            r=min(good,key=lambda x:(abs(len(x[2])-len(ms)),min(x[2])));controls.append(r);good.remove(r)
    doc_alias={did:f'D{i+1:03}' for i,did in enumerate(sorted(d['inputs']))};pid_alias={p:f'P{i+1:03}' for i,p in enumerate(sorted(set(d['truth'].values()),key=str))};name_alias={v:f'N{i+1:03}' for i,v in enumerate(sorted(set(d['nodes'].values())))}
    val_alias={v:f'{v[0]}_{i+1:04}' for i,v in enumerate(sorted(set(d['attrs'].values())))}
    bydoc=defaultdict(list)
    for m,name in d['nodes'].items():bydoc[m[0]].append((m[1],m[2],f'[{name_alias[name]}:{pid_alias[d["truth"][m]]}]'))
    for v,val in d['attrs'].items():bydoc[v[0]].append((v[2],v[3],f'[{val_alias[val]}]'))
    def masked(did):
        text=d['inputs'][did]['text'];pieces=[];end=0
        for a,b,tag in sorted(bydoc[did]):
            if a<end:continue
            pieces.extend([text[end:a],tag]);end=b
        return ''.join(pieces)+text[end:]
    def labels(vals):return sorted(val_alias[v] for v in vals)
    details=[];private=[]
    for idx,(fp,tp,ms) in enumerate(bad+controls,1):
        pp=T.partition_pairs({0:ms});bins=defaultdict(Counter);diff=defaultdict(list)
        for a,b in sorted(pp):
            y='same' if d['truth'][a]==d['truth'][b] else 'different';s=sc.get(E.edge(a,b));sig=I.ev_signature(gold.get(a,set()),gold.get(b,set()));bins[y].update(sig)
            if s is not None:diff[y].append(s)
        case=dict(case=idx,kind='mixed' if fp else 'size_matched_clean_control',tp=tp,fp=fp,mentions=len(ms),documents=len({m[0] for m in ms}),gold_partition_sizes=sorted(Counter(d['truth'][m] for m in ms).values(),reverse=True),gold_evidence={k:dict(v) for k,v in bins.items()},scores={k:dict(min=min(v),median=float(np.median(v)),max=max(v)) for k,v in diff.items() if v})
        details.append(case);private.append('\n# '+json.dumps(case,ensure_ascii=False))
        for m in sorted(ms):
            private.append(f'{doc_alias[m[0]]} span={m[1:]} name={name_alias[d["nodes"][m]]} gold={pid_alias[d["truth"][m]]} role={n[m].get("role")} role4={n[m].get("role4")} aff={n[m].get("aff")} gold_attrs={labels(gold.get(m,set()))} screened_attrs={labels(obs.get(m,set()))}')
        for did in sorted({m[0] for m in ms}):private.append(f'\n--- {doc_alias[did]} (local original id: {did}) ---\n'+masked(did))
    local_path.parent.mkdir(parents=True,exist_ok=True)
    with local_path.open('w',encoding='utf8') as f:f.write('LOCAL ONLY: labeled spans masked; unannotated personal data may remain. Gold labels for audit only. Do not upload this file without manual review.\n'+'\n'.join(private))
    os.chmod(local_path,0o600)
    return details

def self_test():
    I.self_test();a,b,c,d=[(i,0,1) for i in 'abcd'];vs=[a,b,c,d];w={E.edge(x,y):v for x,y,v in [(a,b,.8),(c,d,.8),(b,c,.3),(a,c,-.9),(a,d,-.9),(b,d,-.9)]};p=improve([{x} for x in vs],w);R.need(p==[{a,b},{c,d}],'SIGNED_SPLIT');ex,status=exact_partition(vs,w,2);R.need(ex is not None and partition_value(ex,w)>=partition_value(p,w)-1e-8,'MILP_TEST');w.pop(E.edge(a,b));ex,status=exact_partition(vs,w,2);R.need(valid(ex,vs,w),'HARD_CANNOT_LINK');n={m:dict(strict={}) for m in vs};sc={k:.8 if v>0 else .1 for k,v in w.items()};base=E.cluster(n,sc,.5,True);g,stats=optimize(n,sc,base,{},.5,'linear');R.need(valid(list(g.values()),vs,{k:v for k,v in sc.items()}),'OPTIMIZE_TEST');emit('SELF_TEST',passed=True)

def main(a):
    self_test()
    if a.self_test:return
    st=time.perf_counter();R.need(C.sha(a.data)==C.SHA,'DATA_HASH');p=json.loads(a.data.read_text());man,_,models=A.load(a.scores);model=models[R.MODEL];R.need(man['data_sha256']==C.SHA and model['checkpoint_sha256']==C.CK and p['source_revision']==E.REV,'PINNED_INPUT')
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    old={s:E.prepare(s,a.root,own,token,refine,nodes_for,t4,suffix,s=='synth2') for s in ('synth2','synth3')};orig={s:E.read(a.root/s/(s+'_labeled.jsonl'),E.HASHES[s][0]) for s in old};a.eval_only=True;probs=C.score_all(a,p,model);data={};base={};ranked={}
    for k in C.SCOPES:
        s='synth3' if k=='synth3_original' else 'synth2';data[k],base[k]=C.join_scope(p['sets'][k],orig[s],old[s],probs[k],token,model);ranked[k]=D.relation_candidates(data[k],p['sets'][k],probs[k]);emit('SCOPE',scope=k,docs=len(data[k]['inputs']))
    tr,va,te=C.SCOPES;R.need(not(set(data[tr]['inputs'])&set(data[va]['inputs'])) and not((set(data[tr]['truth'].values())|set(data[tr]['owner'].values()))&(set(data[va]['truth'].values())|set(data[va]['owner'].values()))),'SPLIT_LEAK')
    designs={k:C.design(data[k],base[k],suffix,'confidence') for k in C.SCOPES};y=[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]];fit=C.fit_model(designs[tr][2],y,'GB');bs={k:C.scores_for(fit,designs[k]) for k in (va,te)};opts,_=C.select(data[va],designs[va][0],bs[va]);bt=opts['best_f1']['threshold'];R.need(bt==.3,'BASELINE_THRESHOLD_DRIFT')
    result=dict(development_only=True,gold_spans=True,training_relation_scores_in_sample=True,baseline_refit_only=True,source_revision=E.REV,data_sha256=C.SHA,checkpoint_sha256=C.CK,results={},audit_cases=[])
    for k in (va,te):
        d=data[k];n=designs[k][0];sc=bs[k];_,_,flags=D.repair(d,ranked[k],suffix);ev=F.Fusion(d,suffix,flags['union'],n,sc=sc,t=bt);own=P.local_links(d,base[k],ev)['screened'];observed=I.evidence(d,own)
        # Remove globally ambiguous tokens from the additional evidence channel.
        observed={m:vs-ev.amb for m,vs in observed.items()}
        for t in (.3,.5):
            h=E.cluster(n,sc,t,True);r=report(d,h,own,h);key=f'{k}/{t}';result['results'][key]={'baseline':r,'ownership':R.own_score(d,own)}
            expected={(va,.3):(107,1),(va,.5):(102,1),(te,.3):(2733,400),(te,.5):(2614,367)}[k,t];R.need((r['identity']['tp'],r['identity']['fp'])==expected,'BASELINE_DRIFT')
            if k==te and t==.3:result['audit_cases']=audit(d,n,sc,h,own,a.out.with_name('epr18e5_LOCAL_ONLY_masked_audit.txt'));emit('AUDIT_READY',mixed_cases=sum(x['fp']>0 for x in result['audit_cases']))
            for mode in ('linear','logit','evidence'):
                g,stats=optimize(n,sc,h,observed,t,mode,a.exact_max,a.exact_seconds);r=report(d,g,own,h);r['optimizer']=stats;result['results'][key][mode]=r;emit('POLICY',scope=k,threshold=t,mode=mode,identity=r['identity'],optimizer=stats)
    result.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,weak_links_authorized=False,local_audit_not_for_upload=True,score_weights_not_calibrated=True);C.save(a.out,result);emit('COMPLETE',output=str(a.out),seconds=result['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--exact-max',type=int,default=24);p.add_argument('--exact-seconds',type=float,default=.75);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS');R.need(0<=a.exact_max<=40 and a.exact_seconds>0,'SOLVER_LIMIT')
    with threadpool_limits(limits=a.threads):main(a)
