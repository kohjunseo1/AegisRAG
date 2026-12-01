"""Explicit typed-record lookup over already gated, sanitized evidence.

The VOC family is a configurable domain convention, not an identity decision.
Other document types stay search candidates; unsupported layouts or intents
fall back to the ordinary answer path. No Gold, query IDs, or document IDs.
"""
import re
from collections import defaultdict

# Intent must explicitly request a complaint-record family, not all activity.
PERSON = r"검색인물1\s*(?:고객(?:이랑|과|의|은|님)?|님(?:의)?)?\s*"
FAMILY = r"(?:불만\s*접수(?:\s*처리)?|VOC|고객\s*불만\s*접수)"
LOOKUP = r"\s*(?:관련\s*)?(?:문서|기록|내역|건|자료)\s*(?:좀\s*)?(?:혹시\s*)?(?:있으면\s*)?(?:있나요|있습니까|있어|있나|보여\s*(?:줘|주세요)|찾아\s*(?:줘|주세요|줄래)|알려\s*(?:줘|주세요)|조회(?:해\s*(?:줘|주세요))?)?\s*[?.!]*"
PREFACE = r"(?:오늘|내일|곧)\s*" + PERSON + r"\s*통화\s*예정(?:이라|이어서)\s*미리\s*(?:보려고\s*하는데|확인하려고\s*하는데)\s*,\s*"
INTENT = re.compile(r"(?:" + PERSON + FAMILY + LOOKUP + r"|" + PREFACE + FAMILY + LOOKUP + r")\Z", re.I)
TITLE = re.compile(r"(?:주간\s+|월간\s+)?(?:VOC\s*(?:요약|기록|접수\s*내역)|고객\s*불만\s*접수\s*(?:기록|내역))\s*(?:\((?P<date>\d{4}(?:[-./]\d{1,2}[-./]\d{1,2}|년\s*\d{1,2}월\s*\d{1,2}일))\))?\s*\Z", re.I)
FAMILY_TITLE = re.compile(r"VOC|불만\s*접수", re.I)
ALIAS = re.compile(r"\[D\d+_[PV]\d+\](?:\([^)]*\))?")
SUBJECT = re.compile(r"(\[D\d+_P\d+\])(?:\(인물\))?\s*(?:고객|님|회원|신청인)?\Z")
RECORD_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*-\d+\Z")
NOTE = re.compile(r"특이사항\s*[:：]\s*(\[D\d+_P\d+\])(?:\(인물\))?\s*(?:고객|님|회원)?(?:은|는|이|가)?\s*(.+)\Z")
SAFE_FIELD = re.compile(r"[가-힣A-Za-z0-9\s·,./()~%+!?;:’'\-]+\Z")


def safe_field(s):
    return bool(s and len(s)<=240 and SAFE_FIELD.fullmatch(s) and not ALIAS.search(s))


def complaint_records(question, units, *, documents=None):
    """Return exact row facts and citations or None. No LLM or free-text facts."""
    q=" ".join(question.split())
    if not INTENT.fullmatch(q):return None
    groups=defaultdict(list)
    for u in units:groups[u['doc_id']].append(u)
    sources=[];blocks=[];record_count=0
    texts={d['doc_id']:d['text'] for d in (documents or [])}
    for doc, rows in groups.items():
        title=rows[0]['quote'].strip()
        if not FAMILY_TITLE.search(title):continue
        m=TITLE.fullmatch(title)
        # A matching family with an unfamiliar format must not be silently lost.
        if not m:return None
        targets=set(rows[0]['target_aliases'])
        if not targets or any(set(u['target_aliases'])!=targets for u in rows):return None
        records=[];notes=[];table_count=0;seen_ids=set()
        # Retain only continuations from the very same source line as an
        # explicitly target-bound note; sentence adjacency alone is insufficient.
        continuations={}
        for line in texts.get(doc,'').splitlines():
            parts=[p.strip() for p in re.split(r'(?<=[.!?。])\s+',line) if p.strip()]
            if len(parts)>1 and NOTE.fullmatch(parts[0]):
                if parts[0] in continuations:return None
                continuations[parts[0]]=parts[1:]
        by_quote=defaultdict(list)
        for u in rows:by_quote[u['quote'].strip()].append(u)
        for u in rows[1:]:
            quote=u['quote'].strip()
            if '|' in quote:
                fields=[x.strip() for x in quote.split('|')]
                if len(fields)!=4 or not RECORD_ID.fullmatch(fields[0]):return None
                subj=SUBJECT.fullmatch(fields[1])
                if not subj or fields[0] in seen_ids:return None
                seen_ids.add(fields[0]);table_count+=1
                if subj.group(1) not in targets:continue
                if not all(safe_field(x) for x in fields[2:]):return None
                records.append((u['id'],fields[2],fields[3]))
            else:
                note=NOTE.fullmatch(quote)
                if note and note.group(1) in targets:
                    if not safe_field(note.group(2)):return None
                    notes.append((u['id'],note.group(2)))
                    for part in continuations.get(quote,[]):
                        matching=by_quote.get(part,[])
                        if len(matching)!=1:return None
                        # Generalize the explicitly recorded handler's name,
                        # not their action, tense, or completion status.
                        rendered=re.sub(r'^담당(?:자)?\s*\[D\d+_P\d+\](?:\(인물\))?\s*(?:이|가)\s+', '담당자가 ',part)
                        if not safe_field(rendered):return None
                        notes.append((matching[0]['id'],rendered))
        if not table_count or not records:return None
        # Date belongs to the document heading, not necessarily the incident.
        date=m.group('date') or '미기재'
        lines=['문서 기준일: '+date]
        lines.extend('- '+issue+' / '+state for _,issue,state in records)
        lines.extend('문서 특이사항: '+note for _,note in notes)
        ids=[rows[0]['id']]+[i for i,*_ in records]+[i for i,_ in notes]
        sources.append(dict(doc_id=doc,evidence_ids=ids,
                            identity_context_ids=[i for i,*_ in records],source_type='LOCAL_TYPED_RECORD'))
        blocks.append('\n'.join(lines));record_count+=len(records)
    if not sources:return None
    message='조회된 문서에서 해당 고객의 정형 불만 접수 기록 '+str(record_count)+'건을 확인했습니다.\n\n'+'\n\n'.join(blocks)
    return dict(message=message,sources=sources)


def self_test():
    def u(i,d,q,t):return dict(id=str(i),doc_id=d,quote=q,target_aliases=t)
    t=['[D1_P1]'];a=[u(1,'A','주간 VOC 요약 (2026-03-01)',t),u(2,'A','VOC-1 | [D1_P1](인물) 고객 | 문의 유형 A | 처리 중',t),u(3,'A','VOC-2 | [D1_P2](인물) 고객 | 문의 유형 B | 처리 완료',t),u(4,'A','특이사항: [D1_P1](인물) 고객은 동일 건 재문의.',t),u(5,'B','분쟁 조정 의견서',['[D2_P1]'])]
    q='검색인물1 님 불만 접수 처리 건 혹시 있나요?'
    x=complaint_records(q,a)
    assert x and [r['doc_id'] for r in x['sources']]==['A'] and '문의 유형 B' not in x['message']
    assert x['sources'][0]['evidence_ids']==['1','2','4']
    assert complaint_records('내일 검색인물1 고객이랑 통화 예정이라 미리 보려고 하는데, 불만 접수 처리 관련 문서 있으면 보여줘',a)
    for bad in ('전체 VOC 기록',q+' 금액도 알려줘',q.replace('불만','지난달 불만'),q.replace('있나요','없나요'),q.replace('검색인물1','검색인물2')):
        assert complaint_records(bad,a) is None
    assert complaint_records(q,a+[u(6,'C','주간 VOC 요약 (2026-03-01)',['[D3_P1]'])]) is None
    assert complaint_records(q,[dict(x,target_aliases=[]) for x in a]) is None
    assert complaint_records(q,[*a[:1],dict(a[1],quote=a[1]['quote']+' [D1_V1](전화번호)'),*a[2:]]) is None
    extra=u(7,'A','담당 [D1_P3](인물)이 직접 회신 예정.',t)
    b=[*a[:4],extra,a[4]]
    raw=[dict(doc_id='A',text='\n'.join(x['quote'] for x in a[:3])+'\n'+a[3]['quote']+' '+extra['quote'])]
    result=complaint_records(q,b,documents=raw)
    assert result and '담당자가 직접 회신 예정.' in result['message'] and '7' in result['sources'][0]['evidence_ids']
    raw[0]['text']=raw[0]['text'].replace(' '+extra['quote'],'\n'+extra['quote'])
    assert '회신 예정' not in complaint_records(q,b,documents=raw)['message']
    print('V7_TYPED_RECORDS_SELF_TEST_PASS',flush=True)

if __name__=='__main__':self_test()
