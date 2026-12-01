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
        if len(subject.split())<2 or subject not in q:return None
        targets=set(rows[0]["target_aliases"])
        if not targets:return None
        found=[]
        for u in rows:
            m=ROLE.match(u["quote"])
            if not m:continue
            aliases=set(ALIAS.findall(u["quote"]))
            if aliases and aliases<=targets:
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
    message="조회된 문서에서 요청하신 업무와 관련하여 해당 인물이 담당자 또는 작성자로 기재된 기록 "+str(len(sources))+"건을 확인했습니다."
    if len(set(titles))==1:message+="\n\n문서 유형: "+titles[0]
    message+="\n\n아래 문서 목록에서 개별 기록을 확인하실 수 있습니다."
    return dict(message=message,sources=sources)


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
    print("V7_RECORD_LOOKUP_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
