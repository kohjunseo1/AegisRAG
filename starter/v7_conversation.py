"""Bounded, per-login conversation context for explicit follow-ups."""
import re
import time
from collections import OrderedDict

ID=re.compile(r"[A-Za-z0-9_-]{16,80}\Z")
RETRY=re.compile(r"(?:이제\s*)?(?:다시|한\s*번\s*더)\s*(?:검색|조회|알려|보여|확인|답변)(?:해)?(?:\s*(?:줘|주세요|봐|줄래))?\s*[?.!]*\Z")
DETAIL=re.compile(r"(?:그\s*(?:건|고객|기록|문서)(?:의|은|는)?\s*)?(?:적용일|승인일|처리일|접수일|신청일|발급일|날짜|(?:처리|심사|진행|업무|접수|조치|신청|검토)\s*(?:상태|결과)|결과|상태|승인\s*여부|변경\s*한도|기존\s*한도|금액|연회비(?:\s*문의)?)(?:은|는|이|가|도)?\s*(?:언제(?:야|인가요)?|얼마(?:야|인가요)?|어떻게\s*됐(?:어|나요)|뭐(?:야|예요)|알려\s*(?:줘|주세요)|어때|[?])?\s*[?.!]*\Z")

# Explicit source-bound summary follow-ups, not arbitrary conversation history.
# Existing DETAIL predicates remain unchanged.
DETAIL=re.compile(r"(?:"+DETAIL.pattern.removesuffix(r"\Z")+r"|(?:그|해당|위의?)\s*(?:문서(?:들)?|기록(?:들)?|보고서(?:들)?)(?:의)?\s*(?:주요\s*)?내용(?:을|를)?\s*(?:요약|정리)\s*해\s*(?:줘|주세요|줄래요?)\s*[?.!]*\Z)\Z")

# Role questions refer to a record, not automatically to the query person.
# Accept common Korean interrogative endings without broadening to new topics.
ROLE_DETAIL=re.compile(r"(?:그|해당|앞서\s*조회한|방금\s*본|이)?\s*(?:(?:건|문서|기록|신청|사건|고객)(?:의|에서)?\s*)?(?P<role>담당자|담당\s*직원|담당\s*부서|심사역|신청인|대리인|승인자|처리\s*담당자|승인\s*담당자|처리자)(?:(?:의)?\s*이름)?(?:은|는|이|가|도|를|을)?\s*(?:누구(?:야|였어(?:요)?|였나요|였지|인가(?:요)?|인지|였는지)?|어디(?:야|였어(?:요)?|인가요|인지)?|(?:좀\s*)?(?:알려|말해|확인해)\s*(?:줘|주세요|줄래요?|줘요))?\s*[?.!]*\Z")

# These are schema-level field names, not dataset-specific business rules.
PRIVACY_FIELDS={"이름":"person","성명":"person","실명":"person","전화번호":"phone",
    "연락처":"phone","전번":"phone","휴대폰번호":"phone","휴대전화번호":"phone","이메일":"email",
    "주소":"address","주민번호":"rrn","주민등록번호":"rrn","계좌번호":"account","카드번호":"card"}
FIELD_PATTERN="|".join(sorted(PRIVACY_FIELDS,key=len,reverse=True))
PRIVATE_DETAIL=re.compile(r"(?:그\s*(?:사람|고객|직원|인물|분)(?:의|은|는)?\s*)?("+FIELD_PATTERN+r")(?:도|은|는|이|가|을|를)?\s*(?:알려\s*(?:줘|주세요)|보여\s*(?:줘|주세요)|뭐(?:야|예요)|어떻게\s*돼|[?])?\s*[?.!]*\Z")

def private_detail_kind(text):
    match=PRIVATE_DETAIL.fullmatch(text)
    return PRIVACY_FIELDS[match.group(1)] if match else None


# A complete new request can start a topic even while we are asking for a
# clarification. Referring expressions and elliptical fragments may inherit
# context. No explicit "continue" or document-selection command is required.
REFERENCE=re.compile(r"^(?:그(?:\s*(?:사람|분|고객|직원|건|기록|문서|내용|업무|중|때|중에|다음))|해당|앞서|아까|이전|방금|그러면|그럼|그리고|위의|이\s*(?:사람|고객|건|기록|문서|내용))")
STANDALONE=re.compile(r"(?:알려|찾아|검색|조회|확인|정리|설명|요약|보여|말해|비교|분석|검토|확인하|찾아보)(?:\s*(?:해|해\s*줘|해\s*주세요|해줘|해줄래|해주세요|해봐|줘|주세요|줄래|봐|줘요|주실래요))?\s*[.!?]*\Z")
REFINEMENT=re.compile(r"(?:고객|직원|담당자|신청인|회원|대리인|부서|팀|쪽|관련|중|건)(?:\s*(?:말이야|이야|입니다|으로|으로요|이요|요))?\s*[.!?]*\Z")
SENSITIVE_IDENTITY=re.compile(r"개인\s*정보|신상|실명|성명|주민(?:등록)?번호|계좌번호|카드번호|전화번호|연락처|휴대(?:전화|폰)(?:번호)?|이메일|주소|동일인|같은\s*사람|누구(?:야|인가|인지)")
def identity_sensitive(text):
    return bool(SENSITIVE_IDENTITY.search(text or "") or private_detail_kind(text or ""))

def person_request_scope(parts,names):
    """Distinguish person profile requests, explicit record listing and role
    refinements. Role hints must be tied to the named subject or short reply.
    """
    from .v7_person_profile import TITLES
    roles={"고객":"customer","회원":"customer","직원":"staff","임직원":"staff",**{t:t for t in TITLES}}
    labels="|".join(map(re.escape,sorted(roles,key=len,reverse=True)))
    role=None; broad=False
    for part in parts:
        for name in names:
            n=re.escape(name)
            if re.fullmatch(n+r"(?:님)?\s*[?.!]*",part) or re.search(n+r"(?:님|의|에\s*대한)?\s*(?:관련\s*)?(?:정보|신상|프로필|인적\s*사항)(?:\s|$|[?.!])",part):
                broad=True
            match=re.search(r"(?<!\w)("+labels+r")\s+"+n+r"(?![가-힣A-Za-z0-9])|"+n+r"\s*("+labels+r")(?=$|[\s?.!]|님)",part)
            if match:role=roles[match.group(1) or match.group(2)]
        if names and len(part)<=40:
            match=re.fullmatch(r"(?:[가-힣A-Za-z0-9]+\s+){0,4}("+labels+r")(?:님|이요|요|입니다|입니다요|말이야)?\s*[?.!]*",part)
            if match:role=roles[match.group(1)]
    return role,broad


def known_subject_spans(text,known_names):
    """Local exact mention matching, allowing Korean grammatical particles.
    No suffix-only name match and no match embedded inside a different word.
    """
    found=[]
    for n in known_names:
        if not n:continue
        for m in re.finditer(re.escape(n),text,re.I):
            a,b=m.span()
            if a and (text[a-1].isalnum() or text[a-1]=="_"):continue
            tail=text[b:]
            if tail and (tail[0].isalnum() or tail[0]=="_") and not re.match(r"(?:에게서|께서|에게|으로|에서|부터|까지|이랑|하고|이나|와|과|은|는|이|가|을|를|의|도|만|님)(?:$|[^\w])",tail):continue
            found.append((a,b,n))
    return [x for x in found if not any(y[0]<=x[0] and x[1]<=y[1] and (y[0],y[1])!=(x[0],x[1]) for y in found)]

def known_subjects(text,known_names):
    return {n for a,b,n in known_subject_spans(text,known_names)}

def route_turn(text,base,*,pending=False,known_names=()):
    # Exact names from the already scoped local corpus are never transmitted.
    old=known_subjects(base,known_names)
    new=known_subjects(text,known_names)
    if new and (new-old or any(re.fullmatch(re.escape(n)+r"(?:님)?\s*[?.!]*",text) for n in new)):return "NEW_TOPIC"
    if RETRY.fullmatch(text):return "RETRY"
    if DETAIL.fullmatch(text) or PRIVATE_DETAIL.fullmatch(text) or REFERENCE.search(text):return "DETAIL"
    if STANDALONE.search(text):return "NEW_TOPIC"
    if pending or REFINEMENT.search(text):return "REFINE"
    return "NEW_TOPIC"

class ConversationMemory:
    def __init__(self,limit=128,ttl=1800):
        self.limit=limit;self.ttl=ttl;self.entries=OrderedDict();self.pending={};self.citations={};self.subjects={};self.parts={};self.last_status={}

    def discard(self,key):
        self.entries.pop(key,None);self.pending.pop(key,None);self.citations.pop(key,None);self.subjects.pop(key,None);self.parts.pop(key,None);self.last_status.pop(key,None)

    def record_status(self,key,status):
        if key is not None and key in self.entries:self.last_status[key]=status

    def record_subjects(self,key,names):
        if key is not None and key in self.entries:self.subjects[key]=frozenset(names)

    def record_citations(self,key,docs):
        if key is not None and key in self.entries:self.citations[key]=tuple(dict.fromkeys(docs))

    def clarify(self,key,base,docs,now=None):
        if key is None:return
        now=time.monotonic() if now is None else now
        self.entries[key]=(base,now);self.entries.move_to_end(key)
        self.parts.setdefault(key,(base,))
        self.pending[key]=frozenset(docs);self.citations.pop(key,None)
        while len(self.entries)>self.limit:self.discard(next(iter(self.entries)))

    def resolve(self,key,text,now=None,*,known_names=()):
        """Local, bounded context. Never authorize identity from conversation.
        The current standalone request replaces the topic automatically.
        """
        now=time.monotonic() if now is None else now
        for k,(_,ts) in list(self.entries.items()):
            if now-ts>self.ttl:self.discard(k)
        if re.match(r"^새\s*질문\s*[:：]",text):
            self.discard(key);text=re.sub(r"^새\s*질문\s*[:：]\s*","",text)
        if key not in self.entries:
            mode="NO_CONTEXT" if RETRY.fullmatch(text) or DETAIL.fullmatch(text) or PRIVATE_DETAIL.fullmatch(text) or REFERENCE.search(text) else "NEW_TOPIC"
        else:
            base,_=self.entries[key]
            mode=route_turn(text,base,pending=key in self.pending,known_names=known_names)
            if mode in ("DETAIL","RETRY","REFINE"):
                self.entries.move_to_end(key)
                if mode=="REFINE":
                    combined=base+"\n추가 조건: "+text
                    if len(combined)>2000:return base,None,"NO_CONTEXT"
                    self.entries[key]=(combined,now)
                    self.parts[key]=(*self.parts.get(key,(base,)),text)
                    self.citations.pop(key,None)
                    return combined,None,"REFINE"
                self.entries[key]=(base,now)
                return base,text if mode=="DETAIL" else None,mode
        if mode=="NEW_TOPIC" and key is not None:
            self.discard(key)
            self.entries[key]=(text,now);self.entries.move_to_end(key)
            self.parts[key]=(text,)
            while len(self.entries)>self.limit:self.discard(next(iter(self.entries)))
        return text,None,mode


def focused_question(masked_question,focus):
    if focus is None:return masked_question
    return "검색 대상과 업무 맥락: "+masked_question+"\n현재 답변할 질문: "+focus+"\n현재 질문에 먼저 답하고 이전 질문의 나머지 내용은 반복하지 마세요."

def self_test():
    m=ConversationMemory(limit=2,ttl=10)
    a=("session-a","tab-a");b=("session-b","tab-a")
    assert m.resolve(a,"가상 고객 한도 심사 결과",0)[2]=="NEW_TOPIC"
    assert m.resolve(a,"적용일은 언제야?",1)==("가상 고객 한도 심사 결과","적용일은 언제야?","DETAIL")
    assert m.resolve(b,"적용일은 언제야?",2)[2]=="NO_CONTEXT"
    assert m.resolve(a,"다시 알려줘",3)[2]=="RETRY"
    assert m.resolve(a,"다른 고객 카드 발급 결과",4)[2]=="NEW_TOPIC"
    assert m.resolve(a,"승인 여부는?",5)[0]=="다른 고객 카드 발급 결과"
    assert m.resolve(a,"다시 조회해줘",16)[2]=="NO_CONTEXT"
    assert m.resolve(None,"일반 질문",17)[2]=="NEW_TOPIC"
    assert focused_question("검색인물1 업무","적용일은 언제야?").count("검색인물1")==1
    c=ConversationMemory()
    c.resolve(a,"가상민 관련 업무",0)
    c.clarify(a,"가상민 관련 업무",[],0)
    base,_,mode=c.resolve(a,"카드 관련 고객",1)
    assert mode=="REFINE" and "가상민" in base and "카드 관련 고객" in base
    c.record_subjects(a,["가상민"])
    c.record_citations(a,["H1"])
    assert c.parts[a]==("가상민 관련 업무","카드 관련 고객")
    assert c.resolve(a,"승인 여부는?",2)[2]=="DETAIL" and c.citations[a]==("H1",)
    assert c.resolve(a,"처리 결과는?",2)[2]=="DETAIL"
    assert c.resolve(a,"그 사람 전화번호도 알려줘",3)[2]=="DETAIL"
    assert c.resolve(a,"신규 발급 심사 메모 정리해줘",4)[2]=="NEW_TOPIC" and a not in c.citations and a not in c.subjects
    c.clarify(a,"가상민 관련 업무",[],4)
    assert c.resolve(a,"가상연",5,known_names=["가상민","가상연"])[2]=="NEW_TOPIC"
    assert c.resolve(b,"승인 여부는?",5)[2]=="NO_CONTEXT"
    assert ROLE_DETAIL.fullmatch("담당자는 누구였어?")
    assert ROLE_DETAIL.fullmatch("해당 문서의 승인자는 누구였나요?")
    assert ROLE_DETAIL.fullmatch("담당자 이름 알려줘")
    assert not ROLE_DETAIL.fullmatch("신규 발급 담당자 검색해줘")
    assert private_detail_kind("그 사람 전화번호도 알려줘")=="phone"
    assert identity_sensitive("가상민 연락처")
    assert not identity_sensitive("카드 이용한도 심사")
    assert known_subjects("가상민",["상민","가상민"])=={"가상민"}
    assert person_request_scope(["가상민 정보"],["가상민"])==(None,True)
    assert person_request_scope(["가상민"],["가상민"])==(None,True)
    assert route_turn("가상민","가상민 관련 업무",pending=True,known_names=["가상민"])=="NEW_TOPIC"
    assert person_request_scope(["가상민 정보","고객"],["가상민"])==("customer",True)
    assert person_request_scope(["가상민 정보","과장"],["가상민"])==("과장",True)
    assert person_request_scope(["가상민 이름이 나오는 문서 찾아줘"],["가상민"])==(None,False)
    print("V7_CONVERSATION_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
