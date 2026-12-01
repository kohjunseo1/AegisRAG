"""Score old and new V7 candidate graphs on the same READY development scope.
Gold is read only for evaluation. No model inference, writes, PID confirmation or network.
"""
import argparse
import hashlib
import json
import os
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from .v7_reer_bridge import read_detected
from .s2_pseudonymizer import make_hmac_token

HOME = Path.home()
AUDIT = HOME / "aegis_private_audit"
EVAL = HOME / "AegisRAG/step2_privacy_rag/local_eval"
DOC_SHA = "7ccf27589971ed0911756e527faf475144ab996f6d06416b4a167bda51fda822"
PERSON_SHA = "5acb4443162613891a0d52e08349932fcf8acb9e79e4aceef03803b3bda87fe5"
REF_SHA = "5f13ed960353d7496ce4799927a1e6dc2779f129a0e8ec028505d25ce9fd2150"


def require(ok, code):
    if not ok:
        raise RuntimeError(code)


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def jsonl(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def metric(tp, fp, fn):
    return dict(tp=tp, fp=fp, fn=fn, precision=tp/(tp+fp) if tp+fp else None,
                recall=tp/(tp+fn) if tp+fn else None,
                f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)


def locate_reference(p):
    if p is not None:
        require(sha(p) == REF_SHA, "REFERENCE_HASH")
        return p
    for root in (AUDIT, EVAL, HOME/"Downloads/a187_finish", HOME/"Downloads"):
        if not root.is_dir():
            continue
        paths = root.glob("*.json") if root == HOME/"Downloads" else root.rglob("*.json")
        for x in paths:
            if x.is_file() and 1000 <= x.stat().st_size <= 16000000 and sha(x) == REF_SHA:
                return x
    raise RuntimeError("OWNERSHIP_REFERENCE_NOT_FOUND_USE_REFERENCE")


def pairs(groups, cross=False):
    return {p for g in groups for p in combinations(sorted(g), 2)
            if not cross or p[0][0] != p[1][0]}


def validate(groups, links, detected, attrs):
    flat = [m for g in groups for m in g]
    require(all(groups) and len(flat) == len(set(flat)) and set(flat) == detected, "MENTION_PARTITION")
    lookup = {m:i for i,g in enumerate(groups) for m in g}
    require(set(links) <= set(attrs), "ATTRIBUTE_SCOPE")
    require(all(ms and len(ms) == len(set(ms)) and all(m in lookup and m[0] == v[0] for m in ms)
                for v,ms in links.items()), "OWNER_SCOPE")
    return lookup


def score(groups, links, truth, owner, attrs, gold_attrs):
    lookup = {m:i for i,g in enumerate(groups) for m in g}
    true_groups = defaultdict(set)
    for m,p in truth.items():
        true_groups[p].add(m)
    out = {}
    for cross in (False, True):
        g = pairs(true_groups.values(), cross)
        p = pairs(groups, cross)
        out["identity_cross_doc" if cross else "identity_all"] = metric(len(g&p),len(p-g),len(g-p))
    visible = {v for v,p in owner.items() if p is not None
               and any(m[0] == v[0] and pp == p for m,pp in truth.items())}
    tp = sum(v in visible and all(truth.get(m) == owner[v] for m in ms) for v,ms in links.items())
    out["ownership"] = metric(tp,len(links)-tp,len(visible)-tp)
    out["ownership"].update(negative_false_link=len(set(links)-visible),
                            abstain=len(set(attrs)-set(links)))
    pids = [{truth.get(m) for m in g} for g in groups]
    gold = {(p,gold_attrs[v]) for v,p in owner.items() if p is not None and p in true_groups}
    observed = defaultdict(set)
    sources = defaultdict(set)
    for v,ms in links.items():
        val = attrs[v]
        for i in {lookup[m] for m in ms}:
            observed[i].add(val)
            sources[i,val].add(v)
    correct = set()
    fp = mixed = wrong = duplicate = 0
    for i,vs in observed.items():
        for val in vs:
            ps = pids[i]
            if len(ps) != 1 or None in ps:
                fp += 1; mixed += 1; continue
            p = next(iter(ps))
            if (p,val) not in gold:
                fp += 1; continue
            if not all(owner.get(v) == p for v in sources[i,val]):
                fp += 1; wrong += 1; continue
            duplicate += int((p,val) in correct)
            correct.add((p,val))
    out["dictionary_hypothesis_only"] = dict(metric(len(correct),fp,len(gold)-len(correct)),
        mixed_cluster_entries=mixed,wrong_source_entries=wrong,duplicate_correct_entries=duplicate)
    out["groups"] = len(groups)
    out["mixed_groups"] = sum(len(x-{None}) > 1 for x in pids)
    out["groups_with_unmatched_mentions"] = sum(None in x for x in pids)
    out["split_gold_people"] = sum(len({lookup[m] for m in ms if m in lookup})>1 for ms in true_groups.values())
    out["cross_group_ownership"] = sum(len({lookup[m] for m in ms})>1 for ms in links.values())
    return out


def read_baseline(ready):
    import psycopg
    from dotenv import dotenv_values
    env = dotenv_values(Path.cwd()/".env")
    require(env.get("DB_HOST")=="127.0.0.1" and env.get("DB_PORT")=="5545"
            and env.get("POSTGRES_DB")=="aegisrag_v7_e2e", "DB_GUARD")
    gs = defaultdict(set)
    links = {}
    tokens = {}
    mt = {}
    rows = []
    with psycopg.connect(host="127.0.0.1",port=5545,dbname="aegisrag_v7_e2e",
                         user="migration_user",password=env["MIGRATION_PASSWORD"],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT version_num FROM public.alembic_version")
        require(cur.fetchall()==[("0008",)],"SCHEMA_GUARD")
        cur.execute("SELECT status FROM auth.data_version WHERE version='v1'")
        require(cur.fetchall()==[("BUILDING",)],"VERSION_GUARD")
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==ready,"READY_SCOPE_DRIFT")
        cur.execute("""SELECT m.doc_id,m.start_offset,m.end_offset,m.mention_token,m.candidate_group_id,m.evidence
            FROM vault.person_mention m JOIN rag.document_info d ON d.document_id=m.doc_id
            WHERE d.privacy_status='READY' AND m.mention_token IS NOT NULL""")
        for doc,a,b,t,g,e in cur.fetchall():
            m=(doc,a,b)
            require(t not in mt and g and isinstance(e,dict),"DB_MENTION")
            mt[t]=m; gs[g].add(m); rows.append((doc,t,e))
    for doc,t,e in rows:
        for x in e.get("ownership",[]):
            v=(x["doc_id"],x["label"],x["start"],x["end"])
            require(v[0]==doc and t in x["owner_mention_candidates"],"DB_OWNER_SCOPE")
            ms=tuple(sorted(mt[k] for k in x["owner_mention_candidates"]))
            require(links.setdefault(v,ms)==ms,"DB_OWNER_CONFLICT")
            require(tokens.setdefault(v,x["value_token"])==x["value_token"],"DB_TOKEN_CONFLICT")
    return list(gs.values()),links,tokens


def self_test():
    a=("a",0,1);b=("b",0,1);c=("c",0,1);v=("a","phone_number",2,3)
    truth={a:"x",b:"x",c:"y"}; owner={v:"x"}; attrs={v:("phone_number","p")}
    good=score([{a,b},{c}],{v:(a,)},truth,owner,attrs,attrs)
    bad=score([{a,b,c}],{v:(a,)},truth,owner,attrs,attrs)
    assert good["identity_cross_doc"]["f1"]==1 and good["dictionary_hypothesis_only"]["f1"]==1
    assert bad["mixed_groups"]==1 and bad["dictionary_hypothesis_only"]["tp"]==0
    assert score([{a},{c}],{},truth,owner,attrs,attrs)["identity_cross_doc"]["fn"]==1
    print("V7_REER_EVAL_SELF_TEST_PASS",flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate",type=Path,default=AUDIT/"e2e_runtime/reer_candidates_v1.json")
    p.add_argument("--documents",type=Path,default=EVAL/"holdout_labeled.jsonl")
    p.add_argument("--persons",type=Path,default=EVAL/"holdout_persons_gold.jsonl")
    p.add_argument("--reference",type=Path)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args();self_test()
    if a.self_test:return
    os.umask(0o077)
    rows,key,ready=read_detected(a.documents)
    detected=set();attrs={}
    for doc,text,es in rows:
        for e in es:
            lab,s,t=e["label"],e["start"],e["end"]
            if lab=="person":detected.add((doc,s,t))
            else:attrs[doc,lab,s,t]=(lab,make_hmac_token(key,lab,text[s:t])[0])
    c=json.loads(a.candidate.read_text())
    require(c["schema"]=="v7_reer_candidate_v1" and c["policy"]=="g_0.35_rank_holder"
            and c["document_hashes"]==ready and c["restore_authorized"] is False
            and c["external_transfer_approved"] is False and c["db_writes"] is False,"CANDIDATE_PROVENANCE")
    ng=[set(map(tuple,g)) for g in c["groups"]]
    require(sum(map(len,ng))==sum(map(len,c["groups"])),"DUPLICATE_MENTION")
    nl={tuple(e["occurrence"]):tuple(map(tuple,e["mentions"])) for e in c["links"]}
    require(len(nl)==len(c["links"]),"DUPLICATE_OCCURRENCE")
    require(all(e["status"]=="PROVISIONAL" and attrs.get(tuple(e["occurrence"]))==
                (e["occurrence"][1],e["value_token"]) for e in c["links"]),"NEW_TOKEN_DRIFT")
    og,ol,ot=read_baseline(ready)
    require(all(attrs.get(v)==(v[1],t) for v,t in ot.items()),"OLD_TOKEN_DRIFT")
    validate(og,ol,detected,attrs);validate(ng,nl,detected,attrs)
    # Gold access begins only after both prediction sets are frozen and validated.
    require(sha(a.documents)==DOC_SHA and sha(a.persons)==PERSON_SHA,"GOLD_SOURCE_HASH")
    ref=json.loads(locate_reference(a.reference).read_text())
    require(ref["document_sha256"]==DOC_SHA and ref["person_gold_sha256"]==PERSON_SHA,"REFERENCE_SOURCE")
    docs={str(x["id"]):x for x in jsonl(a.documents)}
    pg={str(x["id"]):x["persons"] for x in jsonl(a.persons)}
    refs={str(x["doc_id"]):x["attributes"] for x in ref["rows"]}
    require(set(ready)<=set(docs)==set(pg)==set(refs),"GOLD_DOC_SCOPE")
    truth={};owner={};gold_attrs={}
    for doc in ready:
        text=docs[doc]["text"]
        local={(e["start"],e["end"]):e["person_id"] for e in pg[doc]}
        truth.update({(doc,*s):pid for s,pid in local.items()})
        for e in refs[doc]:
            v=(doc,e["label"],e["start"],e["end"])
            st=e["status"]
            require(st in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REFERENCE_STATUS")
            ps={local[tuple(m)] for m in e["owner_mentions"]} if st=="PERSON_ASSOCIATED" else set()
            require(st!="PERSON_ASSOCIATED" or len(ps)==1,"REFERENCE_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],make_hmac_token(key,v[1],text[v[2]:v[3]])[0])
    oldp=pairs(og);newp=pairs(ng)
    def same_owners(v):return set(ol[v])==set(nl[v])
    result=dict(scope="A187_READY_DEVELOPMENT_NOT_INDEPENDENT", ownership_reference="provisional",
        docs=len(ready),mention_span=metric(len(detected&set(truth)),len(detected-set(truth)),len(set(truth)-detected)),
        attribute_span=metric(len(set(attrs)&set(owner)),len(set(attrs)-set(owner)),len(set(owner)-set(attrs))),
        old=score(og,ol,truth,owner,attrs,gold_attrs),new=score(ng,nl,truth,owner,attrs,gold_attrs),
        changes=dict(added_identity_pairs=len(newp-oldp),removed_identity_pairs=len(oldp-newp),
            added_ownership=len(set(nl)-set(ol)),removed_ownership=len(set(ol)-set(nl)),
            changed_owner_mentions=sum(not same_owners(v) for v in set(ol)&set(nl))),
        db_writes=False,external_calls=False,restore_authorized=False)
    print("V7_REER_READY_EVAL",json.dumps(result,ensure_ascii=False,sort_keys=True),flush=True)


if __name__=="__main__":
    try:main()
    except Exception as e:
        print("V7_REER_EVAL_FAILED",type(e).__name__,str(e) if type(e) is RuntimeError and str(e).isupper() else getattr(e,"sqlstate",None),flush=True)
        raise SystemExit(1) from None
