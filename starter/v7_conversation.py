"""Bounded, per-login conversation context for explicit follow-ups."""
import re
import time
from collections import OrderedDict

ID=re.compile(r"[A-Za-z0-9_-]{16,80}\Z")
RETRY=re.compile(r"(?:이제\s*)?(?:다시|한\s*번\s*더)\s*(?:검색|조회|알려|보여|확인|답변)(?:해)?(?:\s*(?:줘|주세요|봐|줄래))?\s*[?.!]*\Z")
DETAIL=re.compile(r"(?:그\s*(?:건|고객|기록|문서)(?:의|은|는)?\s*)?(?:적용일|승인일|처리일|접수일|신청일|발급일|날짜|처리\s*상태|심사\s*결과|승인\s*여부|변경\s*한도|기존\s*한도|금액|연회비(?:\s*문의)?)(?:은|는|이|가|도)?\s*(?:언제(?:야|인가요)?|얼마(?:야|인가요)?|어떻게\s*됐(?:어|나요)|뭐(?:야|예요)|알려\s*(?:줘|주세요)|어때|[?])?\s*[?.!]*\Z")


# These are schema-level field names, not dataset-specific business rules.
PRIVACY_FIELDS={"이름":"person","성명":"person","실명":"person","전화번호":"phone",
    "연락처":"phone","휴대폰번호":"phone","휴대전화번호":"phone","이메일":"email",
    "주소":"address","주민번호":"rrn","주민등록번호":"rrn","계좌번호":"account","카드번호":"card"}
FIELD_PATTERN="|".join(sorted(PRIVACY_FIELDS,key=len,reverse=True))
PRIVATE_DETAIL=re.compile(r"(?:그\s*(?:사람|고객|직원|인물|분)(?:의|은|는)?\s*)?("+FIELD_PATTERN+r")(?:도|은|는|이|가|을|를)?\s*(?:알려\s*(?:줘|주세요)|보여\s*(?:줘|주세요)|뭐(?:야|예요)|어떻게\s*돼|[?])?\s*[?.!]*\Z")

def private_detail_kind(text):
    match=PRIVATE_DETAIL.fullmatch(text)
    return PRIVACY_FIELDS[match.group(1)] if match else None

class ConversationMemory:
    def __init__(self,limit=128,ttl=1800):
        self.limit=limit;self.ttl=ttl;self.entries=OrderedDict();self.pending={};self.selected={};self.citations={}

    def discard(self,key):
        self.entries.pop(key,None);self.pending.pop(key,None);self.selected.pop(key,None);self.citations.pop(key,None)

    def record_citations(self,key,docs):
        if key is not None and key in self.entries:self.citations[key]=tuple(dict.fromkeys(docs))

    def clarify(self,key,base,docs,now=None):
        if key is None:return
        now=time.monotonic() if now is None else now
        self.entries[key]=(base,now);self.entries.move_to_end(key)
        self.pending[key]=frozenset(docs);self.selected.pop(key,None);self.citations.pop(key,None)
        while len(self.entries)>self.limit:self.discard(next(iter(self.entries)))

    def resolve(self,key,text,now=None):
        """Return retrieval query, optional focused question and context mode.
        Caller holds a lock, and key is derived from an authenticated session.
        A new standalone request always replaces the previous topic.
        """
        now=time.monotonic() if now is None else now
        for k,(_,ts) in list(self.entries.items()):
            if now-ts>self.ttl:self.discard(k)
        if re.match(r"^새\s*질문\s*[:：]",text):
            self.discard(key);text=re.sub(r"^새\s*질문\s*[:：]\s*","",text)
        if key in self.pending:
            base,_=self.entries[key]
            match=re.fullmatch(r"문서\s+([A-Za-z0-9_-]{1,40})\s*(?:선택)?[.!?]*",text)
            if match:
                doc=match.group(1)
                if doc not in self.pending[key]:return base,None,"CLARIFY_INVALID_SELECTION"
                self.selected[key]=doc;self.pending.pop(key,None)
                self.entries[key]=(base,now)
                return base,None,"CLARIFY_SELECT"
            # A response to our question cannot silently become a broad new query.
            # Keep original subject and let the full local gate evaluate new constraints.
            combined=base+" / 추가 조건: "+text
            if len(combined)>2000:return base,None,"CLARIFY_INVALID_SELECTION"
            self.entries[key]=(combined,now);self.entries.move_to_end(key)
            return combined,None,"CLARIFY_REPLY"
        retry=bool(RETRY.fullmatch(text))
        detail=bool(DETAIL.fullmatch(text) or PRIVATE_DETAIL.fullmatch(text))
        if retry or detail:
            if key not in self.entries:return text,None,"NO_CONTEXT"
            base,_=self.entries[key]
            self.entries.move_to_end(key);self.entries[key]=(base,now)
            return base,text if detail else None,"DETAIL" if detail else "RETRY"
        if key is not None:
            self.pending.pop(key,None);self.selected.pop(key,None);self.citations.pop(key,None)
            self.entries[key]=(text,now);self.entries.move_to_end(key)
            while len(self.entries)>self.limit:self.discard(next(iter(self.entries)))
        return text,None,"NEW_TOPIC"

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
    c.resolve(a,"가상민 관련 업무",0);c.clarify(a,"가상민 관련 업무",["H1","H2"],0)
    base,_,mode=c.resolve(a,"카드 관련 고객.",1)
    assert mode=="CLARIFY_REPLY" and "가상민" in base and "카드 관련 고객" in base
    c.clarify(a,base,["H1","H2"],1)
    assert c.resolve(b,"문서 H1 선택",2)[2]=="NEW_TOPIC"
    assert c.resolve(a,"문서 H9 선택",2)[2]=="CLARIFY_INVALID_SELECTION"
    assert c.resolve(a,"문서 H1 선택",3)[2]=="CLARIFY_SELECT" and c.selected[a]=="H1"
    c.record_citations(a,["H1"])
    assert c.resolve(a,"승인 여부는?",4)[2]=="DETAIL" and c.selected[a]=="H1" and c.citations[a]==("H1",)
    assert c.resolve(a,"그 사람 전화번호도 알려줘",4)[2]=="DETAIL"
    assert private_detail_kind("그 사람 전화번호도 알려줘")=="phone"
    assert private_detail_kind("카드 이용한도 심사") is None
    assert c.resolve(a,"새 질문: 다른 업무",5)[2]=="NEW_TOPIC" and a not in c.selected
    print("V7_CONVERSATION_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
