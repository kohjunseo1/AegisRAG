"""Frozen F2 inference-only preprocessing for incremental ingestion.

Feature vocabulary and standardization come from the checkpoint configuration
and are checked against the pinned training feature payload (no tokenization).
The original model, tokenization, span alignment, pair order and batching
are preserved. Incremental inference is default after local exact parity.
"""
import json
import os
import time
import numpy as np
from .v7_ranking import require,emit


def window_bounds(lo,hi,start,end,budget):
    """Token interval [lo,hi) containing both spans, with balanced context."""
    require(start<=lo<hi<=end and budget>0,"F2_WINDOW_BOUNDS")
    if hi-lo>budget:return None
    left=max(start,min(lo-(budget-(hi-lo))//2,end-budget))
    return left,min(end,left+budget)


def aligned_span(text,off,valid,ab,*,review_boundary_alignment=False,row=None,pair=None,side=None):
    a,b=ab
    require(type(a) is int and type(b) is int and 0<=a<b<=len(text),"F2_SPAN_OFFSETS")
    ix=np.flatnonzero(valid&(off[:,0]<b)&(off[:,1]>a))
    lo=int(off[ix,0].min()) if len(ix) else None
    hi=int(off[ix,1].max()) if len(ix) else None
    contiguous=bool(len(ix) and len(ix)==ix[-1]-ix[0]+1)
    if contiguous and lo<=a and hi>=b:return [int(ix[0]),int(ix[-1]+1)]
    # Manual selection may include whitespace the fast tokenizer does not
    # represent. Accept only whitespace at the uncovered edges, never
    # alter the original typed offsets, masking, features or score manifest.
    if review_boundary_alignment and contiguous and lo<b and a<hi:
        left=text[a:min(b,lo)] if lo>a else ""
        right=text[max(a,hi):b] if hi<b else ""
        if (left or right) and not left.strip() and not right.strip() and text[max(a,lo):min(b,hi)].strip():
            emit("V7_F2_REVIEW_BOUNDARY_ALIGNED",row=row,pair=pair,side=side,
                 leading_whitespace=len(left),trailing_whitespace=len(right),raw_span_changed=False)
            return [int(ix[0]),int(ix[-1]+1)]
    if review_boundary_alignment:
        emit("V7_F2_REVIEW_SPAN_DIAGNOSTIC",row=row,pair=pair,side=side,
             span_length=b-a,overlap_tokens=len(ix),contiguous=contiguous,
             uncovered_left=max(0,lo-a) if lo is not None else None,
             uncovered_right=max(0,b-hi) if hi is not None else None,
             raw_text_logged=False)
    require(False,"F2_SPAN_COVERAGE")


def prepare_new(docs,tok,saved,maxlen=512,*,long_diagnostics=None,review_boundary_alignment=False):
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.preprocessing import StandardScaler
    names=saved["feature_names"]
    require(isinstance(names,list) and names and len(set(names))==len(names)
            and all(isinstance(x,str) for x in names)
            and saved["multiplier"]==.2,"F2_FEATURE_SCHEMA")
    mean=np.asarray(saved["mean"],dtype=np.float64)
    scale=np.asarray(saved["scale"],dtype=np.float64)
    require(mean.shape==scale.shape==(len(names),) and np.isfinite(mean).all()
            and np.isfinite(scale).all() and (scale>0).all(),"F2_SCALER_SCHEMA")
    vec=DictVectorizer(sparse=False)
    vec.feature_names_=list(names)
    vec.vocabulary_={name:i for i,name in enumerate(names)}
    scaler=StandardScaler()
    scaler.mean_=mean;scaler.scale_=scale;scaler.n_features_in_=len(names)
    rows={};out=[]
    for d in docs:
        for q in d["rows"]:
            require(q["index"] not in rows,"F2_ROW_INDEX")
            rows[q["index"]]=q
    require(sorted(rows)==list(range(len(rows))),"F2_ROW_INDEX")
    for start in range(0,len(docs),256):
        chunk=docs[start:start+256]
        enc=tok([d["text"] for d in chunk],truncation=long_diagnostics is None,max_length=maxlen if long_diagnostics is None else None,
                return_offsets_mapping=True,return_token_type_ids=False)
        for d,ids,offs in zip(chunk,enc["input_ids"],enc["offset_mapping"]):
            off=np.asarray(offs);valid=off[:,1]>off[:,0]
            require(valid.any() and off[valid,1].max()>=len(d["text"].rstrip()),"F2_TRUNCATED_DOCUMENT")
            def span(ab,q,j,side):
                return aligned_span(d["text"],off,valid,ab,review_boundary_alignment=review_boundary_alignment,
                                    row=q["index"],pair=j,side=side)
            if len(ids)>maxlen:
                require(long_diagnostics is not None,"F2_TRUNCATED_DOCUMENT")
                # Preserve the original tokenizer IDs, original pair features
                # and row order; repeat the actual boundary special tokens.
                first,last=int(np.flatnonzero(valid)[0]),int(np.flatnonzero(valid)[-1]+1)
                require(valid[first:last].all(),"F2_WINDOW_INTERNAL_SPECIAL")
                budget=maxlen-first-(len(ids)-last)
                windows={}
                long_diagnostics["documents"]+=1
                for q in d["rows"]:
                    require(len(q["pairs"])==len(q["gold"]),"F2_PAIR_SHAPE")
                    for j,(p,y) in enumerate(zip(q["pairs"],q["gold"])):
                        ps,vs=span(p["p"],q,j,"person"),span(p["v"],q,j,"attribute")
                        bounds=window_bounds(min(ps[0],vs[0]),max(ps[1],vs[1]),first,last,budget)
                        if bounds is None:
                            long_diagnostics["unscored_pairs"].append((q["index"],j))
                            continue
                        left,right=bounds
                        win=windows.setdefault(bounds,dict(p=[],v=[],y=[],ix=[],fs=[]))
                        shift=first-left
                        win["p"].append([x+shift for x in ps]);win["v"].append([x+shift for x in vs])
                        win["y"].append(float(y));win["ix"].append((q["index"],j));win["fs"].append(p["f"])
                for (left,right),win in windows.items():
                    wi=ids[:first]+ids[left:right]+ids[last:]
                    wv=valid[:first].tolist()+valid[left:right].tolist()+valid[last:].tolist()
                    require(len(wi)<=maxlen,"F2_WINDOW_LENGTH")
                    structure=(scaler.transform(vec.transform(win.pop("fs")))*saved["multiplier"]).astype(np.float32)
                    require(np.isfinite(structure).all(),"F2_FEATURE_NONFINITE")
                    out.append(dict(ids=wi,valid=wv,structure=structure,**win))
                long_diagnostics["windows"]+=len(windows)
                continue
            pp=[];vv=[];ys=[];ix=[];fs=[]
            for q in d["rows"]:
                require(len(q["pairs"])==len(q["gold"]),"F2_PAIR_SHAPE")
                for j,(p,y) in enumerate(zip(q["pairs"],q["gold"])):
                    pp.append(span(p["p"],q,j,"person"));vv.append(span(p["v"],q,j,"attribute"))
                    ys.append(float(y));ix.append((q["index"],j));fs.append(p["f"])
            require(bool(fs),"F2_EMPTY_DOCUMENT_PAIRS")
            structure=(scaler.transform(vec.transform(fs))*saved["multiplier"]).astype(np.float32)
            require(np.isfinite(structure).all(),"F2_FEATURE_NONFINITE")
            out.append(dict(ids=ids,valid=valid.tolist(),p=pp,v=vv,y=ys,ix=ix,structure=structure))
    emit("V7_F2_INFERENCE_TOKENIZED",documents=len(out),relation_rows=len(rows),training_rows_tokenized=0)
    return out,[rows[i] for i in range(len(rows))]


def verify_scaler_schema(payload,T,saved):
    # Retain the legacy scaler provenance check without tokenizing training
    # documents. This is numeric validation only, not F2 or GB training.
    from sklearn.feature_extraction import DictVectorizer
    from sklearn.preprocessing import StandardScaler
    vec=DictVectorizer(sparse=False);scaler=StandardScaler()
    feats=[p["f"] for k in T.OLD_TRAIN for d in payload["sets"][k]
           for q in d["rows"] for p in q["pairs"]]
    scaler.fit(vec.fit_transform(feats))
    require(saved["feature_names"]==vec.get_feature_names_out().tolist()
            and saved["multiplier"]==.2
            and np.allclose(saved["mean"],scaler.mean_,rtol=0,atol=1e-10)
            and np.allclose(saved["scale"],scaler.scale_,rtol=0,atol=1e-10),"SCALER_PARITY")
    emit("V7_F2_SCALER_VERIFIED",training_documents_tokenized=0)


def deferred_relation_rows(docs, unscored_pairs):
    # A row represents one attribute and its complete set of owner
    # candidates. Do not treat an unavailable competitor as a negative.
    sizes={q["index"]:len(q["pairs"]) for d in docs for q in d["rows"]}
    require(all(i in sizes and 0<=j<sizes[i] for i,j in unscored_pairs),"F2_DEFER_PAIR_SCOPE")
    return {i for i,_ in unscored_pairs}


def retain_scored_windows(ds,deferred):
    out=[]
    for d in ds:
        keep=[i for i,(r,_) in enumerate(d["ix"]) if r not in deferred]
        if not keep:continue
        if len(keep)==len(d["ix"]):
            out.append(d);continue
        # Keep encoder input identical; subset only the pair/head inputs.
        w=dict(d)
        for k in ("p","v","y","ix"):w[k]=[d[k][i] for i in keep]
        w["structure"]=d["structure"][keep]
        out.append(w)
    return out


def inference(a,S,payload,docs,*,long_diagnostics=None,review_boundary_alignment=False,
              defer_unscored_rows=False,on_row_plan=None):
    import torch
    from transformers import AutoModel,AutoTokenizer
    from safetensors.torch import load_file
    import train_epr16f as T
    C=S.B.C;ck=a.checkpoint
    require(C.sha(ck/"best.safetensors")==C.CK,"CHECKPOINT_HASH")
    cfg=json.loads((ck/"config.json").read_text());done=json.loads((ck/"complete.json").read_text())
    require(cfg["data_sha256"]==C.SHA and cfg["mode"]=="L3" and cfg["rank"]==32
            and cfg["head_precision"]=="fp32" and cfg["max_length"]==512 and done["base_frozen"]
            and cfg["revision"]==T.REV==payload["base_revision"] and cfg["base"]==T.BASE,"CHECKPOINT_CONFIG")
    saved=cfg["feature_schema"]
    torch.set_num_threads(a.threads);torch.set_float32_matmul_precision("highest")
    opts=dict(revision=T.REV,trust_remote_code=False,token=os.getenv("HF_TOKEN") or None,
              local_files_only=not a.allow_download)
    t0=time.perf_counter()
    verify_scaler_schema(payload,T,saved)
    tok=AutoTokenizer.from_pretrained(T.BASE,use_fast=True,**opts)
    ds,rows=prepare_new(docs,tok,saved,512,long_diagnostics=long_diagnostics,review_boundary_alignment=review_boundary_alignment)
    t1=time.perf_counter()
    deferred=set()
    if defer_unscored_rows:
        require(long_diagnostics is not None,"F2_DEFER_REQUIRES_DIAGNOSTICS")
        deferred=deferred_relation_rows(docs,long_diagnostics["unscored_pairs"])
        if deferred:
            before=len(ds);ds=retain_scored_windows(ds,deferred)
            emit("V7_F2_LONG_RELATIONS_DEFERRED",unscored_pairs=len(long_diagnostics["unscored_pairs"]),
                 deferred_rows=len(deferred),scorable_rows=len(rows)-len(deferred),
                 skipped_windows=before-len(ds),remaining_windows=len(ds),raw_text_logged=False)
        if on_row_plan is not None:on_row_plan(deferred)
        if not ds:
            require(len(deferred)==len(rows),"F2_DEFER_EMPTY_SCOPE")
            emit("V7_F2_INFERENCE_SKIPPED",deferred_rows=len(deferred),model_inference=False,
                 preprocess_seconds=round(t1-t0,4))
            return [None for _ in rows]
    model,info=AutoModel.from_pretrained(T.BASE,output_loading_info=True,attn_implementation="sdpa",**opts)
    require(not info.get("missing_keys") and not info.get("mismatched_keys"),"BASE_WEIGHTS")
    model.requires_grad_(False)
    require(T.inject(model,cfg["mode"],cfg["rank"])==done["adapter_targets"],"LORA_TARGETS")
    head=T.Head(5*model.config.hidden_size+len(saved["feature_names"]))
    T.restore(model,head,load_file(str(ck/"best.safetensors")))
    model.float().eval().requires_grad_(False);head.float().eval().requires_grad_(False)
    t2=time.perf_counter()
    probs=[[None]*len(q["pairs"]) for q in rows]
    if long_diagnostics is not None:
        for r,j in long_diagnostics["unscored_pairs"]:
            if r not in deferred:probs[r][j]=0.0
        emit("V7_F2_LONG_WINDOWS",documents=long_diagnostics["documents"],windows=long_diagnostics["windows"],unscored_pairs=len(long_diagnostics["unscored_pairs"]))
    batches=T.batches(ds,a.batch,a.batch*512) if ds else []
    with torch.inference_mode():
        for i,ix in enumerate(batches,1):
            b=T.collate(ds,ix,tok.pad_token_id,"cpu")
            z=head(T.features(model(input_ids=b[0],attention_mask=b[1]).last_hidden_state,b)).float().sigmoid().tolist()
            for (r,j),v in zip(b[-1],z):
                require(probs[r][j] is None,"DUP_SCORE");probs[r][j]=v
            emit("V7_F2_INFERENCE_PROGRESS",batch=i,total_batches=len(batches))
    require(all(all(v is None for v in z) if i in deferred else
                all(v is not None and np.isfinite(v) and 0<=v<=1 for v in z)
                for i,z in enumerate(probs)),"SCORE_COVERAGE")
    emit("V7_F2_INFERENCE_TIMING",preprocess_seconds=round(t1-t0,4),
         model_load_seconds=round(t2-t1,4),forward_seconds=round(time.perf_counter()-t2,4),
         training_rows_tokenized=0,training_executed=False)
    return [None if i in deferred else z for i,z in enumerate(probs)]


def score_checked(a,S,payload,docs):
    mode=getattr(a,"f2_mode","inference")
    require(mode in ("legacy","parity","inference"),"F2_MODE")
    if mode=="legacy":return S.B.score(a,payload,docs)
    if mode=="inference":return inference(a,S,payload,docs)
    t=time.perf_counter();legacy=S.B.score(a,payload,docs);old=time.perf_counter()-t
    t=time.perf_counter();new=inference(a,S,payload,docs);fast=time.perf_counter()-t
    require(len(legacy)==len(new) and all(len(x)==len(y) for x,y in zip(legacy,new)),"F2_PARITY_SHAPE")
    delta=[abs(float(x)-float(y)) for a,b in zip(legacy,new) for x,y in zip(a,b)]
    exact=all(x==0 for x in delta)
    emit("V7_F2_INFERENCE_PARITY",rows=len(new),scores=len(delta),max_abs_difference=max(delta,default=0.),
         exact=exact,legacy_seconds=round(old,4),inference_only_seconds=round(fast,4),
         training_rows_tokenized_new=0,production_switch=False)
    require(exact,"F2_INFERENCE_PARITY_FAILED")
    return new


def self_test():
    class FakeTokenizer:
        def __call__(self,texts,**kwargs):
            return {"input_ids":[[1]+[10+i for i in range(len(t))]+[2] for t in texts],
                    "offset_mapping":[[(0,0)]+[(i,i+1) for i in range(len(t))]+[(0,0)] for t in texts]}
    saved=dict(feature_names=["x"],mean=[0.],scale=[1.],multiplier=.2)
    def row(i,pairs):
        return dict(index=i,gold=[False]*len(pairs),
            pairs=[dict(p=p,v=v,f={"x":1.}) for p,v in pairs])
    short=dict(text="abcdefgh",rows=[row(0,[([0,1],[5,6])])])
    old,_=prepare_new([short],FakeTokenizer(),saved,12)
    ld=dict(documents=0,windows=0,unscored_pairs=[])
    same,_=prepare_new([short],FakeTokenizer(),saved,12,long_diagnostics=ld)
    require(old[0]["ids"]==same[0]["ids"] and old[0]["p"]==same[0]["p"] and old[0]["v"]==same[0]["v"]
            and np.array_equal(old[0]["structure"],same[0]["structure"]),"F2_SHORT_PARITY")
    long=dict(text="a"*30,rows=[row(1,[([17,19],[23,25]),([0,1],[29,30])])])
    ds,rows=prepare_new([short,long],FakeTokenizer(),saved,12,long_diagnostics=ld)
    require(len(ds)==2 and len(rows)==2 and ld["documents"]==1 and ld["windows"]==1
            and ld["unscored_pairs"]==[(1,1)],"F2_LONG_PAIR_COVERAGE")
    w=ds[1]
    require(len(w["ids"])==12 and w["ix"]==[(1,0)]
            and w["ids"][w["p"][0][0]:w["p"][0][1]]==[27,28]
            and w["ids"][w["v"][0][0]:w["v"][0][1]]==[33,34],"F2_WINDOW_OFFSETS")
    # Tokenizers may omit spaces at span edges, including manually selected
    # leading/trailing spaces. Preserve original offsets and only use mapped tokens.
    txt=" abc "
    off=np.asarray([(0,0),(1,2),(2,3),(3,4),(0,0)])
    valid=off[:,1]>off[:,0]
    require(aligned_span(txt,off,valid,[0,5],review_boundary_alignment=True)==[1,4],"F2_REVIEW_EDGE_ALIGN")
    require(aligned_span(txt,off,valid,[1,4])==[1,4],"F2_REVIEW_EXACT_UNCHANGED")
    for source,ab,enabled in ((txt,[0,5],False),("XabcY",[0,5],True),(txt,[0,1],True)):
        try:aligned_span(source,off,valid,ab,review_boundary_alignment=enabled)
        except RuntimeError as e:require(str(e)=="F2_SPAN_COVERAGE","F2_REVIEW_REJECTION_CODE")
        else:raise RuntimeError("F2_REVIEW_INVALID_ALIGNMENT_ACCEPTED")
    class SpaceSkippingTokenizer:
        def __call__(self,texts,**kwargs):
            return {"input_ids":[[1]+[10+i for i,c in enumerate(t) if not c.isspace()]+[2] for t in texts],
                    "offset_mapping":[[(0,0)]+[(i,i+1) for i,c in enumerate(t) if not c.isspace()]+[(0,0)] for t in texts]}
    reviewed=dict(text="abc  def ",rows=[row(0,[([0,3],[4,9])])])
    prepared,_=prepare_new([reviewed],SpaceSkippingTokenizer(),saved,12,review_boundary_alignment=True)
    require(prepared[0]["p"]==[[1,4]] and prepared[0]["v"]==[[4,7]]
            and reviewed["rows"][0]["pairs"][0]["v"]==[4,9],"F2_REVIEW_PREPARE_EDGE_SPAN")
    require(deferred_relation_rows([short,long],[(1,1)])=={1},"F2_DEFER_ROW_SCOPE")
    more=dict(text=long["text"],rows=long["rows"]+[row(2,[([17,19],[23,25])])])
    ld2=dict(documents=0,windows=0,unscored_pairs=[])
    mixed,_=prepare_new([short,more],FakeTokenizer(),saved,12,long_diagnostics=ld2)
    held=deferred_relation_rows([short,more],ld2["unscored_pairs"])
    kept=retain_scored_windows(mixed,held)
    require(held=={1} and {x for w in kept for x in w["ix"]}=={(0,0),(2,0)},"F2_DEFER_KEEP_VALID_ROWS")
    require(kept[-1]["ids"]==mixed[-1]["ids"] and kept[-1]["structure"].shape[0]==1,"F2_DEFER_ENCODER_UNCHANGED")
    require(not deferred_relation_rows([short,more],[]),"F2_DEFER_COMPLETE_UNCHANGED")
    emit("V7_F2_LONG_RELATION_DEFER_SELF_TEST_PASS")
    emit("V7_F2_REVIEW_ALIGNMENT_SELF_TEST_PASS")
    emit("V7_F2_WINDOW_SELF_TEST_PASS")

if __name__=="__main__":self_test()
