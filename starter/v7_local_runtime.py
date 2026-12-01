"""Read-only A187 retrieval rehearsal. NOT a live ACL/egress/identity gate.
Reuses the frozen fit's feature definition. No database writes or external model calls.
"""
import argparse, gc, json, os, re, time
from pathlib import Path
from collections import Counter
import numpy as np
from .v7_db_retrieval import (self_test as retrieval_test, Corpus, Dense, LocalCE, Lexical, kiwi_terms, ranked, fusion, condition_ranks, cov, mark, marked_view, require, emit, from_detector, project, canonicalize, metrics, BGE_REV)
from .v7_ranking import RR_REV, equal_rank_rrf
from .v7_retrieval_evidence import Evidence, self_test as evidence_test
from .v7_adaptive_relevance import features, variable_metrics
from .v7_relevance_runtime import load, predict, select, self_test as runtime_test


def rank_prepared(prepared, corpus, dids, mapping, ds, lex, kiwi, ce, lr, *, eligible_docs=None):
    qp_,qm,manifest,names,regs=prepared
    kl=lex.score(kiwi_terms(kiwi,qp_))
    dr=ranked(dids,ds,{})
    kr=ranked([d for d,v in kl.items() if v>0],kl,{})
    req,ns,exact,rs,route=corpus.conditions(manifest,names,regs)
    base,_=condition_ranks(fusion([(dr,2),(kr,1)],20),ns,req,rs,exact)
    if eligible_docs is not None:
        require(set(eligible_docs)<=set(dids),"FAST_RANK_SCOPE")
        base=[d for d in base if d in eligible_docs]
    ps={};ms={}
    if qp_ and base:
        ps=dict(zip(base,ce.score([(qp_,corpus.plain[d]) for d in base])))
        ms=dict(zip(base,ce.score([(qm,mark(corpus.text[d],mapping,names)) for d in base]))) if names else ps
    rows=features(base,ds,kl,req,ns,exact,rs,route,{}, {},ps,ms,bool(qp_))
    lr_rank=select(lr,rows)
    rr4=list(base)
    if route in ('name','mixed','semantic') and ps:
        pos={d:i for i,d in enumerate(base)}
        fused=equal_rank_rrf(base,[(ps,1,False),({d:-pos[d] for d in base},1,False)]+([(ms,1,False)] if names else []))
        rr4=sorted(base,key=lambda d:(-cov(d,req),-cov(d,rs),-cov(d,ns),-fused[d],pos[d]))
    return base,rr4,lr_rank


def self_test():
    from types import SimpleNamespace
    retrieval_test();evidence_test();runtime_test()
    class Kiwi:
        def tokenize(self,text):return [SimpleNamespace(form=w,tag='NNG') for w in text.split()]
    class CE:
        def __init__(self):self.pairs=0
        def score(self,pairs):self.pairs+=len(pairs);return [float('업무' in d) for q,d in pairs]
    from .s2_pseudonymizer import make_hmac_token
    key=b'x'*32;token,name=make_hmac_token(key,'person','가상민');mapping={token:('person',name)}
    c=Corpus([('A#0','A',0,token+' 업무',[token]),('B#0','B',0,'기타',[])],mapping,[],key,{'A','B'})
    kiwi=Kiwi();lex=Lexical({d:kiwi_terms(kiwi,t) for d,t in c.plain.items()})
    from .v7_relevance_runtime import SCHEMA,FEATURE_COUNT,THRESHOLD,CAP
    lr=dict(schema=SCHEMA,feature_count=FEATURE_COUNT,threshold=THRESHOLD,cap=CAP,external_transfer_approved=False,mean=[0.]*FEATURE_COUNT,scale=[1.]*FEATURE_COUNT,coef=[0.]*FEATURE_COUNT,intercept=0.)
    ce=CE();base,rr4,selected=rank_prepared(('업무','검색인물1 업무',[],[name],()),c,['A','B'],mapping,{'A':1.,'B':0.},lex,kiwi,ce,lr)
    assert base[0]==rr4[0]=='A' and set(selected)==set(base) and ce.pairs==2*len(base)
    ce=CE();base,rr4,selected=rank_prepared(('','검색인물1',[],[name],()),c,['A','B'],mapping,{'A':1.,'B':0.},lex,kiwi,ce,lr)
    assert ce.pairs==0 and rr4==base
    print('V7_LOCAL_RUNTIME_SELF_TEST_PASS',flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--self-test',action='store_true')
    p.add_argument('--identity-shadow',action='store_true',help='Compare provisional identity-filtered ranks; no answer authorization')
    p.add_argument('--evidence-gate',action='store_true',help='Prepare document-local context, not authorized for egress')
    p.add_argument('--replay-out',type=Path,help='Optional private local evidence replay; never print content')
    p.add_argument('--query-offset',type=int,default=0)
    p.add_argument('--queries',type=Path)
    p.add_argument('--gold',type=Path,help='Optional development regression only, read after retrieval')
    p.add_argument('--limit',type=int,default=0)
    p.add_argument('--lr',type=Path,default=Path.home()/'aegis_private_audit/e2e_runtime/relevance_lr_v1.json')
    p.add_argument('--batch',type=int,default=4);p.add_argument('--threads',type=int,default=4)
    p.add_argument('--model-dir',type=Path)
    a=p.parse_args();self_test()
    if a.evidence_gate:
        from .v7_evidence_gate import prepare_packet,save_replay,self_test as gate_self_test
        gate_self_test()
    if a.self_test:return
    require(a.queries is not None and a.batch>0 and a.threads>0 and a.limit>=0 and a.query_offset>=0 and (a.replay_out is None or a.evidence_gate),'BAD_ARGS')
    if a.replay_out:require(a.replay_out.resolve().is_relative_to((Path.home()/'aegis_private_audit').resolve()) and not a.replay_out.exists(),'REPLAY_PATH_OR_EXISTS')
    os.umask(0o077)
    lr=load(a.lr)
    require(lr.get('bge_revision')==BGE_REV and lr.get('ce_revision')==RR_REV and lr.get('ce_scope')=='full_existing_candidate_pool' and lr.get('training_scope')=='A187_development_all_queries','LR_ARTIFACT_DRIFT')
    from dotenv import dotenv_values
    from . import config
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    import psycopg
    env=dotenv_values(Path.cwd()/'.env');require(Path.cwd().name=='privacy-rag-e2e' and config.DB_HOST==env.get('DB_HOST')=='127.0.0.1' and config.DB_PORT==5545 and env.get('DB_PORT')=='5545' and config.DB_NAME==env.get('POSTGRES_DB')=='aegisrag_v7_e2e' and config.DATA_VERSION=='v1' and config.EMBED_DIM==1024,'DB_TARGET_GUARD');key=bytes.fromhex(config.HMAC_KEY);require(len(key)==32 and config.HMAC_KEY==env.get('HMAC_KEY'),'KEY_GUARD')
    def connect():return psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5)
    def guard(cur):
        cur.execute('SELECT version_num FROM public.alembic_version');require(cur.fetchall()==[('0008',)],'MIGRATION_GUARD');cur.execute("SELECT status FROM auth.data_version WHERE version='v1'");require(cur.fetchall()==[('BUILDING',)],'NOT_BUILDING')
    def read(cur):
        cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id,c.chunk_idx");return cur.fetchall()
    with connect() as conn,conn.cursor() as cur:
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY');guard(cur);rows=read(cur);allowed={r[1] for r in rows};require(len(allowed)==184 and len(rows)==184,'A187_READY_SCOPE');ts=sorted({t for r in rows for t in r[4] if not t.startswith('region_v1_')});cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,));mapping={t:(l,n) for t,l,n in cur.fetchall()};require(set(mapping)==set(ts),'MAPPING_SCOPE');cur.execute('SELECT doc_id,candidate_group_id,name_token FROM vault.person_mention WHERE doc_id=ANY(%s) AND candidate_group_id IS NOT NULL',(sorted(allowed),));groups=cur.fetchall()
        cur.execute("SELECT note FROM auth.data_version WHERE version='v1'");require(cur.fetchone()[0]=='V7 BGE-M3 indexed; runtime disabled pending integration','BGE_INDEX_GUARD')
        cur.execute("SELECT c.doc_id,c.embedding::text FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id");vectors={d:json.loads(v) for d,v in cur.fetchall()};require(set(vectors)==allowed,'VECTOR_SCOPE')
        cur.execute('SELECT doc_id,mention_token,candidate_group_id,name_token,evidence FROM vault.person_mention WHERE doc_id=ANY(%s)',(sorted(allowed),));ev=Evidence(cur.fetchall(),mapping,allowed)
        if a.identity_shadow or a.evidence_gate:
            from .v7_reer_registry import META, POLICY, decide_candidate
            cur.execute("SELECT evidence->%s FROM vault.person_mention WHERE doc_id=ANY(%s) AND mention_token IS NOT NULL",(META,sorted(allowed)))
            provenance=[r[0] for r in cur.fetchall()]
            require(len(provenance)==len(ev.mentions) and all(isinstance(x,dict) and x.get('policy')==POLICY and x.get('status')=='PROVISIONAL' and x.get('restore_authorized') is False and x.get('external_transfer_approved') is False and x.get('artifact_sha256') for x in provenance) and len({x['artifact_sha256'] for x in provenance})==1,'REER_REGISTRY_REQUIRED')
        views={}
        if a.evidence_gate:
            cur.execute("SELECT doc_id,chunk_idx,mention_text FROM rag.chunks WHERE doc_id=ANY(%s) ORDER BY doc_id,chunk_idx",(sorted(allowed),))
            from collections import defaultdict
            view_parts=defaultdict(list)
            for d,idx,view in cur.fetchall():
                require(isinstance(view,str) and bool(view.strip()),'MENTION_VIEW_MISSING')
                view_parts[d].append(view)
            views={d:'\n'.join(v) for d,v in view_parts.items()}
            require(set(views)==allowed,'MENTION_VIEW_SCOPE')
        cur.execute('SELECT count(*) FROM vault.person');person_count=cur.fetchone()[0]
        cur.execute('SELECT status,count(*) FROM vault.person_mention GROUP BY status');mention_states=dict(cur.fetchall())
        cur.execute('SELECT count(*) FROM vault.person_mention WHERE pid IS NOT NULL');linked_mentions=cur.fetchone()[0]
        cur.execute('SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status');privacy_states=dict(cur.fetchall())
    emit('V7_OWNERSHIP_STORAGE_AUDIT',**ev.stats)
    require(ev.stats['mentions']==551 and ev.stats['ownership_occurrences']==274 and ev.stats['single_mention']==172 and ev.stats['multiple_mentions']==102 and ev.stats['no_owner_rows']==66,'EVIDENCE_PARITY')
    corpus=Corpus(rows,mapping,groups,key,allowed);dids=sorted(corpus.plain);emit('V7_DB_CORPUS_READY',docs=len(dids),tokens=len(mapping),regions=len(corpus.regions),groups=len(corpus.groups),scope='offline_all_READY_not_live_ACL')
    emit('V7_IDENTITY_DB_AUDIT',person_count=person_count,linked_mentions=linked_mentions,mention_states=mention_states,privacy_states=privacy_states)
    qs=[]
    for line in a.queries.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():continue
        r=json.loads(line);v=[r[k] for k in ('query','question','text') if isinstance(r.get(k),str)]
        require(v and len(set(v))==1 and isinstance(r['qid'],str),'QUERY_FORMAT');qs.append((r['qid'],v[0]))
    require(qs and len(qs)==len({q for q,_ in qs}),'QUERY_COUNT')
    qs=qs[a.query_offset:]
    if a.limit:qs=qs[:a.limit]
    require(bool(qs),'EMPTY_QUERY_SLICE')
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',PII_SPANS_CACHE='',PII_SPANS_FALLBACK='0',PII_SPANS_FILTER='0',PII_NUM_THREADS=str(a.threads))
    manifest=read_manifest(Path.cwd()/'models/v7_model_release.json');require(manifest['revision']=='8ff10e86137c4abb2f402a0fd91264b7c02f6404','V7_REVISION')
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:
        from huggingface_hub import snapshot_download
        folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(m['repo_id'],revision=m['revision'],allow_patterns=sorted(m['sha256']),local_files_only=True,token=False))
    detector=ContextValidatedOnepass(folder);prepared={};states=Counter();query_decisions={}
    class Capture:
        def detect(self,text):self.typed,self.meta=detector.detect(text);return self.typed,self.meta
    for i,(qid,text) in enumerate(qs,1):
        cap=Capture();dec=from_detector(text,cap,key=key,lookup=corpus.index.__contains__,region_lookup=corpus.regions.__contains__);states[dec.status]+=1;query_decisions[qid]=dec.status
        if dec.output is not None and dec.status in ('SEARCH_READY','RECOVERED_LOCAL'):
            require(dec.external_transfer_approved is False,'QUERY_EGRESS');m=dec.output.safe_token_manifest;names=list(dict.fromkeys(canonicalize('person',text[e['start']:e['end']]) for e in m if e['label']=='person'))
            proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=corpus.regions.__contains__);regions=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)));mask=cap.meta['mask_intervals'];record={'mask_intervals':mask,'entities':cap.typed};qplain=' '.join(''.join(' ' if any(e['start']<=j<e['end'] for e in mask) else ch for j,ch in enumerate(text)).split());prepared[qid]=(qplain,marked_view(text,record,names),m,names,regions)
        if i==1 or i%10==0 or i==len(qs):emit('V7_QUERY_PROGRESS',done=i,total=len(qs),states=dict(states))
    del detector,cap;gc.collect()
    if not prepared:
        emit('V7_RUNTIME_COMPLETE',queries=len(qs),query_status=dict(states),ranked=0,db_writes=False,external_model_calls=False,answer_authorized=False)
        if a.evidence_gate:
            replay=[dict(qid=q,query_status=query_decisions[q],ranked=[],packet=dict(status='QUERY_NOT_READY',question=None,documents=[],answer_authorized=False,restore_authorized=False,external_transfer_approved=False)) for q,_ in qs]
            if a.replay_out:save_replay(a.replay_out,replay)
            emit('V7_EVIDENCE_GATE_COMPLETE',queries=len(qs),states={'QUERY_NOT_READY':len(qs)},context_documents=0,answer_authorized=False,external_transfer_approved=False)
        return
    from kiwipiepy import Kiwi
    kiwi=Kiwi(num_workers=1);lex=Lexical({d:kiwi_terms(kiwi,corpus.plain[d]) for d in dids});dense=Dense(a.batch,a.threads);dv=np.asarray([vectors[d] for d in dids],dtype=np.float32);require(dv.shape==(len(dids),1024) and np.isfinite(dv).all(),'VECTOR_SHAPE');qids=sorted(prepared);qv=dense.encode([prepared[q][0] for q in qids],'query');scores=qv@dv.T;del dense,qv;gc.collect();ce=LocalCE(a.batch,a.threads)
    ranks={m:{q:[] for q,_ in qs} for m in ('BASE','RR4_FULL_CE','LR_SELECTED')}
    identity_states=Counter();shadow={q:[] for q,_ in qs}
    gate_states=Counter();gate_ranks={q:[] for q,_ in qs};replay={}
    if a.evidence_gate:
        for q,_ in qs:
            if q not in prepared:
                gate_states['QUERY_NOT_READY']+=1
                replay[q]=dict(qid=q,query_status=query_decisions[q],ranked=[],packet=dict(status='QUERY_NOT_READY',question=None,documents=[],answer_authorized=False,restore_authorized=False,external_transfer_approved=False))
    if a.identity_shadow:identity_states['QUERY_NOT_READY']=len(qs)-len(qids)
    started=time.perf_counter()
    for i,q in enumerate(qids):
        ds=dict(zip(dids,map(float,scores[i])))
        base,rr4,selected=rank_prepared(prepared[q],corpus,dids,mapping,ds,lex,kiwi,ce,lr)
        for m,r in zip(ranks,(base,rr4,selected)):ranks[m][q]=r
        if a.identity_shadow:
            status,shadow[q]=decide_candidate(ev,prepared[q],selected,allowed)
            identity_states[status]+=1
        if a.evidence_gate:
            packet=prepare_packet(prepared[q],selected,allowed,corpus,ev,views,mapping)
            gate_states[packet['status']]+=1;gate_ranks[q]=[d['doc_id'] for d in packet['documents']]
            replay[q]=dict(qid=q,query_status=query_decisions[q],ranked=selected,packet=packet)
        emit('V7_RUNTIME_PROGRESS',done=i+1,total=len(qids),candidates=len(base),selected=len(selected),ce_pairs=ce.pairs)
    emit('V7_RUNTIME_COMPLETE',queries=len(qs),query_status=dict(states),ranked=len(qids),mean_selected=sum(map(len,ranks['LR_SELECTED'].values()))/len(qs),empty_selected=sum(not v for v in ranks['LR_SELECTED'].values()),ce_pairs=ce.pairs,ranking_seconds=round(time.perf_counter()-started,2),db_writes=False,external_model_calls=False,answer_authorized=False)
    if a.identity_shadow:
        emit('V7_IDENTITY_SHADOW_COMPLETE',states=dict(identity_states),queries=len(qs),selected=sum(map(len,shadow.values())),answer_authorized=False,restore_authorized=False,db_writes=False)
    if a.evidence_gate:
        if a.replay_out:save_replay(a.replay_out,[replay[q] for q,_ in qs])
        emit('V7_EVIDENCE_GATE_COMPLETE',queries=len(qs),states=dict(gate_states),context_documents=sum(map(len,gate_ranks.values())),answer_authorized=False,external_transfer_approved=False,restore_authorized=False,replay_saved=bool(a.replay_out))
    if a.gold:
        gold={};confusable={};ids=set(ranks['BASE'])
        for line in a.gold.read_text(encoding='utf-8-sig').splitlines():
            if line.strip():
                r=json.loads(line);q=r['qid']
                if q not in ids:continue
                require(q not in gold,'DUP_GOLD');gold[q]=set(r['relevant_doc_ids']);confusable[q]=set(r.get('confusable_doc_ids',[]))
        require(set(gold)==ids,'GOLD_SCOPE')
        emit('V7_RUNTIME_DEV_REGRESSION',scope='development_only_in_sample_LR_not_crossfit',fixed=metrics(ranks,gold,confusable),adaptive=variable_metrics(ranks['LR_SELECTED'],gold,confusable))
        if a.evidence_gate:
            emit('V7_EVIDENCE_GATE_EVAL',scope='development_only_local_context_not_answer_accuracy',adaptive=variable_metrics(gate_ranks,gold,confusable),states=dict(gate_states),answer_authorized=False)
        if a.identity_shadow:
            emit('V7_IDENTITY_SHADOW_EVAL',scope='development_only_provisional_group_filter_not_answer_accuracy',fixed=metrics({'SHADOW':shadow},gold,confusable),adaptive=variable_metrics(shadow,gold,confusable),states=dict(identity_states),answer_authorized=False)

if __name__=='__main__':
    try:main()
    except Exception as e:
        print('V7_LOCAL_RUNTIME_FAILED',type(e).__name__,str(e) if type(e) is RuntimeError and re.fullmatch('[A-Z0-9_]+',str(e)) else getattr(e,'sqlstate',None),flush=True)
        raise SystemExit(1) from None
