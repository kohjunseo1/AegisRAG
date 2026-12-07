"""Read-only A187 Person-aware Retriever ablation against the final ER candidate snapshot.
No identity authorization, DB updates, external inference, or serving activation.
"""
import argparse, hashlib, json, os, re, time, gc
from pathlib import Path
from collections import Counter, defaultdict
import numpy as np
from .v7_ranking import (Lexical, kiwi_terms, ranked, fusion, condition_ranks, cov, suffix, LocalCE, rerank_modes, rr_self_test, marked_view, require, emit)
from .s2_pseudonymizer import make_hmac_token, canonicalize
from .s2_query_controller import from_detector, region_paths, _key
from .s2_project_projection import project
TOKEN=re.compile(r'<[A-Z_]+_[0-9a-f]{24}>|\[REDACTED_UNCLASSIFIED\]|\[ROLE_REFERENCE\]')
LABELS={'person':'인물','phone_number':'전화번호','email':'이메일','address':'주소','resident_registration_number':'정보','account_number':'계좌번호','card_number':'카드번호'}
BGE_REPO='BAAI/bge-m3'; BGE_REV='9a0624b896d81da7492a910ffa53731274b6cf3d'
def plain(s):return ' '.join(TOKEN.sub(' ',s).split())
def mark(s,mapping,names):
    # Equivalent label projection for isolated replacements. Adjacent original
    # masks may differ from old offset-union view; evaluate actual DB variant.
    def replace(m):
        l,n=mapping.get(m.group(),(None,None));tag=LABELS.get(l,'정보')
        if l=='person':
            slots=[i for i,q in enumerate(names,1) if n==q or suffix(n,q)]
            if len(slots)==1:tag='검색인물'+str(slots[0])
        return ' '+tag+' '
    return ' '.join(TOKEN.sub(replace,s).split())
def region_keys(normalized,key):
    out=set()
    for a,b,p in region_paths(normalized):
        if a==0:
            out.add(_key(key,p))
            if p.count('/')==2:out.add(_key(key,p.rsplit('/',1)[0]))
    return out
class Dense:
    def __init__(self,batch,threads):
        import torch
        from huggingface_hub import snapshot_download
        from transformers import AutoTokenizer,AutoModel
        torch.set_num_threads(threads);self.torch=torch;self.batch=batch
        folder=Path(snapshot_download(BGE_REPO,revision=BGE_REV,token=False,local_files_only=True))
        require((folder/'model.safetensors').is_file() or (folder/'model.safetensors.index.json').is_file(),'SAFE_WEIGHTS_MISSING')
        pooling=json.loads((folder/'1_Pooling/config.json').read_text());modes=[k for k,v in pooling.items() if k.startswith('pooling_mode_') and v is True];require(len(modes)==1 and modes[0] in ('pooling_mode_mean_tokens','pooling_mode_cls_token'),'POOLING_UNSUPPORTED');self.mode=modes[0]
        self.tok=AutoTokenizer.from_pretrained(str(folder),local_files_only=True,trust_remote_code=False)
        self.model=AutoModel.from_pretrained(str(folder),local_files_only=True,trust_remote_code=False,use_safetensors=True,torch_dtype=torch.float32).eval()
    def encode(self,texts,kind):
        out=[];torch=self.torch
        with torch.inference_mode():
            for i in range(0,len(texts),self.batch):
                x=self.tok(texts[i:i+self.batch],padding=True,truncation=True,max_length=512,return_tensors='pt');h=self.model(**x).last_hidden_state
                if self.mode=='pooling_mode_cls_token':v=h[:,0]
                else:
                    mask=x['attention_mask'].unsqueeze(-1);v=(h*mask).sum(1)/mask.sum(1).clamp_min(1)
                out.append(torch.nn.functional.normalize(v.float(),p=2,dim=1).cpu().numpy())
                if i==0 or (i//self.batch+1)%10==0 or i+self.batch>=len(texts):emit('V7_DENSE_PROGRESS',kind=kind,done=min(i+self.batch,len(texts)),total=len(texts))
        v=np.concatenate(out);require(v.shape==(len(texts),1024) and np.isfinite(v).all(),'EMBEDDING_INVALID');return v
class Corpus:
    def __init__(self,rows,mapping,group_rows,key,allowed):
        self.mapping=mapping;self.text={};self.index=defaultdict(set);self.names=defaultdict(set);self.regions=defaultdict(set);self.groups=defaultdict(set);self.namegroups=defaultdict(set);self.chunk_regions={};self.address_regions={}
        for cid,did,idx,text,tokens in rows:
            require(did in allowed,'ACL_SCOPE');self.text.setdefault(did,[]).append(text);reg=set()
            for t in tokens:
                if t.startswith('region_v1_'):continue
                require(t in mapping,'MAPPING_MISSING');l,n=mapping[t];self.index[t].add(did)
                if l=='person':self.names[n].add(did)
                if l=='address':
                    keys=region_keys(n,key);self.address_regions[t]=keys;reg.update(keys)
            self.chunk_regions[cid]=reg
            for t in reg:self.regions[t].add(did)
        self.text={d:'\n'.join(t) for d,t in self.text.items()};self.plain={d:plain(t) for d,t in self.text.items()}
        for did,g,t in group_rows:
            require(did in allowed and t in mapping and mapping[t][0]=='person','GROUP_ACL_SCOPE');self.groups[g].add(did);self.namegroups[(did,mapping[t][1])].add(g)
    def conditions(self,manifest,names,regions):
        attrs=list(dict.fromkeys((e['label'],e['token']) for e in manifest if e['label']!='person'))
        req=[set(self.index[t]) for _,t in attrs];ns=[set().union(*(docs for name,docs in self.names.items() if name==n or suffix(name,n))) for n in names];exact=[set(self.names[n]) for n in names];rs=[set(self.regions[t]) for t in regions]
        ids=any(l!='address' for l,t in attrs);address=any(l=='address' for l,t in attrs) or bool(rs);name=bool(ns);route='mixed' if sum((ids,address,name))>1 else 'identifier' if ids else 'address' if address else 'name' if name else 'semantic'
        return req,ns,exact,rs,route


class Registry:
    """Version-scoped group and occurrence index. Unresolved candidates are
    not inherited; a matching group is only a retrieval hint, never authority."""
    def __init__(self,snap,detected,key,ready,*,allow_append_preflight=False):
        from .v7_er_final_policy import scoped,POLICY
        require(snap["schema"]=="v7_er_candidate_snapshot_v1" and snap["policy"]==POLICY,"REGISTRY_SCHEMA")
        # Only an explicitly opted-in, non-serving append preflight may read
        # a candidate append snapshot. Live runtime still rejects it.
        append_ok="append_policy" not in snap
        if allow_append_preflight:
            from .v7_er_append_guard_v3 import APPEND_POLICY
            append_ok=append_ok or snap.get("append_policy")==APPEND_POLICY
        require(append_ok and all(snap[k] is False for k in
                ("restore_authorized","serving_changed","db_writes","identity_ids_persistent","external_transfer_approved")),"REGISTRY_SCOPE")
        payload=dict(snap);revision=payload.pop("snapshot_revision")
        require(scoped(key,"snapshot",payload)==revision,"REGISTRY_HMAC")
        require(len(snap["source_index"])==len(ready) and
                {r["document_id"]:r["source_hash"] for r in snap["source_index"]}==ready,"REGISTRY_SOURCE_DRIFT")
        require({d for d,_,_ in detected}==set(ready),"REGISTRY_DOCUMENTS")
        self.revision=revision;self.docs=defaultdict(set);self.by_name=defaultdict(set)
        self.by_attr=defaultdict(set);self.group_names=defaultdict(set)
        self.group_attrs=defaultdict(set);self.direct=defaultdict(set)
        self.group_rows=[];self.pending=set();self.doc_tokens=defaultdict(set)
        refs={};attrs={}
        for did,raw,es in detected:
            require(hashlib.sha256(raw.encode()).hexdigest()==ready[did],"REGISTRY_RAW_HASH")
            for e in es:
                lab,a,b=e["label"],e["start"],e["end"]
                token,norm=make_hmac_token(key,lab,raw[a:b])
                self.doc_tokens[did].add(token)
                if lab=="person":
                    ref=scoped(key,"mention",[did,ready[did],a,b])
                    require(ref not in refs,"REGISTRY_DUP_MENTION")
                    refs[ref]=(did,a,b,token,norm)
                else:
                    ref=scoped(key,"attribute_occurrence",[did,ready[did],lab,a,b])
                    require(ref not in attrs,"REGISTRY_DUP_ATTRIBUTE")
                    attrs[ref]=(did,lab,token)
        require(len(snap["mentions"])==len(refs),"REGISTRY_MENTION_COUNT")
        seen=set()
        for m in snap["mentions"]:
            ref=m["mention_ref"];require(ref in refs and ref not in seen,"REGISTRY_MENTION_REF")
            did,a,b,_,_=refs[ref]
            require((m["document_id"],m["start"],m["end"],m["source_hash"])==(did,a,b,ready[did]),"REGISTRY_MENTION_DRIFT")
            seen.add(ref)
        loc={};states={}
        for g in snap["groups"]:
            gid=g["group_revision"];ms=g["mention_refs"];state=g["status"]
            require(gid not in states and ms and len(set(ms))==len(ms) and
                    gid==scoped(key,"group_revision",[POLICY,sorted(ms)]),"REGISTRY_GROUP_REF")
            require(state in ("RESOLVED_HYPOTHESIS","UNRESOLVED") and g["restore_authorized"] is False,"REGISTRY_GROUP_STATE")
            states[gid]=state
            for ref in ms:
                require(ref in refs and ref not in loc,"REGISTRY_PARTITION")
                loc[ref]=gid;did,_,_,token,norm=refs[ref]
                self.docs[gid].add(did);self.by_name[norm].add(gid);self.group_names[gid].add(norm)
                self.group_rows.append((did,gid,token))
        require(set(loc)==set(refs),"REGISTRY_PARTITION_COVERAGE")
        pending_refs=set()
        for row in snap["pending"]:
            ref=row["mention_ref"];gid=row["group_revision"]
            require(ref not in pending_refs and loc.get(ref)==gid and states[gid]=="UNRESOLVED" and
                    row["restore_authorized"] is False,"REGISTRY_PENDING")
            pending_refs.add(ref);self.pending.add(gid)
            require(all(c["group_revision"] in states and c["group_revision"]!=gid and
                        c["status"]=="PROVISIONAL_ONLY" for c in row["candidates"]),"REGISTRY_PENDING_TARGET")
        require(self.pending=={g for g,s in states.items() if s=="UNRESOLVED"},"REGISTRY_PENDING_COVERAGE")
        require({r for r,g in loc.items() if g in self.pending}==pending_refs,"REGISTRY_PENDING_MEMBERS")
        seen=set()
        for e in snap["ownership"]:
            ref=e["occurrence_ref"];gid=e["group_revision"];ms=e["mention_refs"]
            require(ref in attrs and ref not in seen and gid in states and gid not in self.pending and ms,"REGISTRY_OWNER")
            did,lab,token=attrs[ref]
            require(all(loc.get(m)==gid and refs[m][0]==did for m in ms),"REGISTRY_OWNER_PROVENANCE")
            seen.add(ref);self.by_attr[token].add(gid);self.group_attrs[gid].add(token);self.direct[gid,token].add(did)
        # Search signals are scoped to source occurrences, never inherited attributes.
        self.counts=dict(groups=len(states),mentions=len(refs),attributes=len(attrs),
                         owned_occurrences=len(seen),pending=len(pending_refs))
    def select(self,names,manifest,allowed):
        """Single-name or identifier-only queries. Multi-person and unresolved
        queries fall back to the ordinary hybrid search. ACL must be supplied
        by caller; offline evaluation uses all READY only."""
        names=list(dict.fromkeys(names))
        tokens=list(dict.fromkeys(e["token"] for e in manifest if e["label"]!="person"))
        if len(names)>1:return "MULTI_NAME",set()
        if not names and not tokens:return "NO_IDENTITY_CONDITION",set()
        if names:
            candidates=set(self.by_name.get(names[0],set()))
            if not candidates:return "NO_EXACT_NAME",set()
        else:
            candidates=set().union(*(self.by_attr.get(t,set()) for t in tokens))
        # A named group counts as accessible only if at least one of its
        # mentions is in scope; identifiers require direct in-scope evidence.
        candidates={g for g in candidates if self.docs[g]&allowed}
        if tokens:
            candidates={g for g in candidates if g not in self.pending and
                        all(self.direct[g,t]&allowed for t in tokens)}
            if len(candidates)!=1:return "AMBIGUOUS_OR_UNOWNED_ATTR",set()
            g=next(iter(candidates))
            return "OWNED_ATTR_UNIQUE",self.docs[g]&allowed
        if len(candidates)!=1:return "AMBIGUOUS_NAME",set()
        g=next(iter(candidates))
        if g in self.pending:return "UNRESOLVED_NAME",set()
        return "UNIQUE_NAME_HINT",self.docs[g]&allowed

def registry_ranks(base,semantic,docs,req,ns,rs,exact):
    """Keep direct condition ordering unchanged; identity is a soft RRF
    channel or a tier tie-break. Never hard filter semantic candidates."""
    if not docs:return list(base),list(base)
    rank={d:i for i,d in enumerate(base,1)}
    # identity membership ties at rank one; no artificial doc-ID advantage.
    pool=set(base)|docs
    def direct(d):return (cov(d,req),cov(d,rs),cov(d,ns))
    def hybrid(d):return 1/(60+rank[d]) if d in rank else semantic.get(d,0)/3
    soft=sorted(pool,key=lambda d:(tuple(-v for v in direct(d)),
                -(hybrid(d)+(0.5/61 if d in docs else 0)),
                -cov(d,exact),rank.get(d,10**9),d))
    tier=sorted(pool,key=lambda d:(tuple(-v for v in direct(d)), -int(d in docs),
                -hybrid(d),-cov(d,exact),rank.get(d,10**9),d))
    return soft,tier

def registry_test():
    from .v7_er_final_policy import snapshot
    key=b"x"*32
    raws={"A":"가상민 010-1234-5678","B":"가상민 010-9999-8888","C":"가상민"}
    ready={d:hashlib.sha256(t.encode()).hexdigest() for d,t in raws.items()}
    a,b,c=[(d,0,3) for d in "ABC"];va=("A","phone_number",4,len(raws["A"]))
    vb=("B","phone_number",4,len(raws["B"]))
    rows=[(d,t,[dict(label="person",start=0,end=3)]+
           ([dict(label="phone_number",start=4,end=len(t))] if d!="C" else [])) for d,t in raws.items()]
    dec=dict(mention=list(c),original=0,preferred=None,candidates=[
       dict(part=0,template_similarity=.5,max_gb=.9),dict(part=1,template_similarity=.5,max_gb=.9)])
    snap=snapshot(key,ready,[{a,b,c}],([{a,c},{b}],{},{}),
                  ([{a},{b},{c}],{va:(a,),vb:(b,)},dict(decisions=[dec])))
    reg=Registry(snap,rows,key,ready);name=make_hmac_token(key,"person","가상민")[1]
    tok=make_hmac_token(key,"phone_number",raws["A"][4:])[0]
    man=[dict(label="phone_number",token=tok)]
    require(reg.select([name],[],set(raws))==("AMBIGUOUS_NAME",set()),"REGISTRY_AMBIGUOUS_TEST")
    require(reg.select([name],man,set(raws))==("OWNED_ATTR_UNIQUE",{"A"}),"REGISTRY_ATTR_TEST")
    require(reg.select([name],man,{"B","C"})[1]==set(),"REGISTRY_ACL_TEST")
    require(reg.select([name],man+[dict(label="email",token="absent")],set(raws))[1]==set(),"REGISTRY_MISSING_TEST")
    soft,tier=registry_ranks(["B","A"],{},{"A"},[{"B"}],[],[],[])
    require(soft==tier==["B","A"],"REGISTRY_DIRECT_PRECEDENCE")
    require(registry_ranks(["B","A"],{},set(),[],[],[],[])[0]==["B","A"],"REGISTRY_FALLBACK")
    print("V7_PERSON_RETRIEVER_SELF_TEST_PASS",flush=True)


def metrics(ranks,gold,confusable=None):
    confusable=confusable or {}
    out={};n=len(gold)
    for mode,rows in ranks.items():
        require(set(rows)==set(gold),'QUERY_COVERAGE');hit=[0,0,0];rr=0;rec=0;micro=0;den=0;complete=0;returned=0;total5=0;conf5=0;conf_before=0
        for q,rel in gold.items():
            r=rows[q];require(len(r)==len(set(r)),'DUP_RANK');returned+=bool(r);total5+=len(r[:5]);cf=confusable.get(q,set());conf5+=len(set(r[:5])&cf);conf_before+=sum(d in cf for d in r[:next((i for i,d in enumerate(r[:5]) if d in rel),5)]);m=len(set(r[:5])&rel);den+=len(rel);micro+=m;rec+=m/len(rel) if rel else 0;complete+=bool(rel) and rel<=set(r[:5]);rr+=next((1/i for i,d in enumerate(r,1) if d in rel),0)
            for j,k in enumerate((1,3,5)):hit[j]+=bool(set(r[:k])&rel)
        out[mode]=dict(hit1=hit[0]/n,hit3=hit[1]/n,hit5=hit[2]/n,mrr=rr/n,macro_recall5=rec/n,micro_recall5=micro/den if den else 0,complete5=complete,precision5=micro/total5 if total5 else None,returned_coverage=returned/n,confusable5=conf5,confusable_before_first_relevant=conf_before,hit_counts=hit,gold_memberships=den)
    return out

def self_test():
    rr_self_test();key=b'x'*32;p,n=make_hmac_token(key,'person','가상민');t,m=make_hmac_token(key,'phone_number','010-1234-5678');mapping={p:('person',n),t:('phone_number',m)}
    c=Corpus([('A#0','A',0,p+' 업무 '+t,[p,t])],mapping,[('A','g',p)],key,{'A'});assert c.plain['A']=='업무';assert mark(p,mapping,['가상민'])=='검색인물1';assert c.conditions([{'label':'phone_number','token':t}],['가상민'],[])[-1]=='mixed';assert metrics({'x':{'Q':['A']}},{'Q':{'A'}})['x']['hit1']==1
    print('V7_DB_RETRIEVAL_SELF_TEST_PASS',flush=True)


def timing_summary(values):
    if not values:return dict(n=0)
    return dict(n=len(values),mean_ms=round(float(np.mean(values))*1000,2),
                p50_ms=round(float(np.percentile(values,50))*1000,2),
                p95_ms=round(float(np.percentile(values,95))*1000,2),
                max_ms=round(max(values)*1000,2))

def plain_rank(base,ce,q,docs,cond,route,k):
    if route not in ("name","semantic","mixed") or not q or min(k,len(base))<2:return list(base)
    prefix=base[:k];pos={d:i for i,d in enumerate(prefix)}
    vals=ce.score([(q,docs[d]) for d in prefix])
    return sorted(prefix,key=lambda d:(tuple(-v for v in cond(d)),-vals[pos[d]],pos[d]))+base[k:]

def adaptive_k(base,cond,route,state):
    # Never narrow ambiguous names, multi-person or semantic routes.
    if route not in ("name","mixed") or state not in ("UNIQUE_NAME_HINT","OWNED_ATTR_UNIQUE") or not base:return 8
    tier=cond(base[0])
    count=sum(cond(d)==tier for d in base)
    return 4 if 0<count<=4 and any(tier) else 8

def speed_self_test():
    class Mock:
        def __init__(self):self.pairs=0
        def score(self,p):self.pairs+=len(p);return list(range(len(p)))
    c=Mock();docs={str(i):str(i) for i in range(10)};b=list(docs)
    cond=lambda d:(int(int(d)<3),)
    require(adaptive_k(b,cond,"name","UNIQUE_NAME_HINT")==4,"ADAPT_K")
    require(adaptive_k(b,cond,"name","AMBIGUOUS_NAME")==8,"AMBIGUOUS_K")
    require(adaptive_k(b,cond,"semantic","UNIQUE_NAME_HINT")==8,"SEMANTIC_K")
    require(plain_rank(b,c,"q",docs,cond,"name",4)==["2","1","0","3","4","5","6","7","8","9"],"PLAIN_RANK")
    require(c.pairs==4 and plain_rank(b,c,"q",docs,cond,"identifier",8)==b and c.pairs==4,"FAST_ROUTE")
    print("V7_SPEED_SELF_TEST_PASS",flush=True)

def review_audit(cur,ready):
    cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status ORDER BY privacy_status")
    counts=dict(cur.fetchall())
    cur.execute("SELECT count(*) FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status<>'READY'")
    nonready_chunks=cur.fetchone()[0]
    require(nonready_chunks==0,"NONREADY_CHUNK")
    require(counts.get("READY")==len(ready) and sum(counts.values())==187,"DOCUMENT_SCOPE")
    emit("V7_REVIEW_AUDIT",status_counts=counts,nonready_chunks=nonready_chunks,
         registry_ready_docs=len(ready),review_to_registry_writer_tested=False)
    return counts



def equal_ranks(docs,values):
    # Competition ranks: equal evidence gets equal rank.
    order=sorted(docs,key=lambda d:-values[d]);out={};last=None
    for i,d in enumerate(order,1):
        if i==1 or values[d]!=last:rank=i
        out[d]=rank;last=values[d]
    return out

def blend_rank(base,prefix,logits,cond,weight=1.0):
    pos={d:i for i,d in enumerate(base,1)}
    cr=equal_ranks(prefix,logits)
    return sorted(prefix,key=lambda d:(tuple(-v for v in cond(d)),
        -(weight/(60+cr[d])+1/(60+pos[d])),pos[d]))+[d for d in base if d not in cr]

def focused_prefix(base,cond,k):
    if not base:return []
    # The leading condition tier cannot be displaced by a weaker tier.
    tier=cond(base[0])
    return [d for d in base if cond(d)==tier][:k] if any(tier) else base[:k]

def shortlist(rank,ds,cond,expected,route,absolute,delta,mode,cap=20):
    # Rank is ordinal; use actual cosine for threshold, not RRF or logit.
    # With explicit conditions, keep only complete coverage when available;
    # missing conditions yield no evidence, not a forced irrelevant document.
    if not rank:return []
    constrained=any(expected)
    eligible=[d for d in rank if cond(d)==expected] if constrained else list(rank)
    if not eligible:return []
    if mode=="direct" and route in ("identifier","address") and constrained:
        return eligible[:cap]
    best=max(ds[d] for d in eligible)
    # Absolute floor AND relative drop; no forced top-1 if all scores are low.
    return [d for d in eligible if ds[d]>=absolute and ds[d]>=best-delta][:cap]

def selection_metrics(ranks,gold,confusable):
    out={}
    for mode,rows in ranks.items():
        n=len(gold);tp=total=den=hit=complete=conf=0;rec=0.;counts=[]
        for q,rel in gold.items():
            rank=rows[q];m=len(set(rank)&rel);tp+=m;total+=len(rank);den+=len(rel);hit+=bool(m)
            complete+=bool(rel) and rel<=set(rank);conf+=len(set(rank)&confusable[q]);rec+=m/len(rel) if rel else 0.;counts.append(len(rank))
        out[mode]=dict(hit=hit/n,macro_recall=rec/n,micro_recall=tp/den,precision=tp/total if total else None,
            complete=complete,confusable=conf,mean_docs=total/n,p95_docs=float(np.percentile(counts,95)),empty=sum(c==0 for c in counts),total_docs=total)
    return out

def policy_test():
    b=["A","B","C"];ds={"A":.7,"B":.68,"C":.9};cond=lambda d:(int(d!="C"),0,0)
    require(focused_prefix(b,cond,8)==["A","B"],"FOCUS_TEST")
    require(shortlist(b,ds,cond,(1,0,0),"name",.4,.05,"cosine")==["A","B"],"CUTOFF_TIER")
    require(shortlist(b,ds,cond,(2,0,0),"name",.4,.05,"cosine")==[],"MISSING_CONDITION")
    require(shortlist(b,ds,cond,(1,0,0),"name",.8,.05,"cosine")==[],"CUTOFF_EMPTY")
    require(shortlist(b,ds,cond,(1,0,0),"identifier",.8,.05,"direct")==["A","B"],"DIRECT_TEST")
    require(blend_rank(b,["A","B"],{"A":0.,"B":0.},cond)==b,"TIE_TEST")
    print("V7_RETRIEVAL_POLICY_SELF_TEST_PASS",flush=True)



def passage_views(text,mapping):
    """Split masked source without cutting placeholders; preserve line order.
    Overlapping windows of up to ~600 characters, with safe long-line splits.
    The resulting plain strings are the only text embedded/scored.
    """
    units=[]
    for part in re.split(r"\n+|(?<=[.!?。])\s+",text):
        if not part.strip():continue
        # Split on whitespace, keeping placeholder units intact.
        words=part.split();buf=[];size=0
        for w in words:
            if buf and size+len(w)+1>600:
                units.append(" ".join(buf));buf=[];size=0
            buf.append(w);size+=len(w)+1
        if buf:units.append(" ".join(buf))
    views=[];seen=set()
    for i in range(len(units)):
        window=units[i]
        for j in range(i+1,min(i+3,len(units))):
            if len(window)+1+len(units[j])>600:break
            window+=" "+units[j]
        txt=plain(window)
        ns={mapping[t][1] for t in TOKEN.findall(window) if t in mapping and mapping[t][0]=="person"}
        if txt and (txt,tuple(sorted(ns))) not in seen:
            views.append((txt,ns));seen.add((txt,tuple(sorted(ns))))
    if not views:views=[(plain(text),set())]
    return views

def best_passages(passage_scores,passages,indices,names):
    scores={};views={}
    for d,ix in indices.items():
        target=[i for i in ix if any(n==v or suffix(v,n) for n in names for v in passages[i][1])]
        # A local name mention is a relevance hint, never proof of ownership.
        # Use the global passage max for recall; for the CE view prefer a
        # name-bearing window only when its semantic score is near that max.
        best=max(ix,key=lambda i:(float(passage_scores[i]),-i))
        near=[i for i in target if float(passage_scores[i])>=float(passage_scores[best])-.03]
        view=max(near,key=lambda i:(float(passage_scores[i]),-i)) if near else best
        scores[d]=float(passage_scores[best]);views[d]=passages[view][0]
    return scores,views

def group_balanced_prefix(prior,cond,k,groups_by_doc):
    """Diversify CE evaluation, not identity assignment. Only leading tier.
    Documents mentioning multiple candidate groups cover all of those groups.
    """
    if not prior:return []
    tier=cond(prior[0]);pool=[d for d in prior if cond(d)==tier]
    if not any(tier):pool=list(prior)
    wanted=set().union(*(groups_by_doc.get(d,set()) for d in pool))
    if len(wanted)<2:return pool[:k]
    picked=[];covered=set()
    for d in pool:
        new=groups_by_doc.get(d,set())-covered
        if new:
            picked.append(d);covered.update(new)
        if len(picked)>=k or covered==wanted:break
    picked.extend(d for d in pool if d not in picked)
    return picked[:k]

def rank_with_ce(prior,prefix,logits,cond):
    # Only permute the selected documents within their condition tier.
    # Other candidates keep their position, avoiding unscored demotion.
    out=list(prior)
    tiers={cond(d) for d in prefix}
    for tier in tiers:
        ps=[i for i,d in enumerate(prior) if d in logits and cond(d)==tier]
        ds=sorted((prior[i] for i in ps),key=lambda d:-logits[d])
        for i,d in zip(ps,ds):out[i]=d
    return out

def clear_gap(pool,values,minimum,ratio=3.0):
    """Return rejected docs only when a pronounced internal gap exists.
    No probability interpretation of CE logits; no gap with <3 observations.
    """
    if len(pool)<3 or not all(d in values for d in pool):return set()
    order=sorted(pool,key=lambda d:-values[d])
    gaps=[values[a]-values[b] for a,b in zip(order,order[1:])]
    positive=[v for v in gaps if v>1e-9]
    if len(positive)<2:return set()
    idx=max(range(len(gaps)),key=lambda i:gaps[i])
    others=[g for i,g in enumerate(gaps) if i!=idx]
    background=float(np.median(others))
    if gaps[idx]<minimum or gaps[idx]<ratio*max(background,1e-9):return set()
    return set(order[idx+1:])

def provisional_selection(rank,ds,cond,expected,route,*,absolute=.30,delta=.08):
    selected=shortlist(rank,ds,cond,expected,route,absolute,delta,"direct")
    if selected or not rank:return selected,False
    tier=max(cond(d) for d in rank)
    if not any(tier):return [],False
    pool=[d for d in rank[:20] if cond(d)==tier]
    if not pool:return [],False
    if route=="address" and tier[1]>0:return pool,True
    best=max(ds[d] for d in pool)
    chosen=[d for d in pool if ds[d]>=absolute and ds[d]>=best-delta]
    return chosen,bool(chosen)

def boundaries(pool,ds,logits,route,provisional):
    if provisional or route not in ("name","semantic","mixed"):
        return {m:list(pool) for m in ("CUTOFF","DENSE_GAP","CE_GAP","AGREE_GAP")}
    dense_rejected=clear_gap(pool,ds,.02)
    # CE is only used for boundary detection if every selected candidate
    # has been scored with the same representation. Missing is not negative.
    ce_rejected=clear_gap(pool,logits,.5)
    return dict(CUTOFF=list(pool),DENSE_GAP=[d for d in pool if d not in dense_rejected],
                CE_GAP=[d for d in pool if d not in ce_rejected],
                AGREE_GAP=[d for d in pool if d not in (dense_rejected&ce_rejected)])

def extra_test():
    require(clear_gap(["a","b","c","d"],dict(a=.7,b=.69,c=.61,d=.60),.02)=={"c","d"},"DENSE_GAP")
    require(not clear_gap(["a","b"],dict(a=.7,b=.4),.02),"SHORT_GAP")
    require(not clear_gap(["a","b","c"],dict(a=2,b=1),.5),"UNSCORED_GAP")
    g={"a":{"A"},"b":{"A"},"c":{"B"}}
    require(group_balanced_prefix(["a","b","c"],lambda d:(1,),2,g)==["a","c"],"GROUP_BALANCE")
    require(rank_with_ce(["a","b","c"],["a","c"],{"a":0,"c":1},lambda d:(1,))==["c","b","a"],"RANK_SLOTS")
    require(boundaries(["a","b","c"],{"a":.9,"b":.89,"c":.5},{}, "name",True)["DENSE_GAP"]==["a","b","c"],"PROVISIONAL_PROTECT")
    views=[("context",set()),("named",{"name"}),("other",{"name"})]
    ps,chosen=best_passages([.80,.79,.70],views,{"D":[0,1,2]},["name"])
    require(ps["D"]==.80 and chosen["D"]=="named","NEAR_NAME_WINDOW")
    ps,chosen=best_passages([.80,.70,.60],views,{"D":[0,1,2]},["name"])
    require(chosen["D"]=="context","SEMANTIC_WINDOW_FALLBACK")
    print("V7_PASSAGE_SELECTION_SELF_TEST_PASS",flush=True)



def rescue_top1(rank,chosen,cond,expected,ps,provisional,cap=20,*,absolute=.30,delta=.08):
    # Keep the independently ranked first candidate only if passage evidence
    # also satisfies the existing absolute/relative criteria. No forced result.
    if provisional or not chosen or not rank or len(chosen)>=cap:return list(chosen),None
    d=rank[0]
    if d in chosen or cond(d)!=expected:return list(chosen),None
    eligible=[x for x in rank if cond(x)==expected]
    if not eligible:return list(chosen),None
    best=max(ps[x] for x in eligible)
    if ps[d]<absolute or ps[d]<best-delta:return list(chosen),None
    wanted=set(chosen)|{d}
    return [x for x in rank if x in wanted],d

def reserve_candidates(rank,chosen,cond,expected,route):
    # Reserve is not the selected evidence. No automatic HCX payload expansion.
    if route not in ("name","mixed") or not any(expected):return []
    return [d for d in rank if d not in chosen and cond(d)==expected]

def cutoff_test():
    c=lambda d:(0,0,1) if d!="z" else (0,0,0)
    p={"a":.55,"b":.59,"c":.31,"z":.99}
    require(rescue_top1(["a","b","c","z"],["b"],c,(0,0,1),p,False)==(["a","b"],"a"),"TOP1_RESCUE")
    require(rescue_top1(["c","b","a"],["b"],c,(0,0,1),p,False)==(["b"],None),"TOP1_LOW")
    require(rescue_top1(["z","b"],["b"],c,(0,0,1),p,False)==(["b"],None),"TOP1_CONDITION")
    require(rescue_top1(["a","b"],["b"],c,(0,0,1),p,True)==(["b"],None),"PROVISIONAL_GUARD")
    require(reserve_candidates(["a","b","c","z"],["b"],c,(0,0,1),"name")==["a","c"],"RESERVE")
    print("V7_CUTOFF_RESCUE_SELF_TEST_PASS",flush=True)

def cached_vectors(dense,texts,kind,folder):
    import tempfile
    from importlib.metadata import version
    # Fingerprint the exact ordered encoder inputs, revision and settings.
    meta=dict(schema="v7_dense_cache_v1",kind=kind,revision=BGE_REV,
              pooling=dense.mode,max_length=512,precision="float32",
              torch=version("torch"),transformers=version("transformers"))
    fp=hashlib.sha256(json.dumps([meta,texts],ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()).hexdigest()
    if folder is None:return dense.encode(texts,kind),False
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=folder/(kind+"_"+fp+".npz")
    def valid(v):
        return v.dtype==np.float32 and v.shape==(len(texts),1024) and np.isfinite(v).all() and np.allclose(np.linalg.norm(v,axis=1),1,atol=1e-4)
    if path.exists():
        with np.load(path,allow_pickle=False) as f:
            v=f["vectors"];require(str(f["fingerprint"].item())==fp and valid(v),"CACHE_INVALID")
            require(str(f["sha256"].item())==hashlib.sha256(v.tobytes()).hexdigest(),"CACHE_CHECKSUM")
        emit("V7_EMBED_CACHE",kind=kind,hit=True,count=len(texts))
        return v,True
    v=dense.encode(texts,kind);require(valid(v),"CACHE_VECTOR_INVALID")
    with tempfile.NamedTemporaryFile(dir=folder,suffix=".npz",delete=False) as f:
        tmp=Path(f.name)
        try:
            np.savez(f,vectors=v,fingerprint=fp,sha256=hashlib.sha256(v.tobytes()).hexdigest());f.flush();os.fsync(f.fileno())
            os.replace(tmp,path)
        finally:
            if tmp.exists():tmp.unlink()
    emit("V7_EMBED_CACHE",kind=kind,hit=False,count=len(texts))
    return v,False

def address_audit(q,doc,prepared,detected,corpus,key):
    # Diagnostics only, after predictions frozen. No raw values in report.
    _,_,manifest,names,regs=prepared[q]
    addresses=[e["token"] for e in manifest if e["label"]=="address"]
    raw,es=detected[doc]
    spans=[e for e in es if e["label"]=="address"]
    paths=region_paths(raw)
    matched=[(a,b) for a,b,p in paths if _key(key,p) in regs or (p.count("/")==2 and _key(key,p.rsplit("/",1)[0]) in regs)]
    covered=sum(any(e["start"]<=a and b<=e["end"] for e in spans) for a,b in matched)
    return dict(query_address_tokens=len(addresses),query_region_keys=len(regs),
        exact_address_matches=sum(doc in corpus.index[t] for t in addresses),
        indexed_region_matches=sum(doc in corpus.regions[t] for t in regs),
        detected_address_spans=len(spans),raw_region_paths=len(paths),
        matching_raw_region_paths=len(matched),matching_raw_paths_covered_by_address_span=covered,
        raw_region_overlap_is_diagnostic_only=True)



def detected_region_keys(raw,spans,key):
    """Supplement normalized address index using only fully covered
    regional paths in existing typed address occurrences. No new NER
    spans, no raw-text search outside typed addresses, no exact-token change.
    """
    keys=set()
    for a,b,p in region_paths(raw):
        if any(e["label"]=="address" and e["start"]<=a<b<=e["end"] for e in spans):
            keys.add(_key(key,p))
            if p.count("/")==2:keys.add(_key(key,p.rsplit("/",1)[0]))
    return keys

def supplement_regions(corpus,detected,ready,key):
    added=0;docs=set()
    for d,raw,es in detected:
        require(d in ready and d in corpus.text and hashlib.sha256(raw.encode()).hexdigest()==ready[d],"REGION_SOURCE_DRIFT")
        for e in es:
            if e["label"]=="address":
                tok,norm=make_hmac_token(key,"address",raw[e["start"]:e["end"]])
                require(d in corpus.index[tok] and corpus.mapping[tok]==("address",norm),"REGION_TOKEN_DRIFT")
        for k in detected_region_keys(raw,es,key):
            if d not in corpus.regions[k]:
                corpus.regions[k].add(d);added+=1;docs.add(d)
    return dict(added_document_region_pairs=added,affected_documents=len(docs),
                exact_tokens_changed=False,source="VERIFIED_TYPED_ADDRESS_OFFSETS")

def region_supplement_test():
    key=b"x"*32;raw="배송지: 서울 강남구 안내"
    paths=region_paths(raw);require(len(paths)==1,"REGION_TEST_PATH")
    a,b,p=paths[0];k=_key(key,p)
    require(detected_region_keys(raw,[dict(label="address",start=0,end=b)],key)=={k},"REGION_PREFIX_TEST")
    require(not detected_region_keys(raw,[dict(label="address",start=a+1,end=b)],key),"REGION_PARTIAL_TEST")
    require(not detected_region_keys(raw,[dict(label="person",start=a,end=b)],key),"REGION_WRONG_TYPE_TEST")
    require(not detected_region_keys(raw,[],key),"REGION_UNTYPED_TEST")
    print("V7_REGION_SUPPLEMENT_SELF_TEST_PASS",flush=True)


def main():
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path);p.add_argument('--batch',type=int,default=4);p.add_argument('--threads',type=int,default=4);p.add_argument('--model-dir',type=Path);p.add_argument('--snapshot',type=Path,default=Path.home()/'aegis_private_audit/e2e_runtime/v7_er_candidate_snapshot_v1.json');p.add_argument('--documents',type=Path,default=Path.home()/'AegisRAG/step2_privacy_rag/local_eval/holdout_labeled.jsonl');p.add_argument('--self-test',action='store_true');p.add_argument('--embedding-cache',type=Path);a=p.parse_args();self_test();registry_test();speed_self_test();policy_test();extra_test();cutoff_test();region_supplement_test()
    if a.self_test:return
    require(a.out and not a.out.exists() and a.out.resolve().is_relative_to((Path.home()/'aegis_private_audit').resolve()),'OUTPUT_REQUIRED_OR_EXISTS');require(a.batch>0 and a.threads>0,'BAD_ARGS');os.umask(0o077)
    if a.embedding_cache is not None:require(a.embedding_cache.resolve().is_relative_to((Path.home()/'aegis_private_audit').resolve()),'CACHE_SCOPE')
    from dotenv import dotenv_values
    from . import config
    from .v7_model_store import read_manifest,verify,provision,DEFAULT_LOCAL
    from .v7_context_validated import ContextValidatedOnepass
    import psycopg
    env=dotenv_values(Path.cwd()/'.env');require(Path.cwd().name=='privacy-rag-e2e' and config.DB_HOST==env.get('DB_HOST')=='127.0.0.1' and config.DB_PORT==5545 and env.get('DB_PORT')=='5545' and config.DB_NAME==env.get('POSTGRES_DB')=='aegisrag_v7_e2e' and config.DATA_VERSION=='v1' and config.EMBED_DIM==1024,'DB_TARGET_GUARD');key=bytes.fromhex(config.HMAC_KEY);require(len(key)==32 and config.HMAC_KEY==env.get('HMAC_KEY'),'KEY_GUARD')
    from . import v7_reer_eval as V
    require(V.sha(a.documents)==V.DOC_SHA,'DOCUMENT_HASH')
    detected,dk,ready=V.read_detected(a.documents);require(dk==key and len(ready)==185,'READY_SCOPE')
    t0=time.perf_counter();registry=Registry(json.loads(a.snapshot.read_text()),detected,key,ready);registry_init=time.perf_counter()-t0
    def connect():return psycopg.connect(host='127.0.0.1',port=5545,dbname='aegisrag_v7_e2e',user='migration_user',password=env['MIGRATION_PASSWORD'],connect_timeout=5)
    def guard(cur):
        cur.execute('SELECT version_num FROM public.alembic_version');require(cur.fetchall()==[('0008',)],'MIGRATION_GUARD');cur.execute("SELECT status FROM auth.data_version WHERE version='v1'");require(cur.fetchall()==[('BUILDING',)],'NOT_BUILDING')
    def read(cur):
        cur.execute("SELECT c.chunk_id,c.doc_id,c.chunk_idx,c.masked_text,c.tokens FROM rag.chunks c JOIN rag.document_info d ON d.document_id=c.doc_id WHERE d.privacy_status='READY' ORDER BY c.doc_id,c.chunk_idx");return cur.fetchall()
    with connect() as conn,conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        guard(cur)
        cur.execute("SELECT document_id,source_hash FROM rag.document_info WHERE privacy_status='READY'")
        require(dict(cur.fetchall())==ready,"DB_READY_DRIFT")
        status_counts=review_audit(cur,ready)
        rows=read(cur);allowed={r[1] for r in rows};require(allowed==set(ready),"A187_READY_SCOPE")
        ts=sorted({t for r in rows for t in r[4] if not t.startswith('region_v1_')})
        cur.execute('SELECT token,label,normalized FROM vault.token_map WHERE token=ANY(%s)',(ts,))
        mapping={t:(l,n) for t,l,n in cur.fetchall()};require(set(mapping)==set(ts),"MAPPING_SCOPE")
        bydoc=defaultdict(set)
        for _,did,_,_,tokens in rows:bydoc[did].update(t for t in tokens if not t.startswith('region_v1_'))
        require(all(registry.doc_tokens[d]==bydoc[d] for d in allowed),"REGISTRY_CHUNK_TOKEN_DRIFT")
    corpus=Corpus(rows,mapping,registry.group_rows,key,allowed)
    region_update=supplement_regions(corpus,detected,ready,key)
    emit('V7_REGION_SUPPLEMENT',**region_update)
    dids=sorted(corpus.plain)
    emit("V7_PERSON_CORPUS_READY",docs=len(dids),chunks=len(rows),registry=registry.counts,scope="offline_all_READY_not_live_ACL")
    root=Path.home()/'AegisRAG/step2_privacy_rag/local_eval';qp=root/'holdout_retrieval_queries.jsonl';gp=root/'holdout_retrieval_queries_gold.jsonl';qs=[]
    for line in qp.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():continue
        r=json.loads(line);v=[r[k] for k in ('query','question','text') if isinstance(r.get(k),str)];require(v and len(set(v))==1,'QUERY_FORMAT');qs.append((r['qid'],v[0]))
    require(len(qs)==len({q for q,_ in qs})==88,'QUERY_COUNT')
    os.environ.update(HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',TOKENIZERS_PARALLELISM='false',PII_SPANS_CACHE='',PII_SPANS_FALLBACK='0',PII_SPANS_FILTER='0',PII_NUM_THREADS=str(a.threads))
    manifest=read_manifest(Path.cwd()/'models/v7_model_release.json');require(manifest['revision']=='8ff10e86137c4abb2f402a0fd91264b7c02f6404','V7_REVISION')
    if a.model_dir:folder=verify(a.model_dir,manifest)
    else:
        from huggingface_hub import snapshot_download
        folder,_=provision(manifest,DEFAULT_LOCAL,fetch=lambda m:snapshot_download(m['repo_id'],revision=m['revision'],allow_patterns=sorted(m['sha256']),local_files_only=True,token=False))
    t0=time.perf_counter();detector=ContextValidatedOnepass(folder);ner_init=time.perf_counter()-t0;prepared={};states=Counter();query_prep={}
    class Capture:
        def detect(self,text):self.typed,self.meta=detector.detect(text);return self.typed,self.meta
    for i,(qid,text) in enumerate(qs,1):
        t0=time.perf_counter();cap=Capture();dec=from_detector(text,cap,key=key,lookup=corpus.index.__contains__,region_lookup=corpus.regions.__contains__);states[dec.status]+=1
        if dec.output is not None and dec.status in ('SEARCH_READY','RECOVERED_LOCAL'):
            require(dec.external_transfer_approved is False,'QUERY_EGRESS');m=dec.output.safe_token_manifest;names=list(dict.fromkeys(canonicalize('person',text[e['start']:e['end']]) for e in m if e['label']=='person'))
            proj=project(text,dec.output,cap.meta,key=key,query=True,region_lookup=corpus.regions.__contains__);regions=tuple(sorted(set(dec.region_keys)|set(proj.region_keys)));mask=cap.meta['mask_intervals'];record={'mask_intervals':mask,'entities':cap.typed};qplain=' '.join(''.join(' ' if any(e['start']<=j<e['end'] for e in mask) else ch for j,ch in enumerate(text)).split());prepared[qid]=(qplain,marked_view(text,record,names),m,names,regions)
        query_prep[qid]=time.perf_counter()-t0
        if i==1 or i%10==0 or i==88:emit('V7_QUERY_PROGRESS',done=i,total=88,states=dict(states))
    del detector,cap;gc.collect();require(prepared,'NO_PREPARED_QUERIES')
    from kiwipiepy import Kiwi
    t0=time.perf_counter();kiwi=Kiwi(num_workers=1);lex=Lexical({d:kiwi_terms(kiwi,corpus.plain[d]) for d in dids});lex_init=time.perf_counter()-t0
    t0=time.perf_counter();dense=Dense(a.batch,a.threads);dense_init=time.perf_counter()-t0
    t0=time.perf_counter();dv,doc_cache_hit=cached_vectors(dense,[corpus.plain[d] for d in dids],'document',a.embedding_cache);doc_embedding=time.perf_counter()-t0
    t0=time.perf_counter();passages=[];indices={}
    for d in dids:
        views=passage_views(corpus.text[d],mapping)
        indices[d]=list(range(len(passages),len(passages)+len(views)));passages.extend(views)
    pv,passage_cache_hit=cached_vectors(dense,[v[0] for v in passages],"passage",a.embedding_cache);passage_init=time.perf_counter()-t0
    qids=sorted(prepared);dense_times={};dense_scores={};passage_vectors={};passage_times={}

    # Query-time measurement uses one query per forward, not an offline batch of 88.
    for q in qids:
        t0=time.perf_counter();v=dense.encode([prepared[q][0]],"single_query");dense_scores[q]=(v@dv.T)[0];dense_times[q]=time.perf_counter()-t0
        t0=time.perf_counter();passage_vectors[q]=(v@pv.T)[0];passage_times[q]=time.perf_counter()-t0
    del dense;gc.collect()
    t0=time.perf_counter();ce=LocalCE(a.batch,a.threads);ce_init=time.perf_counter()-t0
    modes=("FINAL",)
    ranks={"FINAL":{q:[] for q,_ in qs}};selected={q:[] for q,_ in qs};baseline_selected={q:[] for q,_ in qs};reserves={q:[] for q,_ in qs};rescues={};handoff={};timings={};routes={};candidate_conditions={}
    for i,q in enumerate(qids):
        t0=time.perf_counter();qp_,qm,manifest,names,regs=prepared[q]
        ds=dict(zip(dids,map(float,dense_scores[q])));kl=lex.score(kiwi_terms(kiwi,qp_));dr=ranked(dids,ds,{});kr=ranked([d for d,v in kl.items() if v>0],kl,{})
        req,ns,exact,rs,route=corpus.conditions(manifest,names,regs);sem=fusion([(dr,2),(kr,1)],20);base,_=condition_ranks(sem,ns,req,rs,exact)
        cond=lambda d:(cov(d,req),cov(d,rs),cov(d,ns));expected=(len(req),len(rs),len(ns))
        state,person_docs=registry.select(names,manifest,allowed)
        k=adaptive_k(base,cond,route,state);can_ce=route in ("name","semantic","mixed") and bool(qp_)
        use_passage=route in ("name","mixed") and can_ce
        n=ce.pairs;logits={}
        if use_passage:
            ps,views=best_passages(passage_vectors[q],passages,indices,names)
            pr=ranked(dids,ps,{})
            sem2=fusion([(dr,1),(pr,1),(kr,1)],20)
            pbase,_=condition_ranks(sem2,ns,req,rs,exact)
            combined=sorted(set(pbase)|set(base)|person_docs,key=lambda d:(tuple(-v for v in cond(d)),-sem2.get(d,0),-cov(d,exact),d))
            prior=registry_ranks(combined,sem2,person_docs,req,ns,rs,exact)[0]
            prefix=focused_prefix(prior,cond,k)
            if len(prefix)>=2:logits=dict(zip(prefix,ce.score([(qp_,views[d]) for d in prefix])))
            result=rank_with_ce(prior,prefix,logits,cond)
        else:
            prefix=base[:k] if can_ce else []
            if len(prefix)>=2:logits=dict(zip(prefix,ce.score([(qp_,corpus.plain[d]) for d in prefix])))
            result=rank_with_ce(base,prefix,logits,cond)
            result,_=registry_ranks(result,sem,person_docs,req,ns,rs,exact)
        chosen,prov=provisional_selection(result,ds,cond,expected,route)
        if route=="semantic" and not prov:
            rejected=clear_gap(chosen,ds,.02)
            chosen=[d for d in chosen if d not in rejected]
        baseline_selected[q]=list(chosen)
        rescue=None
        if use_passage:chosen,rescue=rescue_top1(result,chosen,cond,expected,ps,prov)
        if rescue is not None:rescues[q]=rescue
        reserves[q]=reserve_candidates(result,chosen,cond,expected,route)
        require(set(chosen)<=set(result)<=allowed and not (set(reserves[q])&set(chosen)),"FINAL_SCOPE")
        ranks["FINAL"][q]=result;selected[q]=chosen;routes[q]=route
        candidate_conditions[q]={d:cond(d) for d in dids}
        handoff[q]=dict(route=route,registry_state=state,expected_condition=expected,
            ranking_mode="PASSAGE_ADAPT" if use_passage else "PERSON_ADAPT",
            evidence_selection="DENSE_GAP" if route=="semantic" else "CUTOFF",
            selected=[dict(document_id=d,source_hash=ready[d],condition=cond(d),
                           identity_hint=d in person_docs,status="PROVISIONAL_ONLY" if prov or d==rescue else "RETRIEVED_UNVERIFIED",
                           selection_reason="PASSAGE_TOP1_RESCUE" if d==rescue else "PARTIAL_CONDITION" if prov else "BASE_CUTOFF",
                           cosine=round(ds[d],7)) for d in chosen],
            reserve=[dict(document_id=d,source_hash=ready[d],condition=cond(d),status="RESERVE_UNVERIFIED",cosine=round(ds[d],7)) for d in reserves[q]],
            ranked_document_ids=result,ce_pairs=ce.pairs-n,restore_authorized=False,
            external_transfer_approved=False)
        timings[q]=query_prep[q]+dense_times[q]+(passage_times[q] if use_passage else 0.)+time.perf_counter()-t0
        if i==0 or (i+1)%10==0 or i+1==len(qids):emit("V7_FINAL_RETRIEVAL_PROGRESS",done=i+1,total=len(qids),ce_pairs=ce.pairs)
    for q,_ in qs:
        if q not in handoff:handoff[q]=dict(route="DEFERRED",selected=[],ranked_document_ids=[],restore_authorized=False,external_transfer_approved=False)
    # Separate model-free handoff from the gold-bearing evaluation report.
    handoff_path=a.out.with_name(a.out.stem+"_handoff.json")
    require(not handoff_path.exists(),"HANDOFF_EXISTS")
    packet=dict(schema="v7_retrieval_handoff_v1",policy="v7_hybrid_passage_route_v3_candidate",
        registry_revision=registry.revision,scope="offline_all_READY_not_live_ACL",
        source_index=ready,queries=handoff,db_writes=False,runtime_enabled=False,
        external_transfer_approved=False,restore_authorized=False)
    with handoff_path.open("x") as f:json.dump(packet,f,indent=2)
    latency=dict(overall=timing_summary(list(timings.values())),by_route={route:timing_summary([v for q,v in timings.items() if routes[q]==route]) for route in sorted(set(routes.values()))},ce_pairs=ce.pairs)
    setup=dict(registry_ms=registry_init*1000,ner_load_ms=ner_init*1000,lex_build_ms=lex_init*1000,dense_load_ms=dense_init*1000,document_embedding_ms=doc_embedding*1000,passage_embedding_ms=passage_init*1000,passages=len(passages),ce_load_ms=ce_init*1000)
    # Gold enters only after ranks and candidate handoff are frozen.
    gold={};confusable={}
    for line in gp.read_text(encoding='utf-8-sig').splitlines():
        if line.strip():
            row=json.loads(line);q=row["qid"];require(q not in gold,"DUP_GOLD")
            gold[q]=set(row["relevant_doc_ids"]);confusable[q]=set(row.get("confusable_doc_ids",[]))
    require(set(gold)=={q for q,_ in qs},"GOLD_QUERY_SCOPE")
    from .v7_rank_metrics_replay import aggregate
    trace={q:dict(relevant_doc_ids=sorted(g),confusable_doc_ids=sorted(confusable[q])) for q,g in gold.items()}
    ready_trace={q:dict(relevant_doc_ids=sorted(g&allowed),confusable_doc_ids=sorted(confusable[q]&allowed)) for q,g in gold.items() if g&allowed}
    missing={q:{d:("NOT_READY" if d not in allowed else "CANDIDATE_MISS" if d not in ranks["FINAL"][q] else "SELECTION_MISS") for d in sorted(g-set(selected[q]))} for q,g in gold.items() if g-set(selected[q])}
    provisional=[(q,e["document_id"]) for q,v in handoff.items() for e in v["selected"] if e["status"]=="PROVISIONAL_ONLY"]
    detected_by_doc={d:(raw,es) for d,raw,es in detected}
    address_diagnostics={q:{d:address_audit(q,d,prepared,detected_by_doc,corpus,key) for d,reason in m.items() if reason=="CANDIDATE_MISS" and q in prepared and d in allowed} for q,m in missing.items() if routes.get(q)=="address"}
    address_diagnostics={q:m for q,m in address_diagnostics.items() if m}
    reserve_union={q:list(selected[q])+reserves[q] for q in selected}
    result=dict(policy=packet["policy"],development_only=True,db_writes=False,runtime_enabled=False,
        baseline_selected_metrics=aggregate(baseline_selected,trace),
        rescue_diagnostics={q:dict(document_id=d,gold_match=d in gold[q]) for q,d in rescues.items()},
        reserve_discovery_metrics=aggregate(reserve_union,trace),reserve_not_final_evidence=True,
        region_supplement=region_update,address_diagnostics=address_diagnostics,embedding_cache_hits=dict(document=doc_cache_hit,passage=passage_cache_hit),
        external_model_calls=False,holdout2_accessed=False,registry_revision=registry.revision,
        document_status=status_counts,latency=latency,setup_ms=setup,
        rank_metrics=metrics(ranks,gold,confusable),
        rank_quality={str(k):dict(all=aggregate(ranks["FINAL"],trace,k),multi=aggregate(ranks["FINAL"],trace,k,True)) for k in (5,10)},
        selected_metrics=aggregate(selected,trace),selected_ready_metrics=aggregate(selected,ready_trace),
        selected_multi_metrics=aggregate(selected,trace,multi_only=True),
        candidate_recall=sum(len(set(ranks["FINAL"][q])&g) for q,g in gold.items())/sum(map(len,gold.values())),
        candidate_ready_recall=sum(len(set(ranks["FINAL"][q])&g) for q,g in gold.items())/sum(len(g&allowed) for g in gold.values()),
        missing=missing,provisional_count=len(provisional),handoff=str(handoff_path),
        query_trace={q:dict(**trace[q],rank=ranks["FINAL"][q],selected=selected[q],route=handoff[q]["route"]) for q in gold})
    with a.out.open("x") as f:json.dump(result,f,indent=2)
    emit("V7_REGION_RETRIEVAL_COMPLETE",rank=result["rank_metrics"],selected=result["selected_metrics"],ready=result["selected_ready_metrics"],candidate_recall=result["candidate_recall"],candidate_ready_recall=result["candidate_ready_recall"],latency=latency,provisional_count=len(provisional),rescues=len(rescues),region_supplement=region_update,address_diagnostics=address_diagnostics,embedding_cache_hits=result["embedding_cache_hits"],db_writes=False)
if __name__=='__main__':
    try:main()
    except Exception as e:
        # No raw text, vault values or DB query parameters in logs.
        print('V7_FINAL_RETRIEVAL_FAILED',type(e).__name__,str(e) if type(e) is RuntimeError and re.fullmatch('[A-Z0-9_]+',str(e)) else getattr(e,'sqlstate',None),flush=True);raise SystemExit(1) from None
