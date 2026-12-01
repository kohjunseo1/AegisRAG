"""Read-only A187 ranking ablation using existing frozen DB vectors; no writes."""
import argparse, json, os, re, gc
from pathlib import Path
from collections import Counter
import numpy as np
from .v7_db_retrieval import (self_test, Corpus, Dense, LocalCE, Lexical, kiwi_terms, ranked, fusion, condition_ranks, cov, mark, marked_view, rerank_modes, require, emit, from_detector, project, canonicalize, metrics, BGE_REV)
from .v7_retrieval_evidence import Evidence, reorder, consensus, self_test as evidence_test
from .v7_adaptive_relevance import features, evaluate as adaptive_evaluate, self_test as adaptive_test

def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path);p.add_argument('--batch',type=int,default=4);p.add_argument('--threads',type=int,default=4);p.add_argument('--model-dir',type=Path);p.add_argument('--self-test',action='store_true');a=p.parse_args();self_test();evidence_test();adaptive_test()
    if a.self_test:return
    require(a.out and not a.out.exists(),'OUTPUT_REQUIRED_OR_EXISTS');require(a.batch>0 and a.threads>0,'BAD_ARGS');os.umask(0o077)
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
        cur.execute('SET TRANSACTION READ ONLY');guard(cur);rows=read(cur);allowed={r[1] for r in rows};require(len(allowed)==184 and len(rows)==184,'A187_READY_SCOPE');ts=sorted({t for r in rows for t in r[4] if not t.startswith('region_v1_')});cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,));mapping={t:(l,n) for t,l,n in cur.fetchall()};require(set(mapping)==set(ts),'MAPPING_SCOPE');cur.execute('SELECT doc_id,candidate_group_id,name_token FROM vault.person_mention WHERE doc_id=ANY(%s) AND candidate_group_id IS NOT NULL',(sorted(allowed),));groups=cur.fetchall()
        cur.execute("SELECT note FROM auth.data_version WHERE version='v1'");require(cur.fetchone()[0]=='V7 BGE-M3 indexed; runtime disabled pending integration','BGE_INDEX_GUARD')
        cur.execute("SELECT c.doc_id,c.embedding::text FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id");vectors={d:json.loads(v) for d,v in cur.fetchall()};require(set(vectors)==allowed,'VECTOR_SCOPE')
        cur.execute('SELECT doc_id,mention_token,candidate_group_id,name_token,evidence FROM vault.person_mention WHERE doc_id=ANY(%s)',(sorted(allowed),));ev=Evidence(cur.fetchall(),mapping,allowed)
    emit('V7_OWNERSHIP_STORAGE_AUDIT',**ev.stats)
    require(ev.stats['mentions']==551 and ev.stats['ownership_occurrences']==274 and ev.stats['single_mention']==172 and ev.stats['multiple_mentions']==102 and ev.stats['no_owner_rows']==66,'EVIDENCE_PARITY')
    corpus=Corpus(rows,mapping,groups,key,allowed);dids=sorted(corpus.plain);emit('V7_DB_CORPUS_READY',docs=len(dids),tokens=len(mapping),regions=len(corpus.regions),groups=len(corpus.groups),scope='offline_all_READY_not_live_ACL')
    root=Path.home()/'AegisRAG/step2_privacy_rag/local_eval';qp=root/'holdout_retrieval_queries.jsonl';gp=root/'holdout_retrieval_queries_gold.jsonl';qs=[]
    for line in qp.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():continue
        r=json.loads(line);v=[r[k] for k in ('query','question','text') if isinstance(r.get(k),str)];require(v and len(set(v))==1,'QUERY_FORMAT');qs.append((r['qid'],v[0]))
    require(len(qs)==len({q for q,_ in qs})==88,'QUERY_COUNT')
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',PII_SPANS_CACHE='',PII_SPANS_FALLBACK='0',PII_SPANS_FILTER='0',PII_NUM_THREADS=str(a.threads))
    manifest=read_manifest(Path.cwd()/'models/v7_model_release.json');require(manifest['revision']=='8ff10e86137c4abb2f402a0fd91264b7c02f6404','V7_REVISION')
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:
        from huggingface_hub import snapshot_download
        folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(m['repo_id'],revision=m['revision'],allow_patterns=sorted(m['sha256']),local_files_only=True,token=False))
    detector=ContextValidatedOnepass(folder);prepared={};states=Counter()
    class Capture:
        def detect(self,text):self.typed,self.meta=detector.detect(text);return self.typed,self.meta
    for i,(qid,text) in enumerate(qs,1):
        cap=Capture();dec=from_detector(text,cap,key=key,lookup=corpus.index.__contains__,region_lookup=corpus.regions.__contains__);states[dec.status]+=1
        if dec.output is not None and dec.status in ('SEARCH_READY','RECOVERED_LOCAL'):
            require(dec.external_transfer_approved is False,'QUERY_EGRESS');m=dec.output.safe_token_manifest;names=list(dict.fromkeys(canonicalize('person',text[e['start']:e['end']]) for e in m if e['label']=='person'))
            proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=corpus.regions.__contains__);regions=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)));mask=cap.meta['mask_intervals'];record={'mask_intervals':mask,'entities':cap.typed};qplain=' '.join(''.join(' ' if any(e['start']<=j<e['end'] for e in mask) else ch for j,ch in enumerate(text)).split());prepared[qid]=(qplain,marked_view(text,record,names),m,names,regions)
        if i==1 or i%10==0 or i==88:emit('V7_QUERY_PROGRESS',done=i,total=88,states=dict(states))
    del detector,cap;gc.collect();require(prepared,'NO_PREPARED_QUERIES')
    from kiwipiepy import Kiwi
    kiwi=Kiwi(num_workers=1);lex=Lexical({d:kiwi_terms(kiwi,corpus.plain[d]) for d in dids});dense=Dense(a.batch,a.threads);dv=np.asarray([vectors[d] for d in dids],dtype=np.float32);require(dv.shape==(len(dids),1024) and np.isfinite(dv).all(),'VECTOR_SHAPE');qids=sorted(prepared);qv=dense.encode([prepared[q][0] for q in qids],'query');scores=qv@dv.T;del dense,qv;gc.collect();ce=LocalCE(a.batch,a.threads)
    modes=('RR0_DB','RR2_DB','RR4_DB','RR2_GROUP_APPEND','RR2_DIRECT','RR4_DIRECT','RR2_ANCHORED_GROUP','RR4_ANCHORED_GROUP','RR24_CONSENSUS','RR24_DIRECT','RR2_FULL_CE','RR4_FULL_CE');ranks={m:{q:[] for q,_ in qs} for m in modes};exp=Counter();feature_rows={};full_ce_pairs=0
    for i,q in enumerate(qids):
        qp_,qm,manifest,names,regs=prepared[q];ds=dict(zip(dids,map(float,scores[i])));kl=lex.score(kiwi_terms(kiwi,qp_));dr=ranked(dids,ds,{});kr=ranked([d for d,v in kl.items() if v>0],kl,{});req,ns,exact,rs,route=corpus.conditions(manifest,names,regs);base,_=condition_ranks(fusion([(dr,2),(kr,1)],20),ns,req,rs,exact);cond=lambda d:(cov(d,req),cov(d,rs),cov(d,ns));marked={d:mark(corpus.text[d],mapping,names) for d in base[:8]};rr=rerank_modes(base,ce,qp_,qm,corpus.plain,marked,cond,route,8,bool(qp_));ranks['RR0_DB'][q]=base;ranks['RR2_DB'][q]=rr['RR2_condition'];ranks['RR4_DB'][q]=rr['RR4_fused']
        # Candidate expansion only, seeded by explicit identifier+name match
        # or exact name candidates; not evidence of ownership or disclosure.
        seeds=set().union(*exact) if exact else set()
        if req:seeds={d for d in seeds if any(d in s for s in req)}
        added=set().union(*(corpus.groups[g] for d in seeds for name in names for g in corpus.namegroups[(d,name)]))-set(base) if seeds else set();expanded=base+sorted(added,key=lambda d:(-ds[d],d));exp['extra_candidates']+=len(added);exp['queries_with_expansion']+=bool(added)
        # Preserve direct conditions. Added candidates compete only in the
        # same condition tier by dense score; original ranks remain tie-breaker.
        # Conservative append control: evaluates candidate coverage, not top5 boost.
        ranks['RR2_GROUP_APPEND'][q]=rr['RR2_condition']+expanded[len(base):]
        direct,group,anchored=ev.features(names,manifest,base);exp['queries_with_direct_evidence']+=any(direct.values());exp['queries_with_unique_anchored_group']+=anchored
        r2,r4=rr['RR2_condition'],rr['RR4_fused'];co=consensus(r2,r4,cond) if route in ('name','mixed','semantic') and qp_ else r2
        for name,r in [('RR2',r2),('RR4',r4)]:
            ranks[name+'_DIRECT'][q]=reorder(r,cond,direct) if any(direct.values()) else r
            ranks[name+'_ANCHORED_GROUP'][q]=reorder(r,cond,direct,group) if any(direct.values()) or group else r
        ranks['RR24_CONSENSUS'][q]=co;ranks['RR24_DIRECT'][q]=reorder(co,cond,direct) if any(direct.values()) else co
        # Score the complete existing candidate universe, not just top 8.
        # Reuse plain/marked definitions and model revision; no gold before scoring.
        ps={};ms={};before=ce.pairs
        if qp_ and base:
            ps=dict(zip(base,ce.score([(qp_,corpus.plain[d]) for d in base])))
            ms=dict(zip(base,ce.score([(qm,mark(corpus.text[d],mapping,names)) for d in base]))) if names else ps
        full_ce_pairs+=ce.pairs-before
        feature_rows[q]=features(base,ds,kl,req,ns,exact,rs,route,direct,group,ps,ms,bool(qp_))
        if route in ('name','mixed','semantic') and ps:
            from .v7_ranking import equal_rank_rrf
            pos={d:i for i,d in enumerate(base)}
            fused=equal_rank_rrf(base,[(ps,1,False),({d:-pos[d] for d in base},1,False)]+([(ms,1,False)] if names else []))
            ranks['RR2_FULL_CE'][q]=sorted(base,key=lambda d:(tuple(-x for x in cond(d)),-ps[d],pos[d]))
            ranks['RR4_FULL_CE'][q]=sorted(base,key=lambda d:(tuple(-x for x in cond(d)),-fused[d],pos[d]))
        else:
            ranks['RR2_FULL_CE'][q]=r2;ranks['RR4_FULL_CE'][q]=r4
        emit('V7_ADAPTIVE_PROGRESS',done=i+1,total=len(qids),ce_pairs=ce.pairs,candidate_count=len(base))
    # Gold enters only after all ranks are fixed.
    gold={};confusable={}
    for line in gp.read_text(encoding='utf-8-sig').splitlines():
        if line.strip():
            r=json.loads(line);require(r['qid'] not in gold,'DUP_GOLD');gold[r['qid']]=set(r['relevant_doc_ids']);confusable[r['qid']]=set(r.get('confusable_doc_ids',[]))
    result=dict(development_only=True,scope='all_READY_offline_no_live_ACL',query_status=dict(states),metrics=metrics(ranks,gold,confusable),candidate_expansion=dict(exp),candidate_memberships={m:sum(len(set(ranks[m][q])&rel) for q,rel in gold.items()) for m in modes},bge_revision=BGE_REV,ce_pairs=ce.pairs,db_writes=False,runtime_enabled=False,external_model_calls=False,holdout2_accessed=False,embedding_representation='strict_rendered_tokens_removed',marked_representation='DB_placeholder_projection_not_exact_original_union')
    result['ownership_storage_audit']=dict(ev.stats)
    result['stored_bge_vectors_used']=True
    result['per_query_changes']={m:{'top1_changed':sum(ranks[m][q][:1]!=ranks['RR2_DB'][q][:1] for q in gold),'top5_membership_changed':sum(set(ranks[m][q][:5])!=set(ranks['RR2_DB'][q][:5]) for q in gold)} for m in modes}
    result['baseline_hit_parity']=result['metrics']['RR2_DB']['hit_counts']==[81,87,87] and result['metrics']['RR4_DB']['hit_counts']==[83,86,87]
    result['top5_capacity']={'full':sum(min(5,len(rel)) for rel in gold.values()),'ready':sum(min(5,len(rel&allowed)) for rel in gold.values()),'candidate':sum(min(5,len(rel&set(ranks['RR2_DB'][q]))) for q,rel in gold.items())}
    require(set(gold)=={q for q,_ in qs},'GOLD_SCOPE')
    fixed,variable=adaptive_evaluate(feature_rows,gold,confusable,ranks)
    result['fixed_k_metrics']=metrics(fixed,gold,confusable)
    result['variable_k_metrics']=variable
    result['full_ce_pairs']=full_ce_pairs
    result['calibration_protocol']='5-fold query-level crossfit on A187 development queries; thresholds selected from these results are development-only; no deployment model exported'
    result['clarification_proxy_only']=True
    result['gold_membership_capacity']=dict(full=sum(map(len,gold.values())),ready=sum(len(r&allowed) for r in gold.values()),candidate=sum(len(r&set(ranks['RR2_DB'][q])) for q,r in gold.items()))
    with a.out.open('x') as f:json.dump(result,f,indent=2)
    emit('V7_ADAPTIVE_COMPLETE',fixed_k=result['fixed_k_metrics'],ownership_storage_audit=result['ownership_storage_audit'],candidate_expansion=result['candidate_expansion'],db_writes=False)
if __name__=='__main__':
    try:main()
    except Exception as e:
        # No raw text, vault values or DB query parameters in logs.
        print('V7_ADAPTIVE_FAILED',type(e).__name__,str(e) if type(e) is RuntimeError and re.fullmatch('[A-Z0-9_]+',str(e)) else getattr(e,'sqlstate',None),flush=True);raise SystemExit(1) from None
