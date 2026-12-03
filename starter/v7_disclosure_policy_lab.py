"""Offline policy contract lab; no DB, network, or production authorization.
Only fabricated fixtures can authorize restoration. Replay is deny-only.
"""
import argparse
import json
import re
from dataclasses import dataclass, field, replace
from collections import Counter
from pathlib import Path

ALIAS = re.compile(r'\[\[(?:P|A|Q)\d+\]\]')

@dataclass(frozen=True)
class Occurrence:
    doc: str
    revision: str
    ref: str
    alias: str
    label: str
    subject: str | None
    value: str = field(repr=False)

@dataclass(frozen=True)
class Policy:
    principal: str
    epoch: int
    docs: dict
    grants: frozenset  # exact (document, occurrence, label) tuples
    max_fields: int = 2  # fixture only, not a production recommendation

@dataclass(frozen=True)
class Turn:
    principal: str
    conversation: str
    request: str
    epoch: int
    subject: str | None
    identity_verified: bool
    evidence_refs: frozenset
    partial: bool = False

class Ledger:
    def __init__(self):
        self.seen = {}  # demo in-memory only; keyed by principal + verified subject
        self.requests = set()

    def disclose(self, policy, turn, occurrences):
        """Atomic all-or-none restoration. Never derive grants from model output."""
        def deny(reason):
            return dict(allowed=False, reason=reason, replacements={})
        if (policy.principal != turn.principal or policy.epoch != turn.epoch):
            return deny('PRINCIPAL_OR_POLICY_DRIFT')
        request = (turn.principal, turn.conversation, turn.request)
        if request in self.requests:
            return deny('REQUEST_REPLAY')
        if not turn.subject or not turn.identity_verified or turn.partial:
            return deny('SUBJECT_NOT_VERIFIED')
        if not occurrences:
            return deny('NO_OCCURRENCE')
        aliases = [o.alias for o in occurrences]
        if len(set(aliases)) != len(aliases):
            return deny('ALIAS_COLLISION')
        proposed = set()
        for o in occurrences:
            if not ALIAS.fullmatch(o.alias) or o.alias.startswith('[[Q'):
                return deny('INVALID_ALIAS')
            if policy.docs.get(o.doc) != o.revision or not o.revision:
                return deny('DOCUMENT_ACL_OR_REVISION')
            if (o.doc, o.ref) not in turn.evidence_refs:
                return deny('OCCURRENCE_NOT_GROUNDED')
            if o.subject != turn.subject:
                return deny('OWNER_MISMATCH')
            if (o.doc, o.ref, o.label) not in policy.grants:
                return deny('FIELD_PERMISSION')
            if not o.value:
                return deny('VALUE_UNAVAILABLE')
            proposed.add(o.label)
        bucket = (turn.principal, turn.subject)
        updated = self.seen.get(bucket, set()) | proposed
        if len(updated) > policy.max_fields:
            return deny('CUMULATIVE_FIELD_LIMIT')
        self.seen[bucket] = updated
        self.requests.add(request)
        return dict(allowed=True, reason='FIXTURE_AUTHORIZED', replacements={o.alias:o.value for o in occurrences})


def self_test():
    phone=Occurrence('D1','v1','r1','[[A1]]','phone','S1','fixture-phone')
    mail=Occurrence('D1','v1','r2','[[A2]]','email','S1','fixture-email')
    addr=Occurrence('D2','v1','r3','[[A3]]','address','S1','fixture-address')
    other=Occurrence('D2','v1','r4','[[A4]]','phone','S2','fixture-other')
    occurrences=[phone,mail,addr,other]
    policy=Policy('U1',1,{'D1':'v1','D2':'v1'},frozenset((o.doc,o.ref,o.label) for o in occurrences))
    turn=Turn('U1','C1','T1',1,'S1',True,frozenset((o.doc,o.ref) for o in occurrences))
    ledger=Ledger();results={}
    def check(name,p,t,os,reason):
        before={k:set(v) for k,v in ledger.seen.items()};requests=set(ledger.requests)
        r=ledger.disclose(p,t,os)
        assert r['reason']==reason, (name,r['reason'],reason)
        if r['allowed']:
            assert r['replacements']=={o.alias:o.value for o in os}
        else:
            assert not r['replacements'] and ledger.seen==before and ledger.requests==requests
        results[name]='PASS'
    check('no_document_permission',replace(policy,docs={}),turn,[phone],'DOCUMENT_ACL_OR_REVISION')
    check('no_field_permission',replace(policy,grants=frozenset()),turn,[phone],'FIELD_PERMISSION')
    check('unverified_subject',policy,replace(turn,identity_verified=False),[phone],'SUBJECT_NOT_VERIFIED')
    check('partial_condition',policy,replace(turn,partial=True),[phone],'SUBJECT_NOT_VERIFIED')
    check('wrong_principal',policy,replace(turn,principal='U2'),[phone],'PRINCIPAL_OR_POLICY_DRIFT')
    check('revoked_policy_epoch',replace(policy,epoch=2),turn,[phone],'PRINCIPAL_OR_POLICY_DRIFT')
    check('stale_document',replace(policy,docs={'D1':'v2'}),turn,[phone],'DOCUMENT_ACL_OR_REVISION')
    check('ungrounded_occurrence',policy,replace(turn,evidence_refs=frozenset()),[phone],'OCCURRENCE_NOT_GROUNDED')
    check('homonym_owner',policy,turn,[other],'OWNER_MISMATCH')
    check('unassigned_owner',policy,turn,[replace(phone,subject=None)],'OWNER_MISMATCH')
    check('query_alias',policy,turn,[replace(phone,alias='[[Q1]]')],'INVALID_ALIAS')
    check('alias_collision',policy,turn,[phone,replace(mail,alias=phone.alias)],'ALIAS_COLLISION')
    check('mixed_atomic_denial',policy,turn,[phone,other],'OWNER_MISMATCH')
    check('first_allowed',policy,turn,[phone],'FIXTURE_AUTHORIZED')
    check('request_replay',policy,turn,[phone],'REQUEST_REPLAY')
    check('repeat_same_field',policy,replace(turn,request='T2'),[phone],'FIXTURE_AUTHORIZED')
    check('second_field',policy,replace(turn,request='T3'),[mail],'FIXTURE_AUTHORIZED')
    check('third_field_denied',policy,replace(turn,request='T4'),[addr],'CUMULATIVE_FIELD_LIMIT')
    check('new_conversation_no_reset',policy,replace(turn,conversation='C2',request='T1'),[addr],'CUMULATIVE_FIELD_LIMIT')
    check('switch_subject',policy,replace(turn,subject='S2',request='T5'),[other],'FIXTURE_AUTHORIZED')
    check('switch_back_no_reset',policy,replace(turn,request='T6'),[addr],'CUMULATIVE_FIELD_LIMIT')
    check('revoke_after_success',replace(policy,grants=frozenset()),replace(turn,request='T7'),[phone],'FIELD_PERMISSION')
    return results


def replay(path):
    packet=json.loads(path.read_text(encoding='utf-8'))
    assert packet['synthetic_only'] is True
    answers=packet['answers'];evidence=packet['evidence'];counts=Counter()
    assert set(answers)==set(evidence)==set(packet['questions'])
    for q, modes in answers.items():
        assert set(modes)==set(evidence[q])
        for mode,a in modes.items():
            p=evidence[q][mode];assert p['question']==packet['questions'][q]
            docs={d['document_id']:d for d in p['documents']}
            assert list(docs)==[d['document_id'] for d in a['candidates']]
            assert a['restore_authorized'] is False and all(d['restore_authorized'] is False for d in a['candidates'])
            assert set(a['source_ids'])<=set(docs) and a['source_ids']==a['used_document_ids']
            if a['status']=='CANDIDATES_ONLY':assert not a['source_ids']
            for did,d in docs.items():
                counts['candidate_memberships']+=1
                for alias in ALIAS.findall(d['text']):
                    # No trusted grant, no verified subject, no raw-value lookup.
                    t=Turn('replay','local',q,0,None,False,frozenset())
                    policy=Policy('replay',0,{},frozenset())
                    o=Occurrence(did,'','',alias,'unknown',None,'')
                    result=Ledger().disclose(policy,t,[o])
                    assert not result['allowed'] and not result['replacements']
                    counts['alias_denied']+=1
            counts['query_mode_packets']+=1
    return dict(counts,raw_values_read=0,restored=0,production_acl_tested=False)


def main():
    p=argparse.ArgumentParser();p.add_argument('--answers',type=Path);p.add_argument('--self-test',action='store_true');a=p.parse_args()
    cases=self_test();out=dict(fixture_tests=len(cases),passed=len(cases),cases=cases,
        fixture_only=True,db_writes=False,external_calls=0,live_acl_tested=False,
        natural_language_coreference_tested=False,persistent_ledger_tested=False)
    if a.answers and not a.self_test:out['deny_only_replay']=replay(a.answers)
    print('V7_DISCLOSURE_POLICY_LAB_COMPLETE '+json.dumps(out,ensure_ascii=False),flush=True)

if __name__=='__main__':main()
