"""Real local 5549 HTTP UI + independently supervised review worker.

No production database, external provider, automatic approval or synthetic
restoration. Human reviewer must inspect the pending source and choose labels.
No initial rebuild, auth reseed, or data reset.
"""
import json
import os
import sys
import subprocess
from v7_team_stage import ROOT, PRIVATE, DOCS, DB, need, runtime_env, prepare, wait_db, run, private_file
from v7_team_stage_next import AUTH_DIR, CREDENTIALS, ADMIN

PORT=8081

def profile():
    env=runtime_env()
    cfg=prepare(env);wait_db(cfg)
    private_file(AUTH_DIR/"business-runtime.json")
    private_file(CREDENTIALS)
    env.update(
        AEGIS_V7_REBUILD_E2E="1",
        AEGIS_V7_SYNTHETIC_UI="1",
        AEGIS_V7_FINAL_UI="1",
        AEGIS_V7_ADMIN_PREVIEW="1",
        AEGIS_V7_REBUILD_REVIEW="1",
        AEGIS_V7_REVIEW_JOBS="1",
        AEGIS_V7_TEAM_STAGE_MANUAL_REVIEW="1",
        AEGIS_V7_AUTO_REVIEW="0",
        AEGIS_V7_SYNTHETIC_RESTORE="0",
        AEGIS_V7_FINAL_SEND_SYNTHETIC="0",
        AEGIS_V7_DOCUMENTS=str(DOCS),
        SERVER_ADMIN_STATE_DIR=str(AUTH_DIR),
        BUSINESS_ALLOWED_ORIGINS="http://127.0.0.1:"+str(PORT),
        AEGIS_V7_THREADS="2",
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        AEGIS_V7_NAME_CE4="1",
        AEGIS_V7_RELEVANCE_GATE="1",
        AEGIS_V7_REGION_QUERY_V2="1",
        AEGIS_V7_NAME_CONTEXT_V2="1",
        AEGIS_V7_LOCAL_PRIOR_V4="1",
        AEGIS_V7_RETRIEVAL_V5="1",
        AEGIS_V7_SEMANTIC_V6="1",
        AEGIS_V7_EVIDENCE_V7="1",
        AEGIS_V7_QUERY_RECOVERY_V8="1",
        AEGIS_V7_ANSWER_BALANCED="1",
        AEGIS_V7_ANSWER_VERIFY="1",
        AEGIS_V7_ANSWER_REPAIR_ONLY="1",
        AEGIS_V7_DIALOGUE_V2="1",
    )
    return env

def status():
    sys.path.insert(0,str(ROOT))
    from v7_team_stage_next import init_guard
    from starter.v7_rebuild_store import connect,guard
    from starter.v7_review_jobs import JOB_COLS,verify_job,committed
    from psycopg.rows import dict_row
    env,key=init_guard()
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status")
        counts=dict(cur.fetchall())
        need(sum(counts.values())==19 and counts.get("BLOCKED")==1,"STAGE_REVIEW_SCOPE_DRIFT")
        for table in ("rag.chunks","rag.v7_embedding","vault.person_mention","vault.v7_f2_score"):
            cur.execute("SELECT count(*) FROM "+table+" t JOIN rag.document_info d ON d.document_id=t.doc_id WHERE d.privacy_status<>'READY'")
            need(cur.fetchone()[0]==0,"STAGE_REVIEW_NONREADY_INDEX")
        cur.row_factory=dict_row
        cur.execute("SELECT "+JOB_COLS+" FROM vault.v7_review_job ORDER BY created_at")
        jobs=cur.fetchall()
        # Use a new tuple cursor for audit/provenance checks.
        with c.cursor() as check:
            for j in jobs:
                verify_job(key,j)
                if j["state"]=="SUCCEEDED":
                    need(committed(check,j)==j["relation_status"],"STAGE_REVIEW_COMMIT_PROVENANCE")
        safe=[dict(doc_id=j["doc_id"],state=j["state"],attempt=j["attempt"],error=j["error_code"],relation_status=j["relation_status"]) for j in jobs]
    print("TEAM_STAGE_REVIEW_STATUS",json.dumps(dict(counts=counts,jobs=safe,nonready_index_rows=0),ensure_ascii=False),flush=True)
    if any(j["state"]=="SUCCEEDED" for j in jobs) and not any(j["state"] in ("QUEUED","RUNNING","FAILED") for j in jobs):
        print("TEAM_STAGE_REVIEW_COMMIT_PASS (readback; see worker and HTTP logs for concurrency)",flush=True)

def main():
    if len(sys.argv)!=2 or sys.argv[1] not in ("serve","worker","status","credentials","_status"):
        raise SystemExit("Usage: python tools/v7_team_stage_review.py {serve|worker|status|credentials}")
    mode=sys.argv[1]
    if mode=="_status":
        status();return
    env=profile()
    if mode=="credentials":
        need(sys.stdout.isatty(),"STAGE_CREDENTIALS_TERMINAL_ONLY")
        creds=json.loads(CREDENTIALS.read_text())
        print("Local staging only:",ADMIN,creds[ADMIN])
        print("Do not paste credentials into chat or logs.")
    elif mode=="serve":
        run([sys.executable,"-m","uvicorn","server:app","--host","127.0.0.1","--port",str(PORT)],env)
    elif mode=="worker":
        run([sys.executable,"-u","-m","starter.v7_review_jobs"],env)
    else:
        run([sys.executable,"-u","tools/v7_team_stage_review.py","_status"],env)

if __name__=="__main__":
    try:main()
    except KeyboardInterrupt:raise SystemExit(130) from None
    except subprocess.CalledProcessError as exc:raise SystemExit(exc.returncode or 1) from None
    except (RuntimeError,AssertionError) as exc:
        print("TEAM_STAGE_REVIEW_FAILED",str(exc),flush=True)
        raise SystemExit(1) from None
