"""Read-only A187 alias and independent contact repair hypotheses. No serving changes."""
import argparse
from collections import Counter, defaultdict
from itertools import combinations
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import tempfile

def need(ok, code):
    if not ok: raise RuntimeError(code)

def row_manifest(docs, mapping):
    out={}
    for doc in docs:
        for q in doc["rows"]:
            i=q["index"];v,ms,groups=mapping[i]
            need(v not in out and q["groups"]==groups and len(q["pairs"])==len(ms),"F2_ROW_MAPPING")
            out[v]=(i,json.dumps([doc["text"],{k:x for k,x in q.items() if k!="index"},ms],
                 ensure_ascii=False,sort_keys=True,separators=(",",":")))
    need(len(out)==len(mapping),"F2_ROW_COVERAGE")
    return out

def pair(a,b): return tuple(sorted((a,b)))

def atomic_json(path,data):
    path=path.resolve()
    need(path.is_relative_to((Path.home()/"aegis_private_audit").resolve()),"OUTPUT_PATH")
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix=".merge-trace-")
    try:
        with os.fdopen(fd,"w") as f:json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


# Experimental hypotheses only. Different contact numbers can belong to one person;
# never use a proposed partition for restoration or a confirmed identity.
CONTACT={"phone_number","email","resident_registration_number"}

def direct_evidence(groups, names, attrs, links, local_pairs):
    by_m={m:set() for m in names}; observations=defaultdict(set)
    for v,ms in links.items():
        if not ms or attrs[v][0] not in CONTACT:continue
        # One occurrence may have several repeated same-name mentions, but
        # must not be inherited from an unverified cross-name alias.
        if len({names[m] for m in ms})!=1 or len({m[0] for m in ms})!=1:continue
        if any(pair(x,y) not in local_pairs for x,y in combinations(ms,2)):continue
        val=attrs[v]
        for m in ms:by_m[m].add(val)
        observations[val].add(v)
    return by_m,observations

def disjoint(a,b,lab):
    x={v for k,v in a if k==lab};y={v for k,v in b if k==lab}
    return bool(x and y and not x&y)

def alias_parts(group,names,scores,anchors,local_pairs):
    buckets=defaultdict(set)
    for m in group:buckets[names[m]].add(m)
    parts=[set(v) for _,v in sorted(buckets.items())]
    # Candidate separation only when cross-document evidence contradicts
    # the alias and no independently attributed shared value supports it.
    conflict=set()
    for i,j in combinations(range(len(parts)),2):
        a,b=parts[i],parts[j]
        cross=[scores.get(pair(x,y)) for x in a for y in b if x[0]!=y[0]]
        if any(anchors[x]&anchors[y] for x in a for y in b if x[0]!=y[0]):continue
        if sum(v is not None and v<.3 for v in cross)>=2:
            conflict.add((i,j))
    if not conflict:return [set(group)],0
    # Complete-link on alias name buckets, so a third name cannot bridge a conflict.
    clusters=[{i} for i in range(len(parts))]
    while True:
        eligible=[]
        for i,j in combinations(range(len(clusters)),2):
            if any(tuple(sorted((x,y))) in conflict for x in clusters[i] for y in clusters[j]):continue
            strength=max((scores.get(pair(x,y),0) for u in clusters[i] for v in clusters[j]
                          for x in parts[u] for y in parts[v]),default=0)
            if strength>=.5:eligible.append((strength,i,j))
        if not eligible:break
        _,i,j=max(eligible,key=lambda t:(t[0],-t[1],-t[2]))
        clusters[i].update(clusters.pop(j))
    return [set().union(*(parts[i] for i in c)) for c in clusters],len(conflict)

def contact_parts(group,names,scores,anchors,local_pairs):
    # Preserve same-name local links as atomic blocks within this hypothesis.
    blocks=[]
    for m in sorted(group):
        hits=[i for i,b in enumerate(blocks) if any(names[x]==names[m] and
                pair(x,m) in local_pairs for x in b)]
        if not hits:blocks.append({m});continue
        i=hits[0];blocks[i].add(m)
        for j in reversed(hits[1:]):blocks[i].update(blocks.pop(j))
    n=len(blocks);weights={};bad=set()
    for i,j in combinations(range(n),2):
        vals=[]
        for x in blocks[i]:
            for y in blocks[j]:
                p=scores.get(pair(x,y))
                if p is None:continue
                # Do not let weak positive paths override independently observed
                # competing contact values when the original model also rejects.
                if p<.3 and not anchors[x]&anchors[y] and any(
                        disjoint(anchors[x],anchors[y],lab) for lab in CONTACT):
                    bad.add((i,j))
                p=max(1e-6,min(1-1e-6,p))
                vals.append(math.log(p/(1-p)))
        weights[i,j]=sum(vals)/len(vals) if vals else 0.
    if not bad:return [set(group)],0,"unchanged"
    # Exact signed partition (subset DP), bounded by local component count.
    if n<=12:
        valid=[True]*(1<<n);value=[0.]*(1<<n)
        for mask in range(1,1<<n):
            bit=mask&-mask;i=bit.bit_length()-1;rem=mask^bit
            others=[j for j in range(n) if rem>>j&1]
            valid[mask]=valid[rem] and all(tuple(sorted((i,j))) not in bad for j in others)
            value[mask]=value[rem]+sum(weights[tuple(sorted((i,j)))] for j in others)
        best=[0.]*(1<<n);pick=[0]*(1<<n)
        for mask in range(1,1<<n):
            bit=mask&-mask;sub=mask;score=-float("inf")
            while sub:
                if sub&bit and valid[sub]:
                    z=value[sub]+best[mask^sub]
                    if z>score:score=z;pick[mask]=sub
                sub=(sub-1)&mask
            best[mask]=score
        chunks=[];mask=(1<<n)-1
        while mask:
            sub=pick[mask];need(sub>0,"PARTITION_DP")
            chunks.append(set().union(*(blocks[i] for i in range(n) if sub>>i&1)))
            mask^=sub
        return chunks,len(bad),"exact"
    # Deterministic bounded alternative for larger groups; no global optimum claim.
    clusters=[{i} for i in range(n)]
    while True:
        best=None
        for i,j in combinations(range(len(clusters)),2):
            pairs=[tuple(sorted((x,y))) for x in clusters[i] for y in clusters[j]]
            if any(p in bad for p in pairs):continue
            gain=sum(weights[p] for p in pairs)
            if gain>0 and (best is None or (gain,-i,-j)>best[0]):best=((gain,-i,-j),i,j)
        if best is None:break
        _,i,j=best;clusters[i].update(clusters.pop(j))
    return [set().union(*(blocks[i] for i in c)) for c in clusters],len(bad),"greedy"

def repair(groups, names, attrs, links, scores, local_pairs, mode):
    anchors,observations=direct_evidence(groups,names,attrs,links,local_pairs)
    out=[];diag=Counter()
    for g in groups:
        parts=[set(g)]
        if "alias" in mode:
            parts,k=alias_parts(g,names,scores,anchors,local_pairs)
            diag["alias_conflict_pairs"]+=k
            diag["alias_split_groups"]+=len(parts)>1
        for part in parts:
            if "contact" in mode:
                ps,k,algorithm=contact_parts(part,names,scores,anchors,local_pairs)
                diag["contact_conflict_blocks"]+=k
                diag["contact_split_groups"]+=len(ps)>1
                diag["contact_"+algorithm]+=1
            else:ps=[part]
            out.extend(ps)
    loc={m:i for i,g in enumerate(out) for m in g}
    need(len(loc)==sum(map(len,out))==sum(map(len,groups)) and set(loc)==set(names),"PARTITION")
    kept={};held={}
    for v,ms in links.items():
        ids={loc[m] for m in ms}
        if len(ids)==1:kept[v]=tuple(sorted(ms));continue
        # Only recover a provisional link if a single candidate has an
        # independently attributed identical value in another document.
        support={loc[m] for m in ms if attrs[v] in anchors[m]}
        # A direct same-occurrence match is insufficient.
        support={i for i in ids if any(attrs[v] in anchors[x] and x[0]!=v[0]
                                        for x in out[i])}
        if mode.endswith("rescue") and len(support)==1 and attrs[v][0] in CONTACT:
            i=next(iter(support));kept[v]=tuple(sorted(m for m in ms if loc[m]==i))
            diag["provisional_rescued_attributes"]+=1
        else:held[v]=ms
    diag["held_attributes"]=len(held)
    diag["anchored_mentions"]=sum(bool(v) for v in anchors.values())
    return out,kept,dict(diag)

def self_test():
    a,b,c,d=[(x,0,3) for x in "ABCD"]
    names={a:"alpha",b:"alpha",c:"alpha",d:"beta"}
    attrs={("A","phone_number",10,20):("phone_number","x"),
           ("B","phone_number",10,20):("phone_number","y")}
    links={v:((a,) if v[0]=="A" else (b,)) for v in attrs}
    sc={pair(a,b):.1,pair(a,c):.9,pair(b,c):.8,
        pair(a,d):.1,pair(b,d):.1,pair(c,d):.9}
    gs,ls,dg=repair([{a,b,c,d}],names,attrs,links,sc,set(),"alias_contact")
    need(all(not ({a,b}<=g or (d in g and len(g)>1)) for g in gs),"REPAIR_CONFLICT")
    need(ls==links and dg["alias_split_groups"]==1 and dg["contact_split_groups"]==1,"REPAIR_DIAG")
    x=("A",4,7)
    ns={a:"alpha",x:"alpha"}
    an,_=direct_evidence([{a,x}],ns,{next(iter(attrs)):next(iter(attrs.values()))},
                         {next(iter(attrs)):(a,x)},{pair(a,x)})
    need(an[a] and an[a]==an[x],"MULTI_MENTION_ANCHOR")
    print("V7_HOMONYM_REPAIR_SELF_TEST_PASS",flush=True)

def context_report(path,rows,truth,baseline,token):
    # Development diagnosis only. Mask detected spans and common untagged
    # numeric/email patterns. This is NOT certified anonymization.
    # Keep this file local until separately checked for residual identifiers.
    import re
    selected={m[0] for g in baseline if len({truth[m] for m in g})>1 for m in g}
    classes={};out=[]
    for did,txt,es in rows:
        if did not in selected:continue
        fragments=[];pos=0
        for e in es:
            a,b,lab=e["start"],e["end"],e["label"]
            v=token(None,lab,txt[a:b])[0]
            k=(lab,v)
            label=classes.setdefault(k,lab.upper()+"_"+str(len(classes)+1))
            fragments.extend([txt[pos:a],"["+label+"]"]);pos=b
        fragments.append(txt[pos:])
        text="".join(fragments)
        text=re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}","[EXTRA_EMAIL]",text)
        text=re.sub(r"\d(?:[\d .()+-]*\d){5,}","[EXTRA_NUMBER]",text)
        out.append(dict(doc_id=did,text=text))
    atomic_json(path,dict(scope="LOCAL_REVIEW_REQUIRED_BEFORE_SHARING",
        certified_anonymous=False,contains_document_context=True,documents=out))
    return len(out)

# Structural mention-level evidence; no document ID/name/Gold-specific rules.
import re
ORG=r"[가-힣A-Za-z0-9·()]+(?:팀|부서|본부|센터|실|부|과)"
def norm_org(v):
    return re.sub(r"\s+","",v).casefold().strip()

def structural(rows,names,attrs):
    facts={m:dict(org=set(),role=set(),direct=set()) for m in names}
    negative=set()
    for did,text,es in rows:
        ms=[(did,e["start"],e["end"]) for e in es if e["label"]=="person"]
        av=[(did,e["label"],e["start"],e["end"]) for e in es if e["label"]!="person"]
        lines=[];pos=0
        for line in text.splitlines(keepends=True):
            lines.append((pos,pos+len(line),line.rstrip("\r\n")));pos+=len(line)
        speakers=defaultdict(set);table_header=None;current=None
        for lo,hi,line in lines:
            lm=[m for m in ms if lo<=m[1]<m[2]<=hi]
            la=[v for v in av if lo<=v[2]<v[3]<=hi]
            cells=[x.strip() for x in line.strip().strip("|").split("|")]
            if "|" in line and "성명" in cells and "소속" in cells:
                table_header=cells;continue
            if table_header and "|" in line and len(cells)==len(table_header) and len(lm)==1:
                org=cells[table_header.index("소속")]
                if org and not re.fullmatch(r"[-: ]+",org):
                    facts[lm[0]]["org"].add(norm_org(org))
                    facts[lm[0]]["direct"].update(attrs[v] for v in la)
            elif line.strip() and "|" not in line:
                table_header=None
            # Structured applicant/representative fields; reset when another
            # named participant appears. Attributes are ER evidence only.
            if len(lm)==1 and re.match(r"^\s*(?:신청자(?:\s*성명)?|신청인|대표자|성명|담당자)\s*:",line):
                current=lm[0]
            elif lm and current not in lm:
                current=None
            if current is not None and not lm:
                mo=re.match(r"^\s*(?:부서\s*/\s*직급|부서|소속)\s*:\s*([^/\n]+)",line)
                if mo:facts[current]["org"].add(norm_org(mo.group(1)))
                if re.match(r"^\s*(?:사업장\s*주소|주소|대표자\s*연락처|연락처|이메일)\s*:",line):
                    facts[current]["direct"].update(attrs[v] for v in la)
            for m in lm:
                pre=text[lo:m[1]];post=text[m[2]:hi]
                mo=re.search(r"("+ORG+r")\s*(?:소속|담당)?\s*$",pre)
                if mo:facts[m]["org"].add(norm_org(mo.group(1)))
                if re.match(r"^\s*(?:최종|1차|2차)\s*승인\s*:",line):
                    facts[m]["role"].add("approver")
                # A speaker name is only the named speaker when it occurs
                # before the colon, not when the speaker addresses a customer.
                sm=re.match(r"^\s*(상담사|상담원|고객|민원인|직원|환자|의사)\s*([^:]*):",line)
                if sm:
                    role=sm.group(1)
                    if m[2]<=lo+sm.end()-1 or (role in {"고객","민원인","환자"} and
                            re.search(r"(?:저|제\s*이름은|저는)\s*$",pre)):
                        speakers[role].add(m);facts[m]["role"].add(role)
                if re.match(r"\s*(?:고객님|고객)\b",post) or re.search(r"(?:고객|신청인)\s*$",pre):
                    facts[m]["role"].add("customer")
        # Explicit distinct participants in the SAME conversation; do not
        # extend the constraint to cross-document role changes.
        agent=set().union(*(speakers[k] for k in ("상담사","상담원")))
        cust=set().union(*(speakers[k] for k in ("고객","민원인")))
        for x in agent:
            for y in cust:
                if x!=y:negative.add(pair(x,y))
        # Propagate a unique explicit affiliation within a same-name document
        # only if no incompatible participant has been identified.
        by=defaultdict(list)
        for m in ms:by[names[m]].append(m)
        for group in by.values():
            org=set().union(*(facts[m]["org"] for m in group))
            if len(org)==1 and not any(pair(x,y) in negative for x,y in combinations(group,2)):
                for m in group:facts[m]["org"].update(org)
    return facts,negative

def partition_weighted(blocks,weights,bad):
    n=len(blocks)
    if n<=12:
        valid=[True]*(1<<n);value=[0.]*(1<<n)
        for mask in range(1,1<<n):
            bit=mask&-mask;i=bit.bit_length()-1;rem=mask^bit
            js=[j for j in range(n) if rem>>j&1]
            valid[mask]=valid[rem] and all(tuple(sorted((i,j))) not in bad for j in js)
            value[mask]=value[rem]+sum(weights[tuple(sorted((i,j)))] for j in js)
        best=[0.]*(1<<n);pick=[0]*(1<<n)
        for mask in range(1,1<<n):
            bit=mask&-mask;sub=mask;zbest=-float("inf")
            while sub:
                if sub&bit and valid[sub]:
                    z=value[sub]+best[mask^sub]
                    if z>zbest:zbest=z;pick[mask]=sub
                sub=(sub-1)&mask
            best[mask]=zbest
        out=[];mask=(1<<n)-1
        while mask:
            sub=pick[mask];need(sub>0,"DP_PARTITION")
            out.append(set().union(*(blocks[i] for i in range(n) if sub>>i&1)));mask^=sub
        return out
    cs=[{i} for i in range(n)]
    while True:
        opts=[]
        for i,j in combinations(range(len(cs)),2):
            ps=[tuple(sorted((x,y))) for x in cs[i] for y in cs[j]]
            if not any(p in bad for p in ps):
                gain=sum(weights[p] for p in ps)
                if gain>0:opts.append((gain,-i,-j))
        if not opts:break
        _,i,j=max(opts);i=-i;j=-j;cs[i].update(cs.pop(j))
    return [set().union(*(blocks[i] for i in c)) for c in cs]

def context_repair(groups,names,attrs,links,scores,local_pairs,facts,negative,mode):
    anchors,_=direct_evidence(groups,names,attrs,links,local_pairs)
    # Explicit field and table evidence + existing RE evidence. Keep address
    # as soft evidence; shared address does not establish identity.
    for v,ms in links.items():
        if attrs[v][0]=="address" and len({names[m] for m in ms})==1 and all(pair(x,y) in local_pairs for x,y in combinations(ms,2)):
            for m in ms:anchors[m].add(attrs[v])
    for m in anchors:anchors[m].update(facts[m]["direct"])
    out=[];diag=Counter()
    for g in groups:
        hard={p for p in negative if set(p)<=g}
        org=set();contact=set()
        for x,y in combinations(sorted(g),2):
            if names[x]!=names[y] or x[0]==y[0]:continue
            ox,oy=facts[x]["org"],facts[y]["org"]
            if ox and oy and not ox&oy and not anchors[x]&anchors[y]:
                org.add(pair(x,y))
            if scores.get(pair(x,y),1)<.3 and not anchors[x]&anchors[y] and any(disjoint(anchors[x],anchors[y],lab) for lab in CONTACT):
                contact.add(pair(x,y))
        # Org conflict is an experimental split hypothesis, not a hard
        # identity fact. Contact-only splitting requires additional address
        # evidence for competing identities somewhere in this component.
        address_conflict=any(disjoint(anchors[x],anchors[y],"address") for x,y in combinations(sorted(g),2))
        active=set(hard)
        if "org" in mode:active.update(org)
        if "contact" in mode and address_conflict:active.update(contact)
        if not active:out.append(set(g));continue
        diag["triggered_groups"]+=1
        diag["speaker_pairs"]+=len(hard)
        diag["org_pairs"]+=len(org & active)
        diag["contact_pairs"]+=len(contact & active)
        # Preserve local same-name repetitions where no explicit conflict.
        blocks=[]
        for m in sorted(g):
            hits=[i for i,b in enumerate(blocks) if any(names[x]==names[m] and pair(x,m) in local_pairs for x in b)
                  and not any(pair(x,m) in active for x in b)]
            if not hits:blocks.append({m});continue
            i=hits[0];blocks[i].add(m)
            for j in reversed(hits[1:]):
                if not any(pair(x,y) in active for x in blocks[i] for y in blocks[j]):
                    blocks[i].update(blocks.pop(j))
        bad=set();weights={}
        for i,j in combinations(range(len(blocks)),2):
            ps=[(x,y) for x in blocks[i] for y in blocks[j]]
            if any(pair(x,y) in active for x,y in ps):bad.add((i,j))
            vals=[]
            for x,y in ps:
                prob=scores.get(pair(x,y))
                w=0. if prob is None else max(-4.,min(4.,math.log(max(1e-6,prob)/max(1e-6,1-prob))))
                # Same-document alias-derived evidence cannot override the
                # explicit actor constraint. Cross-document identity evidence
                # remains available to attach genuine aliases.
                if x[0]==y[0] and names[x]!=names[y]:w=min(w,0.)
                ox,oy=facts[x]["org"],facts[y]["org"]
                if ox&oy:w+=3.
                if ox and oy and not ox&oy:w-=3.
                shared=anchors[x]&anchors[y]
                w+=sum(4. if k in CONTACT else 2. for k,v in shared)
                if disjoint(anchors[x],anchors[y],"address"):w-=2.
                vals.append(w)
            weights[i,j]=sum(vals)/len(vals)
        parts=partition_weighted(blocks,weights,bad)
        loc={m:i for i,b in enumerate(parts) for m in b}
        need(all(loc[x]!=loc[y] for x,y in active),"ACTIVE_CONFLICT")
        out.extend(parts);diag["split_groups"]+=len(parts)>1
    loc={m:i for i,g in enumerate(out) for m in g}
    need(len(loc)==sum(map(len,out))==sum(map(len,groups)) and set(loc)==set(names),"PARTITION")
    kept={}
    for v,ms in links.items():
        ids={loc[m] for m in ms}
        if len(ids)==1:kept[v]=tuple(sorted(ms));continue
        support={i for i in ids if any(attrs[v] in anchors[x] and x[0]!=v[0] for x in out[i])}
        if len(support)==1 and attrs[v][0] in CONTACT:
            i=next(iter(support));kept[v]=tuple(sorted(m for m in ms if loc[m]==i));diag["rescued"]+=1
        else:diag["held"]+=1
    diag["org_mentions"]=sum(bool(f["org"]) for f in facts.values())
    diag["direct_field_mentions"]=sum(bool(f["direct"]) for f in facts.values())
    return out,kept,dict(diag)

def context_test():
    text="상담사 박민: 안녕하세요.\n고객: 저 이박민인데요.\n상담사: 이박민 고객님 확인합니다."
    spans=[]
    for word in ("박민","이박민","이박민"):
        start=text.index(word,spans[-1]["end"] if spans else 0)
        spans.append(dict(label="person",start=start,end=start+len(word)))
    ms=[("T",e["start"],e["end"]) for e in spans]
    names=dict(zip(ms,("a","b","b")))
    fs,neg=structural([("T",text,spans)],names,{})
    need(pair(ms[0],ms[1]) in neg and pair(ms[0],ms[2]) not in neg,"SPEAKER")
    groups,_,_=context_repair([set(ms)],names,{}, {},{pair(x,y):.99 for x,y in combinations(ms,2)},
                             {pair(ms[1],ms[2])},fs,neg,"speaker")
    need(len(groups)==2 and any(set(ms[1:])==g for g in groups),"SPEAKER_SPLIT")
    print("V7_CONTEXT_REPAIR_SELF_TEST_PASS",flush=True)

def actor_evidence(rows, facts, names):
    # Distinguish explicit approval and correspondence roles. Recipient status
    # alone never proves employment or company affiliation.
    for did,text,es in rows:
        for e in es:
            if e["label"]!="person":continue
            m=(did,e["start"],e["end"])
            lo=text.rfind("\n",0,m[1])+1
            hi=text.find("\n",m[2])
            if hi<0:hi=len(text)
            pre=text[lo:m[1]]
            post=text[m[2]:hi]
            if re.match(r"^\s*(?:Dear|To\s*:)\s*",pre,re.I) and not pre.strip().lower().startswith("dear all"):
                facts[m]["role"].add("correspondence_recipient")
            if re.match(r"^\s*(?:수신|받는\s*사람)\s*:",pre):
                facts[m]["role"].add("correspondence_recipient")
    return facts

def anchored_graph(groups,names,attrs,links,scores,local_pairs,facts,negative,mode):
    # Only revisit existing collision-triggered groups. Do not touch the
    # rest of the registry. Speaker constraints remain mandatory.
    anchors,_=direct_evidence(groups,names,attrs,links,local_pairs)
    for v,ms in links.items():
        if attrs[v][0]=="address" and len({names[m] for m in ms})==1 and all(pair(x,y) in local_pairs for x,y in combinations(ms,2)):
            for m in ms:anchors[m].add(attrs[v])
    for m in anchors:anchors[m].update(facts[m]["direct"])
    out=[];diag=Counter();uncertain=set()
    speaker_groups,_,_=context_repair(groups,names,attrs,links,scores,local_pairs,facts,negative,"speaker")
    for g in groups:
        hard={p for p in negative if set(p)<=g}
        org=set();contact=set();address=set()
        for x,y in combinations(sorted(g),2):
            if names[x]!=names[y] or x[0]==y[0]:continue
            p=pair(x,y);ox,oy=facts[x]["org"],facts[y]["org"]
            if ox and oy and not ox&oy and not anchors[x]&anchors[y]:org.add(p)
            if scores.get(p,1)<.3 and not anchors[x]&anchors[y] and any(disjoint(anchors[x],anchors[y],k) for k in CONTACT):contact.add(p)
            if disjoint(anchors[x],anchors[y],"address") and not anchors[x]&anchors[y]:address.add(p)
        # Preserve the previously successful speaker-only repair path exactly.
        if hard or not(org or (contact and address)):
            gg=[set(q) for q in speaker_groups if q&g] if hard else [set(g)]
            need(all(q<=g for q in gg) and set().union(*gg)==g,"SPEAKER_SUBPARTITION")
            out.extend(gg);diag["speaker_groups"]+=bool(hard)
            continue
        active=set(org)
        if contact and address:active.update(contact)
        if not active:out.append(set(g));continue
        diag["triggered_groups"]+=1
        # Local repetitions form blocks, but never cross explicit constraints.
        blocks=[]
        for m in sorted(g):
            hits=[i for i,b in enumerate(blocks) if any(names[x]==names[m] and pair(x,m) in local_pairs for x in b)
                  and not any(pair(x,m) in active for x in b)]
            if not hits:blocks.append({m});continue
            i=hits[0];blocks[i].add(m)
            for j in reversed(hits[1:]):
                if not any(pair(x,y) in active for x in blocks[i] for y in blocks[j]):
                    blocks[i].update(blocks.pop(j))
        # Independent evidence-connected cores. Shared address is soft;
        # a contact match is not allowed to bridge a known conflict.
        cores=[{i} for i in range(len(blocks))]
        def cross(c,d):
            return [(x,y) for i in c for j in d for x in blocks[i] for y in blocks[j]]
        def collision(c,d):
            return any(pair(x,y) in active for x,y in cross(c,d))
        def support(c,d):
            ps=cross(c,d)
            shared={(k,v) for x,y in ps for k,v in anchors[x]&anchors[y] if x[0]!=y[0]}
            orgmatch={o for x,y in ps if x[0]!=y[0] for o in facts[x]["org"]&facts[y]["org"]}
            # Only form cores on contact match, address match in a contact-
            # contested component, or same affiliation in an org-contested one.
            return 4*sum(k in CONTACT for k,v in shared)+2*sum(k=="address" for k,v in shared)*(bool(contact and address))+3*len(orgmatch)*bool(org)
        while True:
            opts=[(support(c,d),-i,-j) for i,c in enumerate(cores) for j,d in enumerate(cores) if i<j and not collision(c,d) and support(c,d)>0]
            if not opts:break
            _,i,j=max(opts);i=-i;j=-j;cores[i].update(cores.pop(j))
        # Partition the evidence cores. Score each independent document
        # pair once; downweight the model's unsupported high confidence.
        # Contact changes and department changes remain soft except for the
        # pre-existing experimental candidate constraints.
        cb=[set().union(*(blocks[i] for i in c)) for c in cores]
        weights={};bad=set()
        for i,j in combinations(range(len(cb)),2):
            ps=[(x,y) for x in cb[i] for y in cb[j]]
            if any(pair(x,y) in active for x,y in ps):bad.add((i,j))
            by_doc=defaultdict(list)
            for x,y in ps:
                prob=scores.get(pair(x,y))
                w=0. if prob is None else max(-4.,min(4.,math.log(max(1e-6,prob)/max(1e-6,1-prob))))
                ox,oy=facts[x]["org"],facts[y]["org"]
                shared=anchors[x]&anchors[y]
                independent=bool(shared or ox&oy)
                if not independent and w>0:w=min(w,1. if mode=="core" else .5)
                if ox&oy:w+=3.
                if ox and oy and not ox&oy:w-=3.
                if shared:w+=sum(4. if k in CONTACT else 3. for k,v in shared)
                if pair(x,y) in address:w-=5. if contact and address else 2.
                rx,ry=facts[x]["role"],facts[y]["role"]
                if "role" in mode and org:
                    if ("approver" in rx and "correspondence_recipient" in ry) or ("approver" in ry and "correspondence_recipient" in rx):
                        w-=1.5
                by_doc[tuple(sorted((x[0],y[0])))].append(w)
            weights[i,j]=sum(sum(v)/len(v) for v in by_doc.values())/len(by_doc)
        parts=partition_weighted(cb,weights,bad)
        loc={m:i for i,p in enumerate(parts) for m in p}
        need(all(loc[x]!=loc[y] for x,y in active),"CORE_CONFLICT")
        # A candidate attachment without positive independent evidence is
        # explicitly flagged. This flag is not a claim of correct separation.
        for part in parts:
            for m in part:
                if not any(x[0]!=m[0] and (anchors[x]&anchors[m] or facts[x]["org"]&facts[m]["org"]) for x in part):
                    uncertain.add(m)
        out.extend(parts);diag["split_groups"]+=len(parts)>1
        diag["evidence_cores"]+=len(cb)
    loc={m:i for i,g in enumerate(out) for m in g}
    need(len(loc)==sum(map(len,out))==sum(map(len,groups)) and set(loc)==set(names),"PARTITION")
    kept={}
    for v,ms in links.items():
        ids={loc[m] for m in ms}
        if len(ids)==1:kept[v]=tuple(sorted(ms));continue
        support={i for i in ids if any(attrs[v] in anchors[x] and x[0]!=v[0] for x in out[i])}
        if len(support)==1 and attrs[v][0] in CONTACT:
            i=next(iter(support));kept[v]=tuple(sorted(m for m in ms if loc[m]==i));diag["rescued"]+=1
        else:diag["held"]+=1
    diag["weakly_supported_mentions_in_repartition"]=len(uncertain)
    return out,kept,dict(diag)

def core_test():
    context_test()
    a,b,c,d=[(x,0,3) for x in "ABCD"]
    names={m:"n" for m in (a,b,c,d)}
    attrs={("A","phone_number",4,8):("phone_number","p1"),("B","phone_number",4,8):("phone_number","p2"),
           ("C","address",4,8):("address","a2"),("D","address",4,8):("address","a1"),
           ("B","address",9,13):("address","a2")}
    links={v:(({"A":a,"B":b,"C":c,"D":d}[v[0]],)) for v in attrs}
    facts={m:dict(org=set(),role=set(),direct=set()) for m in names}
    sc={pair(x,y):.95 for x,y in combinations(names,2)};sc[pair(a,b)]=.1
    gg,ll,dd=anchored_graph([set(names)],names,attrs,links,sc,set(),facts,set(),"core")
    need(any({b,c}<=g for g in gg) and not any({a,b}<=g for g in gg),"CORE_PARTITION")
    need(ll==links and dd["split_groups"]==1,"CORE_LINKS")
    print("V7_CORE_REPAIR_SELF_TEST_PASS",flush=True)

def template_signature(text,es):
    # Mask all detected entity values; compare only source structure.
    out=[];pos=0
    for e in sorted(es,key=lambda e:e["start"]):
        out.extend((text[pos:e["start"]],"["+e["label"]+"]"));pos=e["end"]
    out.append(text[pos:])
    s=re.sub(r"\d+","0","".join(out).casefold())
    s=re.sub(r"\s+","",s)
    return {s[i:i+4] for i in range(max(0,len(s)-3))}

def jaccard(a,b):
    return len(a&b)/len(a|b) if a and b else 0.

def weak_assignment(groups,base,names,attrs,links,local_pairs,facts,negative,rows,scores,mode):
    # Candidate assignment only. A shared template is not identity evidence.
    # Restrict to previously split contact+address contested components.
    core_groups,core_links,_=base
    anchors,_=direct_evidence(groups,names,attrs,links,local_pairs)
    for v,ms in links.items():
        if attrs[v][0]=="address" and len({names[m] for m in ms})==1 and all(pair(x,y) in local_pairs for x,y in combinations(ms,2)):
            for m in ms:anchors[m].add(attrs[v])
    for m in anchors:anchors[m].update(facts[m]["direct"])
    sig={did:template_signature(text,es) for did,text,es in rows}
    linked={m for ms in links.values() for m in ms}
    diag=Counter();out=[];decisions=[]
    for g in groups:
        parts=[set(q) for q in core_groups if q&g]
        need(all(q<=g for q in parts) and set().union(*parts)==g,"CORE_SUBPARTITION")
        if len(parts)<2 or any(set(p)<=g for p in negative):
            out.extend(parts);continue
        contact=set();address=set()
        for x,y in combinations(sorted(g),2):
            if names[x]!=names[y] or x[0]==y[0] or anchors[x]&anchors[y]:continue
            p=pair(x,y)
            if scores.get(p,1)<.3 and any(disjoint(anchors[x],anchors[y],k) for k in CONTACT):contact.add(p)
            if disjoint(anchors[x],anchors[y],"address"):address.add(p)
        if not(contact and address):
            out.extend(parts);continue
        # No movement of anchored, affiliation-known, attributed, or
        # locally coreferent mentions. Preserve the evidence cores.
        weak={m for m in g if not anchors[m] and not facts[m]["org"] and m not in linked
              and not any(pair(m,x) in local_pairs for x in g if x!=m)}
        frozen=[set(q)-weak for q in parts]
        eligible=[i for i,q in enumerate(frozen) if any(anchors[x] for x in q)]
        if len(eligible)<2:
            out.extend(parts);continue
        diag["contested_components"]+=1
        held=[]
        for m in sorted(weak):
            orig=next(i for i,q in enumerate(parts) if m in q)
            opts=[]
            for i in eligible:
                pool=[x for x in frozen[i] if x[0]!=m[0] and names[x]==names[m] and anchors[x]]
                if not pool or any(pair(m,x) in contact or pair(m,x) in negative for x in frozen[i]):continue
                sim=max(jaccard(sig[m[0]],sig[x[0]]) for x in pool)
                gb=max((scores.get(pair(m,x),0.) for x in pool),default=0.)
                opts.append((sim,gb,i))
            opts.sort(reverse=True)
            # Compare competing targets; same-template observations are not
            # independent votes. Never use a provisional assignment as an anchor.
            unique=len(opts)>=2 and opts[0][0]>=.65 and opts[0][0]-opts[1][0]>=.15 and opts[0][1]>=.5
            dest=opts[0][2] if unique else orig
            if len(opts)>=2:
                diag["ambiguous_mentions"]+=1
                decisions.append(dict(mention=list(m),original=orig,
                    candidates=[dict(part=i,template_similarity=round(s,6),max_gb=round(b,6)) for s,b,i in opts],
                    preferred=dest if unique else None,status="PROVISIONAL_ONLY"))
                if mode=="unresolved":
                    parts[orig].remove(m);held.append({m});diag["unresolved_mentions"]+=1
                elif unique and dest!=orig:
                    parts[orig].remove(m);parts[dest].add(m);diag["moved_mentions"]+=1
            # Otherwise retain the original hypothesis.
        out.extend(q for q in parts if q);out.extend(held)
    loc={m:i for i,q in enumerate(out) for m in q}
    need(len(loc)==sum(map(len,out)) and set(loc)==set(names),"WEAK_PARTITION")
    need(all(len({loc[m] for m in ms})==1 for ms in core_links.values()),"WEAK_OWNER_DRIFT")
    diag["decisions"]=decisions
    return out,core_links,dict(diag)

def weak_test():
    core_test()
    a,b,c=[(d,0,3) for d in "ABC"]
    names={m:"n" for m in (a,b,c)}
    attrs={("A","phone_number",5,9):("phone_number","1"),("B","phone_number",5,9):("phone_number","2"),
           ("A","address",10,14):("address","1"),("B","address",10,14):("address","2")}
    links={v:(a if v[0]=="A" else b,) for v in attrs}
    facts={m:dict(org=set(),role=set(),direct=set()) for m in names}
    scores={pair(a,b):.1,pair(a,c):.95,pair(b,c):.8}
    es=[dict(label="person",start=0,end=3)]
    rows=[("A","AAA 해외 카드 결제 변경 안내",es),("B","BBB 주간 문의 접수 목록 앱 로그인 오류 처리 완료",es),
          ("C","CCC 주간 문의 접수 목록 앱 로그인 오류 처리 완료",es)]
    base=([{a,c},{b}],links,{})
    g,l,d=weak_assignment([{a,b,c}],base,names,attrs,links,set(),facts,set(),rows,scores,"template")
    need({frozenset(x) for x in g}=={frozenset((a,)),frozenset((b,c))} and d["moved_mentions"]==1,"TEMPLATE_CANDIDATE")
    g,l,d=weak_assignment([{a,b,c}],base,names,attrs,links,set(),facts,set(),rows,scores,"unresolved")
    need(len(g)==3 and d["unresolved_mentions"]==1,"UNRESOLVED")
    # Identical templates across distinct people cannot uniquely route.
    rows[0]=("A",rows[1][1],es)
    g,l,d=weak_assignment([{a,b,c}],base,names,attrs,links,set(),facts,set(),rows,scores,"template")
    need({frozenset(x) for x in g}=={frozenset((a,c)),frozenset((b,))} and d.get("moved_mentions",0)==0,"SHARED_TEMPLATE")
    print("V7_WEAK_ASSIGNMENT_SELF_TEST_PASS",flush=True)
def run(a):
    from . import v7_reer_bridge as J,v7_reer_eval as V
    from .v7_person_profile import profile
    from .s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    import benchmark_a187_finish as Z
    import benchmark_a187_scope as S
    from threadpoolctl import threadpool_limits
    B,H,G,I,F,P,D,C,R,E=S.B,S.H,S.G,S.I,S.F,S.P,S.D,S.C,S.R,S.E
    need(V.sha(a.documents)==V.DOC_SHA and C.SHA==J.DATA_SHA and
         J.sha(a.checkpoint/"best.safetensors")==C.CK,"SOURCE_HASH")
    policies=json.loads((a.checkpoint/"policies.json").read_text())
    locked=dict(policies["unique_alias"])
    need(locked["best_f1"][:2]==[.3,0] and locked["p95"][:2]==[.95,0],"LOCKED_POLICIES")
    model={"locked_policies":policies}
    payload=json.loads(J.locate_payload(a.data).read_text())
    need(payload["base_revision"]==J.REV and payload["source_revision"]==E.REV,"PINNED_PAYLOAD")
    rows,key,ready=J.read_detected(a.documents)
    bundle=json.loads(a.bundle.read_text())
    need(bundle["schema"]=="v7_a187_comparison_v1" and bundle["document_hashes"]==ready and
         all(bundle[k] is False for k in ("db_writes","restore_authorized","external_transfer_approved")),"BUNDLE_DRIFT")
    ref=bundle["candidates"]["rank_guard_holder"]
    rg=[set(map(tuple,g)) for g in ref["groups"]]
    rl={tuple(x["occurrence"]):tuple(sorted(map(tuple,x["mentions"]))) for x in ref["links"]}
    def token(_,lab,val):return make_hmac_token(key,lab,val)
    own=team_source(False);t4=E.team4_source(J.AUDIT/"source_cache/team4"/E.REV,False)
    with threadpool_limits(limits=a.threads):
        fit=J.train_gb(a,payload,model,own,token,refine,nodes_for,t4,suffix,S)
        d,b,docs,mapping=J.build(rows,own,t4,token,refine,nodes_for,suffix,model,B)
        full=row_manifest(docs,mapping)
        fingerprint=hashlib.sha256(json.dumps(dict(rows=sorted((v,sig) for v,(_,sig) in full.items()),
            checkpoint=C.CK,base=J.REV,train=C.SHA,policy=policies,pin=J.PIN,
            source={p.name:J.sha(p) for p in sorted(a.source.glob("*.py"))},bridge=J.sha(Path(J.__file__))),
            ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        cache=json.loads(a.score_cache.read_text())
        need(cache["fingerprint"]==fingerprint,"F2_CACHE_DRIFT")
        probs=cache["probabilities"]
        need(len(probs)==len(mapping) and all(len(probs[i])==len(ms) and
             all(isinstance(x,(float,int)) and 0<=x<=1 for x in probs[i])
             for i,(_,ms,_) in mapping.items()),"F2_CACHE_SHAPE")
        ranked=B.fill(d,mapping,probs)
        n,ps,fs=C.design(d,b,suffix,"confidence")
        sc=C.scores_for(fit,(n,ps,fs)) if ps else {}
        _,_,flags=D.repair(d,ranked,suffix)
        flags["union"].update(set(d["attrs"])-set(ranked))
        ev=F.Fusion(d,suffix,flags["union"],n,sc=sc,t=.3)
        screen=P.local_links(d,b,ev)["screened"];best=R.proposals(d,"best_f1")
        strong,blocked,holder,_=S.occurrence_rules(d,own,token,refine)
        links=S.choose(screen,best,strong,blocked,holder)["best_holder_rescue"]
        h=E.cluster(n,sc,.5,True);f=H.features(d);obs=Z.filtered_evidence(d,links,ev)
        groups,diag=Z.graph(n,sc,h,f,obs,.35,"rank",suffix)
    gs=[set(g) for g in groups.values()]
    ls={v:tuple(sorted(ms)) for v,ms in links.items()}
    V.validate(gs,ls,set(d["nodes"]),d["attrs"])
    need(set(map(frozenset,gs))==set(map(frozenset,rg)) and ls==rl,"FROZEN_PARITY")
    local_pairs=V.pairs(d["local"].values())
    gb_pairs={pair(*p) for p in E.pairs_for(h)}
    need(len(ps)==len(fs),"FEATURE_LENGTH")
    scores={pair(*p):float(v) for p,v in sc.items()}
    feature_map={pair(*p):z for p,z in zip(ps,fs) if isinstance(z,dict)}
    need(set(scores)<=set(pair(*p) for p in ps),"SCORE_PAIR_KEYS")
    names={};profiles={}
    for did,text,es in rows:
        for e in es:
            if e["label"]=="person":
                x,y=e["start"],e["end"];m=(did,x,y)
                names[m]=token(None,"person",text[x:y])[1]
                profiles[m]=profile(text,x,y)

    from .v7_homonym_audit import audit
    predictions={"baseline":(gs,ls,{})}
    facts,negative=structural(rows,names,d["attrs"])
    facts=actor_evidence(rows,facts,names)
    for mode in ("speaker","speaker_org","speaker_org_contact"):
        predictions[mode]=context_repair(gs,names,d["attrs"],ls,scores,local_pairs,facts,negative,mode)
        V.validate(predictions[mode][0],predictions[mode][1],set(names),d["attrs"])
    for mode in ("core","core_role"):
        predictions[mode]=anchored_graph(gs,names,d["attrs"],ls,scores,local_pairs,facts,negative,mode)
        V.validate(predictions[mode][0],predictions[mode][1],set(names),d["attrs"])
    for mode in ("template","unresolved"):
        predictions[mode]=weak_assignment(gs,predictions["core"],names,d["attrs"],ls,local_pairs,facts,negative,rows,scores,mode)
        V.validate(predictions[mode][0],predictions[mode][1],set(names),d["attrs"])
    # Predictions fixed before labels. Gold is used solely in development evaluation.
    pgp=V.EVAL/"holdout_persons_gold.jsonl"
    need(V.sha(pgp)==V.PERSON_SHA,"PERSON_HASH")
    pg={str(x["id"]):x["persons"] for x in V.jsonl(pgp)}
    truth={(doc,e["start"],e["end"]):e["person_id"] for doc in ready for e in pg[doc]}
    need(set(truth)==set(names),"SPAN_DRIFT")
    ref=json.loads(V.locate_reference(a.reference).read_text())
    need(ref["document_sha256"]==V.DOC_SHA and ref["person_gold_sha256"]==V.PERSON_SHA,"REF_SOURCE")
    texts={doc:text for doc,text,_ in rows};owner={};gold_attrs={}
    for row in ref["rows"]:
        doc=str(row["doc_id"])
        if doc not in ready:continue
        for e in row["attributes"]:
            v=(doc,e["label"],e["start"],e["end"]);status=e["status"]
            need(status in ("PERSON_ASSOCIATED","EVENT_OR_ORG","UNCERTAIN"),"REF_STATUS")
            ps={truth[(doc,*m)] for m in e["owner_mentions"]} if status=="PERSON_ASSOCIATED" else set()
            need(status!="PERSON_ASSOCIATED" or len(ps)==1,"REF_OWNER")
            owner[v]=next(iter(ps)) if ps else None
            gold_attrs[v]=(v[1],token(None,v[1],texts[doc][v[2]:v[3]])[0])
    results={}
    for mode,(gg,ll,dd) in predictions.items():
        z=V.score(gg,ll,truth,owner,d["attrs"],gold_attrs)
        z["homonym"]=audit(names,gg,truth,profiles)["same_name_cross_doc_pairs"]
        z["diagnostics"]=dd
        cases=[]
        loc={m:i for i,g in enumerate(gg) for m in g}
        for g in gs:
            if len({truth[m] for m in g})<2:continue
            pairs=[(x,y) for x,y in combinations(sorted(g),2)]
            cases.append(dict(mentions=len(g),retained_fp=sum(truth[x]!=truth[y] and loc[x]==loc[y] for x,y in pairs),
                     lost_tp=sum(truth[x]==truth[y] and loc[x]!=loc[y] for x,y in pairs)))
        z["mixed_case_impact"]=cases
        z["case_partitions"]=[dict(members=len(g),parts=[[i+1 for i,m in enumerate(sorted(g)) if m in p] for p in gg if p&g]) for g in gs if len({truth[m] for m in g})>1]
        results[mode]=z
        print("V7_WEAK_ASSIGNMENT_SUMMARY",json.dumps(dict(policy=mode,er=z["identity_cross_doc"],homonym=z["homonym"],
              dictionary=z["dictionary_hypothesis_only"],ownership=z["ownership"],mixed_groups=z["mixed_groups"],
              diagnostics=dd,mixed_case_impact=cases),sort_keys=True),flush=True)
    need(results["baseline"]["homonym"]["fp"]==38 and results["baseline"]["identity_cross_doc"]["fp"]==46,"BASELINE_DRIFT")
    atomic_json(a.out,dict(scope="A187_DEVELOPMENT_ONLY",independent_test=False,db_writes=False,
                external_calls=0,restore_authorized=False,serving_changed=False,results=results))
    print("V7_WEAK_ASSIGNMENT_RESULT",json.dumps(dict(policies=list(results),
          report=str(a.out),prefix_tested=False,db_writes=False),sort_keys=True),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    home=Path.home();audit=home/"aegis_private_audit"
    p.add_argument("--self-test",action="store_true");p.add_argument("--bundle",type=Path)
    p.add_argument("--source",type=Path,default=home/"Downloads/a187_finish");p.add_argument("--data",type=Path)
    p.add_argument("--documents",type=Path,default=home/"AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl")
    p.add_argument("--checkpoint",type=Path,default=audit/"epr17/checkpoints/epr16f_compound_v1/F2_rank32_ffn/B1_seed9123")
    p.add_argument("--cache",type=Path,default=audit/"epr17/epr18c3_cpu_scores")
    p.add_argument("--root",type=Path,default=audit/"external_datasets/team4/5c0eb19126a39296a6d41d6ea951904f7e7f3f47")
    p.add_argument("--score-cache",type=Path,default=audit/"e2e_runtime/incremental_f2_scores_v1.json")
    p.add_argument("--out",type=Path,default=audit/"e2e_runtime/homonym_weak_assignment_v4.json")
    p.add_argument("--threads",type=int,default=4);p.add_argument("--batch",type=int,default=8)
    p.add_argument("--reference",type=Path)
    a=p.parse_args();weak_test()
    if a.self_test:return
    need(a.bundle is not None and all(x.resolve().is_relative_to(audit.resolve()) for x in (a.bundle,a.out,a.score_cache))
         and 1<=a.threads<=8 and a.batch>0,"ARGS")
    os.umask(0o077);a.allow_download=False
    os.environ.update(HF_HUB_OFFLINE="1",TRANSFORMERS_OFFLINE="1",HF_HUB_DISABLE_TELEMETRY="1",TOKENIZERS_PARALLELISM="false")
    from . import v7_reer_bridge as J
    with tempfile.TemporaryDirectory(prefix="v7-merge-trace-") as td:
        J.install_imports(a.source,Path(td));run(a)

if __name__=="__main__":main()
