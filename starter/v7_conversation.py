"""Bounded, per-login conversation context for explicit follow-ups."""
import re
import time
from collections import OrderedDict

ID=re.compile(r"[A-Za-z0-9_-]{16,80}\Z")
RETRY=re.compile(r"(?:이제\s*)?(?:다시|한\s*번\s*더)\s*(?:검색|조회|알려|보여|확인|답변)(?:해)?(?:\s*(?:줘|주세요|봐|줄래))?\s*[?.!]*\Z")
DETAIL=re.compile(r"(?:그\s*(?:건|고객|기록|문서)(?:의|은|는)?\s*)?(?:적용일|승인일|처리일|접수일|신청일|발급일|날짜|처리\s*상태|심사\s*결과|승인\s*여부|변경\s*한도|기존\s*한도|금액|연회비(?:\s*문의)?)(?:은|는|이|가|도)?\s*(?:언제(?:야|인가요)?|얼마(?:야|인가요)?|어떻게\s*됐(?:어|나요)|뭐(?:야|예요)|알려\s*(?:줘|주세요)|어때|[?])?\s*[?.!]*\Z")

class ConversationMemory:
    def __init__(self,limit=128,ttl=1800):
        self.limit=limit;self.ttl=ttl;self.entries=OrderedDict()

    def resolve(self,key,text,now=None):
        """Return retrieval query, optional focused question and context mode.
        Caller holds a lock, and key is derived from an authenticated session.
        A new standalone request always replaces the previous topic.
        """
        now=time.monotonic() if now is None else now
        for k,(_,ts) in list(self.entries.items()):
            if now-ts>self.ttl:del self.entries[k]
        retry=bool(RETRY.fullmatch(text))
        detail=bool(DETAIL.fullmatch(text))
        if retry or detail:
            if key not in self.entries:return text,None,"NO_CONTEXT"
            base,_=self.entries[key]
            self.entries.move_to_end(key);self.entries[key]=(base,now)
            return base,text if detail else None,"DETAIL" if detail else "RETRY"
        if key is not None:
            self.entries[key]=(text,now);self.entries.move_to_end(key)
            while len(self.entries)>self.limit:self.entries.popitem(last=False)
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
    print("V7_CONVERSATION_SELF_TEST_PASS",flush=True)

if __name__=="__main__":self_test()
