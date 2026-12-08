#!/usr/bin/env python3
"""EPR3: evidence matching and clustering ablation; aggregate output only.
Run from privacy-rag-v7 repo. Gold spans are oracle input; Synth2 PIDs are used for training and validation, Synth3 PIDs only for scoring.
Lightweight logistic regression only; no detector, embeddings, DB, external LLM, or Holdout2 access.
"""
import argparse
import ast
import copy
import re
import types
import unicodedata
from urllib.parse import quote
from urllib.request import urlopen
import hashlib
import json
import secrets
import sys
import time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

REV = '5c0eb19126a39296a6d41d6ea951904f7e7f3f47'
HASHES = {
    'synth2': ('f10155ee51be45fbba63de6e0f22c3b00d2b06b6371f1de0f5308bd44fe5c14d', '6f251acce558a400951f31ef1f285960d52918dd885333141f8d21953e9534c4', 1000, 2730),
    'synth3': ('0c24c9b9af0e712508b2121ca5174f12676f054dbd04e6e2181c6d595e8bc3e2', 'ed6c84d4685cadc69a491f0451c1e1465b4bd05726ef7867169dd68c0fc7e5a1', 300, 890),
}

def need(ok, reason):
    if not ok:
        raise RuntimeError(reason)

def emit(tag, **data):
    print(tag, json.dumps(data, ensure_ascii=False, sort_keys=True), flush=True)

def read(path, expected):
    data = path.read_bytes()
    need(hashlib.sha256(data).hexdigest() == expected, 'DATA_HASH_MISMATCH')
    return [json.loads(x) for x in data.decode('utf-8-sig').splitlines() if x.strip()]

def pair_score(truth, pairs):
    # Counts true cross-document pairs without enumerating all negative pairs.
    by_pid = Counter(truth.values())
    by_doc_pid = Counter((m[0], p) for m, p in truth.items())
    choose2 = lambda n: n * (n - 1) // 2
    actual_all = sum(map(choose2, by_pid.values()))
    actual_cross = actual_all - sum(map(choose2, by_doc_pid.values()))
    all_tp = all_fp = cross_tp = cross_fp = 0
    for a, b in pairs:
        need(a != b and a in truth and b in truth, 'PAIR_KEY_MISMATCH')
        same = truth[a] == truth[b]
        all_tp += same
        all_fp += not same
        if a[0] != b[0]:
            cross_tp += same
            cross_fp += not same
    out = {}
    for scope, tp, fp, actual in [('all', all_tp, all_fp, actual_all), ('cross_doc', cross_tp, cross_fp, actual_cross)]:
        fn = actual - tp
        need(fn >= 0, 'PAIR_COUNT_MISMATCH')
        out[scope] = dict(tp=tp, fp=fp, fn=fn,
            precision=tp/(tp+fp) if tp+fp else None,
            recall=tp/actual if actual else None,
            f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)
    return out

def ownership_score(c):
    tp, fp = c['correct'], c['wrong']
    total, visible = c['total'], c['owner_mentioned']
    return dict(c, precision=tp/(tp+fp) if tp+fp else None,
                recall_all=tp/total if total else None,
                recall_owner_mentioned=tp/visible if visible else None,
                f1_all=2*tp/(total+tp+fp) if total+tp+fp else None)

def test():
    a=('d1',0,1); b=('d2',0,1); c=('d2',3,4); d=('d3',0,1)
    g={a:'p1',b:'p1',c:'p1',d:'p2'}
    x=pair_score(g,{(a,b),(b,c),(a,d)})
    need(x['all']['tp']==2 and x['all']['fp']==1 and x['all']['fn']==1,'SELF_PAIR')
    need(x['cross_doc']['tp']==1 and x['cross_doc']['fp']==1 and x['cross_doc']['fn']==1,'SELF_CROSS')
    x=ownership_score(Counter(total=4,owner_mentioned=3,correct=2,wrong=1,abstain=1))
    need(x['recall_all']==.5 and x['recall_owner_mentioned']==2/3,'SELF_OWN')
    emit('EPR_SELF_TEST', passed=3)


# Original code, pinned by Git blob SHA. Only pure normalization helpers and
# resolver are loaded. No team config, database, detector, or API imports.
BLOBS={'person_resolve.py':'f5682b3379b3faa16922dd8f56b417db7c50267d',
       'pii_pipeline.py':'76c8baf8185056aa75f85cbe3e5bde1a7ebfc0a4'}

def team4_source(cache, fetch):
    cache.mkdir(parents=True,exist_ok=True)
    sources={}
    for name,expected in BLOBS.items():
        path=cache/name
        if path.exists(): raw=path.read_bytes()
        else:
            need(fetch,'TEAM4_SOURCE_MISSING_USE_FETCH_TEAM4')
            url='https://raw.githubusercontent.com/BBuSang/likelion-AI-4team/'+REV+'/'+quote('실전프로젝트2/starter/'+name)
            with urlopen(url,timeout=60) as r: raw=r.read()
        need(hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()==expected,'TEAM4_BLOB_MISMATCH')
        path.write_bytes(raw);sources[name]=raw.decode('utf-8')
    pkg=types.ModuleType('_epr_team4');pkg.__path__=[];sys.modules[pkg.__name__]=pkg
    mod=types.ModuleType(pkg.__name__+'.pii_pipeline');mod.__package__=pkg.__name__;sys.modules[mod.__name__]=mod
    mod.__dict__.update(re=re,unicodedata=unicodedata)
    tree=ast.parse(sources['pii_pipeline.py']); funcs={'normalize','split_name','_digits','_normalize_address'}; vars={'_SIDO','_SURNAME2'}
    chosen=[];got=set()
    for n in tree.body:
        if isinstance(n,ast.FunctionDef) and n.name in funcs:chosen.append(n);got.add(n.name)
        if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in vars for t in n.targets):
            chosen.append(n);got.update(t.id for t in n.targets if isinstance(t,ast.Name))
    need(funcs|vars <= got,'TEAM4_NORMALIZE_SOURCE_PARITY')
    exec(compile(ast.Module(body=chosen,type_ignores=[]),'team4_normalize','exec'),mod.__dict__)
    resolver=types.ModuleType(pkg.__name__+'.person_resolve');resolver.__package__=pkg.__name__;sys.modules[resolver.__name__]=resolver
    exec(compile(sources['person_resolve.py'],'team4_person_resolve','exec'),resolver.__dict__)
    need(mod.normalize('person','가 상민')=='가상민','TEAM4_NORMALIZE_TEST')
    return resolver,mod

def pairs_for(groups):
    return {tuple(sorted((a,b))) for ms in groups.values() for a,b in combinations(ms,2)}

def graph_pairs(nodes,full_snapshot):
    graph=full_snapshot(nodes)
    need(all(len(a)==len(b)==1 for a,b in graph),'NON_SINGLETON_GRAPH')
    return {tuple(sorted((a[0],b[0]))) for a,b in graph}

def quality(d, gt, attrs):
    m=d.get('meta',{});meta=set(filter(None,[m.get('customer'),m.get('external'),*m.get('staff',[])]))
    visible=set(gt.values());all_pids=visible|set(attrs.values())
    return dict(meta_mention_mismatch=meta!=visible,meta_entity_mismatch=meta!=all_pids,
                owner_absent=sum(v not in visible for v in attrs.values()))


import math
import random
from itertools import product

LABELS=('phone_number','email','resident_registration_number','account_number','card_number','address')
ANCHORS=LABELS[:-1]
RRN='resident_registration_number'
GRID=(0.50,0.65,0.75,0.85,0.90,0.95,0.97,0.98,0.99,0.995,1.000001)
UNKNOWN={None,'','역할 미확인','unknown'}

def known(x):return x not in UNKNOWN

def cmp(a,b):
    return (int(bool(a and b and a&b)),int(bool(a and b and not a&b)),int(bool(a and b)))

def role_cmp(a,b):return cmp({a} if known(a) else set(),{b} if known(b) else set())

def merge_attrs(*sources):
    out=defaultdict(set)
    for src in sources:
        for k,v in src.items():out[k].update(v)
    return dict(out)

def attr(n,channel,label):return n[channel].get(label,set())

def rrn_conflict(a,b):
    x,y=attr(a,'strict',RRN),attr(b,'strict',RRN)
    return len(x)>1 or len(y)>1 or bool(x and y and not x&y)

def edge(a,b):return tuple(sorted((a,b)))

class Groups:
    def __init__(self,ids):self.parent={x:x for x in ids};self.members={x:{x} for x in ids}
    def find(self,x):
        while self.parent[x]!=x:
            self.parent[x]=self.parent[self.parent[x]];x=self.parent[x]
        return x
    def join(self,a,b):
        a,b=self.find(a),self.find(b)
        if a==b:return
        if len(self.members[a])<len(self.members[b]) or (len(self.members[a])==len(self.members[b]) and b<a):a,b=b,a
        self.parent[b]=a;self.members[a].update(self.members.pop(b))


def local_features(nodes,suffix):
    # One-step possible coreference; NOT a merge, NOT an explicit owner.
    # Do not cross clear role/affiliation disagreement or explicit RRN conflict.
    by_doc=defaultdict(list)
    for m,n in nodes.items():by_doc[m[0]].append(m)
    for m,n in nodes.items():
        n['direct']=merge_attrs(n['wide'],n['team4'])
    for m,n in nodes.items():
        others=[]
        for k in by_doc[m[0]]:
            if k==m:continue
            z=nodes[k]
            if not(n['name']==z['name'] or suffix(n['name'],z['name'])):continue
            if rrn_conflict(n,z) or role_cmp(n['role4'],z['role4'])[1] or role_cmp(n['role'],z['role'])[1] or role_cmp(n['aff'],z['aff'])[1]:continue
            others.append(z['direct'])
        n['local']=merge_attrs(n['direct'],*others)
        n['local_neighbors']=len(others)


def candidates(nodes,suffix):
    by_name=defaultdict(list);by_token=defaultdict(list)
    for m,n in nodes.items():
        by_name[n['name']].append(m)
        for lab in ANCHORS:
            for v in n['direct'].get(lab,set()):by_token[lab,v].append(m)
    exact=pairs_for(by_name);broad=set(exact)
    for a,b in combinations(sorted(by_name),2):
        if suffix(a,b):broad.update(edge(x,y) for x,y in product(by_name[a],by_name[b]))
    union=broad|pairs_for(by_token)
    return exact,broad,union


def features(nodes,pairs,suffix):
    ndocs=defaultdict(set);vdocs=defaultdict(set);vnames=defaultdict(set)
    for m,n in nodes.items():
        ndocs[n['name']].add(m[0])
        for lab,vals in n['direct'].items():
            for v in vals:vdocs[lab,v].add(m[0]);vnames[lab,v].add(n['name'])
    out=[]
    for a,b in pairs:
        x,y=nodes[a],nodes[b];f={}
        f.update(name_exact=int(x['name']==y['name']),name_suffix=int(suffix(x['name'],y['name'])),same_document=int(a[0]==b[0]))
        for k in ('role','role4','aff'):
            for tag,v in zip(('match','diff','both_known'),role_cmp(x[k],y[k])):f[k+'_'+tag]=v
        # Every feature is a comparison/count, never a literal identifier/name.
        f0=dict(f)
        for ch in ('strict','wide','team4'):
            for lab in LABELS:
                for tag,v in zip(('match','diff','both_known'),cmp(attr(x,ch,lab),attr(y,ch,lab))):f[ch+'_'+lab+'_'+tag]=v
        f1=dict(f)
        f['name_doc_logfreq']=math.log1p(max(len(ndocs[x['name']]),len(ndocs[y['name']])))
        f['local_neighbors_min']=min(x['local_neighbors'],y['local_neighbors'])
        f['local_neighbors_max']=max(x['local_neighbors'],y['local_neighbors'])
        for lab in LABELS:
            for tag,v in zip(('match','diff','both_known'),cmp(attr(x,'local',lab),attr(y,'local',lab))):f['local_'+lab+'_'+tag]=v
            common=attr(x,'direct',lab)&attr(y,'direct',lab)
            f['freq_'+lab+'_doc_log']=min((math.log1p(len(vdocs[lab,v])) for v in common),default=0.)
            f['freq_'+lab+'_multi_name']=int(any(len(vnames[lab,v])>1 for v in common))
        out.append((f0,f1,f))
    return out


def score_partition(truth,pairs,seed=20261126):
    # Gold is permitted for experimental partitioning only. Keep all candidate
    # connected components AND all true identity groups intact across splits.
    g=Groups(truth)
    for a,b in sorted(pairs):g.join(a,b)
    by_pid=defaultdict(list)
    for m,p in truth.items():by_pid[p].append(m)
    for ms in by_pid.values():
        for m in ms[1:]:g.join(ms[0],m)
    blocks=sorted((sorted(v) for v in g.members.values()),key=lambda ms:ms[0])
    random.Random(seed).shuffle(blocks)
    val=set()
    for ms in blocks:
        if len(val)>=len(truth)*.25:break
        val.update(ms)
    train=set(truth)-val
    need(train and val,'EMPTY_GROUP_SPLIT')
    need(not({truth[m] for m in train}&{truth[m] for m in val}),'PID_SPLIT_LEAK')
    need(all((a in train)==(b in train) for a,b in pairs),'CANDIDATE_SPLIT_LEAK')
    emit('EPR3_PARTITION',train_mentions=len(train),validation_mentions=len(val),train_persons=len({truth[m] for m in train}),validation_persons=len({truth[m] for m in val}),components=len(blocks),largest_component=max(map(len,blocks)),overlap_persons=0,overlap_candidate_edges=0)
    return train,val


def cluster(nodes,scores,t,guarded):
    g=Groups(nodes)
    for (a,b),v in sorted(scores.items(),key=lambda kv:(-kv[1],kv[0])):
        if v<t:break
        u,w=g.find(a),g.find(b)
        if u==w:continue
        if guarded:
            # Complete-link threshold + explicit RRN cannot-link. Missing
            # cross-pair evidence does not count as an affirmative match.
            if any(scores.get(edge(x,y),-1)<t or rrn_conflict(nodes[x],nodes[y]) for x,y in product(g.members[u],g.members[w])):continue
        g.join(u,w)
    return g.members


def cluster_stats(truth,groups):
    counts=Counter(truth.values());p=r=0.;mixed=single=0
    for ms in groups.values():
        cc=Counter(truth[m] for m in ms);mixed+=len(cc)>1;single+=len(ms)==1
        for pid,n in cc.items():p+=n*n/len(ms);r+=n*n/counts[pid]
    p/=len(truth);r/=len(truth)
    return dict(b3_precision=p,b3_recall=r,b3_f1=2*p*r/(p+r),clusters=len(groups),mixed_clusters=mixed,singleton_mentions=single)


def report_pairs(scope,mode,truth,pairs,**extra):
    emit('EPR3_RESULT',scope=scope,mode=mode,metrics=pair_score(truth,pairs),**extra)


def report_clusters(scope,mode,truth,groups,**extra):
    report_pairs(scope,mode,truth,pairs_for(groups),**cluster_stats(truth,groups),**extra)


def prepare(split,root,own,make_hmac_token,refine,nodes_for,t4,suffix,clean):
    h1,h2,nd,nm=HASHES[split];docs=read(root/split/f'{split}_labeled.jsonl',h1);pg=read(root/split/f'{split}_persons_gold.jsonl',h2)
    pmap={str(d['id']):d['persons'] for d in pg};need(len(docs)==len(pg)==len(pmap)==nd and {str(d['id']) for d in docs}==set(pmap),'DOC_IDS')
    resolver,normalizer=t4;secret=secrets.token_bytes(32);truth={};nodes={};strict_nodes=[];wide_nodes=[];raw_features=[];inputs={};spans={};excluded=0;total_mentions=0
    for d in docs:
        did=str(d['id']);text=d['text'];gt={(e['start'],e['end']):e['person_id'] for e in pmap[did]};need(len(gt)==len(pmap[did]),'DUP_GOLD');total_mentions+=len(gt)
        attrs={};records=[];seen=set()
        for e in d['entities']:
            lab,a,b=e['label'],e['start'],e['end'];k=(lab,a,b)
            need(0<=a<b<=len(text) and text[a:b]==e['text'] and k not in seen,'ENTITY_PARITY');seen.add(k)
            if lab=='person':need(gt.get((a,b))==e['person_id'],'PERSON_PARITY')
            else:attrs[k]=e['person_id']
            token,norm=make_hmac_token(secret,lab,text[a:b]);records.append(dict(label=lab,start=a,end=b,token=token,normalized=norm))
        records.sort(key=lambda e:(e['start'],e['end'],e['label']));need({(e['start'],e['end']) for e in records if e['label']=='person'}==set(gt),'PERSON_COVERAGE')
        flag=quality(d,gt,attrs)
        # This is an offline evaluation view, not a production filter.
        if clean and (flag['meta_mention_mismatch'] or flag['meta_entity_mismatch']):excluded+=1;continue
        subjects,legacy,old,modes,strict,wide=refine(text,records,own)
        sn=nodes_for(did,subjects,strict,records);wn=nodes_for(did,subjects,wide,records);strict_nodes.extend(sn);wide_nodes.extend(wn)
        need(len(sn)==len(wn)==len(gt),'NODE_PARITY')
        for x,y in zip(sn,wn):
            need(x['mentions']==y['mentions'] and len(x['mentions'])==1,'NODE_SINGLETON');m=x['mentions'][0];truth[m]=gt[m[1:]];nodes[m]=dict(name=x['name'],role=x['role'],strict=x['attrs'],wide=y['attrs'])
        ss=[{k:e[k] for k in ('label','start','end')} for e in records]
        inputs[did]={'id':did,'text':text};spans[did]=ss
        for i,e in enumerate(ss):
            if e['label']=='person':
                m=(did,e['start'],e['end']);f=resolver.mention_features(text,ss,i);raw_features.append((m,f))
    need(total_mentions==nm and set(nodes)==set(truth),'MENTION_PARITY')
    # Original team4 corpus-level affiliation guard, unsupervised, no labels.
    resolver._check_prefix_affs(raw_features)
    for m,f in raw_features:
        anchors=defaultdict(set)
        for lab,value in f['anchors']:
            token,_=make_hmac_token(secret,lab,value);anchors[lab].add(token)
        nodes[m].update(role4=f['role'],aff=f['aff'],team4=dict(anchors))
    need(len(raw_features)==len(nodes),'TEAM4_FEATURE_PARITY')
    local_features(nodes,suffix);exact,broad,union=candidates(nodes,suffix);pairs=sorted(union)
    fs=features(nodes,pairs,suffix)
    emit('EPR3_PREPARED',scope=split+('_clean' if clean else '_original'),docs=nd-excluded,excluded_docs=excluded,mentions=len(nodes),persons=len(set(truth.values())),candidate_pairs=len(pairs))
    return dict(truth=truth,nodes=nodes,strict_nodes=strict_nodes,wide_nodes=wide_nodes,exact=exact,broad=broad,pairs=pairs,features=fs,inputs=inputs,spans=spans)


def baseline(scope,data,ids,t4,full_snapshot):
    truth={m:p for m,p in data['truth'].items() if m in ids}
    for mode,ps in [('exact_name_merge',data['exact']),('exact_suffix_candidates',data['broad']),('multipass_candidates',data['pairs'])]:report_pairs(scope,mode,truth,{(a,b) for a,b in ps if a in ids and b in ids})
    for mode,key in [('O4_explicit_graph','strict_nodes'),('O4_candidate_graph_diagnostic','wide_nodes')]:
        report_pairs(scope,mode,truth,graph_pairs([n for n in data[key] if n['mentions'][0] in ids],full_snapshot))
    # Validation partition can contain only part of a document. Do not run a
    # modified team4 document on it. Score the full clean/original view only.
    if ids==set(data['truth']):
        resolver,normalizer=t4;out,_=resolver.resolve([data['inputs'][d] for d in sorted(data['inputs'])],{d:copy.deepcopy(data['spans'][d]) for d in sorted(data['spans'])});groups=defaultdict(list)
        for did,ss in out.items():
            for e in ss:
                if e['label']=='person':
                    m=(did,e['start'],e['end']);norm=e.get('normalized') or normalizer.normalize('person',data['inputs'][did]['text'][e['start']:e['end']]);groups[norm,e.get('person_key') or None].append(m)
        need(set(m for ms in groups.values() for m in ms)==set(truth),'TEAM4_COVERAGE');report_clusters(scope,'team4_token_equivalent',truth,groups)


def train_models(data,train,val):
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression
    truth=data['truth'];nodes=data['nodes'];p=data['pairs'];f=data['features'];models=[]
    tr=[i for i,(a,b) in enumerate(p) if a in train];va=[i for i,(a,b) in enumerate(p) if a in val]
    y=[int(truth[p[i][0]]==truth[p[i][1]]) for i in tr];need(set(y)=={0,1},'TRAIN_REQUIRES_BOTH_CLASSES')
    need(set(int(truth[p[i][0]]==truth[p[i][1]]) for i in va)=={0,1},'VALIDATION_REQUIRES_BOTH_CLASSES')
    vt={m:truth[m] for m in val};vn={m:nodes[m] for m in val}
    for j,mode in enumerate(('F0_name_role_aff','F1_direct_evidence','F2_local_frequency')):
        vec=DictVectorizer();X=vec.fit_transform([f[i][j] for i in tr]);model=LogisticRegression(C=1.0,max_iter=1000,random_state=0,solver='lbfgs').fit(X,y)
        need(int(model.n_iter_.max())<1000,'CLASSIFIER_NOT_CONVERGED')
        probs=model.predict_proba(vec.transform([f[i][j] for i in va]))[:,1];sc={p[i]:float(v) for i,v in zip(va,probs)}
        trials=[]
        for t in GRID:
            pm=pair_score(vt,{e for e,v in sc.items() if v>=t})['cross_doc'];cm=pair_score(vt,pairs_for(cluster(vn,sc,t,True)))['cross_doc'];trials.append((t,pm,cm))
            emit('EPR3_VALIDATION_GRID',mode=mode,threshold=t,pair=pm,guarded=cm)
        best=max(trials,key=lambda z:(z[1]['f1'] or 0,z[1]['precision'] or 0,z[0]))[0]
        feasible=[z for z in trials if z[2]['precision'] is not None and z[2]['precision']>=.99 and z[2]['tp']>0]
        strict=max(feasible,key=lambda z:(z[2]['recall'] or 0,z[2]['precision'] or 0,z[0]))[0] if feasible else GRID[-1]
        emit('EPR3_SELECTED',mode=mode,train_pairs=len(tr),train_positive=sum(y),val_pairs=len(va),candidate_threshold=best,guarded_threshold=strict,validation_precision_target=.99,guarded_abstain_all=not bool(feasible),features=len(vec.feature_names_))
        weights=sorted(zip(vec.feature_names_,map(float,model.coef_[0])),key=lambda z:(-abs(z[1]),z[0]))
        emit('EPR3_WEIGHTS',mode=mode,intercept=float(model.intercept_[0]),largest_coefficients=dict(weights[:15]))
        models.append((mode,j,vec,model,best,strict))
    return models


def evaluate(scope,data,ids,models):
    truth={m:p for m,p in data['truth'].items() if m in ids};nodes={m:data['nodes'][m] for m in ids};p=data['pairs'];f=data['features'];ix=[i for i,(a,b) in enumerate(p) if a in ids and b in ids]
    for mode,j,vec,model,best,strict in models:
        prob=model.predict_proba(vec.transform([f[i][j] for i in ix]))[:,1];sc={p[i]:float(v) for i,v in zip(ix,prob)}
        report_pairs(scope,mode+'_candidate',truth,{e for e,v in sc.items() if v>=best},threshold=best)
        report_clusters(scope,mode+'_connected_components',truth,cluster(nodes,sc,best,False),threshold=best,diagnostic_only=True)
        report_clusters(scope,mode+'_guarded',truth,cluster(nodes,sc,strict,True),threshold=strict,diagnostic_only=True)


def self_test():
    test()
    a=('d1',0,1);b=('d2',0,1);c=('d3',0,1)
    n={x:dict(strict={},wide={},team4={},role=None,role4=None,aff=None,name='가상민') for x in (a,b,c)}
    sc={(a,b):.99,(b,c):.98,(a,c):.2}
    need(len(pairs_for(cluster(n,sc,.9,False)))==3,'CC_TEST')
    need(pairs_for(cluster(n,sc,.9,True))=={(a,b)},'COMPLETE_LINK_TEST')
    n[a]['strict']={RRN:{'x'}};n[b]['strict']={RRN:{'y'}}
    need((a,b) not in pairs_for(cluster(n,sc,.9,True)),'CONFLICT_TEST')
    local_features(n,lambda a,b:False);e,br,u=candidates(n,lambda a,b:False);need(len(e)==len(br)==len(u)==3,'BLOCK_TEST')
    fs=features(n,sorted(u),lambda a,b:False);need(len(fs)==3 and 'name_exact' in fs[0][0] and len(fs[0][0])<len(fs[0][1])<len(fs[0][2]),'FEATURE_TEST')
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.linear_model import LogisticRegression
    v=DictVectorizer();X=v.fit_transform([{'x':0},{'x':1},{'x':0},{'x':1}]);m=LogisticRegression().fit(X,[0,1,0,1]);need(m.predict_proba(X)[1,1]>m.predict_proba(X)[0,1],'LOGISTIC_TEST')
    emit('EPR3_SELF_TEST',passed=6)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/REV);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();self_test()
    if a.self_test:return
    sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from tools.benchmark_s2_identity_incremental import full_snapshot
    import sklearn
    own=team_source(a.fetch_team);t4=team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/REV,a.fetch_team4);root=a.root.expanduser();t0=time.perf_counter()
    emit('EPR3_START',revision=REV,sklearn=sklearn.__version__,training='synth2 metadata-consistent grouped split',transfer='synth3 previously inspected; no threshold selection there',policy='all proposed clusters diagnostic only; no authorization')
    d=prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=score_partition(d['truth'],d['pairs']);baseline('synth2_clean_full_reference',d,set(d['truth']),t4,full_snapshot);baseline('synth2_validation',d,va,t4,full_snapshot)
    models=train_models(d,tr,va);evaluate('synth2_validation',d,va,models)
    # Freeze the fit and thresholds before scoring any Synth3 view.
    emit('EPR3_FROZEN',models=len(models),thresholds=[dict(mode=x[0],candidate=x[4],guarded=x[5]) for x in models])
    for clean in (True,False):
        d=prepare('synth3',root,own,make_hmac_token,refine,nodes_for,t4,suffix,clean);scope='synth3_clean' if clean else 'synth3_original';ids=set(d['truth']);baseline(scope,d,ids,t4,full_snapshot);evaluate(scope,d,ids,models)
    emit('EPR3_COMPLETE',seconds=time.perf_counter()-t0,db_writes=False,holdout2_accessed=False,external_model_calls=False,detector_inference=False,production_registry_written=False)

if __name__=='__main__':main()
