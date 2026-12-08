#!/usr/bin/env python3
"""Development-only score audit. No encoder inference or private raw text required."""
import argparse, hashlib, json, zipfile
from pathlib import Path
import numpy as np
from scipy.special import expit
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LogisticRegression

MODELS=['D1_rank64','D2_rank32_ffn','F1_rank64','F2_rank32_ffn']
VAL=['synth2_validation','epr9_validation','epr13_validation','f16_validation']
TEST=['synth3_original','epr9_challenge','epr13_challenge','f16_probe']
STRESS=[k+'_stress' for k in TEST[:3]]

def load(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        m=json.loads(z.read('manifest.json'));assert m['development_only'] and set(m['models'])==set(MODELS)
        def checked(fn,h):
            b=z.read(fn);assert hashlib.sha256(b).hexdigest()==h;return json.loads(b)
        r=checked('row_index.json',m['row_index_sha256']);assert r['data_sha256']==m['data_sha256']; rows=r['scopes'];assert set(rows)==set(VAL+TEST+STRESS)
        ds={n:checked(m['models'][n]['file'],m['models'][n]['sha256']) for n in MODELS}
        for n,d in ds.items():
            assert d['model']==n and d['data_sha256']==m['data_sha256'] and d['checkpoint_sha256']==m['models'][n]['checkpoint_sha256']
            assert set(d['scopes'])==set(rows)
            for k,rr in rows.items():
                l=d['scopes'][k]['logits'];p=d['scopes'][k]['probabilities'];assert len(l)==len(p)==len(rr)
                for q,a,b in zip(rr,l,p):
                    assert len(a)==len(b)==len(q['gold']) and len(a)>0 and sorted(i for g in q['groups'] for i in g)==list(range(len(a)))
                    assert np.isfinite(a).all() and np.allclose(expit(a),b,atol=1e-7,rtol=1e-6)
        for k in TEST[:3]:
            assert rows[k]==rows[k+'_stress'],k
    return m,rows,ds

def candidate(q,s):
    ix=np.argsort(-s,kind='stable');j=int(ix[0]);gap=float(s[j]-s[ix[1]]) if len(ix)>1 else 1.
    return j if gap>0 else -1,float(s[j]),gap

def top(q,s):
    j,_,_=candidate(q,s);return j

def features(z,p):
    s=np.sort(z)[::-1];pp=np.sort(p)[::-1]
    return [float(s[0]),float(s[0]-s[1]) if len(s)>1 else 0.,float(pp[0]),float(pp[0]-pp[1]) if len(s)>1 else 1.,float(s.mean()),float(s.min()),len(s)]

def metrics(pos,good,pred):
    tp=int((good&pred).sum());fp=int((~good&pred).sum());neg=int((~pos).sum());nfp=int((~pos&pred).sum());p=int(pos.sum())
    return dict(tp=tp,fp=fp,positive=p,negative=neg,negative_false_link=nfp,abstain=int((~pred).sum()),precision=tp/(tp+fp) if tp+fp else None,recall=tp/p if p else None,f1=2*tp/(p+tp+fp) if p+tp+fp else 0.,coverage=float(pred.mean()))

def train(X,y):return make_pipeline(StandardScaler(),LogisticRegression(C=1,max_iter=2000,random_state=9123)).fit(X,y)

def fit_oof(X,y,V,folds):
    pred=np.full(len(y),np.nan)
    for a,b in folds:
        f=train(X[V[a]],y[V[a]]);pred[V[b]]=f.predict_proba(X[V[b]])[:,1]
    model=train(X[V],y[V]);out=model.predict_proba(X)[:,1];out[V]=pred[V];assert np.isfinite(out).all();return out

def select(pos,good,valid,eligible,score,gap,grid,margins):
    opts=[]
    for t in grid:
        for m in margins:
            p=eligible&(score>=t)&(gap>=m);v=metrics(pos[valid],good[valid],p[valid]);opts.append((float(t),float(m),v))
    best=max(opts,key=lambda x:(x[2]['f1'],-x[2]['negative_false_link'],x[2]['precision'] or 0,x[0],x[1]))
    out={'best_f1':best}
    for name,p in [('p95',.95),('p99',.99),('p99_zero_negative',.99)]:
        ok=[x for x in opts if x[2]['tp'] and x[2]['precision']>=p and (name!='p99_zero_negative' or x[2]['negative_false_link']==0)]
        out[name]=max(ok,key=lambda x:(x[2]['recall'],-x[2]['negative_false_link'],x[2]['precision'],x[0],x[1])) if ok else None
    return out

def main(path):
    man,rows,ds=load(path); scopes=VAL+TEST+STRESS;qs=[];scope=[];grp=[];P={n:[] for n in MODELS};Z={n:[] for n in MODELS}
    for k in scopes:
        for i,q in enumerate(rows[k]):
            qs.append(q);scope.append(k);grp.append(k+':'+str(q['doc_index']))
            for n in MODELS:
                a=ds[n]['scopes'][k];P[n].append(np.array([max(a['probabilities'][i][j] for j in g) for g in q['groups']]))
                Z[n].append(np.array([max(a['logits'][i][j] for j in g) for g in q['groups']]))
    scope=np.array(scope);V=np.flatnonzero(np.isin(scope,VAL));pos=np.array([any(q['gold']) for q in qs]);groupgood=[np.array([all(q['gold'][i] for i in g) for g in q['groups']]) for q in qs]
    # Connected groups: keep all attributes of a document, all family members, and contrast siblings together.
    parent={x:x for x in grp}
    def root(x):
        while parent[x]!=x:
            parent[x]=parent[parent[x]];x=parent[x]
        return x
    seen={}
    for i in V:
        q=qs[i]
        for key in ('family','contrast_group'):
            if q.get(key) is None:continue
            k=(scope[i],key,str(q[key]));g=grp[i]
            if k in seen:parent[root(g)]=root(seen[k])
            else:seen[k]=g
    vg=np.array([root(grp[i]) for i in V]);folds=list(GroupKFold(5).split(V,groups=vg)); masks={k:scope==k for k in scopes};masks['val_oof']=np.isin(scope,VAL)
    def good(j):return np.array([k>=0 and g[k] for k,g in zip(j,groupgood)])
    J={n:np.array([top(q,s) for q,s in zip(qs,P[n])]) for n in MODELS}; G={n:good(J[n]) for n in MODELS};result={'manifest':man,'counts':{k:{'attrs':len(rows[k]),'pairs':sum(len(q['gold']) for q in rows[k])} for k in scopes},'folds':[{'train':len(a),'val':len(b)} for a,b in folds],'methods':{},'oracle':{}}
    A,B='F2_rank32_ffn','D1_rank64'
    for k,ix in masks.items():
        result['oracle'][k]={'positive':int(pos[ix].sum()),'top1':{n:int(G[n][ix].sum()) for n in MODELS},'pair_either':int((G[A]|G[B])[ix].sum()),'all_either':int(np.logical_or.reduce(list(G.values()))[ix].sum()),'both_correct':int((G[A]&G[B])[ix].sum()),'F2_only':int((G[A]&~G[B])[ix].sum()),'D1_only':int((~G[A]&G[B])[ix].sum()),'agreement':int(((J[A]==J[B])&(J[A]>=0))[ix].sum())}
    grid=[0,.3,.5,.65,.75,.85,.9,.95,.97,.99,.995,1.000001]; margins=[0,.05,.15,.3];cgrid=np.linspace(0,1,101)
    def report(name,j,s,g,eligible,grid,margins,route=None,locked=None):
        y=good(j);pol=select(pos,y,V,eligible,s,g,grid,margins)
        if locked is not None:pol['locked']=(locked[0],locked[1],None)
        o={};result['methods'][name]=o
        for key,v in pol.items():
            if v is None:o[key]=None;continue
            t,m,_=v;pred=eligible&(s>=t)&(g>=m);o[key]={'threshold':t,'margin':m,'scopes':{k:metrics(pos[ix],y[ix],pred[ix]) for k,ix in masks.items()}}
            if route is not None:
                o[key]['secondary_attr_rate']={k:float(route[ix].mean()) for k,ix in masks.items()}
                o[key]['secondary_doc_rate']={k:len({q['doc_index'] for i,q in enumerate(qs) if ix[i] and route[i]})/len({q['doc_index'] for i,q in enumerate(qs) if ix[i]}) for k,ix in masks.items() if k!='val_oof'}
    C={};X={n:np.array([features(z,p) for z,p in zip(Z[n],P[n])]) for n in MODELS}
    for n in MODELS:
        tmp=[candidate(q,s) for q,s in zip(qs,P[n])];s=np.array([t[1] for t in tmp]);g=np.array([t[2] for t in tmp]);locked=dict(ds[n]['locked_policies']['unique_alias'])['best_f1'][:2]
        report(n,J[n],s,g,J[n]>=0,grid,margins,locked=locked)
        C[n]=fit_oof(X[n],G[n].astype(int),V,folds)
        report(n+'_cal',J[n],C[n],np.ones(len(qs)),J[n]>=0,cgrid,[0])
    for typ in ['prob','logit']:
        arr=[(a+b)/2 for a,b in zip(P[A] if typ=='prob' else Z[A],P[B] if typ=='prob' else Z[B])];arr=arr if typ=='prob' else [expit(v) for v in arr];tmp=[candidate(q,s) for q,s in zip(qs,arr)];j,s,g=map(np.array,zip(*tmp));j=j.astype(int)
        report('mean_'+typ,j,s,g,j>=0,grid,margins)
    agree=(J[A]==J[B])&(J[A]>=0)
    # OOF confidence values are used only for policy selection. Pair gate uses raw features, not stacked OOF outputs.
    chooseA=(C[A]>=C[B])|(J[B]<0);chooseA&=J[A]>=0;j=np.where(chooseA,J[A],J[B]);s=np.where(chooseA,C[A],C[B]);report('confidence_select',j,s,np.ones(len(qs)),j>=0,cgrid,[0]);report('agree_only',J[A],np.minimum(C[A],C[B]),np.ones(len(qs)),agree,cgrid,[0])
    # Fixed router cutoffs predeclared; evaluate each separately. High-confidence primary never uses secondary.
    for cut in [.7,.85,.95]:
        route=(C[A]<cut)|(J[A]<0);j=np.where(route,np.where(chooseA,J[A],J[B]),J[A]);s=np.where(route,np.where(chooseA,C[A],C[B]),C[A]);report('cascade_'+str(cut),j,s,np.ones(len(qs)),j>=0,cgrid,[0],route=route)
    # Candidate-level correctness model, group maximum logit/probability and relative rank only.
    # Per-attribute equal total training weight avoids over-weighting documents with many mentions.
    for name,ns in [('F2_candidate_lr',[A]),('pair_candidate_lr',[A,B])]:
        xx=[];yy=[];owner=[];ww=[]
        for i,q in enumerate(qs):
            for j in range(len(q['groups'])):
                f=[]
                for n in ns:
                    z,p=Z[n][i],P[n][i]
                    f.extend([float(z[j]),float(p[j]),float(z.max()-z[j]),float(p.max()-p[j]),float((z>z[j]).sum()),float(z.max()),float(np.sort(z)[-1]-np.sort(z)[-2]) if len(z)>1 else 0.,len(z)])
                f.append(len(q['groups'][j]));xx.append(f);yy.append(groupgood[i][j]);owner.append(i);ww.append(1/len(q['groups']))
        xx=np.array(xx);yy=np.array(yy);owner=np.array(owner);ww=np.array(ww);out=np.full(len(yy),np.nan)
        def fit(ix):
            f=make_pipeline(StandardScaler(),LogisticRegression(C=1,max_iter=2000,random_state=9123));f.fit(xx[ix],yy[ix],logisticregression__sample_weight=ww[ix]);return f
        for a,b in folds:
            tr=np.isin(owner,V[a]);te=np.isin(owner,V[b]);out[te]=fit(tr).predict_proba(xx[te])[:,1]
        tr=np.isin(owner,V);out[~tr]=fit(tr).predict_proba(xx[~tr])[:,1];assert np.isfinite(out).all()
        split=np.split(out,np.cumsum([len(q['groups']) for q in qs])[:-1]);tmp=[candidate(q,s) for q,s in zip(qs,split)];j,s,g=map(np.array,zip(*tmp));j=j.astype(int)
        report(name,j,s,g,j>=0,cgrid,[0,.05,.15])
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--scores',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();r=main(a.scores);a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(json.dumps(r,indent=2,allow_nan=False));print('EPR17_AUDIT_COMPLETE',a.out)
