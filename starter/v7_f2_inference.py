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


def prepare_new(docs,tok,saved,maxlen=512,*,long_diagnostics=None):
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
            def span(ab):
                ix=np.flatnonzero(valid&(off[:,0]<ab[1])&(off[:,1]>ab[0]))
                require(len(ix) and off[ix,0].min()<=ab[0] and off[ix,1].max()>=ab[1]
                        and len(ix)==ix[-1]-ix[0]+1,"F2_SPAN_COVERAGE")
                return [int(ix[0]),int(ix[-1]+1)]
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
                        ps,vs=span(p["p"]),span(p["v"])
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
                    pp.append(span(p["p"]));vv.append(span(p["v"]))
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


def inference(a,S,payload,docs,*,long_diagnostics=None):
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
    ds,rows=prepare_new(docs,tok,saved,512,long_diagnostics=long_diagnostics)
    t1=time.perf_counter()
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
        for r,j in long_diagnostics["unscored_pairs"]:probs[r][j]=0.0
        emit("V7_F2_LONG_WINDOWS",documents=long_diagnostics["documents"],windows=long_diagnostics["windows"],unscored_pairs=len(long_diagnostics["unscored_pairs"]))
    batches=T.batches(ds,a.batch,a.batch*512) if ds else []
    with torch.inference_mode():
        for i,ix in enumerate(batches,1):
            b=T.collate(ds,ix,tok.pad_token_id,"cpu")
            z=head(T.features(model(input_ids=b[0],attention_mask=b[1]).last_hidden_state,b)).float().sigmoid().tolist()
            for (r,j),v in zip(b[-1],z):
                require(probs[r][j] is None,"DUP_SCORE");probs[r][j]=v
            emit("V7_F2_INFERENCE_PROGRESS",batch=i,total_batches=len(batches))
    require(all(all(v is not None and np.isfinite(v) and 0<=v<=1 for v in z) for z in probs),"SCORE_COVERAGE")
    emit("V7_F2_INFERENCE_TIMING",preprocess_seconds=round(t1-t0,4),
         model_load_seconds=round(t2-t1,4),forward_seconds=round(time.perf_counter()-t2,4),
         training_rows_tokenized=0,training_executed=False)
    return probs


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
    emit("V7_F2_WINDOW_SELF_TEST_PASS")

if __name__=="__main__":self_test()
