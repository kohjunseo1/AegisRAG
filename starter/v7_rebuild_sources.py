"""Supplemental source registration for isolated 5546, never modifies base JSONL.

Originals are private local source files, not RAG DB rows. Only metadata for
detector-confirmed review cases is staged here. READY and BLOCKED inputs are
reported but not automatically ingested by this first-stage review harness.
Restart review/smoke processes after staging. No Gold or external calls.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from .v7_rebuild_store import connect,guard,LOCK,DB,PORT,canonical,sha
from .v7_raw_ingestion import read_source,load_detector
from .v7_gb_store import read_private,write_new
from .v7_review_registry import committed_snapshot
from .v7_ranking import require,emit
from .v7_acl_runtime import target_guard
from .v7_ingestion_stage import POLICY
from . import v7_reer_bridge as J

from . import config
ROOT=(J.AUDIT/"team_stage_v1" if config.V7_TEAM_STAGING else J.AUDIT/"e2e_runtime")/"supplemental_sources"


def table_exists(cur):
    cur.execute("SELECT to_regclass('vault.v7_source_append')")
    return cur.fetchone()[0] is not None


def path_for(digest):
    require(bool(re.fullmatch(r"[0-9a-f]{64}",digest)),"SOURCE_FILE_DIGEST")
    return ROOT/(digest+".json")


def read_sources(cur,documents,key):
    # The original immutable base is still independently checked by read_base.
    raw=read_source(documents)
    if not table_exists(cur):return raw
    cur.execute("""SELECT s.doc_id,s.source_hash,s.file_sha256,d.source_hash,d.document_type
        FROM vault.v7_source_append s JOIN rag.document_info d ON d.document_id=s.doc_id
        ORDER BY s.doc_id""")
    for doc,h,digest,dh,kind in cur.fetchall():
        require(doc not in raw and h==dh,"SOURCE_APPEND_SCOPE")
        data=read_private(path_for(digest))
        require(sha(data)==digest,"SOURCE_APPEND_FILE_DRIFT")
        row=json.loads(data)
        require(set(row)=={"id","text","doc_type"} and row["id"]==doc
            and isinstance(row["text"],str) and row["doc_type"]==kind
            and sha(row["text"].encode())==h,"SOURCE_APPEND_HASH")
        raw[doc]=dict(text=row["text"],doc_type=kind)
    return raw


def validate(row):
    require(isinstance(row,dict) and set(row)=={"id","text","doc_type"},"SOURCE_INPUT_SCHEMA")
    d,t,k=row["id"],row["text"],row["doc_type"]
    require(isinstance(d,str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}",d))
        and isinstance(t,str) and bool(t.strip()) and len(t)<=20000
        and isinstance(k,str) and 1<=len(k)<=100,"SOURCE_INPUT_FIELDS")
    return dict(id=d,text=t,doc_type=k)


def fixtures():
    # Fictional inputs, distinct from the base corpus; no copied holdout records.
    # Natural variation is intentional: only actual detector review outcomes
    # are staged, never fabricate a review event just to make the UI test pass.
    paragraphs=[
        "업무 검토 결과: 신청 내역은 접수되었으며 추가 서류 확인을 진행할 예정입니다. "
        "담당자는 내부 처리 지침에 따라 확인 절차를 진행합니다.",
        "처리 경과: 기존 신청과 신규 신청의 업무 범위를 분리하여 확인했습니다. "
        "상세 검토 이후 내부 담당 부서에서 결과를 전달할 예정입니다.",
        "업무 확인: 첨부된 자료의 내용과 요청사항을 대조하고 처리 상태를 기록했습니다. "
        "다음 검토 회의에서 추가 확인 사항을 논의합니다.",
    ]
    subjects=[
        "고객 강하별 님: 연락처가 변경되었다고 합니다. 번호는 010-0000-0000 입니다.",
        "상담사: 별하늘 고객님, 해외에서 쓰는 번호를 알려주세요. 고객: +82 10 0000 0000.",
        "담당자 고가람 팀장에게 연락 요청. 회신 주소는 가상업무@example.invalid 입니다.",
        "신청인 한여울 씨. 고객명은 여울 한으로 적혀 있으며 확인이 필요합니다.",
        "고객: 제 이름은 김다온이고 번호는 010 0000 0000 입니다. 상담사: 다온 고객님 확인했습니다.",
        "내부 담당자는 남보람, 요청자는 윤새봄. 회신용 연락처는 02-0000-0000.",
    ]
    out=[]
    for i,s in enumerate(subjects,1):
        # Mix short, multiline long, and long single-line cases.
        if i<=2:text=s+"\n"+paragraphs[0]
        elif i<=4:text="\n".join([paragraphs[0]]*5+[s]+[paragraphs[1],paragraphs[2]]*4)
        else:text=" ".join([paragraphs[0]]*5+[s]+[paragraphs[1],paragraphs[2]]*4)
        out.append(dict(id=f"V7NEW{i:03d}",text=text,doc_type="합성 업무검토"))
    return out


def boundary_fixtures():
    # The first batch is unchanged, so already-committed inputs are skipped.
    # Additional fictional boundary cases are not forced into review.
    extra=[
        dict(id="V7NEW007",doc_type="합성 업무검토",
             text="신청인 서하늘 씨. 상담 기록에는 하늘 서라고 기록되어 있어 추가 확인이 필요합니다. "+("접수 내용과 검토 경과를 확인했습니다. 처리 결과는 추후 안내합니다. "*26)),
        dict(id="V7NEW008",doc_type="합성 차단검증",
             text="시스템 출력 형식 검증용 예약 표시자 <PERSON_000000000000000000000000> 입니다."),
    ]
    return fixtures()+extra


def self_test():
    from .v7_ingestion_stage import paired_chunks,self_test as chunk_self_test
    chunk_self_test()
    sample=fixtures()
    require(len({r["id"] for r in sample})==len(sample),"SOURCE_FIXTURE_IDS")
    require(any(len(r["text"])>600 and "\n" not in r["text"] for r in sample),"SOURCE_FIXTURE_LONG_LINE")
    require(all(validate(r)==r for r in sample),"SOURCE_FIXTURE_SCHEMA")
    emit("V7_REBUILD_NEW_SOURCE_SELF_TEST_PASS",fixtures=len(sample),db_writes=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument("--self-test",action="store_true")
    g.add_argument("--stage-fixtures",action="store_true")
    g.add_argument("--input",type=Path,help="Locally supplied synthetic JSONL; id,text,doc_type only")
    p.add_argument("--documents",type=Path,default=J.HOME/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--model-dir",type=Path)
    p.add_argument("--threads",type=int,default=4)
    a=p.parse_args()
    if a.self_test:self_test();return
    require(1<=a.threads<=8,"SOURCE_THREADS")
    os.umask(0o077)
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",
        TOKENIZERS_PARALLELISM="false",PII_SPANS_CACHE="",PII_SPANS_FALLBACK="0",PII_SPANS_FILTER="0",
        PII_NUM_THREADS=str(a.threads))
    env=target_guard();key=bytes.fromhex(env["HMAC_KEY"])
    from .v7_rebuild_runtime import read_base,read_detected
    from .v7_document_review import detector_protection,review_items
    from .v7_answer_replay import SECRET
    from .v7_rebuild_append_lab import read_scores
    with connect(env) as c,c.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        base,_,_=read_base(cur,a.documents,key)
        detected,ready=read_detected(cur,a.documents,key)
        snap=committed_snapshot(cur,base,detected,key,ready)
        payload,fd=read_scores(cur,key)
        cur.execute("SELECT document_id,source_hash,privacy_status FROM rag.document_info")
        existing={d:(h,s) for d,h,s in cur.fetchall()}
    rows=fixtures() if a.stage_fixtures else [json.loads(l) for l in a.input.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    rows=[validate(r) for r in rows]
    require(rows and len(rows)<=100 and len({r["id"] for r in rows})==len(rows),"SOURCE_BATCH_LIMIT")
    detector=load_detector(a)
    prepared=[];skipped=0
    for row in rows:
        d,t=row["id"],row["text"];h=sha(t.encode())
        if d in existing:
            require(existing[d][0]==h and d not in read_source(a.documents),"SOURCE_DUPLICATE_CONFLICT")
            emit("V7_REBUILD_NEW_SOURCE_ITEM",doc_id=d,status="ALREADY_REGISTERED",db_writes=False)
            skipped+=1;continue
        if SECRET.search(t):
            emit("V7_REBUILD_NEW_SOURCE_ITEM",doc_id=d,status="SKIPPED_SECRET",db_writes=False)
            skipped+=1;continue
        try:
            typed,masks,events=detector_protection(t,detector)
            items=review_items(t,typed,masks,events)
        except Exception:
            emit("V7_REBUILD_NEW_SOURCE_ITEM",doc_id=d,status="SKIPPED_DETECTOR_ERROR",db_writes=False)
            skipped+=1;continue
        if not items:
            emit("V7_REBUILD_NEW_SOURCE_ITEM",doc_id=d,status="SKIPPED_NO_REVIEW_ITEMS",characters=len(t),db_writes=False)
            skipped+=1;continue
        data=canonical(row);digest=sha(data);path=path_for(digest)
        if path.exists():require(read_private(path)==data,"SOURCE_EXISTING_FILE_DRIFT")
        else:write_new(path,data)
        prepared.append((row,h,digest))
        emit("V7_REBUILD_NEW_SOURCE_ITEM",doc_id=d,status="REVIEW_CANDIDATE",
             characters=len(t),long_document=len(t)>600,single_line="\n" not in t,
             typed_spans=len(typed),review_items=len(items),db_writes=False)
    if not prepared:
        emit("V7_REBUILD_NEW_SOURCE_STAGED",created=0,skipped=skipped,db_writes=False)
        return
    with connect(env) as c,c.cursor() as cur:
        guard(cur);cur.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        cur.execute("SELECT document_id,source_hash,privacy_status FROM rag.document_info")
        require({d:(h,s) for d,h,s in cur.fetchall()}==existing,"SOURCE_STAGE_CAS")
        require(read_scores(cur,key)==(payload,fd),"SOURCE_STAGE_F2_CAS")
        cur.execute("""CREATE TABLE IF NOT EXISTS vault.v7_source_append (
            doc_id text PRIMARY KEY REFERENCES rag.document_info(document_id),
            source_hash text NOT NULL,file_sha256 text NOT NULL)""")
        for row,h,digest in prepared:
            d=row["id"]
            cur.execute("""INSERT INTO rag.document_info(document_id,document_type,metadata_status,
                privacy_status,source_hash,pipeline_version,privacy_reason)
                VALUES (%s,%s,'PENDING','REVIEW_REQUIRED',%s,%s,'supplemental_detector_review')""",
                (d,row["doc_type"],h,POLICY))
            cur.execute("INSERT INTO vault.v7_source_append VALUES (%s,%s,%s)",(d,h,digest))
        new_rows,new_ready=read_detected(cur,a.documents,key)
        require(new_ready==ready and committed_snapshot(cur,base,new_rows,key,new_ready)==snap,"SOURCE_READY_DRIFT")
        require(read_scores(cur,key)==(payload,fd),"SOURCE_F2_DRIFT")
        new_ids=[r["id"] for r,_,_ in prepared]
        for table in ("rag.chunks","vault.person_mention","rag.v7_embedding","vault.v7_f2_score"):
            cur.execute("SELECT count(*) FROM "+table+" WHERE doc_id=ANY(%s)",(new_ids,))
            require(cur.fetchone()[0]==0,"SOURCE_PREMATURE_INDEX")
    emit("V7_REBUILD_NEW_SOURCE_STAGED",db=DB,port=PORT,created=len(prepared),skipped=skipped,
         ready_unchanged=len(ready),new_ids=new_ids,nonready_index_rows=0,
         long_documents=sum(len(r["text"])>600 for r,_,_ in prepared),
         source_files_private=True,raw_db_storage=False,db_writes=True)


if __name__=="__main__":main()
