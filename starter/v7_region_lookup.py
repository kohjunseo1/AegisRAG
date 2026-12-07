"""Direct inventory of locally verified regional address occurrences.

This is document retrieval, not a claim of current residence, ownership,
customer identity or transaction status. No region names, QIDs or business
document types in runtime routing.
"""
import re

# Only a geographic expression plus an optional generic document/subject
# reference or explicit document retrieval verb. Any other predicate goes
# through the semantic path, including residence and temporal restrictions.
INVENTORY = re.compile(
    r"\s*(?:의|지역|쪽)?\s*(?:주소(?:가|는|로|의)?\s*)?"
    r"(?:(?:고객|직원|회원|신청인|사업장)(?:들|의)?\s*)?"
    r"(?:관련(?:된)?\s*)?(?:(?:문서|기록|자료|내역|건)(?:을|를|이)?\s*)?"
    r"(?:(?:전부|모두|다|전체)\s*)?"
    r"(?:찾아\s*(?:줘|주세요|줄래)|보여\s*(?:줘|주세요)|조회(?:해\s*(?:줘|주세요))?|있(?:어|나요|습니까|나))?\s*[?.!]*\Z"
)
ALIAS = re.compile(r"\[D\d+_V\d+\]")


def inventory_intent(text, span):
    a,b=span
    if not 0<=a<b<=len(text) or text[:a].strip():
        return False
    return bool(INVENTORY.fullmatch(" ".join(text[b:].split())))


def region_inventory(units):
    """Render only exact matched alias occurrences in sanitized evidence."""
    groups={}
    for u in units:
        groups.setdefault(u["doc_id"],[]).append(u)
    sources=[]
    for doc,rows in groups.items():
        matches=set(rows[0].get("matched_region_aliases",[]))
        if not matches or any(not ALIAS.fullmatch(a) for a in matches):
            return None
        seen=set();ids=[]
        for u in rows:
            if (u.get("target_aliases") or u.get("matched_value_aliases")
                or set(u.get("matched_region_aliases",[]))!=matches):
                return None
            hit=matches & set(ALIAS.findall(u["quote"]))
            if hit:
                seen.update(hit);ids.append(u["id"])
        if seen!=matches or not ids:
            return None
        sources.append(dict(doc_id=doc,evidence_ids=ids,
            identity_context_ids=[],source_type="LOCAL_REGION_MATCH"))
    if not sources:return None
    return dict(message="검색하신 지역과 일치하는 주소가 기재된 문서 "+str(len(sources))+
        "건을 확인했습니다. 아래 문서에서 주소의 용도와 업무 내용을 확인할 수 있습니다. "
        "기재된 주소가 해당 지역에 속한다는 뜻이며, 개인의 현재 거주 여부나 주소 소유 관계까지 확인한 것은 아닙니다.",
        sources=sources)


def self_test():
    q="가상지역 고객 관련 문서 보여줘"
    assert inventory_intent(q,(0,4))
    assert inventory_intent("가상지역 고객",(0,4))
    for q in ("가상지역 거주하는 고객","가상지역 고객 카드 심사","가상지역 작년 문서",
              "가상지역 고객 문서 중 완료된 건","가상지역이 아닌 고객"):
        assert not inventory_intent(q,(0,4))
    u=lambda i,d,q,m:dict(id=i,doc_id=d,quote=q,matched_region_aliases=m,
                          target_aliases=[],matched_value_aliases=[])
    a=[u("S1","A","주소: [D1_V1](주소)",["[D1_V1]"]),
       u("S2","A","다른 주소: [D1_V2](주소)",["[D1_V1]"]),
       u("S3","B","사업장: [D2_V1](주소)",["[D2_V1]"])]
    r=region_inventory(a)
    assert r and [s["doc_id"] for s in r["sources"]]==["A","B"]
    assert r["sources"][0]["evidence_ids"]==["S1"]
    assert region_inventory([dict(a[0],matched_region_aliases=["[D1_V3]"])]) is None
    assert region_inventory([dict(a[0],target_aliases=["[D1_P1]"])]) is None
    assert region_inventory([dict(a[0],matched_value_aliases=["[D1_V1]"])]) is None
    print("V7_REGION_LOOKUP_SELF_TEST_PASS",flush=True)


def audit(qid):
    """Synthetic development diagnostic, read only. Gold is used here only,
    never by runtime retrieval. No values, tokens, raw text or secrets printed."""
    from . import v7_ui_preview as ui,config
    from .db import rag_conn,vault_conn
    from .s2_query_controller import region_paths,_key
    from .v7_db_retrieval import region_keys
    ui.target_guard();source=ui.source_hashes()
    queries={r["qid"]:next(r[k] for k in ("query","question","text") if isinstance(r.get(k),str))
        for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries.jsonl")}
    gold={r["qid"]:set(r["relevant_doc_ids"]) for r in ui.read_jsonl(ui.EVAL/"holdout_retrieval_queries_gold.jsonl")}
    key=bytes.fromhex(config.HMAC_KEY)
    req={_key(key,p) for _,_,p in region_paths(queries[qid])}
    ui.need(len(req)==1,"REGION_AUDIT_QUERY")
    with rag_conn() as conn,conn.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        ready=set(ui.check_sources(cur,source))
        ids=sorted(gold[qid]&ready)
        cur.execute("SELECT doc_id,tokens FROM rag.chunks WHERE doc_id=ANY(%s)",(ids,))
        chunks=cur.fetchall()
    tokens=sorted({t for _,ts in chunks for t in ts if t.startswith("<ADDRESS_")})
    with vault_conn() as conn,conn.cursor() as cur:
        cur.execute(ui.READ_ONLY_SNAPSHOT)
        cur.execute("SELECT token,normalized FROM vault.token_map WHERE token=ANY(%s) AND label='address'",(tokens,))
        normalized=dict(cur.fetchall())
    raw={str(r["id"]):r["text"] for r in ui.read_jsonl(ui.EVAL/"holdout_labeled.jsonl") if str(r["id"]) in ids}
    for doc in ids:
        ts={t for d,tt in chunks if d==doc for t in tt if t.startswith("<ADDRESS_")}
        ks=set().union(*(region_keys(normalized[t],key) for t in ts if t in normalized))
        raw_keys={_key(key,p) for _,_,p in region_paths(raw[doc])}
        ui.emit("V7_REGION_AUDIT",qid=qid,doc_id=doc,source_region_match=req<=raw_keys,
            index_region_match=req<=ks,address_tokens=len(ts),mapped_addresses=len(ts&set(normalized)),
            addresses_with_parsed_region=sum(bool(region_keys(normalized[t],key)) for t in ts if t in normalized))


if __name__=="__main__":
    import argparse
    p=argparse.ArgumentParser()
    p.add_argument("--audit")
    a=p.parse_args()
    self_test()
    if a.audit:audit(a.audit)
