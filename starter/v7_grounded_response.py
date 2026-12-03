"""Masked, source-extractive response safety layer. Not an authorization layer."""
import re
from collections import defaultdict

ALIAS = re.compile(r'\[\[(?:P|A|Q)\d+\]\]')
TOKEN = re.compile(r'<[A-Z_]+_[0-9a-f]{24}>')
STOP = frozenset('고객 고객님 직원 사람 이름 문서 자료 기록 내용 정보 관련 확인 부탁 조회 검색 결과 경우 건들 어떤 누구 알려주세요 찾아주세요 정리해주세요 보여줘 어떻게 했는지 있었는지 뭐였지 이거 그거 있잖아 씨가 맡았던'.split())

def terms(question):
    out=set()
    for w in re.findall(r'[가-힣A-Za-z0-9]{2,}', ALIAS.sub(' ',question)):
        w=w.casefold()
        if w in STOP:continue
        out.add(w)
        for suffix in ('님께서','에게서','으로','에서','에게','님이','님은','라고','다고','까지','부터','로','에','을','를','은','는','이','가','의','도'):
            if w.endswith(suffix) and len(w)-len(suffix)>=2:
                stem=w[:-len(suffix)]
                if stem not in STOP:out.add(stem)
                break
    return out

def safe_line(s):
    return isinstance(s,str) and bool(s.strip()) and not TOKEN.search(s) and '[[' not in ALIAS.sub('',s) and ']]' not in ALIAS.sub('',s)

def matched_lines(d):
    lines=d['text'].splitlines();indices=set()
    for m in d.get('matching_occurrences',[]):
        idx=m.get('line_number');occ=m.get('occurrence')
        if type(idx) is int and 1<=idx<=len(lines) and isinstance(occ,str) and ALIAS.fullmatch(occ) and occ in lines[idx-1] and safe_line(lines[idx-1]):
            indices.add(idx-1)
    return lines,sorted(indices)

def is_record_row(line):
    return line.count('|')>=2 and bool(re.search(r'\[\[P\d+\]\]',line))

def row_risk(payload, restrict_ids=None):
    if len(payload.get('query_placeholders',[]))!=1 or payload['query_placeholders'][0]['label']!='person':return False
    return any(sum(is_record_row(x) for x in d['text'].splitlines())>=2 and any(is_record_row(lines[i]) for i in idx)
               for d in payload['documents'] if restrict_ids is None or d['document_id'] in restrict_ids for lines,idx in [matched_lines(d)])

def rank_evidence(payload,*,rows_only=False,restrict_ids=None):
    qs=terms(payload['question']);out=[]
    for rank,d in enumerate(payload['documents']):
        if restrict_ids is not None and d['document_id'] not in restrict_ids:continue
        lines,idx=matched_lines(d)
        scoped_rows=bool(sum(is_record_row(x) for x in lines)>=2 and any(is_record_row(lines[i]) for i in idx))
        if rows_only or scoped_rows:
            idx=[i for i in idx if is_record_row(lines[i])]
            windows=[[i] for i in idx]
        elif idx:
            nonempty=[i for i,x in enumerate(lines) if safe_line(x)]
            windows=[]
            for i in idx:
                pos=nonempty.index(i)
                windows.append(nonempty[max(0,pos-2):pos+3])
        elif not payload.get('query_placeholders') or d.get('matching_region_count',0)>0:
            windows=[[i for i,x in enumerate(lines) if safe_line(x)][:5]]
        else:
            windows=[]
        for window in windows:
            if not window:continue
            quote='\n'.join(lines[i] for i in window)
            if len(quote)>1800:continue
            focus=' '.join(lines[i] for i in window if i in idx) or quote
            heading=next((x for x in lines if safe_line(x)), '') if not (rows_only or scoped_rows) else ''
            hits={t for t in qs if t in (focus+' '+heading).casefold()}
            score=sum(len(t) for t in hits)
            focus_score=sum(len(t) for t in qs if t in focus.casefold())
            out.append(dict(document_id=d['document_id'],quote=quote,line_numbers=[i+1 for i in window],
                partial=bool(d.get('partial_condition')),matched_terms=sorted(hits),score=score,focus_score=focus_score,rank=rank))
    out.sort(key=lambda r:(-r['score'],-r['focus_score'],r['partial'],r['rank'],r['line_numbers']))
    best=[];seen=set()
    for r in out:
        if r['document_id'] not in seen:best.append(r);seen.add(r['document_id'])
    return best

def extractive_response(payload,reason,*,rows_only=False,restrict_ids=None,limit=4):
    evidence=rank_evidence(payload,rows_only=rows_only,restrict_ids=restrict_ids)
    if not evidence:return None
    if (rows_only or reason in ('TABLE_ROW_SCOPE','DOCUMENT_LIST_RELEVANCE_UNCERTAIN')) and evidence[0]['score']>0:
        displayed=[r for r in evidence if r['score']==evidence[0]['score']][:limit]
    else:displayed=evidence[:limit]
    lines=['자동으로 내용을 종합해 확정하기 어려워, 현재 검색 문서에서 직접 확인할 수 있는 근거를 안내드립니다.']
    if reason=='DOCUMENT_LIST_RELEVANCE_UNCERTAIN':lines=['검색 후보 중 질문에 사용된 표현과 직접 일치하는 근거를 우선 안내드립니다. 다른 후보는 추가 확인이 필요합니다.']
    if rows_only or reason=='TABLE_ROW_SCOPE':lines=['검색 대상이 실제로 등장하는 기록 중 우선 확인할 근거입니다. 아래는 문서의 기재 내용이며 전체 조건 일치나 동일 인물을 확정한 결과는 아닙니다.']
    for r in displayed:
        lines.append(f"[{r['document_id']}]"+(' (일부 조건 일치)' if r['partial'] else '')+'\n'+r['quote'])
    remaining=len(payload['documents'])-len(displayed)
    if remaining>0:lines.append(f'이 외 검색 후보 {remaining}건은 별도 문서 목록에서 확인할 수 있습니다.')
    lines.append('특정 문서의 상세 내용이나 처리 결과를 더 확인하시겠어요?')
    return dict(answer='\n\n'.join(lines),source_ids=[],used_document_ids=[],status='EXTRACTIVE_EVIDENCE',reason=reason,
        excerpt_source_ids=[r['document_id'] for r in displayed],excerpts=displayed,restore_authorized=False)

def repeated_group_aliases(payload, answer, ids):
    used=set(ALIAS.findall(answer));groups=defaultdict(set)
    for d in payload['documents']:
        if d['document_id'] not in ids:continue
        for g in d.get('local_person_groups',[]):
            if g['state']=='ER_HYPOTHESIS':groups[g['group']].update(used.intersection(g['mentions']))
    return any(len(a)>1 for a in groups.values())

def protect_generated(payload,obj):
    ids=obj.get('source_ids',[])
    if obj.get('kind')=='FACTS' and row_risk(payload,set(ids)):
        return 'TABLE_ROW_SCOPE'
    if obj.get('kind')=='FACTS' and (len(ids)>1 or repeated_group_aliases(payload,obj.get('answer',''),ids)):
        return 'FACTS_ATTRIBUTION_RISK'
    if obj.get('kind')=='DOCUMENT_LIST' and len(ids)>1:
        evidence=rank_evidence(payload,restrict_ids=set(ids))
        if len(evidence)>1 and evidence[0]['score']>0 and evidence[0]['score']>evidence[-1]['score']:
            return 'DOCUMENT_LIST_RELEVANCE_UNCERTAIN'
    return None

def self_test():
    p=dict(question='[[Q1]] 환불 상태 알려줘',query_placeholders=[dict(alias='[[Q1]]',label='person')],documents=[
        dict(document_id='D1',text='기록\n[[P1]] | 환불 | 진행 중\n[[P2]] | 배송 | 완료',partial_condition=False,matching_occurrences=[dict(line_number=2,occurrence='[[P1]]')]),
        dict(document_id='D2',text='기록\n[[P3]] | 배송 | 진행 중\n[[P4]] | 환불 | 완료',partial_condition=False,matching_occurrences=[dict(line_number=2,occurrence='[[P3]]')])])
    reason=protect_generated(p,dict(kind='FACTS',source_ids=['D1','D2'],answer='테스트'))
    assert reason=='TABLE_ROW_SCOPE'
    out=extractive_response(p,reason)
    assert out['excerpt_source_ids']==['D1'] and not out['source_ids'] and not out['restore_authorized']
    assert out['excerpts'][0]['quote']==p['documents'][0]['text'].splitlines()[1]
    assert '[[P2]]' not in out['answer'] and '[[P4]]' not in out['answer']
    assert extractive_response(dict(p,documents=[]),'NO_CANDIDATES') is None
    assert not safe_line('<PERSON_1234567890abcdef12345678>')
    print('V7_GROUNDED_RESPONSE_SELF_TEST_PASS',flush=True)

if __name__=='__main__':self_test()
