#!/usr/bin/env python3
"""A187 development transfer check: fixed Synth2-trained GB and F2, no A187 fitting.
Gold spans on all 187 docs; actual NER and DB evaluation are separate.
No raw text in output, DB, external inference, or new blind dataset access.
"""
import argparse, os, sys, time, json, secrets, copy
from pathlib import Path
from collections import Counter, defaultdict
import numpy as np
from threadpoolctl import threadpool_limits
import benchmark_epr18e6_profile as H
import benchmark_epr18e5_global as G
import benchmark_epr18c3_refit as C
import benchmark_epr18_registry as R
import benchmark_epr3_matching as E
import benchmark_epr4_ownership as O
import benchmark_epr8_coreference as K
import benchmark_epr18d_audit as D
import benchmark_epr18d5_fusion as F
import benchmark_epr18d4_selective as P
import benchmark_epr18e4_identifiability as I
import epr17_policy_audit as A
need=R.need
REF='5f13ed960353d7496ce4799927a1e6dc2779f129a0e8ec028505d25ce9fd2150'
PERSON_SHA='5acb4443162613891a0d52e08349932fcf8acb9e79e4aceef03803b3bda87fe5'
PERSON='PERSON_ASSOCIATED'
def emit(tag,**kw):R.emit('A187_FROZEN_'+tag,**kw)
def jsonl(p):return [json.loads(s) for s in p.read_text(encoding='utf-8-sig').splitlines() if s.strip()]
def inputs(a,load_data):
    docs=load_data('A187',a.documents);pg=jsonl(a.persons);ref=json.loads(a.reference.read_text());need(C.sha(a.persons)==PERSON_SHA and C.sha(a.reference)==REF,'REFERENCE_HASH');need(ref['document_sha256']==C.sha(a.documents) and ref['person_gold_sha256']==C.sha(a.persons),'REFERENCE_SOURCE');pg={str(x['id']):x['persons'] for x in pg};refs={str(x['doc_id']):x['attributes'] for x in ref['rows']};need(len(docs)==len(pg)==len(refs)==187 and set(pg)==set(refs)=={str(x['id']) for x in docs},'DOC_IDS')
    out=[]
    for x in docs:
        did=str(x['id']);text=x['text'];es=x['entities'];pids={(e['start'],e['end']):e['person_id'] for e in pg[did]};rr={(e['label'],e['start'],e['end']):e for e in refs[did]};need(len(pids)==len(pg[did]) and len(rr)==len(refs[did]),'GOLD_DUP');need(set(pids)=={(e['start'],e['end']) for e in es if e['label']=='person'} and set(rr)=={(e['label'],e['start'],e['end']) for e in es if e['label']!='person'},'SPAN_PARITY');need(all(text[e['start']:e['end']]==e['text'] for e in pg[did]),'PERSON_TEXT');out.append((did,text,es,pids,rr))
    need(sum(len(x[3]) for x in out)==560 and sum(len(x[4]) for x in out)==352,'A187_COUNTS');return out

def build(rows,own,t4,token,refine,nodes_for,suffix,model):
    d=dict(nodes={},truth={},attrs={},owner={},queries={},local={},inputs={},spans={},model=model);base={'nodes':{}};docs=[];raw_features=[];statuses={};mapping={};idx=0
    for did,text,entities,pids,rr in rows:
        rec=[];d['inputs'][did]={'id':did,'text':text}
        for e in entities:
            lab,a,b=e['label'],e['start'],e['end'];need(0<=a<b<=len(text),'OFFSET');tok,norm=token(None,lab,text[a:b]);rec.append(dict(label=lab,start=a,end=b,token=tok,normalized=norm))
            if lab=='person':m=(did,a,b);d['nodes'][m]=R.norm_name(text[a:b]);d['truth'][m]=pids[a,b]
            else:
                v=(did,lab,a,b);ref=rr[lab,a,b];st=ref['status'];statuses[v]=st;need(st in (PERSON,'EVENT_OR_ORG','UNCERTAIN'),'STATUS');d['attrs'][v]=(lab,tok);owners={pids[tuple(m)] for m in ref['owner_mentions']} if st==PERSON else set();need(st!=PERSON or len(owners)==1,'OWNER');d['owner'][v]=next(iter(owners)) if owners else None
        rec.sort(key=lambda e:(e['start'],e['end'],e['label']));ss=[{k:e[k] for k in ('label','start','end')} for e in rec];d['spans'][did]=ss
        if not pids:continue # retained attributes, no owner candidate by definition
        subjects,_,_,_,strict,wide=refine(text,rec,own);sn=nodes_for(did,subjects,strict,rec);wn=nodes_for(did,subjects,wide,rec);names=[s['checks'][0] for s in subjects];need(len(names)==len(pids)==len(sn)==len(wn),'SINGLETONS');ms=[(did,n['start'],n['end']) for n in names];need(set(ms)=={(did,*s) for s in pids},'MENTIONS');meta=[];rrns=defaultdict(set)
        for i,(m,x,y) in enumerate(zip(ms,sn,wn)):
            need(x['mentions']==y['mentions']==(m,),'NODE_ORDER');base['nodes'][m]=dict(name=x['name'],role=x['role'],strict=x['attrs'],wide=y['attrs']);meta.append((m[1:],d['nodes'][m],x['role']));rrns[i].update(x['attrs'].get(E.RRN,set()))
        for i,e in enumerate(ss):
            if e['label']=='person':raw_features.append(((did,e['start'],e['end']),t4[0].mention_features(text,ss,i)))
        groups=K.groups(meta,rrns,'unique_alias',suffix);d['local'].update({min(ms[i] for i in g):{ms[i] for i in g} for g in groups});qrows=[]
        for e in rec:
            lab=e['label'];a,b=e['start'],e['end'];v=(did,lab,a,b)
            if lab=='person':continue
            si,wi=strict[lab,a,b][0],wide[lab,a,b][0];pairs=[]
            for i,p in enumerate(names):
                f,_=O.features(text,rec,p,e,subjects[i]['role'],si==i,wi==i);pairs.append(dict(p=list(ms[i][1:]),v=[a,b],f=f))
            # Inference payload carries dummy targets; actual gold stays in d and never enters feature extraction/scoring.
            qrows.append(dict(index=idx,label=lab,gold=[False]*len(ms),groups=groups,pairs=pairs));mapping[idx]=(v,ms,groups);idx+=1
        if qrows:docs.append(dict(text=text,rows=qrows))
    t4[0]._check_prefix_affs(raw_features)
    for m,f in raw_features:
        anchors=defaultdict(set)
        for lab,val in f['anchors']:anchors[lab].add(token(None,lab,val)[0])
        base['nodes'][m].update(role4=f['role'],aff=f['aff'],team4=dict(anchors))
    need(set(base['nodes'])==set(d['nodes'])==set(R.index_groups(d['local'])),'MENTION_COVERAGE');return d,base,docs,mapping,statuses

def score(a,payload,docs):
    import torch
    from transformers import AutoModel,AutoTokenizer
    from safetensors.torch import load_file
    import train_epr16f as T
    ck=a.checkpoint;need(C.sha(ck/'best.safetensors')==C.CK,'CHECKPOINT_HASH');cfg=json.loads((ck/'config.json').read_text());done=json.loads((ck/'complete.json').read_text());need(cfg['data_sha256']==C.SHA and cfg['mode']=='L3' and cfg['rank']==32 and cfg['head_precision']=='fp32' and cfg['max_length']==512 and done['base_frozen'] and cfg['revision']==T.REV==payload['base_revision'] and cfg['base']==T.BASE,'CHECKPOINT_CONFIG')
    torch.set_num_threads(a.threads);torch.set_float32_matmul_precision('highest');opts=dict(revision=T.REV,trust_remote_code=False,token=os.getenv('HF_TOKEN') or None,local_files_only=not a.allow_download)
    tok=AutoTokenizer.from_pretrained(T.BASE,use_fast=True,**opts);sets={k:payload['sets'][k] for k in T.OLD_TRAIN};sets['a187']=docs;ds,rows,_,scaler=T.prepare(sets,tok,512);saved=cfg['feature_schema'];need(saved['feature_names']==scaler['feature_names'] and saved['multiplier']==scaler['multiplier'] and all(np.allclose(saved[k],scaler[k],rtol=0,atol=1e-10) for k in ('mean','scale')),'SCALER_PARITY');del sets
    model,info=AutoModel.from_pretrained(T.BASE,output_loading_info=True,attn_implementation='sdpa',**opts);need(not info.get('missing_keys') and not info.get('mismatched_keys'),'BASE_WEIGHTS');model.requires_grad_(False);need(T.inject(model,cfg['mode'],cfg['rank'])==done['adapter_targets'],'LORA_TARGETS');head=T.Head(5*model.config.hidden_size+len(saved['feature_names']));T.restore(model,head,load_file(str(ck/'best.safetensors')));model.float().eval().requires_grad_(False);head.float().eval().requires_grad_(False);probs=[[None]*len(q['pairs']) for q in rows['a187']];batches=T.batches(ds['a187'],a.batch,a.batch*512)
    with torch.inference_mode():
        for i,ix in enumerate(batches,1):
            b=T.collate(ds['a187'],ix,tok.pad_token_id,'cpu');z=head(T.features(model(input_ids=b[0],attention_mask=b[1]).last_hidden_state,b)).float().sigmoid().tolist()
            for (r,j),v in zip(b[-1],z):need(probs[r][j] is None,'DUP_SCORE');probs[r][j]=v
            emit('RE_PROGRESS',batch=i,total_batches=len(batches))
    need(all(all(v is not None and np.isfinite(v) and 0<=v<=1 for v in z) for z in probs),'SCORE_COVERAGE');return probs

def fill(d,mapping,probs):
    ranked={}
    for i,(v,ms,groups) in mapping.items():
        p=probs[i];z=np.array([max(p[j] for j in g) for g in groups]);j,s,gap=A.candidate({},z);d['queries'][i]=dict(v=v,selected=tuple(ms[k] for k in groups[j]) if j>=0 else (),score=s,gap=gap);ranked[v]=sorted([(tuple(sorted(ms[k] for k in g)),float(z[k])) for k,g in enumerate(groups)],key=lambda x:(-x[1],x[0]))
    return ranked

def report_scope(d,base,ranked,statuses,fit,suffix,t4):
    n,ps,fs=C.design(d,base,suffix,'confidence');sc=C.scores_for(fit,(n,ps,fs)) if ps else {};_,_,flags=D.repair(d,ranked,suffix);flags['union'].update(set(d['attrs'])-set(ranked));ev=F.Fusion(d,suffix,flags['union'],n,sc=sc,t=.3);own=P.local_links(d,base,ev)['screened'];obs={m:vs-ev.amb for m,vs in I.evidence(d,own).items()};f=H.features(d);h03=E.cluster(n,sc,.3,True);h05=E.cluster(n,sc,.5,True)
    policies={'exact_name':R.name_groups(d),'GB_03':h03,'GB_05':h05};diag={}
    # Same ownership for all partitions to isolate identity quality.
    res,_=t4[0].resolve([d['inputs'][k] for k in sorted(d['inputs'])],{k:copy.deepcopy(d['spans'][k]) for k in sorted(d['spans'])});tg=defaultdict(set)
    for did,ss in res.items():
        for e in ss:
            if e['label']=='person':m=(did,e['start'],e['end']);name=e.get('normalized') or t4[1].normalize('person',d['inputs'][did]['text'][m[1]:m[2]]);tg[name,e.get('person_key') or None].add(m)
    need(set(R.index_groups(tg))==set(d['nodes']),'TEAM4_COVERAGE');policies['team4_identity_replay']=dict(tg)
    for t,h in ((.3,h03),(.5,h05)):
        for mode in ('profile_weak','profile_strict'):
            key=mode+('_03' if t==.3 else '_05');policies[key],diag[key]=H.profile_split(d,n,sc,h,f,obs,t,mode.split('_')[1])
    policies['rank_guard_05'],diag['rank_guard_05']=H.signed_graph(n,sc,h05,f,obs,.5,'rank_guard',24,.75)
    out={}
    for name,g in policies.items():
        r=G.report(d,g,own,h03);r['diagnostics']=diag.get(name,{});r['homonym']=R.registry_metrics(d,g,own)['homonym_cross_doc'];out[name]=r;emit('POLICY',policy=name,identity=r['identity'],dictionary=r['dictionary_hypothesis_only'],mixed=r['clusters']['mixed_clusters'],transfer=r['unrestricted_transfer_diagnostic_only'])
    def ownership(links):
        r=R.own_score(d,links);r['assigned_nonperson']=sum(statuses[v]=='EVENT_OR_ORG' for v in links);r['assigned_uncertain']=sum(statuses[v]=='UNCERTAIN' for v in links);r['pending_docs']=len({v[0] for v in set(d['attrs'])-set(links)});return r
    return dict(documents=len(d['inputs']),mentions=len(d['truth']),persons=len(set(d['truth'].values())),attributes=len(d['attrs']),reference_status=dict(Counter(statuses.values())),ownership={k:ownership(v) for k,v in [('best_f1',R.proposals(d,'best_f1')),('p95',R.proposals(d,'p95')),('screened',own)]},feature_audit=H.audit_features(d,n,sc,h03,f,obs),policies=out)

def main(a):
    H.self_test()
    if a.self_test:return
    start=time.perf_counter();need(C.sha(a.data)==C.SHA,'TRAIN_DATA_HASH');p=json.loads(a.data.read_text());man,_,models=A.load(a.scores);model=models[R.MODEL];need(man['data_sha256']==C.SHA and model['checkpoint_sha256']==C.CK and p['source_revision']==E.REV,'PINNED_INPUT');sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    from tools.benchmark_step1 import load_data
    rows=inputs(a,load_data);own=team_source(False);t4=E.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/E.REV,False);secret=secrets.token_bytes(32)
    def token(_,lab,val):return make_hmac_token(secret,lab,val)
    a.eval_only=True;prob=C.score_all(a,p,model);old=E.prepare('synth2',a.root,own,token,refine,nodes_for,t4,suffix,True);orig=E.read(a.root/'synth2/synth2_labeled.jsonl',E.HASHES['synth2'][0]);tr,va,_=C.SCOPES;td,tb=C.join_scope(p['sets'][tr],orig,old,prob[tr],token,model);vd,vb=C.join_scope(p['sets'][va],orig,old,prob[va],token,model);need(not(set(td['inputs'])&set(vd['inputs'])) and not(set(td['truth'].values())&set(vd['truth'].values())),'SPLIT_LEAK');des=C.design(td,tb,suffix,'confidence');y=[int(td['truth'][x]==td['truth'][z]) for x,z in des[1]];fit=C.fit_model(des[2],y,'GB');need((len(y),sum(y),len(fit[0].feature_names_))==(4496,3141,115),'GB_TRAIN_PARITY');vs=C.design(vd,vb,suffix,'confidence');vsc=C.scores_for(fit,vs);m=E.pair_score(vd['truth'],E.pairs_for(E.cluster(vs[0],vsc,.3,True)))['cross_doc'];need((m['tp'],m['fp'],m['fn'])==(107,1,8),'GB_VALIDATION_DRIFT');emit('GB_REPRODUCED',validation=m)
    d,b,docs,mapping,statuses=build(rows,own,t4,token,refine,nodes_for,suffix,model);emit('A187_INPUT',documents=len(rows),mentions=len(d['nodes']),attributes=len(d['attrs']),relation_rows=len(mapping));probs=score(a,p,docs);ranked=fill(d,mapping,probs);result={'development_only':True,'gold_spans':True,'a187_training':False,'gb_refit_synth2_only':True,'ownership_reference_provisional':True,'gold_span_all187':report_scope(d,b,ranked,statuses,fit,suffix,t4),'actual_ner_evaluated':False,'db_writes':False,'holdout2_accessed':False,'external_model_calls':False,'production_authorized':False,'source_hashes':{k:C.sha(getattr(a,k)) for k in ('documents','persons','reference')}}
    result['seconds']=time.perf_counter()-start;C.save(a.out,result);emit('COMPLETE',output=str(a.out),seconds=result['seconds'])

if __name__=='__main__':
    os.umask(0o077);p=argparse.ArgumentParser(description=__doc__)
    for k in ('data','scores','checkpoint','cache','documents','persons','reference','out'):p.add_argument('--'+k,type=Path)
    p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--threads',type=int,default=4);p.add_argument('--batch',type=int,default=8);p.add_argument('--allow-download',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();need(a.self_test or all(getattr(a,k) for k in ('data','scores','checkpoint','cache','documents','persons','reference','out')),'REQUIRED_ARGS')
    with threadpool_limits(limits=a.threads):main(a)
