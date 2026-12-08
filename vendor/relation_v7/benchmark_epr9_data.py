#!/usr/bin/env python3
"""EPR9: small authored contrastive-data pilot; fixed algorithms, no deployment.
--data-only writes synthetic JSONL + manifest, no repo dependencies.
Default benchmarks Synth2-only vs Synth2 + new train on identical validation and test sets.
Requires EPR3/4/5/6 scripts beside this file, and existing repo/data.
All new documents are artificial; held-out authored families are not independent real-world data.
"""
import argparse, hashlib, json, random, re, sys, time, secrets
from pathlib import Path
from collections import Counter

# Each family has four contrastive alternatives: A, B, absent person, non-person.
# Different families are reserved for validation and challenge, not random row splits.
FAMILIES={
 'train':[
 ('intake','접수자 [[A]], 검토자 [[B]]. 제출된 {field}는 {ref}에 해당한다: [[V]].', ['접수자 본인의 정보','검토자 본인의 정보','이름이 기록되지 않은 별도 민원인의 정보','기관 공용 정보']),
 ('handoff','신청인 [[A]]가 확인자 [[B]]에게 {ref} {field} [[V]]를 전달했다.', ['신청인 자신의','확인자 자신의','기록에 이름이 없는 다른 신청인의','부서 공용']),
 ('table','요청자 | [[A]]\n승인자 | [[B]]\n정보 대상 | {ref}\n{field} | [[V]]', ['요청자 본인','승인자 본인','미기재 외부인의 정보','조직 공용']),
 ('report','작성자 [[A]] / 면담자 [[B]].\n확인 결과: [[V]]는 {ref} {field}임을 기록함.', ['작성자의','면담자의','성명이 누락된 제삼자의','기관 공용']),
 ('message','발신인 [[A]], 수신인 [[B]]\n{ref} {field}를 공유합니다. [[V]]', ['발신인 본인의','수신인 본인의','이름이 없는 별도 의뢰인의','팀 공용']),
 ('forward','담당 [[A]]와 보조 [[B]]가 자료를 점검했다. [[V]]는 {ref} {field}로 확인됐다.', ['담당자의','보조자의','이 문서에 기재되지 않은 의뢰인의','사업장 공용']),
 ('ordinal','참석자 목록: 1. [[A]], 2. [[B]]. {field} [[V]]는 {ref} 정보이다.', ['첫 번째 참석자의','두 번째 참석자의','목록에 없는 참석자의','행사 운영용 공용']),
 ('value_first','{field}: [[V]]\n기록 대상: {ref}\n처리자 [[A]] / 확인자 [[B]]', ['처리자 개인','확인자 개인','성명 미기재 외부인','기관 공용']),
 ],
 'validation':[
 ('minutes','회의 서기 [[A]]와 진행자 [[B]]가 확인한 내용이다. 해당 {field} [[V]]의 관련 주체는 {ref}이다.', ['서기 자신','진행자 자신','회의록에 성명이 없는 방문자','회의 운영 조직']),
 ('mail','보낸 사람 [[A]] / 받는 사람 [[B]]\n첨부 정보 [[V]] ({field})는 {ref} 것이다.', ['보낸 사람의','받는 사람의','본문에 이름이 없는 다른 사람의','공용 업무 계정의']),
 ('form','책임자: [[A]]\n지원자: [[B]]\n{ref} {field}: [[V]]', ['책임자 개인','지원자 개인','익명 신청인의','기관 대표']),
 ('review','[[A]]는 의뢰인, [[B]]는 심사역이다. {ref} 등록한 {field}가 [[V]]로 확인됨.', ['의뢰인 본인이','심사역 본인이','성명을 밝히지 않은 별도의 사람이','법인 명의로 조직이']),
 ],
 'challenge':[
 ('reverse','[[V]] ({field})의 정보 주체는 {ref}. 기록자는 [[A]], 동석자는 [[B]]였다.', ['기록자 본인','동석자 본인','이름이 생략된 제3자','해당 기관']),
 ('negation','담당자 [[A]]와 대리인 [[B]]가 [[V]]를 검토했다. 이 {field}는 {ref}.', ['대리인의 것이 아니라 담당자 본인의 정보다','담당자의 것이 아니라 대리인 본인의 정보다','두 사람 모두의 것이 아닌 미기명 고객의 정보다','두 사람의 개인 정보가 아닌 부서 공용 정보다']),
 ('dialogue','[[A]](문의자): 자료를 확인해 주세요.\n[[B]](응대자): {ref} {field}는 [[V]]입니다.', ['문의자 본인의','응대자 본인의','성명이 기록되지 않은 다른 문의자의','센터 공용']),
 ('same_role','검토 직원 [[A]], 검토 직원 [[B]]가 순서대로 서명했다. [[V]]는 {ref} {field}이다.', ['먼저 서명한 직원의','나중에 서명한 직원의','서명하지 않은 미기명 직원의','검토 부서 공용']),
 ]}
AMBIG={
 'train':('ambiguous_note','[[A]]와 [[B]]가 자료를 전달받았다. {field}는 [[V]]이다. 어느 사람의 정보인지는 기록하지 않았다.'),
 'validation':('ambiguous_form','확인자 [[A]] / 검토자 [[B]]\n{field}: [[V]]\n정보 주체 미확정.'),
 'challenge':('ambiguous_dialogue','[[A]]와 [[B]] 모두 {field} [[V]]를 확인했으나 귀속 대상에 대한 설명은 없다.')}
STATES=('PERSON_A','PERSON_B','OWNER_ABSENT','NON_PERSON')
FIELDS={'phone_number':'전화번호','email':'이메일 주소','account_number':'계좌번호'}
NAMES={'train':('김이박최정강조윤','서준지우현민하율'), 'validation':('한오신임황송','수빈예린다은나연'), 'challenge':('문백남고유배','태호재혁승연도윤')}

def canonical(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def render(template,a,b,value,pa,pb,label,owner):
    pieces=[];entities=[];pos=0;size=0
    for m in re.finditer(r'\[\[(A|B|V)\]\]',template):
        chunk=template[pos:m.start()];pieces.append(chunk);size+=len(chunk)
        val,lab,pid={'A':(a,'person',pa),'B':(b,'person',pb),'V':(value,label,owner)}[m[1]]
        entities.append(dict(label=lab,start=size,end=size+len(val),text=val,person_id=pid));pieces.append(val);size+=len(val);pos=m.end()
    pieces.append(template[pos:]);return ''.join(pieces),entities

def generate():
    data={};seq=0
    for split,fams in FAMILIES.items():
        rng=random.Random({'train':9121,'validation':9122,'challenge':9123}[split]);last,first=NAMES[split]
        pool=[x+y+z for x in last for y in first for z in first if y!=z];rng.shuffle(pool)
        n=9 if split=='train' else 6;docs=[];idx=0
        for family,template,refs in fams+[(AMBIG[split][0],AMBIG[split][1],None)]:
            for rep in range(n):
                a,b=pool[idx:idx+2];idx+=2
                key=f'EPR9-{split}-{family}-{rep:02d}';pa=key+'-A';pb=key+'-B'
                label=list(FIELDS)[rep%3]
                for j,state in enumerate(STATES if refs else ('UNCERTAIN',)):
                    seq+=1;value={'phone_number':'010-0000-0000','email':f'case{rep:03d}@example.invalid','account_number':'000-0000-0000'}[label]
                    owner=pa if state=='PERSON_A' else pb if state=='PERSON_B' else None
                    txt,entities=render(template.format(field=FIELDS[label],ref=refs[j] if refs else ''),a,b,value,pa,pb,label,owner)
                    docs.append(dict(id=f'{key}-{state}',family=family,contrast_group=key,split=split,state=state,text=txt,entities=entities))
        data[split]=docs
    validate(data);return data

def validate(data):
    ids=set();families=set();texts=set();pids=set()
    for split,docs in data.items():
        ff={d['family'] for d in docs};assert not ff&families;families|=ff
        pp=set();gg={}
        for d in docs:
            assert d['id'] not in ids and d['text'] not in texts;ids.add(d['id']);texts.add(d['text'])
            e=d['entities'];assert len(e)==3 and sum(x['label']=='person' for x in e)==2
            assert all(d['text'][x['start']:x['end']]==x['text'] for x in e)
            assert all(x['end']<=y['start'] for x,y in zip(e,e[1:]))
            ps={x['person_id'] for x in e if x['label']=='person'};pp|=ps
            v=next(x for x in e if x['label']!='person')
            assert (v['person_id'] in ps)==d['state'].startswith('PERSON_')
            gg.setdefault(d['contrast_group'],set()).add(d['state'])
        assert not pids&pp;pids|=pp
        assert all(v==set(STATES) or v=={'UNCERTAIN'} for v in gg.values())

def write_data(data,out):
    out.mkdir(parents=True,exist_ok=False);manifest={}
    for split,docs in data.items():
        raw=''.join(canonical(d)+'\n' for d in docs).encode();(out/(split+'.jsonl')).write_bytes(raw)
        manifest[split]=dict(docs=len(docs),families=len({d['family'] for d in docs}),contrast_groups=len({d['contrast_group'] for d in docs}),states=dict(Counter(d['state'] for d in docs)),labels=dict(Counter(next(x['label'] for x in d['entities'] if x['label']!='person') for d in docs)),sha256=hashlib.sha256(raw).hexdigest())
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf8');return manifest

def prepare_new(docs,own,hmac,refine,c,b):
    rows=[];secret=secrets.token_bytes(32)
    for doc in docs:
        text=doc['text'];rs=[];pid={}
        for e in doc['entities']:
            t,n=hmac(secret,e['label'],e['text']);rs.append(dict(label=e['label'],start=e['start'],end=e['end'],token=t,normalized=n));pid[e['start'],e['end']]=e['person_id']
        sub,_,_,_,strict,wide=refine(text,rs,own);names=[s['checks'][0] for s in sub]
        assert len(names)==2 and {(n['start'],n['end']) for n in names}=={(e['start'],e['end']) for e in rs if e['label']=='person'}
        a=next(e for e in rs if e['label']!='person');k=(a['label'],a['start'],a['end']);owner=pid[a['start'],a['end']]
        si,wi=strict[k][0],wide[k][0]
        rows.append(dict(label=a['label'],gold=[owner is not None and pid[n['start'],n['end']]==owner for n in names],explicit=si,wide=wi,features=[c.lexical_features(text,rs,n,a,sub[i]['role'],i==si,i==wi) for i,n in enumerate(names)],state=doc['state'],family=doc['family']))
    return rows

def measure(rows,preds):
    # Recall uses resolvable positive relations only; abstaining on negative is correct.
    # Legacy S2/S3 recall_all is also emitted separately by caller.
    tp=fp=pos=neg=tn=0;states={}
    for q,p in zip(rows,preds):
        positive=any(q['gold']);good=p is not None and q['gold'][p];bad=p is not None and not good
        tp+=int(good);fp+=int(bad);pos+=int(positive);neg+=int(not positive);tn+=int(not positive and p is None)
        s=q.get('state','VISIBLE' if positive else 'OWNER_ABSENT');z=states.setdefault(s,Counter());z['total']+=1;z['correct_link']+=int(good);z['wrong_link']+=int(bad);z['abstain']+=int(p is None)
    return dict(tp=tp,fp=fp,positive=pos,negative=neg,negative_correct_abstain=tn,negative_false_link=neg-tn,precision=tp/(tp+fp) if tp+fp else None,recall_visible=tp/pos if pos else None,f1_visible=2*tp/(pos+tp+fp) if pos+tp+fp else None,by_state={k:dict(v) for k,v in states.items()})

def benchmark(data,args):
    import benchmark_epr3_matching as b
    import benchmark_epr4_ownership as o
    import benchmark_epr5_context as c
    import benchmark_epr6_ranking as r
    from threadpoolctl import threadpool_limits
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    t=time.perf_counter();own=team_source(args.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,args.fetch_team4)
    root=args.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=4):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        o.features=c.lexical_features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True)
        train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val)
        b.need(not tp&vp and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        new={k:prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in data.items()}
        sets={'synth2_validation':rva,'new_validation':new['validation'],'new_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        # Same combined validation and threshold grid for both training variants; no tuning on challenge/S3.
        validation=rva+new['validation']
        def report(scope,rows,p,**kw):
            b.emit('EPR9_RESULT',scope=scope,metrics=measure(rows,p),legacy=o.metric(rows,p)[0] if scope.startswith('synth') else None,**kw)
        for scope,rows in sets.items():
            for mode,p in [('nearest_before',[c.nearest(q,True) for q in rows]),('O4',[q['explicit'] for q in rows])]:report(scope,rows,p,training='none',mode=mode)
        for aug in (False,True):
            rows=rtr+(new['train'] if aug else []);tag='synth2_plus_new' if aug else 'synth2_only'
            # Same algorithms/ hyperparameters; rank keeps prior dropout in both variants.
            models={'context':c.fit(rows,'context_only'),'gb':o.fit(r.structural(rows),'GB_evidence'),'rank_context_aug':r.fit_rank(rows,True,True)}
            sv=r.score_all(validation,models)
            for mode in models:
                # No O4 override in learned policies; report O4 separately above.
                opts=[]
                for th in r.GRID:
                    for ma in r.MARGINS:
                        p=r.prediction(validation,sv,mode,th,ma,False);m=measure(validation,p);opts.append((th,ma,m))
                best=max(opts,key=lambda x:(x[2]['f1_visible'] or 0,-x[2]['negative_false_link'],x[2]['precision'] or 0,x[0],x[1]))
                strict=[x for x in opts if (x[2]['precision'] or 0)>=.99 and x[2]['negative_false_link']==0 and x[2]['tp']>0]
                safe=max(strict,key=lambda x:(x[2]['recall_visible'],x[2]['precision'],x[0],x[1])) if strict else None
                b.emit('EPR9_SELECTED',training=tag,mode=mode,best_f1=best,p99_zero_negative=safe)
                for scope,test in sets.items():
                    st=time.perf_counter();s=r.score_all(test,{mode:models[mode]});elapsed=time.perf_counter()-st
                    for policy,opt in [('best_f1',best),('p99_zero_negative',safe)]:
                        if opt is None:continue
                        th,ma,_=opt;report(scope,test,r.prediction(test,s,mode,th,ma,False),training=tag,mode=mode,policy=policy,threshold=th,margin=ma,score_seconds=elapsed)
    b.emit('EPR9_COMPLETE',seconds=time.perf_counter()-t,holdout2_accessed=False,db_writes=False,detector_inference=False,external_model_calls=False)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,required=True);p.add_argument('--data-only',action='store_true');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');args=p.parse_args()
    data=generate();manifest=write_data(data,args.out);print('EPR9_DATA_READY',canonical(manifest),flush=True)
    assert measure([{'gold':[True,False]},{'gold':[False,False]}],[0,None])['f1_visible']==1
    assert measure([{'gold':[True,False]},{'gold':[False,False]}],[1,0])['negative_false_link']==1
    print('EPR9_SELF_TEST',canonical({'span_integrity':True,'split_families':True,'contrast_groups':True,'metric':True}),flush=True)
    if not args.data_only:benchmark(data,args)
if __name__=='__main__':main()
