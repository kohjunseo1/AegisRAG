"""Bounded cross-topic comparison of previously displayed masked evidence.
No raw history, identity merging, new retrieval, or inherited authorization."""
import re
from .v7_ranking import require

ORD={"처음":1,"첫":1,"첫번째":1,"두번째":2,"세번째":3,"네번째":4,"다섯번째":5,"여섯번째":6,"일곱번째":7,"여덟번째":8}
NUM=r"(?:처음|첫\s*번째|두\s*번째|세\s*번째|네\s*번째|다섯\s*번째|여섯\s*번째|일곱\s*번째|여덟\s*번째|[1-9][0-9]{0,2}\s*번째)"
REF=rf"({NUM})\s*(?:질문|조회|주제)"
END=r"(?:의)?\s*(?:(?:주요\s*)?내용|처리\s*결과|결과|차이(?:점)?)?(?:을|를|의)?\s*(?:비교|종합|정리)\s*(?:해\s*(?:줘|주세요|줄래)|해봐|해|부탁해요)\s*[?.!]*"
EXPLICIT=re.compile(rf"^{REF}\s*(?:과|와|및|,|그리고)\s*{REF}(?:\s*(?:과|와|및|,|그리고)\s*{REF})?{END}$")
RECENT=re.compile(r"^(?:앞서|아까|지금까지|방금)\s*(?:조회한|확인한|검색한|질문한)?\s*(?:두|세|2|3)\s*(?:개(?:의)?\s*)?(?:문서|기록|질문|조회|주제)(?:들)?"+END+r"$")
ALL_TOPICS=re.compile(r"^(?:지금까지|앞서|아까)\s*(?:조회한|확인한|검색한|질문한)\s*(?:내용|결과|기록|문서|질문)(?:들)?(?:을|를)?\s*(?:종합|정리|비교)\s*(?:해서\s*알려\s*(?:줘|주세요)|해\s*(?:줘|주세요|줄래)|해봐|해)\s*[?.!]*$")
def number(x):
    x=re.sub(r"\s+","",x)
    return ORD[x] if x in ORD else int(x.removesuffix("번째"))

def comparison_request(text,state):
    """Return None for non-comparison, [] for unavailable topics."""
    m=EXPLICIT.fullmatch(text)
    if m:
        nums=[number(x) for x in m.groups() if x is not None]
    elif RECENT.fullmatch(text):
        n=3 if re.search(r"(?:세|3)\s*(?:개(?:의)?\s*)?(?:문서|기록|질문|조회|주제)",text) else 2
        nums=sorted(state["topics"])[-n:] if state else []
        # A missing/failed topic is not silently skipped.
        if not state or len(nums)!=n or nums!=list(range(state["count"]-n+1,state["count"]+1)):return []
    elif ALL_TOPICS.fullmatch(text):
        if not state or not 2<=state["count"]<=3:return []
        nums=list(range(1,state["count"]+1))
    else:return None
    if len(set(nums))!=len(nums) or not state or any(n not in state["topics"] for n in nums):return []
    return nums

def build_comparison(state,nums,allowed,focus="비교"):
    from .v7_answer_safe_final_lab import ALIAS,TOKEN
    from .v7_answer_balanced import project_documents
    docs=[];topics=[];seen=set();counters=dict(Q=0,P=0,A=0,G=0)
    for n in nums:
        entry=state["topics"][n];p=entry["payload"]
        if p["identity_state"] in ("MULTI_SUBJECT","AMBIGUOUS_OR_UNOWNED_ANCHOR","DEFERRED","DOCUMENT_COMPARISON"):return None
        if p["identity_state"]=="AMBIGUOUS_OR_PENDING_NAME" and not p.get("record_scope"):return None
        src=set(entry["sources"]);original=[d for d in p["documents"] if d["document_id"] in src]
        if not src or not src<=set(allowed) or seen&src or {d["document_id"] for d in original}!=src or any(d["partial_condition"] for d in original):return None
        # No independent re-projection that could introduce additional docs.
        scoped,_=project_documents(dict(p,documents=original))
        if {d["document_id"] for d in scoped["documents"]}!=src:return None
        # Every independent request has its own P/A/Q/G numbering. Rebase
        # consistently; group IDs never become a cross-topic identity join.
        amap={};gmap={}
        def alias(m):
            old=m.group();k=old[2]
            if old not in amap:
                counters[k]+=1;amap[old]=f"[[{k}{counters[k]}]]"
            return amap[old]
        def convert(v):
            if isinstance(v,str):
                if re.fullmatch(r"G\d+",v):
                    if v not in gmap:counters["G"]+=1;gmap[v]=f"G{counters['G']}"
                    return gmap[v]
                return ALIAS.sub(alias,v)
            if isinstance(v,list):return [convert(x) for x in v]
            if isinstance(v,dict):return {k:convert(x) for k,x in v.items()}
            return v
        # Rebase original documents first; projected versions then share
        # exactly the same aliases, so UI restoration can verify offsets.
        q=convert(p["question"]);qp=convert(p["query_placeholders"])
        full=convert(original);view=convert(scoped["documents"])
        docs.extend(full);seen.update(src)
        topics.append(dict(topic_number=n,question=q,query_placeholders=qp,identity_state=p["identity_state"],
            query_region_condition_count=p.get("query_region_condition_count",0),
            document_ids=[d["document_id"] for d in full],projected_documents=view))
    if len(docs)>20:return None
    require(focus in ("비교","종합"),"COMPARE_FOCUS")
    payload=dict(question="앞서 조회한 기록들의 주요 내용과 처리 결과를 "+focus+"해 주세요.",
        identity_state="DOCUMENT_COMPARISON",documents=docs,
        query_placeholders=[q for t in topics for q in t["query_placeholders"]],
        comparison_topics=topics,query_region_condition_count=0)
    import json
    if TOKEN.search(json.dumps(payload,ensure_ascii=False)):return None
    # Source scope and total input bound remain at least as restrictive as
    # ordinary conversation memory; no silent truncation of a topic.
    if len(json.dumps(payload,ensure_ascii=False).encode("utf-8"))>1_000_000:return None
    aliases=set(ALIAS.findall(json.dumps(payload,ensure_ascii=False)))
    return payload,aliases

def self_test():
    s=dict(count=3,topics={1:{},2:{},3:{}})
    require(comparison_request("첫 번째 질문과 두 번째 질문의 내용을 비교해 줘.",s)==[1,2],"COMPARE_EXPLICIT")
    require(comparison_request("첫 번째 질문과 두 번째 질문과 세 번째 질문의 내용을 종합해 주세요.",s)==[1,2,3],"COMPARE_THREE")
    require(comparison_request("앞서 조회한 두 문서의 처리 결과를 비교해 줘.",s)==[2,3],"COMPARE_RECENT")
    require(comparison_request("첫 번째 질문과 두 번째 질문의 내용을 비교해 줘.",None)==[],"COMPARE_NO_CONTEXT")
    require(comparison_request("처리 결과는?",s) is None,"COMPARE_OTHER")
    require(comparison_request("지금까지 확인한 내용을 종합해서 알려줘.",s)==[1,2,3],"COMPARE_ALL")
    require(comparison_request("지금까지 확인한 내용을 종합해서 알려줘.",dict(count=4,topics=s["topics"]))==[],"COMPARE_MISSING_TOPIC")
    from .v7_answer_balanced import project_documents
    def entry(did,amount):
        d=dict(document_id=did,text=f"업무 기록\n[[P1]] 고객\n금액: {amount}",partial_condition=False,
            matching_occurrences=[dict(query_alias="[[Q1]]",occurrence="[[P1]]",match="EXACT_NAME_TOKEN",line_number=2,group="G1")],
            local_person_groups=[dict(group="G1",mentions=["[[P1]]"],state="ER_HYPOTHESIS")],attributes=[])
        return dict(sources={did},payload=dict(question="[[Q1]] 업무",identity_state="NAME_ONLY_HYPOTHESIS",
            query_placeholders=[dict(alias="[[Q1]]",label="person")],documents=[d]))
    s=dict(count=2,topics={1:entry("A","500만원"),2:entry("B","900만원")})
    p,aliases=build_comparison(s,[1,2],{"A","B"})
    require(set(aliases)=={"[[P1]]","[[P2]]","[[Q1]]","[[Q2]]"},"COMPARE_ALIAS")
    require(p["documents"][0]["local_person_groups"][0]["group"]!=p["documents"][1]["local_person_groups"][0]["group"],"COMPARE_GROUP")
    require(build_comparison(s,[1,2],{"A"}) is None,"COMPARE_ACL")
    require(build_comparison(dict(count=2,topics={1:s["topics"][1],2:s["topics"][1]}),[1,2],{"A"}) is None,"COMPARE_DUP_DOC")
    print("V7_DIALOGUE_V2_SELF_TEST_PASS",flush=True)
if __name__=="__main__":self_test()
