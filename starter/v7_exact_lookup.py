"""Exact-condition document inventory, independent of business domain.
Only explicit value searches; ownership, dates, and additional predicates
remain on the semantic path. Call only with gated and sanitized evidence.
"""
import re

VALUE = r'(?:전화번호|이메일|주소|주민번호|주민등록번호|계좌번호|카드번호)'
# marked_view inserts the type instead of the original value. Repeated type
# words are possible (e.g. '계좌번호가 계좌번호 인 문서 찾아주세요').
LOOKUP = re.compile(r'(?:'+VALUE+r'\s*(?:가|이|는|은|:)?\s*)?'+VALUE+r'\s*(?:인|로|으로|의)?\s*(?:(?:관련(?:된)?\s*)?(?:문서|자료|기록|내역|건)(?:을|를|이)?\s*)?(?:찾아\s*(?:줘|주세요|줄래)|보여\s*(?:줘|주세요)|조회(?:해\s*(?:줘|주세요))?|있(?:어|나요|었나요|습니까|나))?\s*[?.!]*\Z')
ALIAS = re.compile(r'\[D\d+_V\d+\]')


def exact_value_intent(question):
    q=' '.join(question.split())
    types={x.replace('주민등록번호','주민번호') for x in re.findall(VALUE,q)}
    return len(types)==1 and bool(LOOKUP.fullmatch(q))


def exact_value_inventory(question, units):
    if not exact_value_intent(question):
        return None
    groups = {}
    for u in units:
        groups.setdefault(u['doc_id'], []).append(u)
    sources = []
    for doc, rows in groups.items():
        matches = set(rows[0].get('matched_value_aliases', []))
        if not matches or any(not ALIAS.fullmatch(a) for a in matches):
            return None
        if any(u['target_aliases'] or set(u.get('matched_value_aliases', [])) != matches for u in rows):
            return None
        seen = set()
        ids = []
        for u in rows:
            hit = matches & set(ALIAS.findall(u['quote']))
            if hit:
                seen.update(hit)
                ids.append(u['id'])
        if seen != matches or not ids:
            return None
        sources.append(dict(doc_id=doc, evidence_ids=ids, identity_context_ids=[], source_type='LOCAL_EXACT_VALUE_MATCH'))
    if not sources:
        return None
    return dict(message='검색 조건과 일치하는 값이 기재된 문서 '+str(len(sources))+'건을 확인했습니다. 아래 가명처리 문서에서 기록 내용을 확인하실 수 있습니다. 값의 일치만으로 소유자나 실제 업무 수행 여부를 단정하지 않습니다.', sources=sources)


def self_test():
    def u(i, doc, quote, matches, targets=()):
        return dict(id=i, doc_id=doc, quote=quote, matched_value_aliases=matches, target_aliases=list(targets))
    a=[u('S1','A','연락처: [D1_V1](전화번호)',['[D1_V1]']),u('S2','B','연락처: [D2_V2](전화번호)',['[D2_V2]'])]
    assert len(exact_value_inventory('전화번호',a)['sources'])==2
    assert exact_value_intent('계좌번호가 계좌번호 인 문서 찾아주세요')
    assert exact_value_intent('이메일 관련 문서 찾아줘')
    assert not exact_value_intent('주소 전화번호')
    for q in ['이메일 이거 누구 건지 확인 좀','주소 변경 완료된 건','전화번호 관련 문서 중 지난달 건','검색인물1 전화번호','전화번호가 없는 문서']:
        assert exact_value_inventory(q,a) is None
    assert exact_value_inventory('전화번호',[dict(a[0],matched_value_aliases=[])]) is None
    assert exact_value_inventory('전화번호',[dict(a[0],target_aliases=['[D1_P1]'])]) is None
    assert exact_value_inventory('전화번호',[dict(a[0],quote='연락처 없음')]) is None
    print('V7_EXACT_LOOKUP_SELF_TEST_PASS')


if __name__=='__main__':
    self_test()
