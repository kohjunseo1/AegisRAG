"""Frozen EPR18E6 explicit adjacent profile observations, local only."""
import re
TITLES='대표이사 부사장 전무이사 상무이사 수석연구원 책임연구원 선임연구원 주임연구원 연구원 본부장 센터장 실장 부장 차장 과장 대리 주임 사원 팀장 매니저 책임 선임 수석 이사 사장 대표 인턴 교수 박사'.split()
TITLE='(?:'+'|'.join(sorted(TITLES,key=len,reverse=True))+')'
END=r'(?=님|이(?=\s|$)|가(?=\s|$)|은|는|의|에게|께|한테|입니다|드림|[ \t\r\n)\[\],.?!/→:;~]|$)'
ORG=r'(?:[가-힣A-Za-z0-9]{1,20}(?:본부|센터|팀|부|실)(?:팀)?)'
AFTER_TITLE=re.compile(r'^[ \t]*(?:\([ \t]*(?:'+ORG+r'[ \t]*[/·,][ \t]*)?)?('+TITLE+r')'+END)
BEFORE_TITLE=re.compile(r'(?:^|[\s(:,/])('+TITLE+r')[ \t]+$')
AFTER_ORG=re.compile(r'^[ \t]*(?:\([ \t]*|/[ \t]*)?('+ORG+r')(?=[ \t]*(?:[/·,):\r\n]|담당|'+TITLE+r'|$))')
BEFORE_ORG=re.compile(r'(?:^|[\s(:,/])('+ORG+r')[ \t]+$')
TITLE_ORG=re.compile(r'^[ \t]*'+TITLE+r'(?:님)?[ \t]*\([ \t]*('+ORG+r')[ \t]*\)')
CUSTOMER_AFTER=re.compile(r'^[ \t]*고객(?:님|이|은|을|의|께|[ \t,.)]|$)')
CUSTOMER_BEFORE=re.compile(r'(?:고객(?:명|[ \t]*성명|[ \t]*이름)?|신청인|요청자)[ \t]*[:：][ \t]*$')
STAFF_BEFORE=re.compile(r'(?:담당(?:자|[ \t]*직원)?|작성자|응대[ \t]*직원|처리[ \t]*담당)[ \t]*[:：][ \t]*$')
def extract(text,a,b):
    # Exact person span; never search arbitrary windows for a nearby title.
    left=text[max(0,a-64):a];right=text[b:b+64];rank=set();org=set();role=set()
    for p,s in ((AFTER_TITLE,right),(BEFORE_TITLE,left)):
        q=p.search(s)
        if q:rank.add(q.group(1))
    for p,s in ((AFTER_ORG,right),(BEFORE_ORG,left),(TITLE_ORG,right)):
        q=p.search(s)
        if q:
            v=re.sub(r'팀팀$','팀',q.group(1))
            # Generic labels such as '담당팀' are not department identities.
            if v not in {'담당팀','관련팀','처리팀','해당팀','지원팀','내부팀'}:org.add(v)
    if rank or STAFF_BEFORE.search(left):role.add('staff')
    if CUSTOMER_AFTER.search(right) or CUSTOMER_BEFORE.search(left):role.add('customer')
    # Conflicting same-span observations are unknown, not two independent facts.
    return {'rank':rank if len(rank)==1 else set(),'org':org if len(org)==1 else set(),'role':role if len(role)==1 else set()}

def profile(text,a,b):
    if not 0<=a<b<=len(text): raise ValueError("INVALID_SPAN")
    return {k:sorted(v) for k,v in extract(text,a,b).items()}
