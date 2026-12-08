#!/usr/bin/env python3
"""EPR13: synthetic relation families + surface augmentation; frozen V7 binary MLP.
Requires EPR12 and prior scripts in same directory. No production writes, saved embeddings,
model weights, external inference, or Holdout2. New challenge is authored development data.
--data-only works without ML or repo dependencies. All generated identifiers are fictitious placeholders.
"""
import argparse, hashlib, json, os, random, re, secrets, sys, time
from collections import Counter, defaultdict
from pathlib import Path

# Each entry: family, two/three participant template, role references for A/B.
# Ref alternatives occupy the same grammatical slot. C is a distractor, never the owner.
FAMILIES={
 'train':[
 ('intake','접수 담당 [[A]], 신청인 [[B]]. {field} 확인 결과: [[V]]. 정보 주체는 {ref}이다.','접수 담당자','신청인'),
 ('transfer','[[A]] 씨가 [[B]] 씨에게 자료를 전달했다. 전달한 {field} [[V]]의 명의는 {ref}이다.','전달자','수신자'),
 ('phone_log','상담자 [[A]] / 문의자 [[B]]\n{ref}의 {field}: [[V]]','상담자','문의자'),
 ('memo','작성자 [[A]]와 검토자 [[B]]의 메모. {ref}의 {field}가 [[V]]로 기록되었다.','작성자','검토자'),
 ('form','신청인: [[A]]\n대리인: [[B]]\n정보 대상: {ref}\n{field}: [[V]]','신청인','대리인'),
 ('reverse','{field}: [[V]]\n명의: {ref}\n기록 담당 [[A]] / 확인 담당 [[B]]','기록 담당자','확인 담당자'),
 ('mail','발신 [[A]] / 수신 [[B]] / 참조 [[C]]\n첨부한 {field} [[V]]는 {ref}의 정보입니다.','발신인','수신인'),
 ('minutes','회의 참석자 [[A]], [[B]], [[C]]. {field} [[V]]에 관한 확인 결과, {ref}의 정보로 기록함.','첫 번째 참석자','두 번째 참석자'),
 ('contract','계약 요청인 [[A]]와 검토인 [[B]]. 서류에 기재한 {field} [[V]]의 관련 주체는 {ref}이다.','요청인','검토인'),
 ('question','[[A]] 씨와 [[B]] 씨가 서류를 확인했다. {field} [[V]]는 누구의 정보인가? 답: {ref}.','먼저 언급된 사람','나중에 언급된 사람'),
 ('audit','조사자 [[A]] / 신고자 [[B]] / 입회자 [[C]]. 확인된 {field} [[V]]는 {ref}에 관한 정보다.','조사자','신고자'),
 ('delivery','발송 담당 [[A]] 및 수령 담당 [[B]]. 배송 관련 문서의 {field} [[V]]는 {ref}에 해당한다.','발송 담당자','수령 담당자'),
 ('request','[[A]] 씨(요청자)는 [[B]] 씨(응답자)에게 확인을 부탁했다. 확인할 {field} [[V]]의 주체: {ref}.','요청자','응답자'),
 ('table','구분 | 성명\n작성 | [[A]]\n승인 | [[B]]\n정보 주체 | {ref}\n{field} | [[V]]','작성자','승인자'),
 ('handover','인계자 [[A]]와 인수자 [[B]]가 서명했다. {ref}의 {field} [[V]]를 별도 항목으로 인계했다.','인계자','인수자'),
 ('report','[[A]] 씨는 작성, [[B]] 씨는 검수, [[C]] 씨는 보관을 맡았다. {field} [[V]]의 정보 주체: {ref}.','작성 담당자','검수 담당자'),
 ('dialogue','[[A]](상담): 서류를 확인했습니다.\n[[B]](고객): {ref}의 {field}는 [[V]]입니다.','상담자','고객'),
 ('repeated','담당 [[A]], 협조 [[B]]. [[A]] 씨는 [[B]] 씨와 다시 확인했다. {field} [[V]]는 {ref}에 관한 정보다.','담당자','협조자'),
 ('parenthetic','[[A]](제출자), [[B]](접수자). {field}([[V]])의 정보 주체는 {ref}로 표시됨.','제출자','접수자'),
 ('order','직원 [[A]], 직원 [[B]]가 차례로 확인했다. {field} [[V]]는 {ref}의 정보다.','먼저 확인한 직원','나중에 확인한 직원'),
 ('negation','관리자 [[A]], 이용자 [[B]]. 두 사람의 정보를 혼동하지 말 것. {field} [[V]]는 {ref}의 정보다.','관리자','이용자'),
 ('ticket','문의 접수 번호 아래에 {field} [[V]]가 있다. 담당 [[A]], 문의 [[B]]. 이 정보의 주체는 {ref}이다.','담당자','문의자'),
 ('correction','[[A]] 씨(기록자)와 [[B]] 씨(확인자)가 정정했다. 정정 대상 {field} [[V]]의 주체는 {ref}이다.','기록자','확인자'),
 ('inspection','{ref}의 {field} [[V]]를 확인한 기록. 검사 담당 [[A]], 피검사자 [[B]].','검사 담당자','피검사자'),
 ],
 'validation':[
 ('handoff_receipt','인수증에 [[A]] 씨를 인계 담당, [[B]] 씨를 수령 담당으로 적었다. [[V]]라는 {field}의 정보 주체는 {ref}이다.','인계 담당자','수령 담당자'),
 ('call_transcript','[[A]] 씨는 전화를 걸었고 [[B]] 씨는 전화를 받았다. 통화에서 확인된 {field} [[V]]는 {ref}의 정보였다.','발신자','응답자'),
 ('annotation','검토 의견: [[A]] / [[B]] 순으로 확인함. [[V]]({field})의 정보 주체는 {ref}로 정리함.','첫 확인자','두 번째 확인자'),
 ('summary','[[A]] 씨가 초안을 쓰고 [[B]] 씨가 고쳤다. 요약본에는 {ref}의 {field}가 [[V]]로 남아 있다.','초안 작성자','수정자'),
 ('approval','승인 문서의 {field}는 [[V]]이다. 작성 [[A]], 승인 [[B]], 보관 [[C]]. 명의 확인: {ref}.','작성자','승인자'),
 ('note','[[A]] 씨(요청), [[B]] 씨(확인). 이름과 정보 주체는 별도 항목이다. {ref}의 {field} = [[V]].','요청자','확인자'),
 ('visit','방문 접수자 [[A]]와 방문자 [[B]]의 기록에 [[V]]라는 {field}가 있다. 이는 {ref}의 정보이다.','접수자','방문자'),
 ],
 'challenge':[
 ('deny','[[A]] 씨와 [[B]] 씨가 함께 검토했지만, 둘이 함께 있다는 사실이 정보의 주체를 뜻하지는 않는다. [[V]]({field})의 주체는 {ref}이다.','먼저 언급된 사람','두 번째로 언급된 사람'),
 ('quote','[[A]] 씨(기록 담당)가 [[B]] 씨(확인 담당)의 말을 인용했다. “{field} [[V]]의 주체는 {ref}입니다.”','기록 담당자','확인 담당자'),
 ('after','[[V]]는 {field}로 등록되어 있다. 그 정보가 가리키는 주체는 {ref}이다. 이 건을 [[A]] 씨가 접수하고 [[B]] 씨가 심사했다.','접수자','심사자'),
 ('samejob','검토 직원 [[A]]와 검토 직원 [[B]]가 서명했다. 두 번째 서명 뒤에 적힌 [[V]]({field})는 위치와 무관하게 {ref}의 정보로 확인됐다.','첫 번째 서명자','두 번째 서명자'),
 ('embedded','[[A]] 씨가 [[B]] 씨에게 [[C]] 씨가 보관한 기록을 읽어 주었다. 읽은 {field} [[V]]의 주체는 {ref}이다.','읽어 준 사람','들은 사람'),
 ('repeated_other','[[A]] 씨는 접수, [[B]] 씨는 회신 담당이다. [[B]] 씨가 다시 문의했고 [[A]] 씨가 답했다. [[V]]라는 {field}는 {ref}의 정보였다.','접수 담당자','회신 담당자'),
 ('field_reverse','{ref}에 해당하는 정보라고 표시된 [[V]]가 있다({field}). 이 항목은 [[A]] 씨(작성) 및 [[B]] 씨(검토)가 공동으로 확인했다.','작성자','검토자'),
 ('case','사건 기록을 [[A]] 씨가 작성했고 [[B]] 씨가 확인했으며 [[C]] 씨가 전달했다. 전달된 [[V]]의 항목은 {field}, 정보 주체는 {ref}이다.','작성자','확인자'),
 ('aside','[[A]] 씨(신청자)의 방문 중 [[B]] 씨(접수자)가 안내했다. 안내 내용과 별개로 {ref}의 {field} [[V]]가 기록에 남았다.','신청자','접수자'),
 ]}
FIELDS={'phone_number':'전화번호','email':'이메일 주소','account_number':'계좌번호','card_number':'카드번호','address':'주소','resident_registration_number':'주민등록번호'}
NAMES={'train':('김이박최정강조윤','민준서연지현유진수빈하늘예은도현'), 'validation':('한오신임황송','태호재혁승연다은나연'), 'challenge':('문백남고유배','은우시온건우해린소민')}
STATES=('PERSON_A','PERSON_B','OWNER_ABSENT','NON_PERSON','UNCERTAIN')

def fake_value(label,rng,n):
    # Invalid/reserved examples, not generated valid RRN/card/account identifiers.
    d=lambda k: ''.join(str(rng.randrange(10)) for _ in range(k))
    return {'phone_number':lambda:'010-0000-'+d(4),'email':lambda:f'case{n:06d}@example.invalid','account_number':lambda:'000-'+d(4)+'-'+d(4),'card_number':lambda:'0000-0000-'+d(4)+'-'+d(4),'address':lambda:f'가상시 예시구 샘플로 {rng.randrange(1,300)}','resident_registration_number':lambda:'000000-0'+d(6)}[label]()

def generate(mult=1.):
    data={};counter=0
    for split,fams in FAMILIES.items():
        rng=random.Random({'train':13001,'validation':13002,'challenge':13003}[split]);last,first=NAMES[split];syll=list(dict.fromkeys(first));pool=[x+y+z for x in last for y in syll for z in syll if y!=z];pool=[x+y for x in last for y in GIVEN];rng.shuffle(pool)
        # Name pools are disjoint by surname; identities are per contrast group.
        count=max(len(fams),round({'train':840,'validation':126,'challenge':210}[split]*mult));docs=[]
        for i in range(count):
            family,template,ra,rb=fams[i%len(fams)];label=list(FIELDS)[(i//len(fams)+i%len(fams))%6];a,bb,cc=rng.sample(pool,3);key=f'EPR13-{split}-{i:05d}';v=fake_value(label,rng,counter);counter+=1
            negative_refs={
                'train':(['성명이 기록되지 않은 별도의 개인','명단에 없는 외부인','이름을 밝히지 않은 제삼자'],['해당 조직','업무를 수행하는 기관','공용 정보의 관리 부서'],['아직 확인하지 못한 사람 또는 조직','정보 주체 미상의 대상']),
                'validation':(['본문에 등장하지 않는 다른 개인','별도 기록에만 있는 사람'],['법인','공동 업무를 담당하는 단체'],['확인되지 않은 정보 주체','판단이 유보된 대상']),
                'challenge':(['두 사람과 무관한 익명의 외부 개인','성명 항목이 비어 있는 다른 이용자'],['개인 명의가 아닌 사업체','운영 주체인 회사'],['누구인지 확정할 수 없는 대상','추가 확인이 필요한 정보 주체'])}
            refs=[ra,rb]+[rng.choice(x) for x in negative_refs[split]]
            # Different negative states are explicit; uncertainty is not the same as absent.
            for s,ref in zip(STATES,refs):
                if label=='resident_registration_number' and s=='NON_PERSON':continue
                # Use an explicit uncertainty sentence rather than asserting an unknown identity.
                tt=template.format(field=FIELDS[label],ref=ref)
                if s=='UNCERTAIN':tt+=rng.choice({'train':[' 어느 사람 또는 조직의 정보인지 확인되지 않았다.',' 추가 확인이 필요하다.'],'validation':[' 귀속 판단은 보류한다.'],'challenge':[' 이 기록만으로 관련 주체를 특정할 수 없다.']}[split])
                owner=key+'-A' if s=='PERSON_A' else key+'-B' if s=='PERSON_B' else None
                vals={'A':(a,'person',key+'-A'),'B':(bb,'person',key+'-B'),'C':(cc,'person',key+'-C'),'V':(v,label,owner)};parts=[];entities=[];pos=length=0
                for m in re.finditer(r'\[\[([ABCV])\]\]',tt):
                    z=tt[pos:m.start()];parts.append(z);length+=len(z);value,lab,pid=vals[m[1]];entities.append(dict(label=lab,start=length,end=length+len(value),text=value,person_id=pid));parts.append(value);length+=len(value);pos=m.end()
                parts.append(tt[pos:]);docs.append(dict(id=key+'-'+s,split=split,family=family,contrast_group=key,state=s,text=''.join(parts),entities=entities))
        data[split]=docs
    validate(data);return data

def validate(data):
    ids=set();texts=set();families=set();names=set();pids=set()
    for split,docs in data.items():
        fs={x['family'] for x in docs};ns={e['text'] for x in docs for e in x['entities'] if e['label']=='person'};ps={e['person_id'] for x in docs for e in x['entities'] if e['label']=='person'}
        assert not fs&families and not ns&names and not ps&pids;families|=fs;names|=ns;pids|=ps;groups=defaultdict(list)
        for x in docs:
            assert x['id'] not in ids and x['text'] not in texts;ids.add(x['id']);texts.add(x['text']);es=x['entities'];assert all(x['text'][e['start']:e['end']]==e['text'] for e in es);assert all(a['end']<=b['start'] for a,b in zip(es,es[1:]));people={e['person_id'] for e in es if e['label']=='person'};attrs=[e for e in es if e['label']!='person'];assert len(attrs)==1 and 2<=len(people)<=3;assert (attrs[0]['person_id'] in people)==x['state'].startswith('PERSON_');groups[x['contrast_group']].append(x)
        for g in groups.values():
            lab=next(e['label'] for e in g[0]['entities'] if e['label']!='person');assert {x['state'] for x in g}==set(STATES)-({'NON_PERSON'} if lab=='resident_registration_number' else set());assert len({tuple((e['text'],e['label']) for e in x['entities']) for x in g})==1

def write_data(data,out):
    out.mkdir(parents=True,exist_ok=False);summary={}
    for k,docs in data.items():
        blob=''.join(json.dumps(x,ensure_ascii=False,sort_keys=True)+'\n' for x in docs).encode();(out/(k+'.jsonl')).write_bytes(blob);summary[k]=dict(docs=len(docs),families=len({x['family'] for x in docs}),contrast_groups=len({x['contrast_group'] for x in docs}),states=dict(Counter(x['state'] for x in docs)),labels=dict(Counter(e['label'] for x in docs for e in x['entities'] if e['label']!='person')),sha256=hashlib.sha256(blob).hexdigest())
    (out/'manifest.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n');return summary

# Use realistic three-syllable names where consistent same-length substitution is possible.
# Reject a document if its annotated name surfaces cannot be mapped consistently;
# preserve exact/partial alias equality, whitespace, and final consonant category.
SURNAMES='김이박최정강조윤장임한오신권황안송류홍문백남고유배'
GIVEN='민준 서준 도윤 예준 시우 하준 주원 지호 지후 준우 현우 건우 우진 선우 연우 유준 도현 은우 재현 민재 지민 수현 지현 서연 서윤 지우 하윤 지유 채원 지아 수빈 예은 유진 소윤 예린 나연 다은 가은 하은 서현 민서 지은 수진 예진 현지 연서 승현 지훈 정우 민수 준호 수호 태현 재훈 정민 효진 지영 은정 현정 혜진 은주 영희 경수 철수 영수 영진 상훈 성민 진우 현수'.split()
NAME_POOL=[s+g for s in SURNAMES for g in GIVEN]
def jong(ch):
    u=ord(ch)-0xac00
    if not 0<=u<11172:return -1
    t=u%28;return 0 if t==0 else 2 if t==8 else 1

def natural_names(text,spans,seed):
    rng=random.Random(seed);surfaces={text[a:z] for a,z,l in spans if l=='person'}
    norm={re.sub(r'\s+','',x) for x in surfaces}
    if not norm or any(not re.fullmatch('[가-힣]{2,4}',x) for x in norm):return None
    mapping={};used=set(norm)
    for old in sorted(norm,key=lambda x:(-len(x),x)):
        if old in mapping:continue
        longer=[v[-len(old):] for k,v in mapping.items() if len(k)>len(old) and k.endswith(old)]
        if longer:
            if len(set(longer))!=1 or longer[0] in mapping.values():return None
            new=longer[0]
        else:
            pool=NAME_POOL if len(old)==3 else GIVEN if len(old)==2 else []
            options=[n for n in pool if len(n)==len(old) and n not in used and n not in mapping.values() and jong(n[-1])==jong(old[-1])]
            # Avoid accidental suffix matches between distinct names.
            options=[n for n in options if all((k.endswith(old)==v.endswith(n)) and (old.endswith(k)==n.endswith(v)) for k,v in mapping.items())]
            if not options:return None
            new=rng.choice(options)
        if jong(new[-1])!=jong(old[-1]) or new in used:return None
        mapping[old]=new
    if any((a.endswith(b))!=(mapping[a].endswith(mapping[b])) for a in norm for b in norm):return None
    out=list(text)
    for a,z,l in spans:
        if l!='person':continue
        new=iter(mapping[re.sub(r'\s+','',text[a:z])]);out[a:z]=[ch if ch.isspace() else next(new) for ch in text[a:z]]
    return ''.join(out)

def augment_col(col,rows,seed):
    from types import SimpleNamespace
    selected={g['_doc'] for q in rows for _,g in q['features']};new=list(col.items);ok=set()
    for i in sorted(selected):
        txt,sp=col.items[i];v=natural_names(txt,col.spans[i],seed+i)
        if v is not None and v!=txt:
            assert len(v)==len(txt);new[i]=(v,sp);ok.add(i)
    ix=[i for i,q in enumerate(rows) if q['features'] and q['features'][0][1]['_doc'] in ok]
    return SimpleNamespace(items=new,mode='natural_name_aug'),ix,len(ok),len(selected)

def prepare_new(docs,own,hmac,refine,col,b):
    rows=[];secret=secrets.token_bytes(32)
    for d in docs:
        txt=d['text'];rs=[];pid={}
        for e in d['entities']:
            token,norm=hmac(secret,e['label'],e['text']);rs.append(dict(label=e['label'],start=e['start'],end=e['end'],token=token,normalized=norm));pid[e['start'],e['end']]=e['person_id']
        sub,_,_,_,strict,wide=refine(txt,rs,own);names=[s['checks'][0] for s in sub]
        b.need(len(names)==sum(e['label']=='person' for e in rs) and {(n['start'],n['end']) for n in names}=={(e['start'],e['end']) for e in rs if e['label']=='person'},'NEW_NODE_PARITY')
        a=next(e for e in rs if e['label']!='person');k=(a['label'],a['start'],a['end']);owner=pid[a['start'],a['end']];si,wi=strict[k][0],wide[k][0]
        gold=[owner is not None and pid[n['start'],n['end']]==owner for n in names]
        b.need(any(gold)==d['state'].startswith('PERSON_'),'NEW_GOLD_PARITY')
        rows.append(dict(label=a['label'],gold=gold,explicit=si,wide=wi,features=[col.features(txt,rs,n,a,sub[i]['role'],i==si,i==wi) for i,n in enumerate(names)],state=d['state'],family=d['family'],contrast_group=d['contrast_group']))
    return rows

def contrast_metrics(rows,pred):
    groups=defaultdict(list);families=defaultdict(list);labels=defaultdict(list)
    for i,(q,p) in enumerate(zip(rows,pred)):
        correct=(p is None and not any(q['gold'])) or (p is not None and all(q['gold'][j] for j in p))
        if 'contrast_group' in q:groups[q['contrast_group']].append(correct)
        if 'family' in q:families[q['family']].append(i)
        labels[q['label']].append(i)
    return dict(contrast_groups=len(groups),all_states_correct=sum(all(v) for v in groups.values()),families={k:len(v) for k,v in families.items()})

def benchmark(data,args):
    import numpy as np
    import torch
    from transformers import AutoTokenizer,AutoModel
    from threadpoolctl import threadpool_limits
    import benchmark_epr12_groupwise as g
    j,b,o,c,e,d9=g.j,g.b,g.o,g.c,g.e,g.d9
    torch.set_num_threads(args.threads);t=time.perf_counter();rev=args.revision or (e.DEFAULT_REV if args.model==e.DEFAULT_MODEL else None);opts=dict(local_files_only=True,trust_remote_code=False,**({'revision':rev} if rev else {}));tok=AutoTokenizer.from_pretrained(args.model,use_fast=True,**opts);b.need(tok.is_fast,'FAST_TOKENIZER_REQUIRED');model,info=AutoModel.from_pretrained(args.model,output_loading_info=True,**opts);b.need(not info.get('missing_keys') and not info.get('mismatched_keys'),'ENCODER_WEIGHTS_INCOMPLETE');model.requires_grad_(False).eval().to(args.device)
    b.emit('EPR13_MODEL',revision=rev,device=args.device,parameters=sum(x.numel() for x in model.parameters()))
    sys.path.insert(0,str(Path.cwd()))
    from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_ownership_o4 import refine,nodes_for
    from tools.benchmark_s2_identity_graph import team_source,suffix
    own=team_source(args.fetch_team);t4=b.team4_source(Path.home()/'aegis_private_audit/source_cache/team4'/b.REV,args.fetch_team4);root=args.root or Path.home()/'aegis_private_audit/external_datasets/team4'/b.REV
    with threadpool_limits(limits=args.threads):
        d=b.prepare('synth2',root,own,make_hmac_token,refine,nodes_for,t4,suffix,True);tr,va=b.score_partition(d['truth'],d['pairs']);tp={d['truth'][m] for m in tr};vp={d['truth'][m] for m in va}
        col=g.Collector();o.features=col.features;c.lexical_features=col.features;ds=o.prepare('synth2',root,own,make_hmac_token,refine,True);train={k:v for k,v in ds.items() if v['pids'] and v['pids']<=tp};val={k:v for k,v in ds.items() if v['pids'] and v['pids']<=vp};rtr=o.flatten(train);rva=o.flatten(val);b.need(not tp&vp and (len(train),len(val),len(rtr),len(rva))==(516,84,763,123),'SPLIT_PARITY')
        old={k:d9.prepare_new(v,own,make_hmac_token,refine,c,b) for k,v in d9.generate().items()};new={k:prepare_new(v,own,make_hmac_token,refine,col,b) for k,v in data.items()}
        sets={'synth2_train':rtr,'epr9_train':old['train'],'epr13_train':new['train'],'synth2_validation':rva,'epr9_validation':old['validation'],'epr13_validation':new['validation'],'epr9_challenge':old['challenge'],'epr13_challenge':new['challenge'],'synth3_original':o.flatten(o.prepare('synth3',root,own,make_hmac_token,refine,False))}
        # Existing and augmented rows use same labels/structural features. Recompute encoder only.
        aug,ix,n,total=augment_col(col,rtr,13011);sets['name_aug']=[rtr[i] for i in ix];b.need(bool(ix),'NO_NAME_AUG');b.emit('EPR13_AUGMENT',docs_changed=n,docs_eligible=total,attributes=len(ix),note='name only; fixed structural features and gold spans')
        modes=('singleton','unique_alias');groups={m:{k:g.grouping(v,suffix,m) for k,v in sets.items()} for m in modes}
        es={k:j.encode(aug if k=='name_aug' else col,rows,model,tok,args.device,args.batch,args.max_length,k) for k,rows in sets.items()}
        tests=('synth2_validation','epr9_validation','epr13_validation','epr9_challenge','epr13_challenge','synth3_original');stress=g.stress_col(col,9124);se={k:j.encode(stress,sets[k],model,tok,args.device,args.batch,args.max_length,k) for k in ('synth3_original','epr9_challenge','epr13_challenge')};del model,tok,col,stress,aug
        # Exact EPR11 control + factorial comparison; new family data includes true negatives.
        configs={'baseline':['synth2_train'],'epr9_control':['synth2_train','epr9_train'],'name_aug':['synth2_train','name_aug'],'relation_data':['synth2_train','epr13_train'],'both':['synth2_train','name_aug','epr13_train']}
        # Same validation set for every configuration. Do not use challenge for selection.
        vkeys=('synth2_validation','epr9_validation','epr13_validation');valid=[q for k in vkeys for q in sets[k]]
        for tag,keys in configs.items():
            train=[q for k in keys for q in sets[k]];et=[v for k in keys for v in es[k]];b.emit('EPR13_START_FIT',training=tag,attrs=len(train),negative=sum(not any(q['gold']) for q in train));m=e.fit(train,et,'semantic_structure_mlp');scores={k:e.scores(sets[k],es[k],m) for k in tests};st_scores={k:e.scores(sets[k],se[k],m) for k in se}
            for mode in modes:
                vg=[x for k in vkeys for x in groups[mode][k]];vs=[x for k in vkeys for x in scores[k]];oldkeys=vkeys[:2];oldval=[q for k in oldkeys for q in sets[k]];oldpol=g.tune(oldval,[x for k in oldkeys for x in scores[k]],[x for k in oldkeys for x in groups[mode][k]],False);pol=g.tune(valid,vs,vg,False)+[('oldval_'+p,opt) for p,opt in oldpol]+[('fixed_065',(.65,0))];b.emit('EPR13_SELECTED',training=tag,group=mode,policies=pol)
                for k in tests:
                    b.emit('EPR13_TOP1',training=tag,group=mode,scope=k,input='raw',**g.diagnostics(sets[k],scores[k],groups[mode][k],False))
                    for p,opt in pol:
                        if opt is None:continue
                        th,ma=opt[:2];pred=g.pick(scores[k],groups[mode][k],th,ma,False);b.emit('EPR13_RESULT',training=tag,group=mode,scope=k,input='raw',policy=p,threshold=th,margin=ma,metrics=g.measure(sets[k],pred),contrast=contrast_metrics(sets[k],pred))
                for k,ss in st_scores.items():
                    b.emit('EPR13_TOP1',training=tag,group=mode,scope=k,input='surface_stress',**g.diagnostics(sets[k],ss,groups[mode][k],False))
                    for p,opt in pol:
                        if opt is None:continue
                        th,ma=opt[:2];pred=g.pick(ss,groups[mode][k],th,ma,False);b.emit('EPR13_RESULT',training=tag,group=mode,scope=k,input='surface_stress',policy=p,threshold=th,margin=ma,metrics=g.measure(sets[k],pred),contrast=contrast_metrics(sets[k],pred))
                    g.stability(sets[k],scores[k],ss,groups[mode][k],False,pol,training=tag,group=mode,scope=k)
    b.emit('EPR13_COMPLETE',seconds=time.perf_counter()-t,encoder_frozen=True,db_writes=False,model_saved=False,embedding_saved=False,external_model_calls=False,holdout2_accessed=False,detector_inference=False)

def selftest():
    data=generate(.03);validate(data);t='김민수 민수 김민수';s=natural_names(t,[(0,3,'person'),(4,6,'person'),(7,10,'person')],13011);assert s and s[:3]==s[7:10] and s[1:3]==s[4:6] and len(s)==len(t) and s!=t
    print('EPR13_SELF_TEST',json.dumps(dict(passed=True,span_offsets=True,split_disjoint=True,contrast_groups=True,natural_alias=True)),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path);p.add_argument('--scale',type=float,default=1.);p.add_argument('--data-only',action='store_true');p.add_argument('--self-test',action='store_true');p.add_argument('--model',default='PII-detect/pii-v7-onepass');p.add_argument('--revision');p.add_argument('--batch',type=int,default=8);p.add_argument('--max-length',type=int,default=512);p.add_argument('--threads',type=int,default=4);p.add_argument('--device',choices=['cpu','cuda','mps'],default='cpu');p.add_argument('--root',type=Path);p.add_argument('--fetch-team',action='store_true');p.add_argument('--fetch-team4',action='store_true');a=p.parse_args();selftest()
    if a.self_test:return
    if a.scale<=0 or min(a.batch,a.max_length,a.threads)<=0:p.error('positive arguments required')
    os.umask(0o077);os.environ['HF_HUB_OFFLINE']='1';os.environ['TRANSFORMERS_OFFLINE']='1';data=generate(a.scale)
    if a.out:summary=write_data(data,a.out)
    else:summary={k:dict(docs=len(v),families=len({x['family'] for x in v})) for k,v in data.items()}
    print('EPR13_DATASET',json.dumps(summary,ensure_ascii=False,sort_keys=True),flush=True)
    if not a.data_only:benchmark(data,a)
if __name__=='__main__':main()
