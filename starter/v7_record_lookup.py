"""Conservative local record lookup. No model calls and no QID/title whitelist.

Only explicit record-existence requests, literal business title matches and
explicit matching target role lines qualify. Otherwise use ordinary RAG.
Returns documentary facts (record title and recorded role), not inferred
transaction completion, verified identity, or cross-document ownership.
"""
import re

LOOKUP=re.compile(r"(?:있(?:어|나|습니까|나요|는지)|찾아|조회|목록|보여|검색)")
RECORD=re.compile(r"(?:기록|문서|내역|자료|사례|보고서|접수|건)")
FACT=re.compile(r"(?:어떻게|왜|얼마|금액|번호|연락처|주소|상태|결과가|결과는|처리됐|완료됐)")
ROLE=re.compile(r"^\s*(담당(?:자| 직원)?|처리 담당(?:자)?|작성자|응대 직원)\s*[:：]\s*")
TITLE_END=re.compile(r"\s+(?:기록|문서|내역|자료|사례|보고서|안내|현황)$")
ALIAS=re.compile(r"\[D\d+_[PV]\d+\]")
SAFE_TITLE=re.compile(r"[가-힣A-Za-z0-9 ()·/._-]{2,80}\Z")
ROLE_QUERY=re.compile(r"(?:직원|담당자|담당|작성자|작성한|처리한)")
PREFIX=r"검색인물1\s*(?:직원(?:이|가|의)?\s*)?(?:처리한|담당한|작성한)\s*"
END=r"\s*(?:관련\s*)?(?:기록|문서|내역|자료|사례|보고서|건)?\s*(?:있어|있나요|있습니까|있나|있는지|찾아(?:주세요|줘)?|조회(?:해\s*주세요|해줘)?|보여(?:주세요|줘)?)\s*[?.!]*"

def topic_matches(question,subject):
    return len(subject.split())>=2 and bool(re.fullmatch(PREFIX+re.escape(subject)+END,question))


def local_record_lookup(question,us):
    q=" ".join(question.split())
    if not (LOOKUP.search(q) and RECORD.search(q) and ROLE_QUERY.search(q)) or FACT.search(q):
        return None
    groups={}
    for u in us:groups.setdefault(u["doc_id"],[]).append(u)
    if not groups:return None
    sources=[];titles=[]
    for d,rows in groups.items():
        title=rows[0]["quote"].strip()
        if not SAFE_TITLE.fullmatch(title):return None
        subject=TITLE_END.sub("",title).strip()
        # Require a literal multi-word topic, not a generic one-word match.
        if not topic_matches(q,subject):return None
        targets=set(rows[0]["target_aliases"])
        if not targets:return None
        found=[]
        for u in rows:
            m=ROLE.match(u["quote"])
            if not m:continue
            aliases=set(ALIAS.findall(u["quote"]))
            first=ALIAS.match(u["quote"][m.end():])
            if first and aliases<=targets:
                role=m.group(1)
                if ("작성" in q and role!="작성자") or ("작성" not in q and role=="작성자"):continue
                found.append((u,role))
        if len(found)!=1:return None
        anchor,role=found[0]
        sources.append(dict(doc_id=d,evidence_ids=[rows[0]["id"],anchor["id"]],
                            identity_context_ids=[anchor["id"]],source_type="LOCAL_RECORD_MATCH",
                            recorded_role=role))
        titles.append(title)
    # Scope the statement to the retrieved records, not the entire DB.
    role_name="작성자" if all(x["recorded_role"]=="작성자" for x in sources) else "담당자"
    message="조회된 문서에서 제목과 "+role_name+" 항목이 요청하신 내용과 일치하는 기록 "+str(len(sources))+"건을 확인했습니다."
    if len(set(titles))==1:message+="\n\n문서 유형: "+titles[0]
    message+="\n\n아래 문서 목록에서 개별 기록을 확인하실 수 있습니다."
    return dict(message=message,sources=sources)


def exact_record_candidates(packet):
    """Fast exact-title listing route, only for a whole-query match.

    No ignored date/amount/negative/extra conditions. A nonmatching title is
    not declared irrelevant to general semantic questions. This route answers
    a narrower literal record lookup, not a semantic completeness guarantee.
    """
    q=" ".join(packet["question"].split())
    if FACT.search(q):return []
    matched=[]
    for d in packet["documents"]:
        parts=[p.strip() for p in re.split(r"\n+|(?<=[.!?。])\s+",d["text"]) if p.strip()]
        if not parts:continue
        title=parts[0]
        if not SAFE_TITLE.fullmatch(title):continue
        subject=TITLE_END.sub("",title).strip()
        if not topic_matches(q,subject):continue
        us=[dict(id="S"+str(i+1),doc_id=d["doc_id"],quote=p,target_aliases=d["target_aliases"]) for i,p in enumerate(parts)]
        if local_record_lookup(q,us):matched.append(d["doc_id"])
    return matched



# Generic mention inventory: not a claim about a person's role, actions,
# verified identity, or the relevance of every document to a narrower task.
MENTION_LIST = re.compile(r"검색인물1\s*(?:(?:직원|고객|님)(?:의)?\s*)?(?:(?:이름이\s*나오는|이름이\s*등장하는|관련|언급된)\s*)?(?:문서|기록|자료)(?:를|을)?\s*(?:(?:전부|모두|다|전체)\s*)?(?:찾아\s*(?:줘|주세요)|보여\s*(?:줘|주세요)|조회(?:해\s*(?:줘|주세요))?)\s*[?.!]*\Z")

def mention_inventory_intent(question):
    q=" ".join(question.split())
    return q=="검색인물1" or bool(MENTION_LIST.fullmatch(q))

def mention_inventory(question,us):
    if not mention_inventory_intent(question):return None
    groups={}
    for u in us:groups.setdefault(u["doc_id"],[]).append(u)
    if not groups:return None
    sources=[]
    for doc,rows in groups.items():
        targets=set(rows[0]["target_aliases"])
        if not targets:return None
        ids=[u["id"] for u in rows if targets & set(ALIAS.findall(u["quote"]))]
        if not ids:return None
        sources.append(dict(doc_id=doc,evidence_ids=ids[:8],identity_context_ids=ids[:8],
                            source_type="LOCAL_MENTION_INVENTORY"))
    return dict(message="조회된 문서에서 검색 대상의 이름이 확인되는 기록 "+str(len(sources))+"건을 찾았습니다. 문서별 언급 맥락은 아래 가명처리 문서에서 확인할 수 있습니다. 이름이 등장한다는 사실만으로 해당 인물이 모든 업무를 수행했다고 판단하지 않습니다.",sources=sources)


# Explicit literal status lookup, using the already frozen business-status
# vocabulary rather than treating any unmatched PERSON prediction as public.
# This is local retrieval from the sanitized index, never the source corpus.
STATUS_LOOKUP=re.compile(
    r"(?P<term>[가-힣]{2,8})\s*"
    r"(?:(?:이라는|라는|이란|란)\s*(?:내용|표현|문구|단어|키워드)(?:이|가)?\s*"
    r"(?:(?:포함(?:된|되는)|있는|나오는|들어\s*있는)\s*)?(?:(?:문서|기록|자료)(?:를|을)?\s*)?"
    r"|(?:관련\s*)?(?:건|껀|기록|문서|자료|내역|내용)(?:를|을)?\s*)"
    r"(?:찾아\s*(?:줘(?:봐)?|주세요|줄래)?|검색(?:해\s*(?:줘(?:봐)?|주세요))?|"
    r"조회(?:해\s*(?:줘(?:봐)?|주세요))?|보여\s*(?:줘(?:봐)?|주세요)?)\s*[?.!]*\Z")

def explicit_status_term(text):
    from .v7_frozen import STATUS_EVENT
    m=STATUS_LOOKUP.fullmatch(" ".join(text.split()))
    return m.group("term") if m and STATUS_EVENT.fullmatch(m.group("term")) else None

def status_spans(text,term=None):
    from .v7_frozen import classify_nonperson
    words=re.finditer(r"(?<![가-힣A-Za-z0-9])[가-힣]{2,8}(?![가-힣A-Za-z0-9])",text)
    return [(m.start(),m.end(),m.group()) for m in words if (term is None or m.group()==term)
            and classify_nonperson(text,m.start(),m.end())=="event_status_nominal"]

def literal_status_lookup(packet,us):
    """Count only context-confirmed literal occurrences already in the local
    index. Quote IDs are optional when the independent display scan redacts
    the original matching phrase; never fabricate a quote.
    """
    info=packet.get("literal_status_inventory")
    if not info:return None
    term=info["term"];sources=[]
    for d in packet["documents"]:
        ids=[u["id"] for u in us if u["doc_id"]==d["doc_id"] and status_spans(u["quote"],term)]
        sources.append(dict(doc_id=d["doc_id"],evidence_ids=ids[:8],
                            identity_context_ids=[],source_type="LOCAL_STATUS_MATCH"))
    if not sources:return None
    total=info["total"]
    msg="현재 조회 가능한 색인에서 '"+term+"' 업무 표현이 확인된 문서 "+str(total)+"건을 찾았습니다."
    if total>len(sources):msg+=" 아래에는 "+str(len(sources))+"건을 표시합니다."
    msg+=" 각 기록의 처리 내용과 결과는 아래 문서에서 확인하실 수 있습니다."
    return dict(message=msg,sources=sources)


def self_test():
    def u(i,d,q,t):return dict(id=i,doc_id=d,quote=q,target_aliases=t)
    a=[u("S1","A","분실 카드 접수 기록",["[D1_P1]"]),
       u("S2","A","담당: [D1_P1](인물)",["[D1_P1]"]),
       u("S3","B","분실 카드 접수 기록",["[D2_P1]"]),
       u("S4","B","담당자: [D2_P1](인물)",["[D2_P1]"])]
    q="검색인물1 직원이 처리한 분실 카드 접수 건 있어?"
    x=local_record_lookup(q,a)
    assert x and len(x["sources"])==2 and "2건" in x["message"]
    assert local_record_lookup("분실 카드 접수 금액은 얼마야?",a) is None
    assert local_record_lookup(q,a[:-1]+[u("S4","B","피해 고객: [D2_P1](인물)",["[D2_P1]"])]) is None
    assert local_record_lookup(q,a[:-1]+[u("S4","B","담당자: [D2_P2](인물)",["[D2_P1]"])]) is None
    assert local_record_lookup(q,a[:-1]+[u("S4","B","작성자: [D2_P1](인물)",["[D2_P1]"])]) is None
    assert local_record_lookup(q,a[:2]+[u("S3","B","다른 업무 접수 기록",["[D2_P1]"]),a[3]]) is None
    packet=dict(question=q,documents=[
        dict(doc_id="A",text="분실 카드 접수 기록\n담당: [D1_P1](인물)",target_aliases=["[D1_P1]"]),
        dict(doc_id="B",text="다른 업무 접수 기록\n담당: [D2_P1](인물)",target_aliases=["[D2_P1]"])])
    assert exact_record_candidates(packet)==["A"]
    assert not exact_record_candidates(dict(packet,question=q.replace("분실","지난달 분실")))
    assert not exact_record_candidates(dict(packet,question=q.replace("있어","없어")))
    assert not exact_record_candidates(dict(packet,question=q+" 금액은 얼마야?"))
    assert local_record_lookup(q.replace("분실","지난달 분실"),a) is None
    assert local_record_lookup(q,a[:-1]+[u("S4","B","담당: 미정, 참고 [D2_P1](인물)",["[D2_P1]"])]) is None
    assert mention_inventory_intent("검색인물1")
    assert mention_inventory_intent("검색인물1 관련 문서 다 보여줘")
    assert mention_inventory_intent("검색인물1 직원 이름이 나오는 문서 전부 찾아주세요")
    assert not mention_inventory_intent("검색인물1 관련 지난달 문서 다 보여줘")
    assert not mention_inventory_intent("검색인물1 직원이 처리한 분실 카드 접수 건 있어?")
    assert len(mention_inventory("검색인물1",a)["sources"])==2
    assert mention_inventory("검색인물1",a[:-1]) is None
    assert explicit_status_term("미수신 껀 찾아줘봐")=="미수신"
    assert explicit_status_term("미수신 이라는 내용 있는 문서 찾아줘")=="미수신"
    assert explicit_status_term("미발송 관련 기록 찾아주세요")=="미발송"
    assert explicit_status_term("가상민 문서 찾아줘") is None
    assert explicit_status_term("미수신 고객 전화번호 찾아줘") is None
    assert status_spans("결제 알림 미수신 (가림) | 처리 완료","미수신")
    assert not status_spans("고객명: 미수신","미수신")
    print("V7_RECORD_LOOKUP_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
