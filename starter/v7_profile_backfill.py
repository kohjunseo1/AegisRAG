"""Populate missing local profile evidence from verified source offsets, without re-clustering."""
import argparse, hashlib, json, os
from pathlib import Path
from collections import Counter
from .v7_person_profile import profile

def need(ok,code):
    if not ok: raise RuntimeError(code)

def self_test():
    assert profile('김가나 과장님',0,3)['rank']==['과장']
    assert profile('고객명: 김가나',5,8)['role']==['customer']
    assert profile('김가나님, 다른 김나다 과장에게 문의',0,3)['rank']==[]
    print('V7_PROFILE_SELF_TEST_PASS',flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--documents',type=Path);p.add_argument('--apply',action='store_true');p.add_argument('--self-test',action='store_true');a=p.parse_args();self_test()
    if a.self_test:return
    from dotenv import dotenv_values
    import psycopg
    from psycopg.types.json import Jsonb
    from . import config
    from .s2_pseudonymizer import make_hmac_token
    from .v7_ingestion_stage import scope
    env=dotenv_values(Path.cwd()/'.env');need(Path.cwd().name=='privacy-rag-e2e' and config.DB_HOST==env.get('DB_HOST')=='127.0.0.1' and config.DB_PORT==5545 and env.get('DB_PORT')=='5545' and config.DB_NAME==env.get('POSTGRES_DB')=='aegisrag_v7_e2e' and config.DATA_VERSION=='v1','DB_GUARD');key=bytes.fromhex(config.HMAC_KEY);need(len(key)==32 and config.HMAC_KEY==env.get('HMAC_KEY'),'KEY_GUARD')
    need(a.documents is not None,'DOCUMENTS_REQUIRED');raw={}
    for line in a.documents.read_text(encoding='utf-8-sig').splitlines():
        if line.strip():
            r=json.loads(line);d=str(r['id']);need(d not in raw,'DUP_DOC');raw[d]=r['text']
    c=Counter()
    with psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute('SELECT pg_advisory_xact_lock(738219461083)');cur.execute('SELECT version_num FROM public.alembic_version');need(cur.fetchall()==[('0008',)],'SCHEMA_GUARD');cur.execute("SELECT status FROM auth.data_version WHERE version='v1'");need(cur.fetchall()==[('BUILDING',)],'VERSION_GUARD')
        cur.execute("SELECT m.mention_id,m.doc_id,m.start_offset,m.end_offset,m.name_token,m.mention_token,m.source_hash,d.source_hash,m.evidence,m.role,m.decided_by,m.status FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id WHERE m.mention_token IS NOT NULL AND d.privacy_status='READY' ORDER BY m.mention_id FOR UPDATE OF m")
        rows=cur.fetchall();need(bool(rows),'NO_MENTIONS')
        for mid,d,s,e,t,mt,rev,doc_rev,ev,oldrole,by,status in rows:
            text=raw[d];need(rev==doc_rev==hashlib.sha256(text.encode()).hexdigest(),'SOURCE_DRIFT');need(0<=s<e<=len(text) and make_hmac_token(key,'person',text[s:e])[0]==t and mt=='<PERSON_'+scope(key,'mention',[d,rev,s,e])+'>','MENTION_DRIFT');need(isinstance(ev,dict),'BAD_EVIDENCE')
            if by!='auto' or status!='held':c['manual_or_nonheld_skipped']+=1;continue
            z=profile(text,s,e);c['mentions']+=1
            for k,v in z.items():c[k+'_observed']+=bool(v)
            role={'staff':'직원','customer':'고객'}.get(z['role'][0]) if z['role'] else None
            # Preserve an existing nonempty role (e.g. another reviewed source).
            role=oldrole or role;new=dict(ev,profile_observation=dict(z,policy='EPR18E6_adjacent_v1',status='PROVISIONAL',restore_authorized=False))
            if a.apply and (new!=ev or role!=oldrole):
                cur.execute('UPDATE vault.person_mention SET role=%s,evidence=%s WHERE mention_id=%s AND decided_by=\'auto\' AND status=\'held\'',(role,Jsonb(new),mid));need(cur.rowcount==1,'UPDATE_DRIFT');c['updated']+=1
        if not a.apply:conn.rollback()
    print('V7_PROFILE_COMPLETE',json.dumps(dict(c),ensure_ascii=False),flush=True)

if __name__=='__main__':
    try:main()
    except Exception as e:
        print('V7_PROFILE_FAILED',type(e).__name__,str(e) if type(e) is RuntimeError else getattr(e,'sqlstate',None),flush=True);raise SystemExit(1) from None
