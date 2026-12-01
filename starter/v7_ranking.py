# Extracted from pinned AegisRAG commit 6dd9039; no Gold/runtime benchmark imports.
import math,re,time,json
from collections import Counter,defaultdict
from pathlib import Path
from .s2_pseudonymizer import canonicalize
def require(ok,reason):
    if not ok: raise RuntimeError(reason)
def emit(tag,**v):print(tag,json.dumps(v,ensure_ascii=False),flush=True)
def suffix(a,b):
    # Candidate only, no automatic stripping of surname and no short-name merge.
    s,l=sorted((a,b),key=len)
    return len(s)>=2 and len(l)-len(s) in (1,2) and l.endswith(s) and all("가"<=x<="힣" for x in l)

def terms(text,intervals):
    # Local-only BM25 on text outside STRICT protection union.
    # Preserve offsets and split at removed spans; no original values in index.
    chars=list(text)
    for e in intervals:
        for i in range(e["start"],e["end"]):chars[i]=" "
    out=[]
    for w in re.findall(r"[가-힣A-Za-z0-9]+","".join(chars).lower()):
        out.append("w:"+w)
        out.extend("g:"+w[i:i+n] for n in (2,3) for i in range(len(w)-n+1))
    return Counter(out)

class Lexical:
    def __init__(self,docs):
        self.docs=docs;self.n=len(docs);self.avg=sum(sum(x.values()) for x in docs.values())/self.n
        df=Counter(t for c in docs.values() for t in c)
        self.idf={t:math.log(1+(self.n-d+.5)/(d+.5)) for t,d in df.items()}
    def score(self,q):
        out={}
        for did,c in self.docs.items():
            norm=1.2*(.25+.75*sum(c.values())/max(self.avg,1))
            out[did]=sum(self.idf.get(t,0)*c[t]*2.2/(c[t]+norm) for t in q if c[t])
        return out

def ranked(ds,score,lex):
    return sorted(ds,key=lambda d:(-score.get(d,0),-lex.get(d,0),d))

def rrf(*ranks):
    out=defaultdict(float)
    for rank in ranks:
        for i,d in enumerate(rank,1):out[d]+=1/(60+i)
    return sorted(out,key=lambda d:(-out[d],d))

def kiwi_terms(kiwi,text):
    return Counter(t.form.lower() for t in kiwi.tokenize(text)
                   if t.tag.startswith(("N","V","M","SL","SN","XR")))

def fusion(weighted,limit=20):
    out=defaultdict(float)
    for rank,w in weighted:
        for i,d in enumerate(rank[:limit],1):out[d]+=w/(60+i)
    return out

def condition_ranks(semantic,name_sets,required,region_sets,exact_sets):
    # One slot per distinct query name. Counts express coverage, not identity
    # probabilities. Positive evidence only; no global role/graph bonus.
    # Missing/ambiguous values stay fallback candidates, not verified negatives.
    ds=set(semantic).union(*name_sets,*required,*region_sets)
    cov=lambda d,sets:sum(d in s for s in sets)
    def tier(d):
        return (cov(d,required),cov(d,region_sets),cov(d,name_sets))
    # Exact vs suffix is a small secondary signal, never precedes semantic rank.
    strong=sorted(ds,key=lambda d:(tuple(-v for v in tier(d)),-semantic.get(d,0),-cov(d,exact_sets),d))
    # Soft condition boost compared against strict priority ordering. Each
    # available condition family contributes at most one weighted RRF term.
    def soft(d):
        return semantic.get(d,0)+sum((cov(d,s)/len(s))/61 for s in (required,region_sets,name_sets) if s)
    return strong,sorted(ds,key=lambda d:(-soft(d),-cov(d,exact_sets),d))

def equal_rank_rrf(pool,channels):
    """Competition ranks inside pool. Ties receive identical score.
    Lexical zero is absent evidence; dense may be negative and still ranks.
    """
    out=dict.fromkeys(pool,0.0)
    for scores,weight,positive_only in channels:
        ordered=sorted((d for d in pool if d in scores and
                        (not positive_only or scores[d]>0)),
                       key=lambda d:(-scores[d],d))
        prev=None;rank=0
        for j,d in enumerate(ordered,1):
            v=scores[d]
            if j==1 or v!=prev:rank=j
            out[d]+=weight/(60+rank);prev=v
    return out

def cov(d,sets):
    return sum(d in s for s in sets)

RR_REPO="BAAI/bge-reranker-v2-m3"

RR_REV="b9a8f459d786a86f171264d4b075572506495226"

def marked_view(text,record,names):
    # Render ONLY the complement of the original strict mask union, plus
    # synthetic slot labels. A matching name is a candidate, not a PID.
    intervals=sorted((e["start"],e["end"]) for e in record["mask_intervals"])
    merged=[]
    for a,b in intervals:
        require(0<=a<b<=len(text),"MARK_MASK_OFFSETS")
        if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else:merged.append((a,b))
    for e in record["entities"]:
        require(any(a<=e["start"]<e["end"]<=b for a,b in merged),"MARK_MASK_COVERAGE")
    parts=[];pos=0
    for a,b in merged:
        parts.append(text[pos:a])
        es=[e for e in record["entities"] if e["start"]<b and e["end"]>a]
        tag="정보"
        if len(es)==1 and es[0]["label"]=="person":
            e=es[0];n=canonicalize("person",text[e["start"]:e["end"]])
            slots=[i for i,q in enumerate(names,1) if n==q or suffix(n,q)]
            tag="검색인물"+str(slots[0]) if len(slots)==1 else "인물"
        elif len(es)==1:tag={"address":"주소","phone_number":"전화번호","email":"이메일","rrn":"주민번호","account_number":"계좌번호","card_number":"카드번호"}.get(es[0]["label"],"정보")
        parts.append(" "+tag+" ");pos=b
    parts.append(text[pos:])
    return " ".join("".join(parts).split())

class LocalCE:
    def __init__(self,batch,threads):
        import torch
        from huggingface_hub import snapshot_download
        from transformers import AutoTokenizer,AutoModelForSequenceClassification
        self.torch=torch;self.batch=batch;self.pairs=0;self.truncated=0;self.seconds=0
        torch.set_num_threads(threads)
        folder=snapshot_download(RR_REPO,revision=RR_REV,token=False,local_files_only=True)
        require((Path(folder)/"model.safetensors").is_file(),"RR_SAFE_WEIGHTS_MISSING")
        self.tokenizer=AutoTokenizer.from_pretrained(folder,local_files_only=True,trust_remote_code=False)
        self.model=AutoModelForSequenceClassification.from_pretrained(folder,local_files_only=True,
                       trust_remote_code=False,use_safetensors=True,torch_dtype=torch.float32).eval()
        require(self.model.config.num_labels==1,"RR_NUM_LABELS")
        emit("RR_MODEL_READY",repo=RR_REPO,revision=RR_REV,device="cpu")
    def score(self,pairs):
        if not pairs:return []
        t=time.perf_counter();out=[0.0]*len(pairs)
        # Optional synthetic UI experiment: preserve every pair, checkpoint,
        # tokenization, truncation, and original score ordering; only batch
        # together similar sequence lengths to reduce padding computation.
        bucket=getattr(self,"length_bucket",False)
        order=list(range(len(pairs)))
        if bucket:
            raw=self.tokenizer([q for q,d in pairs],[d for q,d in pairs],truncation=False,verbose=False)
            lengths=[len(x) for x in raw["input_ids"]]
            self.truncated+=sum(n>512 for n in lengths)
            order.sort(key=lambda i:(min(lengths[i],512),i))
        with self.torch.inference_mode():
            for i in range(0,len(order),self.batch):
                ix=order[i:i+self.batch];p=[pairs[j] for j in ix];q=[x[0] for x in p];d=[x[1] for x in p]
                if not bucket:
                    raw=self.tokenizer(q,d,truncation=False,verbose=False)
                    self.truncated+=sum(len(x)>512 for x in raw["input_ids"])
                z=self.tokenizer(q,d,padding=True,truncation="only_second",max_length=512,return_tensors="pt")
                self.padded_tokens=getattr(self,"padded_tokens",0)+int(z["input_ids"].numel())
                scores=self.model(**z).logits.reshape(-1).tolist()
                require(len(scores)==len(p) and all(math.isfinite(v) for v in scores),"RR_INVALID_SCORES")
                for j,v in zip(ix,scores):out[j]=v
        self.pairs+=len(pairs);self.seconds+=time.perf_counter()-t
        return out


def rerank_modes(base,ce,plain_q,marked_q,plain_docs,marked_docs,conditions,route,k,has_text):
    # Preserve high performing exact identifier/address routes. No qid or
    # Gold based routing. Compare all variants with same top-k prefix.
    prefix=base[:k];tail=base[k:];pos={d:i for i,d in enumerate(base)}
    if route not in ("name","semantic","mixed") or not has_text or len(prefix)<2:
        return {m:list(base) for m in ("RR1_plain","RR2_condition","RR3_marked","RR4_fused")}
    ps=dict(zip(prefix,ce.score([(plain_q,plain_docs[d]) for d in prefix])))
    ms=dict(zip(prefix,ce.score([(marked_q,marked_docs[d]) for d in prefix]))) if route in ("name","mixed") else ps
    def sort(s,condition):
        return sorted(prefix,key=lambda d:((tuple(-v for v in conditions(d)) if condition else ()), -s[d],pos[d]))+tail
    # Rank fusion within original prefix; equal scores receive equal rank.
    f=equal_rank_rrf(prefix,[(ps,1,False),(ms,1,False),({d:-pos[d] for d in prefix},1,False)]) if route!="semantic" else equal_rank_rrf(prefix,[(ps,1,False),({d:-pos[d] for d in prefix},1,False)])
    return {"RR1_plain":sort(ps,False),"RR2_condition":sort(ps,True),
            "RR3_marked":sort(ms,True),"RR4_fused":sort(f,True)}

def rr_self_test():
    class Mock:
        def score(self,p):return [1.0 if x[1]=="b" else 0.0 for x in p]
    v=rerank_modes(["a","b","c"],Mock(),"q","q",{"a":"a","b":"b"},{"a":"a","b":"b"},lambda d:(int(d=="a"),),"name",2,True)
    assert v["RR1_plain"]==["b","a","c"] and v["RR2_condition"]==["a","b","c"]
    s=marked_view("가상민 전화",{"entities":[{"start":0,"end":3,"label":"person"}],"mask_intervals":[{"start":0,"end":3}]},["가상민"])
    assert s=="검색인물1 전화" and "가상민" not in s
    emit("RR_SELF_TEST",passed=2)
