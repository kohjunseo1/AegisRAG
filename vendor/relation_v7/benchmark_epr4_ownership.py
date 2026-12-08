#!/usr/bin/env python3
"""EPR4: Gold-span ownership ranking, independent from identity clustering.
Requires benchmark_epr3_matching.py alongside this script and pinned repo.
No external inference, raw logs, DB, Holdout2, or production registry.
"""
import argparse, math, re, secrets, sys, time
from collections import Counter, defaultdict
from pathlib import Path
import benchmark_epr3_matching as base

MODES=('O4_explicit','O4_candidate','LR_structure','LR_evidence','GB_evidence')
GRID=(0,.3,.5,.65,.75,.85,.9,.95,.97,.99,.995,1.000001)
MARGINS=(0,.05,.15,.3)

def features(text,rec,person,attr,role,strict,wide):
    a,b=person['start'],person['end']; c,d=attr['start'],attr['end']
    left,right=(b,c) if b<=c else (d,a)
    gap=text[left:right]; same_line='\n' not in gap
    # Remove spans before looking for boundaries, so dots in addresses/emails
    # do not become sentence delimiters. No literal names/values are features.
    chars=list(gap)
    for e in rec:
        for k in range(max(left,e['start']),min(right,e['end'])): chars[k-left]=' '
    masked=''.join(chars)
    line_start=text.rfind('\n',0,c)+1; line_end=text.find('\n',d)
    if line_end<0:line_end=len(text)
    ap=text[line_start:c]; pp=text[text.rfind('\n',0,a)+1:a]
    between=[e for e in rec if left<=e['start'] and e['end']<=right]
    n_between=sum(e['label']=='person' for e in between)
    same_role_hint=bool(role and role not in base.UNKNOWN and role in ap)
    # Structural, generic features, no doc_type or gold metadata.
    f={'person_before':int(b<=c),'distance_log':math.log1p(max(0,right-left)),
       'same_line':int(same_line),'line_breaks':min(gap.count('\n'),10),
       'sentence_breaks':min(len(re.findall(r'[.!?;]\s|[.!?;]$',masked)),10),
       'intervening_people':min(n_between,10),'intervening_attrs':min(len(between)-n_between,10),
       'attr_field':int(bool(re.match(r'^\s*[^:：\n]{1,40}[:：]',ap))),
       'person_field':int(bool(re.match(r'^\s*[^:：\n]{1,40}[:：]\s*$',pp))),
       'possessive':int(bool(re.match(r'^\s*(?:님|씨)?\s*의\s*',gap))) if b<=c else 0,
       'parenthetical':int(bool(re.match(r'^\s*(?:님|씨)?\s*\(',gap))) if b<=c else 0,
       'same_role_hint':int(same_role_hint),'role_known':int(role not in base.UNKNOWN),
       'pipe_between':min(gap.count('|'),10),'doc_people':min(sum(e['label']=='person' for e in rec),20),
       'same_label_count':min(sum(e['label']==attr['label'] for e in rec),20),
       'label='+attr['label']:1}
    g=dict(f,o4_explicit=int(strict),o4_candidate=int(wide))
    return f,g

def prepare(split,root,own,make_hmac_token,refine,clean):
    h1,h2,nd,nm=base.HASHES[split]
    docs=base.read(root/split/f'{split}_labeled.jsonl',h1)
    gold=base.read(root/split/f'{split}_persons_gold.jsonl',h2)
    pg={str(d['id']):d['persons'] for d in gold}
    base.need(len(docs)==len(pg)==nd and {str(d['id']) for d in docs}==set(pg),'DOC_PARITY')
    secret=secrets.token_bytes(32);out={};excluded=0;mentions=0
    for doc in docs:
        did=str(doc['id']);text=doc['text'];gt={(e['start'],e['end']):e['person_id'] for e in pg[did]};mentions+=len(gt)
        attrs={};rs=[];seen=set()
        for e in doc['entities']:
            lab,a,b=e['label'],e['start'],e['end'];k=(lab,a,b)
            base.need(0<=a<b<=len(text) and text[a:b]==e['text'] and k not in seen,'SPAN_PARITY');seen.add(k)
            if lab=='person':base.need(gt.get((a,b))==e['person_id'],'PERSON_PARITY')
            else:attrs[k]=e['person_id']
            token,norm=make_hmac_token(secret,lab,text[a:b]);rs.append(dict(label=lab,start=a,end=b,token=token,normalized=norm))
        rs.sort(key=lambda e:(e['start'],e['end'],e['label']))
        base.need({(e['start'],e['end']) for e in rs if e['label']=='person'}==set(gt),'PERSON_COVERAGE')
        flag=base.quality(doc,gt,attrs)
        if clean and (flag['meta_mention_mismatch'] or flag['meta_entity_mismatch']):excluded+=1;continue
        subjects,_,_,_,strict,wide=refine(text,rs,own)
        names=[s['checks'][0] for s in subjects]
        base.need(len(names)==len(gt) and {(e['start'],e['end']) for e in names}==set(gt),'NODE_PARITY')
        pid=[gt[e['start'],e['end']] for e in names]
        rows=[]
        for e in rs:
            if e['label']=='person':continue
            k=(e['label'],e['start'],e['end']);owner=attrs[k];si=strict[k][0];wi=wide[k][0]
            pairs=[features(text,rs,n,e,subjects[i]['role'],si==i,wi==i) for i,n in enumerate(names)]
            rows.append(dict(label=e['label'],gold=[p==owner for p in pid],explicit=si,wide=wi,features=pairs))
        out[did]=dict(pids=set(pid)|set(attrs.values()),rows=rows)
    base.need(mentions==nm,'MENTION_COUNT')
    base.emit('EPR4_PREPARED',split=split,clean=clean,docs=len(out),excluded_docs=excluded,attributes=sum(len(d['rows']) for d in out.values()))
    return out

def metric(rows,preds):
    c=Counter(total=len(rows));by=defaultdict(Counter)
    for r,p in zip(rows,preds):
        for v in (c,by[r['label']]):
            if v is not c:v['total']+=1
            v['owner_mentioned']+=any(r['gold'])
            v['owner_not_mentioned']+=not any(r['gold'])
            k='abstain' if p is None else 'correct' if r['gold'][p] else 'wrong'
            v[k]+=1
    return base.ownership_score(c),{k:base.ownership_score(v) for k,v in sorted(by.items())}

def flatten(docs):return [r for d in docs.values() for r in d['rows']]

def fit(rows,mode):
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import HistGradientBoostingClassifier
    j=0 if mode=='LR_structure' else 1
    fs=[f[j] for r in rows for f in r['features']]; y=[int(x) for r in rows for x in r['gold']]
    base.need(set(y)=={0,1},'TRAIN_CLASSES')
    v=DictVectorizer(sparse=False);X=v.fit_transform(fs)
    m=(HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=15,min_samples_leaf=20,l2_regularization=2,random_state=0,early_stopping=False) if mode=='GB_evidence' else LogisticRegression(max_iter=1000,C=1,random_state=0))
    m.fit(X,y)
    base.emit('EPR4_FIT',mode=mode,pairs=len(y),positive=sum(y),features=len(v.feature_names_))
    return j,v,m

def predict_scores(rows,model):
    j,v,m=model;fs=[f[j] for r in rows for f in r['features']]
    flat=m.predict_proba(v.transform(fs))[:,1] if fs else []
    out=[];i=0
    for r in rows:
        n=len(r['features']);out.append(list(map(float,flat[i:i+n])));i+=n
    return out

def select(scores,t,margin):
    out=[]
    for s in scores:
        if not s:out.append(None);continue
        ix=sorted(range(len(s)),key=lambda k:(-s[k],k));best=ix[0]
        # Near-ties are ambiguous unless margin==0 (diagnostic baseline).
        gap=s[best]-s[ix[1]] if len(ix)>1 else 1.
        out.append(best if s[best]>=t and gap>=margin else None)
    return out

def tune(rows,scores):
    grid=[]
    for t in GRID:
        for m in MARGINS:
            v,_=metric(rows,select(scores,t,m));grid.append((t,m,v))
    best=max(grid,key=lambda x:(x[2]['f1_all'] or 0,x[2]['precision'] or 0,x[0],x[1]))
    ok=[x for x in grid if x[2]['precision'] is not None and x[2]['precision']>=.99 and x[2]['correct']>0]
    strict=max(ok,key=lambda x:(x[2]['recall_all'] or 0,x[2]['precision'],x[0],x[1])) if ok else (1.000001,0,metric(rows,[None]*len(rows))[0])
    return best,strict

def evaluate(scope,rows,models):
    def report(mode,pred,**kwargs):
        m,b=metric(rows,pred);base.emit('EPR4_RESULT',scope=scope,mode=mode,metrics=m,by_label=b,**kwargs)
    for mode,k in [('O4_explicit','explicit'),('O4_candidate','wide')]:report(mode,[r[k] for r in rows])
    for mode,model,thresholds in models:
        s=predict_scores(rows,model)
        for name,(t,margin,_) in zip(('best_f1','p99'),thresholds):
            p=select(s,t,margin);report(mode+'_'+name,p,threshold=t,margin=margin)
            # Keep explicit evidence unchanged, only fill its abstentions.
            report(mode+'_'+name+'_explicit_first',[r['explicit'] if r['explicit'] is not None else x for r,x in zip(rows,p)],threshold=t,margin=margin)

def selftest():
    rows=[dict(label='phone_number',gold=[True,False],features=[({'x':1},{'x':1}),({'x':0},{'x':0})],explicit=0,wide=0),dict(label='email',gold=[False,True],features=[({'x':0},{'x':0}),({'x':1},{'x':1})],explicit=None,wide=1),dict(label='email',gold=[False,False],features=[({'x':0},{'x':0}),({'x':0},{'x':0})],explicit=None,wide=None)]*20
    assert select([[.8,.79],[.9],[]],.5,.05)==[None,0,None]
    m,_=metric(rows,[0,1,None]*20);assert m['correct']==40 and m.get('wrong',0)==0 and m['abstain']==20
    for mode in MODES[2:]:
        model=fit(rows,mode);scores=predict_scores(rows,model);assert len(scores)==len(rows);a,b=tune(rows,scores);assert a[2]['correct']>0
    base.emit('EPR4_SELF_TEST',passed=5)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/base.REV);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from threadpoolctl import threadpool_limits
    import sklearn
    t0=time.perf_counter();own=team_source(a.fetch_team);t4=base.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/base.REV,a.fetch_team4)
    base.emit('EPR4_START',revision=base.REV,sklearn=sklearn.__version__,input='gold spans; person IDs training/scoring/partition only',transfer='synth3 seen development transfer, not blind',scope='ownership only; association gold not legal ownership')
    with threadpool_limits(limits=4):
        # Reuse EPR3 person-group split; keep only whole docs whose ALL gold
        # person IDs are exclusive to one side. No cross-split document context.
        d=base.prepare('synth2',a.root,own,make_hmac_token,refine,nodes_for,t4,suffix,True)
        tr,va=base.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        ds=prepare('synth2',a.root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp}
        base.need(train and val and not set(train)&set(val),'WHOLE_DOC_PARTITION')
        rtr,rva=flatten(train),flatten(val);base.need(rtr and rva,'EMPTY_ATTRIBUTE_SPLIT')
        base.emit('EPR4_PARTITION',train_docs=len(train),val_docs=len(val),excluded_cross_group_docs=len(ds)-len(train)-len(val),train_attrs=len(rtr),val_attrs=len(rva),overlap_persons=0,overlap_docs=0)
        models=[]
        for mode in MODES[2:]:
            model=fit(rtr,mode);s=predict_scores(rva,model);th=tune(rva,s);models.append((mode,model,th));base.emit('EPR4_SELECTED',mode=mode,best_f1=dict(threshold=th[0][0],margin=th[0][1],metrics=th[0][2]),p99=dict(threshold=th[1][0],margin=th[1][1],metrics=th[1][2]))
        evaluate('synth2_validation_whole_docs',rva,models)
        for clean in (True,False):
            ds=prepare('synth3',a.root,own,make_hmac_token,refine,clean);evaluate('synth3_clean' if clean else 'synth3_original',flatten(ds),models)
    base.emit('EPR4_COMPLETE',seconds=time.perf_counter()-t0,db_writes=False,holdout2_accessed=False,external_model_calls=False,detector_inference=False,production_registry_written=False)

if __name__=='__main__':main()
