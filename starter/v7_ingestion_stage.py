"""First, offline A187 DB staging adapter. No Gold, network, or identity confirmation.
Only a verified development snapshot may enter the isolated DB. No reset, no ACL
changes, no production activation. Do not use legacy ingestion/review on this DB.
"""
import argparse, hashlib, hmac, json, os, re, stat
from pathlib import Path
from collections import Counter, defaultdict

POLICY='v7_f2_holder_rankguard05_stage1'
READY='READY_FOR_LOCAL_PSEUDONYMIZATION'
LABEL_COL={'phone_number':'data1','person':'data2','email':'data3','address':'data4','resident_registration_number':'data5','account_number':'data6','card_number':'data7'}
COLS=[f'data{i}' for i in range(1,8)]
TOKEN=re.compile(r'<[A-Z_]+_[0-9a-f]{24}>')
MENTION=re.compile(r'<PERSON_[0-9a-f]{32}>')

def need(x,code):
    if not x: raise RuntimeError(code)

def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def source_hash(t): return hashlib.sha256(t.encode()).hexdigest()
def scope(key,domain,parts):
    return hmac.new(key,b'aegisrag:identity:v1\0'+domain.encode()+b'\0'+json.dumps(parts,ensure_ascii=False,separators=(',',':')).encode(),hashlib.sha256).hexdigest()[:32]

def paired_chunks(index,view,max_chars=600):
    """Pair index/mention chunks without splitting placeholders.

    Preserve the original line breaks. For overlong single lines insert
    retrieval-only boundaries, preferentially at whitespace; original source
    text and typed offsets are immutable. Both paired renderings are checked.
    """
    need(type(max_chars) is int and max_chars>0,"CHUNK_LIMIT")
    a,b=index.split('\n'),view.split('\n');need(len(a)==len(b),'VIEW_LINE_PARITY')
    pattern=re.compile(TOKEN.pattern+"|"+MENTION.pattern)
    out=[];x=[];y=[];n=m=0
    def flush():
        nonlocal x,y,n,m
        if x:out.append(('\n'.join(x),'\n'.join(y)))
        x=[];y=[];n=m=0
    def pieces(u,v):
        if max(len(u),len(v))<=max_chars:return [(u,v)]
        left=list(TOKEN.finditer(u));right=list(pattern.finditer(v))
        need(len(left)==len(right),"CHUNK_TOKEN_PAIR")
        units=[];i=j=0
        def plain_units(p,q):
            need(p==q,"CHUNK_PLAIN_PAIR")
            for w in re.findall(r'\s+|\S+',p):
                for k in range(0,len(w),max_chars):
                    units.append((w[k:k+max_chars],w[k:k+max_chars]))
        for p,q in zip(left,right):
            plain_units(u[i:p.start()],v[j:q.start()])
            units.append((p.group(),q.group()));i=p.end();j=q.end()
        plain_units(u[i:],v[j:])
        result=[];p=[];q=[];ln=rn=0
        for s,t in units:
            if p and max(ln+len(s),rn+len(t))>max_chars:
                result.append((''.join(p),''.join(q)));p=[];q=[];ln=rn=0
            p.append(s);q.append(t);ln+=len(s);rn+=len(t)
        if p:result.append((''.join(p),''.join(q)))
        need(''.join(s for s,_ in result)==u and ''.join(t for _,t in result)==v,"CHUNK_LINE_PARITY")
        return result or [("","")]
    for u,v in zip(a,b):
        parts=pieces(u,v)
        if len(parts)>1:
            flush()
            out.extend(parts)
            continue
        u,v=parts[0]
        if x and max(n+1+len(u),m+1+len(v))>max_chars:flush()
        n+=len(u)+(1 if x else 0);m+=len(v)+(1 if y else 0);x.append(u);y.append(v)
    flush()
    need(TOKEN.findall('\n'.join(s for s,_ in out))==TOKEN.findall(index)
        and pattern.findall('\n'.join(t for _,t in out))==pattern.findall(view),"CHUNK_TOKEN_PARITY")
    # An indivisible placeholder can exceed a tiny caller-provided test cap;
    # the production 600-character cap is larger than every placeholder.
    if max_chars>=64:
        need(all(max(len(s),len(t))<=max_chars for s,t in out),"CHUNK_SIZE")
    return out


def blank():return {c:[] for c in COLS}

def build(snap,raw,key,make_token):
    need(snap['schema']=='aegisrag_local_ingestion_v1' and snap['scope']=='A187_DEVELOPMENT_ONLY','SNAPSHOT_SCHEMA')
    need(snap['external_transfer_approved'] is False and snap['cross_doc_auto_transfer_enabled'] is False,'UNSAFE_SNAPSHOT')
    docs={};mapping={};mentions={};attrs={};records={};group_map={};rows=[];chunks=[];counts=Counter()
    for g in snap['candidate_groups']:
        gid=g['candidate_group_id'];ts=g['mention_tokens'];need(g['status']=='PROVISIONAL' and len(ts)==len(set(ts)) and ts and gid==scope(key,'candidate_group',sorted(ts)),'BAD_GROUP')
        for t in ts:
            need(t not in group_map,'DUP_GROUP');group_map[t]=gid
    for d in snap['documents']:
        did=d['doc_id'];need(did in raw and did not in docs and d['external_transfer_approved'] is False,'BAD_DOC')
        text=raw[did]['text'];rev=source_hash(text);docs[did]=(did,raw[did].get('doc_type'),'READY',rev,'local_render_validated')
        index,view=d['index_text'],d['mention_text'];last=0;vt=[];mt=[]
        for r in d['records']:
            a,b,l=r['start'],r['end'],r['label'];need(type(a) is int and type(b) is int and last<=a<b<=len(text) and l in LABEL_COL,'BAD_SPAN');last=b
            t,n=make_token(key,l,text[a:b]);need(t==r['value_token'] and TOKEN.fullmatch(t),'VALUE_TOKEN_DRIFT')
            m=mapping.setdefault(t,[l,n,set()]);need(m[:2]==[l,n],'TOKEN_COLLISION');m[2].add(text[a:b]);vt.append(t)
            v=r['view_token'];mt.append(v);rec=(did,l,a,b);records[rec]=t
            if l=='person':
                need(v=='<PERSON_'+scope(key,'mention',[did,rev,a,b])+'>' and v in group_map and group_map[v]==r['candidate_group_id'] and v not in mentions,'MENTION_DRIFT')
                row=dict(doc_id=did,owner_key='mention|'+v,role=None,name_token=t,**blank(),start_offset=a,end_offset=b,mention_token=v,candidate_group_id=group_map[v],evidence={'state':'PROVISIONAL','ownership':[]},source_hash=rev,reason='V7_IDENTITY_PROVISIONAL')
                row['data2']=[t];mentions[v]=row;counts['person_mentions']+=1
            else:
                need(v==t,'ATTRIBUTE_VIEW_DRIFT');attrs[rec]=t;counts['attributes']+=1
        # Ordered exact placeholder parity. Rebuild mention view by replacing only
        # the recorded person token occurrences, not a global name replacement.
        found=list(TOKEN.finditer(index));need([m.group() for m in found]==vt,'INDEX_TOKEN_PARITY')
        out=[];end=0
        for m,v in zip(found,mt):out.extend([index[end:m.start()],v]);end=m.end()
        out.append(index[end:]);need(''.join(out)==view,'VIEW_PARITY')
        for i,(ix,mx) in enumerate(paired_chunks(index,view)):
            chunks.append((f'{did}#{i}',did,i,raw[did].get('doc_type'),ix,sorted(set(TOKEN.findall(ix))),mx))
    need(set(mentions)==set(group_map),'GROUP_COVERAGE')
    for d in snap['excluded_documents']:
        did=d['doc_id'];need(did in raw and did not in docs and d['status'] in ('REVIEW_REQUIRED','BLOCKED'),'BAD_EXCLUDED')
        docs[did]=(did,raw[did].get('doc_type'),d['status'],source_hash(raw[did]['text']),d['reason'])
    need(set(docs)==set(raw),'DOCUMENT_COVERAGE')
    assigned=set();seen=set()
    for e in snap['ownership_evidence']:
        r=(e['doc_id'],e['label'],e['start'],e['end']);v=e['owner_mention_candidates'];need(r in attrs and r not in seen and attrs[r]==e['value_token'] and v and len(v)==len(set(v)) and e['status']=='PROVISIONAL' and e['restore_authorized'] is False,'BAD_EVIDENCE');seen.add(r)
        need(all(t in mentions and mentions[t]['doc_id']==r[0] for t in v),'CROSS_DOC_OWNER')
        for t in v:mentions[t]['evidence']['ownership'].append(e)
        if len(v)==1:
            # Candidate attributes shown in held review row; not confirmed PID.
            mentions[v[0]][LABEL_COL[r[1]]].append(attrs[r]);assigned.add(r)
    rows.extend(mentions.values())
    for (did,l,a,b),t in attrs.items():
        if (did,l,a,b) in assigned:continue
        row=dict(doc_id=did,owner_key=f'orphan|{l}|{a}|{b}',role=None,name_token=None,**blank(),start_offset=a,end_offset=b,mention_token=None,candidate_group_id=None,evidence={'state':'UNRESOLVED','candidate_owners':next((e['owner_mention_candidates'] for e in snap['ownership_evidence'] if (e['doc_id'],e['label'],e['start'],e['end'])==(did,l,a,b)),[])},source_hash=docs[did][3],reason='V7_ATTRIBUTE_UNRESOLVED');row[LABEL_COL[l]]=[t];rows.append(row)
    for r in rows:
        for c in COLS:r[c]=sorted(set(r[c]))
    counts.update(dict(documents=len(docs),ready=sum(x[2]=='READY' for x in docs.values()),review=sum(x[2]=='REVIEW_REQUIRED' for x in docs.values()),chunks=len(chunks),value_tokens=len(mapping),candidate_groups=len(snap['candidate_groups']),ownership_evidence=len(seen),unique_owner_attributes=len(assigned),unresolved_attribute_rows=len(attrs)-len(assigned),held_rows=len(rows)))
    return docs,chunks,mapping,rows,dict(counts)

def self_test():
    key=b'x'*32;raw={'A':{'text':'김가나\n김가나 010-1234-5678'},'B':{'text':'검토'}}
    from .s2_pseudonymizer import make_hmac_token
    txt=raw['A']['text'];rev=source_hash(txt);p=make_hmac_token(key,'person','김가나')[0];q=make_hmac_token(key,'phone_number','010-1234-5678')[0]
    ts=['<PERSON_'+scope(key,'mention',['A',rev,a,b])+'>' for a,b in [(0,3),(4,7)]];g=scope(key,'candidate_group',sorted(ts));recs=[dict(label='person',start=a,end=b,value_token=p,view_token=t,candidate_group_id=g) for (a,b),t in zip([(0,3),(4,7)],ts)];recs.append(dict(label='phone_number',start=8,end=21,value_token=q,view_token=q))
    s=dict(schema='aegisrag_local_ingestion_v1',scope='A187_DEVELOPMENT_ONLY',external_transfer_approved=False,cross_doc_auto_transfer_enabled=False,documents=[dict(doc_id='A',index_text=p+'\n'+p+' '+q,mention_text=ts[0]+'\n'+ts[1]+' '+q,records=recs,external_transfer_approved=False)],candidate_groups=[dict(candidate_group_id=g,mention_tokens=ts,status='PROVISIONAL')],excluded_documents=[dict(doc_id='B',status='REVIEW_REQUIRED',reason='detector_review')],ownership_evidence=[dict(doc_id='A',label='phone_number',start=8,end=21,value_token=q,owner_mention_candidates=[ts[1]],status='PROVISIONAL',restore_authorized=False)])
    d,c,m,r,n=build(s,raw,key,make_hmac_token);need(n['person_mentions']==2 and n['review']==1 and n['unique_owner_attributes']==1 and r[0]['data1']==[] and r[1]['data1']==[q],'SELF_TEST')
    need(len(paired_chunks(p+'\n'+p,ts[0]+'\n'+ts[1],10))==2,'CHUNK_SELF_TEST')
    long_index=("업무 검토 내역 "*85)+p+("후속 처리 "*85)+q
    long_view=long_index.replace(p,ts[0],1)
    parts=paired_chunks(long_index,long_view)
    need(len(parts)>1 and all(max(len(x),len(y))<=600 for x,y in parts)
         and ''.join(x for x,_ in parts)==long_index
         and ''.join(y for _,y in parts)==long_view,"LONG_LINE_CHUNK_TEST")
    need(TOKEN.findall(''.join(x for x,_ in parts))==[p,q],"LONG_LINE_TOKEN_TEST")
    plainlong="가"*1501
    need(''.join(x for x,_ in paired_chunks(plainlong,plainlong))==plainlong,"LONG_UNBROKEN_TEST")
    s['ownership_evidence'][0]['owner_mention_candidates']=['invalid']
    try:build(s,raw,key,make_hmac_token)
    except RuntimeError:pass
    else:raise AssertionError('invalid evidence accepted')
    print('V7_STAGE_SELF_TEST_PASS')

def main():
    p=argparse.ArgumentParser();p.add_argument('--snapshot',type=Path);p.add_argument('--report',type=Path);p.add_argument('--documents',type=Path);p.add_argument('--key-file',type=Path);p.add_argument('--out',type=Path);p.add_argument('--apply',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();os.umask(0o077);self_test()
    if a.self_test:return
    need(all([a.snapshot,a.report,a.documents,a.key_file,a.out]),'REQUIRED_ARGS');need(not a.out.exists(),'OUTPUT_EXISTS')
    from dotenv import dotenv_values
    from . import config
    from .s2_pseudonymizer import make_hmac_token
    from .embed import _local
    import psycopg
    from psycopg.types.json import Jsonb
    env=dotenv_values(Path.cwd()/'.env');need(Path.cwd().name=='privacy-rag-e2e' and env.get('DB_HOST')=='127.0.0.1' and env.get('DB_PORT')=='5545' and env.get('POSTGRES_DB')=='aegisrag_v7_e2e' and config.DB_HOST=='127.0.0.1' and config.DB_PORT==5545 and config.DB_NAME=='aegisrag_v7_e2e' and config.DATA_VERSION=='v1' and config.EMBED_DIM==1024 and config.EMBED_PROVIDER=='local','DB_TARGET_GUARD')
    need(not a.key_file.is_symlink() and stat.S_ISREG(a.key_file.stat().st_mode) and not a.key_file.stat().st_mode&0o077,'KEY_PERMISSIONS');key=a.key_file.read_bytes();need(len(key)==32 and key.hex()==env['HMAC_KEY']==config.HMAC_KEY,'KEY_MISMATCH')
    report=json.loads(a.report.read_text());snap=json.loads(a.snapshot.read_text());v=report['actual_ner_ready_replay']['local_ingestion'];need(v['snapshot_sha256']==digest(a.snapshot) and v['actual_mask_rendering_tested'] and v['cache_parity'] and v['counts']['uncovered_gold_chars']==0 and not v['external_transfer_approved'] and snap['source_sha256']==digest(a.documents)==report['source_hashes']['documents'],'SNAPSHOT_ATTESTATION')
    raw={}
    for line in a.documents.read_text(encoding='utf-8-sig').splitlines():
        if line.strip():
            r=json.loads(line);did=str(r['id']);need(did not in raw,'DUP_DOC');raw[did]={'text':r['text'],'doc_type':r.get('doc_type')}
    docs,chunks,mapping,mentions,counts=build(snap,raw,key,make_hmac_token);need((counts['documents'],counts['ready'],counts['review'],counts['person_mentions'],counts['attributes'],counts['candidate_groups'],counts['ownership_evidence'])==(187,184,3,551,340,153,274),'A187_COUNT_DRIFT')
    print('V7_STAGE_PLAN',json.dumps(counts),flush=True)
    if not a.apply:return
    # Explicit local-only hash embedding; never call team embed API.
    vecs=_local([c[4] for c in chunks]);need(all(len(v)==1024 and v.any() for v in vecs),'BAD_EMBEDDING')
    # Dedicated maintenance role; single transaction over rag and vault. Runtime
    # service accounts remain separated. Fresh DB only; rerun requires dry audit.
    with psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_advisory_xact_lock(738219461083)');cur.execute('SELECT version_num FROM public.alembic_version');need(cur.fetchall()==[('0008',)],'MIGRATION_REQUIRED')
        for t in ('rag.document_info','rag.chunks','vault.person','vault.person_mention','vault.token_map','auth.data_version'):
            cur.execute('SELECT count(*) FROM '+t);need(cur.fetchone()[0]==0,'DB_NOT_EMPTY')
        fp=hmac.new(env['HMAC_KEY'].encode(),b'pii-rag/data-version/key-fingerprint',hashlib.sha256).hexdigest()[:16]
        cur.execute("INSERT INTO auth.data_version(version,rag_schema,vault_schema,key_fingerprint,status,note) VALUES ('v1','rag','vault',%s,'BUILDING','V7 offline staging; runtime disabled pending integration')",(fp,))
        cur.executemany("INSERT INTO rag.document_info(document_id,document_type,metadata_status,privacy_status,source_hash,pipeline_version,privacy_reason) VALUES (%s,%s,'PENDING',%s,%s,%s,%s)",[(*d[:4],POLICY,d[4]) for d in docs.values()])
        cur.executemany('INSERT INTO rag.chunks(chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text,embedding) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)',[(*c,'['+','.join(map(str,v.tolist()))+']') for c,v in zip(chunks,vecs)])
        cur.executemany('INSERT INTO vault.token_map(token,label,normalized,originals) VALUES (%s,%s,%s,%s)',[(t,l,n,sorted(o)) for t,(l,n,o) in mapping.items()])
        cols=['doc_id','owner_key','role','name_token',*COLS,'source_hash','reason','start_offset','end_offset','mention_token','candidate_group_id','evidence']
        cur.executemany('INSERT INTO vault.person_mention('+','.join(cols)+",status,policy_version,sensitivity) VALUES ("+','.join(['%s']*len(cols))+",'held',%s,'strict')",[tuple(Jsonb(r[c]) if c=='evidence' else r[c] for c in cols)+(POLICY,) for r in mentions])
        for table,n in [('rag.document_info',len(docs)),('rag.chunks',len(chunks)),('vault.token_map',len(mapping)),('vault.person_mention',len(mentions)),('vault.person',0)]:
            cur.execute('SELECT count(*) FROM '+table);need(cur.fetchone()[0]==n,'DB_COUNT_MISMATCH')
        cur.execute("SELECT count(*) FROM rag.chunks c JOIN rag.document_info d ON c.doc_id=d.document_id WHERE d.privacy_status<>'READY'");need(cur.fetchone()[0]==0,'NON_READY_CHUNK')
        cur.execute('SELECT count(*) FROM vault.person_mention WHERE pid IS NOT NULL');need(cur.fetchone()[0]==0,'UNEXPECTED_PID')
        cur.execute('SELECT chunk_id,doc_id,chunk_idx,doc_type,masked_text,tokens,mention_text FROM rag.chunks')
        need({r[0]:tuple(r[1:]) for r in cur.fetchall()}=={c[0]:tuple(c[1:]) for c in chunks},'DB_CHUNK_READBACK')
        cur.execute('SELECT token,label,normalized,originals FROM vault.token_map')
        need({t:(l,n,set(o)) for t,l,n,o in cur.fetchall()}=={t:(l,n,o) for t,(l,n,o) in mapping.items()},'DB_MAPPING_READBACK')
        cur.execute('SELECT doc_id,owner_key,mention_token,candidate_group_id,evidence FROM vault.person_mention')
        need({(d,o):(m,g,e) for d,o,m,g,e in cur.fetchall()}=={(r['doc_id'],r['owner_key']):(r['mention_token'],r['candidate_group_id'],r['evidence']) for r in mentions},'DB_EVIDENCE_READBACK')
    result=dict(counts=counts,db_writes=True,db_readback_verified=True,external_model_calls=False,confirmed_pids=0,data_version_status='BUILDING',embedding='team_local_hash_smoke_only',runtime_enabled=False,holdout2_accessed=False,snapshot_sha256=v['snapshot_sha256'])
    fd=os.open(a.out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(result,f,indent=2)
    print('V7_STAGE_COMPLETE',flush=True)

if __name__=='__main__':
    try:main()
    except Exception as e:
        # DB exception details may include raw vault records; do not emit them.
        if type(e) is RuntimeError and re.fullmatch('[A-Z0-9_]+',str(e)):print('V7_STAGE_FAILED',str(e),flush=True)
        else:print('V7_STAGE_FAILED',type(e).__name__,getattr(e,'sqlstate',None),flush=True)
        raise SystemExit(1) from None
