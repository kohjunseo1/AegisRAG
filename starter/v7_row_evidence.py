"""Target-aware projection for explicit person-column tables.

Only remove rows when the table structure itself establishes the subject.
Prose, headers, malformed/mixed tables, and multi-person rows stay unchanged.
No query ID, document ID, name, or benchmark-specific topic rules.
"""
import re
from collections import defaultdict

ALIAS = re.compile(r'\[D\d+_P\d+\]')
SUBJECT = re.compile(r'\s*\[D\d+_P\d+\](?:\(인물\))?\s*(?:고객|님|직원|회원|신청인|신청자|담당자|상담사|대리인)?\s*\Z')


def project_rows(units):
    """Return the original evidence IDs, minus clearly unrelated table rows.

    Restrict only tables with >=2 consistent rows and a single explicit person
    column. Keep all non-table units and all rows with multiple people.
    Never remove a complete document from the candidate inventory.
    """
    groups = defaultdict(list)
    for u in units:
        groups[u['doc_id']].append(u)
    omit = set()
    for rows in groups.values():
        targets = set(rows[0]['target_aliases'])
        if not targets or any(set(u['target_aliases']) != targets for u in rows):
            continue
        # Group only consecutive rows with the same field count and subject
        # column. A change in layout ends the table, including prose/header.
        run = []
        signature = None
        def flush():
            if len(run) < 2 or not any(p in targets for _, p, _ in run):
                return
            for u, subject, people in run:
                if subject not in targets and people == {subject}:
                    omit.add(u['id'])
        for u in rows:
            fields = u['quote'].split('|')
            subjects = [(i, ALIAS.search(f).group()) for i, f in enumerate(fields)
                        if SUBJECT.fullmatch(f)]
            if len(fields) < 3 or len(subjects) != 1:
                flush(); run = []; signature = None
                continue
            i, subject = subjects[0]
            sig = (len(fields), i)
            if signature != sig:
                flush(); run = []; signature = sig
            run.append((u, subject, set(ALIAS.findall(u['quote']))))
        flush()
    return [u for u in units if u['id'] not in omit], len(omit)


def self_test():
    def u(i, q, target=('[D1_P2]',), doc='A'):
        return dict(id=str(i),doc_id=doc,quote=q,target_aliases=list(target))
    a=[u(1,'업무 요약'),u(2,'1 | [D1_P1](인물) 고객 | 오류 | 완료'),
       u(3,'2 | [D1_P2](인물) 고객 | 문의 | 처리 중'),
       u(4,'3 | [D1_P3](인물) 고객 | 취소 | 완료'),
       u(5,'특이사항: [D1_P2](인물) 고객의 문의'),u(6,'담당 [D1_P3](인물) 회신 예정')]
    b,n=project_rows(a)
    assert n==2 and [x['id'] for x in b]==['1','3','5','6']
    assert project_rows(a[:2])==(a[:2],0)
    assert project_rows([dict(x,target_aliases=[]) for x in a])[1]==0
    mixed=[*a[:3],u(4,'3 | [D1_P3](인물) 고객 | [D1_P2](인물) 확인 | 완료')]
    assert '4' in {x['id'] for x in project_rows(mixed)[0]}
    assert project_rows([a[0],a[1],a[4],a[2]])[1]==0
    assert project_rows([a[0],a[1],dict(a[2],doc_id='B')])[1]==0
    print('V7_ROW_EVIDENCE_SELF_TEST_PASS',flush=True)

if __name__ == '__main__':
    self_test()
