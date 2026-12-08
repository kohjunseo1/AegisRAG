"""One committed synthetic append to verify live refresh, no Holdout2 access.
Keep server running. Uses a previously rehearsed synthetic identity fixture,
with a distinct test document ID. This command intentionally leaves the
one successfully ingested fixture in the isolated rebuild database.
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from . import config
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard
from .v7_rebuild_runtime import read_detected
from .v7_er_append_guard_v3 import fixtures
from .s2_pseudonymizer import make_hmac_token
from .v7_rebuild_service_check import login,query,ids,displayed,checked,BASE
from .v7_ranking import require,emit

DOC="V7E2EREFRESH001"

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--commit-fixture",action="store_true",required=True)
    p.add_argument("--threads",type=int,default=4)
    a=p.parse_args()
    require(config.V7_REBUILD_E2E and 1<=a.threads<=8,"REFRESH_FLAGS")
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    documents=Path.home()/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl"
    def read():
        with connect(env) as c,c.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY");guard(cur)
            return read_detected(cur,documents,key)
    rows,ready=read()
    with connect(env) as c,c.cursor() as cur:
        guard(cur)
        cur.execute("SELECT 1 FROM rag.document_info WHERE document_id=%s",(DOC,))
        require(cur.fetchone() is None,"REFRESH_FIXTURE_ALREADY_REGISTERED")
    extra,_=fixtures(rows,lambda _,lab,val:make_hmac_token(key,lab,val))
    _,text,spans=next(x for x in extra if x[0]=="H9008")
    e=next(x for x in spans if x["label"]=="email");email=text[e["start"]:e["end"]]
    q="이메일 "+email+" 등록 정보 확인 요청서 찾아줘"
    admin,me=login("businessadmin",getpass.getpass("businessadmin 비밀번호: "))
    with admin:
        require(me.get("synthetic_admin_preview"),"REFRESH_ADMIN")
        before,_=query(admin,q,secrets.token_hex(16))
        require(DOC not in ids(before),"REFRESH_PREEXISTING")
        emit("V7_E2E_REFRESH_BEFORE",doc_id=DOC,ready=len(ready),fixture_visible=False)
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="v7-refresh-fixture-") as td:
            f=Path(td)/"fixture.jsonl"
            f.write_text(json.dumps(dict(id=DOC,text=text,doc_type="합성 인물 증분 검증"),ensure_ascii=False)+"\n")
            subprocess.run([sys.executable,"-m","starter.v7_rebuild_auto_ingest","--input",str(f),
                "--threads",str(a.threads),"--batch","8"],check=True)
        _,after_ready=read()
        require(set(after_ready)==set(ready)|{DOC} and all(after_ready[d]==h for d,h in ready.items()),"REFRESH_COMMIT_SCOPE")
        after,t=query(admin,q,secrets.token_hex(16))
        require(DOC in ids(after),"REFRESH_SEARCH_MISSING")
        emit("V7_E2E_REFRESH_COMPLETE",doc_id=DOC,ready_before=len(ready),ready_after=len(after_ready),
             retrieved=True,displayed=DOC in displayed(after),status=after.get("v7_status"),
             seconds=t,old_ready_hashes_preserved=True,fixture_retained=True,holdout2_accessed=False)
        checked(admin.post(BASE+"/api/logout",timeout=20))

if __name__=="__main__":main()
