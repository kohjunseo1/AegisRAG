"""Serializable numeric LR inference, no pickle, Gold, or training on live requests."""
import json, math, os
from pathlib import Path
import numpy as np
SCHEMA='v7_relevance_lr_no_evidence_v1'
THRESHOLD=.3
CAP=20
FEATURE_COUNT=21

def export(rows,gold,out):
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    data=[(v[:-2],int(d in gold[q])) for q,rs in sorted(rows.items()) for d,v in sorted(rs.items())]
    x=np.asarray([v for v,y in data],dtype=float);y=np.asarray([y for v,y in data]);assert x.ndim==2 and x.shape[1]==FEATURE_COUNT and set(y)=={0,1} and np.isfinite(x).all()
    m=make_pipeline(StandardScaler(),LogisticRegression(C=1.,max_iter=1000,random_state=9123));m.fit(x,y);s,lr=m.steps[0][1],m.steps[1][1]
    state=dict(schema=SCHEMA,mean=s.mean_.tolist(),scale=s.scale_.tolist(),coef=lr.coef_[0].tolist(),intercept=float(lr.intercept_[0]),threshold=THRESHOLD,cap=CAP,training_scope='A187_development_all_queries',feature_count=FEATURE_COUNT,bge_revision='9a0624b896d81da7492a910ffa53731274b6cf3d',ce_revision='b9a8f459d786a86f171264d4b075572506495226',ce_scope='full_existing_candidate_pool',external_transfer_approved=False)
    validate(state);z=predict(state,{str(i):v+[0.,0.] for i,v in enumerate(x.tolist())});assert np.allclose(list(z.values()),m.predict_proba(x)[:,1],rtol=1e-10,atol=1e-10)
    out=Path(out);fd=os.open(out,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:json.dump(state,f,indent=2)
    return len(data)

def validate(s):
    if not (s['schema']==SCHEMA and s['feature_count']==FEATURE_COUNT and s['threshold']==THRESHOLD and s['cap']==CAP and s['external_transfer_approved'] is False):raise ValueError('LR_SCHEMA')
    for k in ('mean','scale','coef'):
        v=np.asarray(s[k],dtype=float)
        if v.shape!=(FEATURE_COUNT,) or not np.isfinite(v).all() or (k=='scale' and np.any(v<=0)):raise ValueError('LR_PARAMETERS')
    if not math.isfinite(s['intercept']):raise ValueError('LR_INTERCEPT')

def load(path):
    s=json.loads(Path(path).read_text());validate(s);return s

def predict(s,rows):
    validate(s);out={}
    for d,v in rows.items():
        x=np.asarray(v[:-2],dtype=float)
        if x.shape!=(FEATURE_COUNT,) or not np.isfinite(x).all():raise ValueError('LR_FEATURES')
        z=float(((x-s['mean'])/s['scale'])@s['coef']+s['intercept']);out[d]=1/(1+math.exp(-max(-700.,min(700.,z))))
    return out

def select(s,rows):
    p=predict(s,rows);rank=sorted(p,key=lambda d:(-p[d],d));return [d for d in rank if p[d]>=s['threshold']][:s['cap']]

def self_test():
    s=dict(schema=SCHEMA,feature_count=FEATURE_COUNT,threshold=THRESHOLD,cap=CAP,external_transfer_approved=False,mean=[0.]*FEATURE_COUNT,scale=[1.]*FEATURE_COUNT,coef=[1.]+[0.]*(FEATURE_COUNT-1),intercept=0.)
    assert select(s,{'a':[3.]+[0.]*(FEATURE_COUNT+1),'b':[-3.]+[0.]*(FEATURE_COUNT+1)})==['a'];assert select(s,{})==[]
    print('V7_RELEVANCE_RUNTIME_SELF_TEST_PASS',flush=True)
if __name__=='__main__':self_test()
