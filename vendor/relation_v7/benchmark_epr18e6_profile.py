#!/usr/bin/env python3
"""E6: explicit title/affiliation extraction, bounded signed graph and profile competition.
Development only. No gold in inference, no new encoder, no production authorization.
Rank and affiliation are mutable, never definitive identity proof.
"""
import argparse, json, math, os, re, secrets, sys, time
from collections import Counter, defaultdict
from itertools import combinations, product
from pathlib import Path
from threadpoolctl import threadpool_limits
import benchmark_epr18e5_global as G
import benchmark_epr18e4_identifiability as I
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18d_audit as D
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import epr17_policy_audit as A

# Conventional Korean job titles, not names, IDs, document templates or dataset labels.
TITLES='대표이사 부사장 전무이사 상무이사 수석연구원 책임연구원 선임연구원 주임연구원 연구원 본부장 센터장 실장 부장 차장 과장 대리 주임 사원 팀장 매니저 책임 선임 수석 이사 사장 대표 인턴 교수 박사'.split()
TITLE='(?:'+'|'.join(sorted(TITLES,key=len,reverse=True))+')'
END=r'(?=님|이(?=\s|$)|가(?=\s|$)|은|는|의|에게|께|한테|입니다|드림|[ \t\r\n)\[\],.?!/→:;~]|$)'
ORG=r'(?:[가-힣A-Za-z0-9]{1,20}(?:본부|센터|팀|부|실)(?:팀)?)'
AFTER_TITLE=re.compile(r'^[ \t]*(?:\([ \t]*(?:'+ORG+r'[ \t]*[/·,][ \t]*)?)?('+TITLE+r')'+END)
BEFORE_TITLE=re.compile(r'(?:^|[\s(:,/])('+TITLE+r')[ \t]+$')
AFTER_ORG=re.compile(r'^[ \t]*(?:\([ \t]*|/[ \t]*)?('+ORG+r')(?=[ \t]*(?:[/·,):\r\n]|담당|'+TITLE+r'|$))')
BEFORE_ORG=re.compile(r'(?:^|[\s(:,/])('+ORG+r')[ \t]+$')
TITLE_ORG=re.compile(r'^[ \t]*'+TITLE+r'(?:님)?[ \t]*\([ \t]*('+ORG+r')[ \t]*\)')
CUSTOMER_AFTER=re.compile(r'^[ \t]*고객(?:님|이|은|을|의|께|[ \t,.)]|$)')
CUSTOMER_BEFORE=re.compile(r'(?:고객(?:명|[ \t]*성명|[ \t]*이름)?|신청인|요청자)[ \t]*[:：][ \t]*$')
STAFF_BEFORE=re.compile(r'(?:담당(?:자|[ \t]*직원)?|작성자|응대[ \t]*직원|처리[ \t]*담당)[ \t]*[:：][ \t]*$')

def emit(tag,**kw):R.emit('EPR18E6_'+tag,**kw)

def extract(text,a,b):
    # Exact person span; never search arbitrary windows for a nearby title.
    left=text[max(0,a-64):a];right=text[b:b+64];rank=set();org=set();role=set()
    for p,s in ((AFTER_TITLE,right),(BEFORE_TITLE,left)):
        q=p.search(s)
        if q:rank.add(q.group(1))
    for p,s in ((AFTER_ORG,right),(BEFORE_ORG,left),(TITLE_ORG,right)):
        q=p.search(s)
        if q:
            v=re.sub(r'팀팀$','팀',q.group(1))
            # Generic labels such as '담당팀' are not department identities.
            if v not in {'담당팀','관련팀','처리팀','해당팀','지원팀','내부팀'}:org.add(v)
    if rank or STAFF_BEFORE.search(left):role.add('staff')
    if CUSTOMER_AFTER.search(right) or CUSTOMER_BEFORE.search(left):role.add('customer')
    # Conflicting same-span observations are unknown, not two independent facts.
    return {'rank':rank if len(rank)==1 else set(),'org':org if len(org)==1 else set(),'role':role if len(role)==1 else set()}

def features(d):return {m:extract(d['inputs'][m[0]]['text'],m[1],m[2]) for m in d['nodes']}
def compare(x,y,k):
    a=x[k];b=y[k];return int(bool(a&b)),int(bool(a and b and not a&b))
def attrs_diff(x,y):return len({l for l,_ in x}&{l for l,_ in y}-{l for l,_ in x&y})
def pair_weight(s,t,a,b,f,obs,mode,n):
    # Bounded GB contribution avoids .999 scores swamping all explicit evidence.
    v=s-t;rm,rd=compare(f[a],f[b],'rank');om,od=compare(f[a],f[b],'org');cm,cd=compare(f[a],f[b],'role');x=obs.get(a,set());y=obs.get(b,set());shared=len({l for l,_ in x&y});diff=attrs_diff(x,y)
    if mode=='rank':v+=.30*rm-1.25*rd
    elif mode=='rank_org':v+=.30*rm-1.25*rd+.25*om-.40*od-.35*cd
    elif mode in ('rank_evidence','rank_guard'):v+=.30*rm-1.25*rd+.25*om-.40*od-.35*cd+.45*min(2,shared)-.30*min(2,diff)
    else:raise ValueError(mode)
    # Promotion/transfer and shared attributes are possible: conflict remains SOFT.
    return v

def signed_graph(n,sc,h,f,obs,t,mode,cap,seconds):
    # Use E5 logit optimizer as a general signed weight solver. Logistic mapping
    # preserves the requested weight at t=.5; bounded weights avoid clipping.
    adj={e:1/(1+math.exp(-pair_weight(s,t,*e,f,obs,mode,n))) for e,s in sc.items() if mode!='rank_guard' or not compare(f[e[0]],f[e[1]],'rank')[1]}
    return G.optimize(n,adj,h,{},.5,'logit',cap,seconds)

def profile_split(d,n,sc,h,f,obs,t,mode):
    """Only repair existing GB groups with two observed distinct ranks.
    Seed profiles from explicit ranks; assign unknowns using direct source evidence,
    never attributes inferred from earlier assignments. Weak mode also compares GB
    means; unresolved mentions keep a separate provisional subpartition.
    This is a hypothesis, not verified identity or permission to propagate.
    """
    out={};diag=Counter()
    def eligible(a,b):return E.edge(a,b) in sc and not E.rrn_conflict(n[a],n[b])
    for ms in h.values():
        ranks=defaultdict(set);unknown=set()
        for m in ms:
            if f[m]['rank']:ranks[next(iter(f[m]['rank']))].add(m)
            else:unknown.add(m)
        if len(ranks)<2:
            out[min(ms)]=set(ms);continue
        diag['groups_with_multiple_ranks']+=1
        # Same rank is not identity proof: retain only baseline-compatible subsets.
        seed=[set(v) for _,v in sorted(ranks.items())]
        original=[set(v) for v in seed]
        vals=[set().union(*(obs.get(m,set()) for m in p)) for p in original]
        orgs=[set().union(*(f[m]['org'] for m in p)) for p in original]
        # Do not let already attached unknowns modify the evidence profiles.
        pending=set()
        for m in sorted(unknown):
            options=[]
            for j,p in enumerate(original):
                if not all(eligible(m,q) for q in p):continue
                scores=[sc[E.edge(m,q)] for q in p];mean=sum(scores)/len(scores)
                x=obs.get(m,set());y=vals[j];shared=len({l for l,_ in x&y});diff=attrs_diff(x,y)
                om=bool(f[m]['org']&orgs[j]);od=bool(f[m]['org'] and orgs[j] and not om)
                z=2*shared+int(om)-.5*diff-.5*int(od)+mean
                options.append((z,j,shared,om,mean))
            options.sort(reverse=True);best=options[0] if options else None;gap=best[0]-options[1][0] if len(options)>1 else float('inf') if best else 0
            accept=best and best[4]>=t and ((best[2]>0 or best[3]) and gap>=.25 or mode=='weak' and gap>=.15)
            if accept and all(eligible(m,q) for q in seed[best[1]]):seed[best[1]].add(m);diag['attached_unknown']+=1
            else:pending.add(m);diag['unresolved_unknown']+=1
        # Unknowns do not bridge known conflicting rank profiles. Preserve their
        # existing within-baseline grouping as a separate hypothesis, not a verified cluster.
        if pending:seed.append(pending)
        for p in seed:out[min(p)]=p
    R.need(set(R.index_groups(out))==set(n) and sum(map(len,out.values()))==len(n),'PARTITION_COVERAGE')
    return out,dict(diag)

def audit_features(d,n,sc,h,f,obs):
    # Gold only for reporting after all feature extraction / scoring.
    counts=defaultdict(Counter);coverage=Counter();pid_ranks=defaultdict(set)
    for m,z in f.items():
        for k,v in z.items():coverage[k]+=bool(v)
        pid_ranks[d['truth'][m]].update(z['rank'])
    for a,b in sorted(E.pairs_for(h)):
        if a[0]==b[0]:continue
        y='same' if d['truth'][a]==d['truth'][b] else 'different';counts['all'][y]+=1
        for k in ('rank','org','role'):
            m,c=compare(f[a],f[b],k);counts[k+('_match' if m else '_conflict' if c else '_unknown')][y]+=1
    return dict(mention_coverage=dict(coverage),mentions=len(f),gold_people_with_multiple_observed_ranks=sum(len(v)>1 for v in pid_ranks.values()),gold_people_with_observed_rank=sum(bool(v) for v in pid_ranks.values()),baseline_pair_strata={k:dict(v) for k,v in counts.items()})

def self_test():
    G.self_test();z=extract('담당자: 홍길동(리스크관리팀/차장) 고객 요청',5,8);R.need(z['rank']=={'차장'} and z['org']=={'리스크관리팀'},'TITLE_ORG')
    z=extract('홍길동과장님 문의',0,3);R.need(z['rank']=={'과장'},'ATTACHED_TITLE')
    z=extract('홍길동님, 다른 김철수 과장에게 문의',0,3);R.need(not z['rank'],'NEARBY_TITLE_FALSE')
    z=extract('고객명: 홍길동',5,8);R.need(z['role']=={'customer'},'CUSTOMER_ROLE')
    z=extract('여신심사팀팀 홍길동에게 문의',7,10);R.need(z['org']=={'여신심사팀'},'ORG_NORMALIZE')
    a,b,c,d=[(i,0,1) for i in 'abcd'];vs=[a,b,c,d];n={m:dict(strict={}) for m in vs};sc={e:.99 for e in combinations(vs,2)};h={a:set(vs)};f={m:dict(rank={r} if r else set(),org=set(),role=set()) for m,r in zip(vs,['과장','과장','차장',None])};obs={a:{('email','x')},d:{('email','x')}}
    g,_=signed_graph(n,sc,h,f,obs,.3,'rank_evidence',24,2);R.need(R.index_groups(g)[a]!=R.index_groups(g)[c],'RANK_GRAPH_SPLIT')
    g,_=signed_graph(n,sc,h,f,obs,.3,'rank_guard',24,2);R.need(R.index_groups(g)[a]!=R.index_groups(g)[c],'RANK_GUARD_SPLIT')
    g,_=profile_split({},n,sc,h,f,obs,.3,'strict');ix=R.index_groups(g);R.need(ix[a]==ix[d] and ix[a]!=ix[c],'PROFILE_DIRECT')
    g,_=profile_split({},n,sc,h,f,{},.3,'strict');ix=R.index_groups(g);R.need(ix[d]!=ix[a] and ix[d]!=ix[c],'UNKNOWN_COMPETITION')
    emit('SELF_TEST',passed=True)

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
    designs={k:C.design(data[k],base[k],suffix,'confidence') for k in C.SCOPES};y=[int(data[tr]['truth'][x]==data[tr]['truth'][z]) for x,z in designs[tr][1]];fit=C.fit_model(designs[tr][2],y,'GB');bs={k:C.scores_for(fit,designs[k]) for k in (va,te)};opts,_=C.select(data[va],designs[va][0],bs[va]);R.need(opts['best_f1']['threshold']==.3,'BASELINE_THRESHOLD_DRIFT')
    result=dict(development_only=True,posthoc_audit_informed=True,gold_spans=True,training_relation_scores_in_sample=True,baseline_refit_only=True,source_revision=E.REV,data_sha256=C.SHA,checkpoint_sha256=C.CK,results={})
    for k in (va,te):
        d=data[k];n=designs[k][0];sc=bs[k];_,_,flags=D.repair(d,ranked[k],suffix);ev=F.Fusion(d,suffix,flags['union'],n,sc=sc,t=.3);own=P.local_links(d,base[k],ev)['screened'];obs={m:vs-ev.amb for m,vs in I.evidence(d,own).items()};f=features(d)
        for t in (.3,.5):
            h=E.cluster(n,sc,t,True);r=G.report(d,h,own,h);key=f'{k}/{t}';rr={'baseline':r,'ownership':R.own_score(d,own),'feature_audit':audit_features(d,n,sc,h,f,obs)};result['results'][key]=rr
            expected={(va,.3):(107,1),(va,.5):(102,1),(te,.3):(2733,400),(te,.5):(2614,367)}[k,t];R.need((r['identity']['tp'],r['identity']['fp'])==expected,'BASELINE_DRIFT')
            for mode in ('rank','rank_org','rank_evidence','rank_guard','profile_strict','profile_weak'):
                if mode.startswith('profile_'):g,diag=profile_split(d,n,sc,h,f,obs,t,mode.split('_')[1])
                else:g,diag=signed_graph(n,sc,h,f,obs,t,mode,a.exact_max,a.exact_seconds)
                r=G.report(d,g,own,h);r['diagnostics']=diag;rr[mode]=r;emit('POLICY',scope=k,threshold=t,mode=mode,identity=r['identity'],diagnostics=diag)
    result.update(seconds=time.perf_counter()-st,db_writes=False,holdout2_accessed=False,encoder_training=False,external_model_calls=False,production_policy_selected=False,weak_links_authorized=False,weights_uncalibrated=True);C.save(a.out,result);emit('COMPLETE',output=str(a.out),seconds=result['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--exact-max',type=int,default=24);p.add_argument('--exact-seconds',type=float,default=.75);p.add_argument('--self-test',action='store_true');a=p.parse_args();R.need(a.self_test or all((a.data,a.scores,a.checkpoint,a.cache,a.out)),'REQUIRED_ARGS');R.need(0<=a.exact_max<=40 and a.exact_seconds>0,'SOLVER_LIMIT')
    with threadpool_limits(limits=a.threads):main(a)
