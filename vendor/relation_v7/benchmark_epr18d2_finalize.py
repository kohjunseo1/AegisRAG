#!/usr/bin/env python3
"""Development-only D2: alternative-owner corroboration, source-level transfer gates,
review work units. Frozen C3 classifier; no new encoder inference, DB or final holdout.
All thresholds are fixed diagnostic comparators, not production approval rules.
"""
import argparse, os, sys, time, json, secrets
from pathlib import Path
from collections import defaultdict
from itertools import combinations
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A
from threadpoolctl import threadpool_limits

def emit(tag,**kw): R.emit('EPR18D2_'+tag,**kw)

class Evidence:
    def __init__(self,d,suffix):
        self.d=d;self.suffix=suffix;self.loc=R.index_groups(d['local']);self.ev=defaultdict(set);self.inv=defaultdict(set)
        self.names={k:{d['nodes'][m] for m in ms} for k,ms in d['local'].items()}
        for v,ms in R.proposals(d,'p95').items():
            k=self.loc[ms[0]];R.need(all(self.loc[m]==k for m in ms),'LOCAL_GROUP');val=d['attrs'][v];self.ev[k].add(val);self.inv[val].add(k)
        self.amb={val for val,ks in self.inv.items() if any(not self.compat(a,b) for a,b in combinations(ks,2))}
    def compat(self,a,b):return all(x==y or self.suffix(x,y) for x in self.names[a] for y in self.names[b])
    def conflict(self,a,b):
        x={v for l,v in self.ev[a] if l==R.RRN};y={v for l,v in self.ev[b] if l==R.RRN};return len(x)>1 or len(y)>1 or bool(x and y and x.isdisjoint(y))
    def support(self,a,b,val,mode):
        if a[0]==b[0] or not self.compat(a,b) or self.conflict(a,b):return False
        if self.d['inputs'][a[0]]['text']==self.d['inputs'][b[0]]['text']:return False
        labs={l for l,v in ((self.ev[a]&self.ev[b])-{val}-self.amb)}
        if mode=='contact':return bool(labs&(R.CONTACT|{R.RRN}))
        if mode=='strong':return R.RRN in labs or R.CONTACT<=labs
        raise ValueError(mode)

def alternatives(d,ranked,ev,flags,mode):
    base=R.proposals(d,'best_f1');out=dict(base);strict=R.proposals(d,'p95');reasons=defaultdict(int)
    # only screened, non-p95 relations; original direct evidence frozen; never recursive
    for v in sorted(flags):
        if v in strict:reasons['strict_kept']+=1;continue
        val=d['attrs'][v]
        if val in ev.amb:reasons['shared_incompatible_value']+=1;continue
        hits=[]
        for ms,score in ranked[v]:
            if score<.3:continue
            k=ev.loc[ms[0]]
            if any(ev.support(k,o,val,mode) for o in ev.inv[val]):hits.append((ms,score))
        if len(hits)!=1:reasons['none_or_multiple_supported']+=1;continue
        ms,score=hits[0]
        if set(ms)==set(base.get(v,())):reasons['already_selected']+=1;continue
        out[v]=ms;reasons['proposed_change']+=1
    return out,dict(reasons)

def oracle_rank(d,ranked,flags):
    # Evaluation only; never returned as model links or used in selection.
    visible={(m[0],p) for m,p in d['truth'].items()};base=R.proposals(d,'best_f1');good=lambda v,ms:bool(ms) and all(d['truth'][m]==d['owner'][v] for m in ms)
    err={v for v in flags if (v in base and not good(v,base[v])) or (v not in base and (v[0],d['owner'][v]) in visible)}
    vis={v for v in err if (v[0],d['owner'][v]) in visible};neg=err-vis
    ranks=[]
    for v in vis:
        ranks.append(next((i+1 for i,(ms,_) in enumerate(ranked[v]) if good(v,ms)),None))
    return dict(flagged_errors=len(err),visible_owner_errors=len(vis),owner_absent_false_links=len(neg),pure_candidate_exists=sum(x is not None for x in ranks),correct_candidate_top1=sum(x==1 for x in ranks),correct_candidate_top2=sum(x is not None and x<=2 for x in ranks),correct_candidate_top3=sum(x is not None and x<=3 for x in ranks),oracle_only=True)

def transfer(d,groups,links,ev,sc,mode):
    # Evaluate source-aware projected attributes, not change identity groups.
    # Same-document direct observations remain local; only other-doc propagation gated.
    lookup=R.index_groups(groups);strict=R.proposals(d,'p95');sources=defaultdict(set);gold=defaultdict(set);direct=defaultdict(set)
    for v,val in d['attrs'].items():gold[d['owner'][v]].add(val);direct[v[0],d['owner'][v]].add(val)
    for v,ms in links.items():
        for m in ms:sources[lookup[m],d['attrs'][v]].add((v,m))
    vals=defaultdict(set)
    for k,val in sources:vals[k].add(val)
    def allow(m,v,s):
        if mode=='all':return True
        if v not in strict or val_of(v) in ev.amb:return False
        if mode=='p95':return True
        a,b=ev.loc[m],ev.loc[s]
        if mode=='p95_score':return sc.get(E.edge(m,s),0)>=.95 and not ev.conflict(a,b) and ev.compat(a,b)
        return ev.support(a,b,val_of(v),'contact' if mode=='p95_contact' else 'strong')
    def val_of(v):return d['attrs'][v]
    tp=fp=fn=wrong=possible=allowed=0
    for m,p in d['truth'].items():
        newgold=gold[p]-direct[m[0],p];pred=set();bad=set()
        for val in vals[lookup[m]]-direct[m[0],p]:
            other={(v,s) for v,s in sources[lookup[m],val] if v[0]!=m[0]}
            if not other:continue
            possible+=1;ok={(v,s) for v,s in other if allow(m,v,s)}
            if ok:
                allowed+=1;pred.add(val)
                if any(d['owner'][v]!=p for v,s in ok):bad.add(val)
        tp+=len(pred&newgold);fp+=len(pred-newgold);fn+=len(newgold-pred);wrong+=len(bad)
    return dict(R.metric(tp,fp,fn),wrong_source_transfer=wrong,possible=possible,allowed=allowed,coverage=allowed/possible if possible else None)

def work_units(d,groups,links,flags,sc,ev):
    # Potential audit UI bundles, NOT actual human reviews or mandatory blocking.
    lookup=R.index_groups(groups);bydoc=defaultdict(set)
    for v in flags:bydoc[v[0]].add(v)
    suspicious=defaultdict(set)
    for a,b in E.pairs_for(groups):
        if a[0]!=b[0] and (sc.get(E.edge(a,b),0)<.95 or ev.conflict(ev.loc[a],ev.loc[b])):suspicious[lookup[a]].add(E.edge(a,b))
    mixed={k for k,ms in groups.items() if len({d['truth'][m] for m in ms})>1}
    broad=set();missing_bundles=set()
    for x,y in E.pairs_for(groups):
        if x[0]!=y[0] and not (ev.ev[ev.loc[x]]&ev.ev[ev.loc[y]]):broad.add(lookup[x])
    for (x,y),score in sc.items():
        if x[0]!=y[0] and lookup[x]!=lookup[y] and score>=.95:missing_bundles.add(E.edge(lookup[x],lookup[y]))
    return dict(attributes_screened=len(flags),attribute_document_bundles=len(bydoc),cluster_bundles=len(suspicious),clusters_total=len(groups),cluster_screen=D.screen(set(suspicious),mixed,set(groups)),broad_cluster_screen=D.screen(broad,mixed,set(groups)),missing_cluster_pair_bundles=len(missing_bundles),unassigned_attributes=len(d['attrs'])-len(links),retained_attributes=len(d['attrs']),retained_mentions=sum(map(len,groups.values())),mandatory_review=0,mandatory_review_is_policy_simulation=True,review_bundles_are_candidates_not_errors=True)


def self_test():
    D.self_test();a=('a',0,1);b=('b',0,1);c=('a',2,3);v=('a','phone_number',4,5);w=('b','phone_number',4,5);r=('a','email',6,7);s=('b','email',6,7)
    d=dict(nodes={a:'가',b:'가',c:'나'},truth={a:'1',b:'1',c:'2'},attrs={v:('phone_number','x'),w:('phone_number','x'),r:('email','y'),s:('email','y')},owner={v:'1',w:'1',r:'1',s:'1'},local={m:{m} for m in (a,b,c)},inputs={'a':{'text':'a'},'b':{'text':'b'}},queries={i:dict(v=k,selected=(m,),score=z,gap=z) for i,(k,m,z) in enumerate([(v,c,.6),(w,b,.99),(r,a,.99),(s,b,.99)])},model={'locked_policies':{'unique_alias':[['best_f1',[.3,0]],['p95',[.95,0]]]}})
    ev=Evidence(d,lambda x,y:False);rank={v:[((c,),.6),((a,),.5)]};out,_=alternatives(d,rank,ev,{v},'contact');R.need(out[v]==(a,),'CONTACT_REPAIR');out,_=alternatives(d,rank,ev,{v},'strong');R.need(out[v]==(c,),'STRONG_NO_REPAIR');groups={a:{a,b},c:{c}};base=R.proposals(d,'best_f1');m=R.registry_metrics(d,groups,base)['cross_doc_new_attribute'];t=transfer(d,groups,base,ev,{},'all');R.need(all(t[k]==m[k] for k in ('tp','fp','fn','wrong_source_transfer')),'TRANSFER_PARITY');R.need(not ev.support(a,b,('email','y'),'contact'),'TARGET_EXCLUSION');emit('SELF_TEST',passed=True)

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
    designs={k:C.design(data[k],base[k],suffix,'confidence') for k in C.SCOPES};fit=C.fit_model(designs[tr][2],[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]],'GB');scores={k:C.scores_for(fit,designs[k]) for k in C.SCOPES};opts,_=C.select(data[va],designs[va][0],scores[va]);t=opts['best_f1']['threshold'];out=dict(development_only=True,gold_spans=True,training_relation_scores_in_sample=True,data_sha256=C.SHA,checkpoint_sha256=C.CK,source_revision=E.REV,results={})
    for scope in (va,te):
        d=data[scope];ev=Evidence(d,suffix);links,_,flags=D.repair(d,ranked[scope],suffix);flags=flags['union']
        for label,threshold in [('fixed_05',.5),('val_selected',t)]:
            groups=E.cluster(designs[scope][0],scores[scope],threshold,True);baseline=R.registry_metrics(d,groups,links)
            if scope==te:
                z=baseline['identity']['cross_doc'];expected=(2614,367,421) if label=='fixed_05' else (2733,400,302);R.need((z['tp'],z['fp'],z['fn'])==expected,'C3_BASELINE_DRIFT')
            r=dict(baseline=baseline,oracle_rank=oracle_rank(d,ranked[scope],flags),repairs={},transfer={},review_work_units=work_units(d,groups,links,flags,scores[scope],ev))
            for mode in ('contact','strong'):
                repaired,why=alternatives(d,ranked[scope],ev,flags,mode);r['repairs'][mode]=dict(delta=D.own_delta(d,links,repaired),ownership=R.own_score(d,repaired),registry=R.registry_metrics(d,groups,repaired),reasons=why)
            for mode in ('all','p95','p95_score','p95_contact','p95_strong'):
                r['transfer'][mode]=transfer(d,groups,links,ev,scores[scope],mode)
            R.need(all(r['transfer']['all'][k]==baseline['cross_doc_new_attribute'][k] for k in ('tp','fp','fn','wrong_source_transfer')),'TRANSFER_PARITY');out['results'][scope+'/'+label]=r;emit('RESULT',scope=scope,policy=label,oracle_rank=r['oracle_rank'],repairs={k:v['delta'] for k,v in r['repairs'].items()},transfer=r['transfer'],review_work_units=r['review_work_units'])
    out.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False);C.save(a.out,out);emit('COMPLETE',output=str(a.out),seconds=out['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for x in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+x,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
