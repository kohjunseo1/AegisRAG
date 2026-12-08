#!/usr/bin/env python3
"""EPR18-A: offline person registry replay, frozen F2, pinned Synth3, gold spans.
No encoder, no DB, no network, no Holdout2. Gold identity is scoring only.
All mergers are diagnostic hypotheses, never authorized identity restoration.
"""
import argparse, hashlib, json, os, secrets, sys, time, unicodedata
from collections import Counter, defaultdict
from itertools import combinations, product
from pathlib import Path
import benchmark_epr3_matching as E
import epr17_policy_audit as A

SCOPE='synth3_original'; MODEL='F2_rank32_ffn'; RRN='resident_registration_number'
CONTACT={'phone_number','email'}
def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def emit(tag, **obj): print(tag,json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False),flush=True)
def norm_name(s): return ''.join(unicodedata.normalize('NFKC',s).split())
def metric(tp,fp,fn):
    return dict(tp=tp,fp=fp,fn=fn,precision=tp/(tp+fp) if tp+fp else None,recall=tp/(tp+fn) if tp+fn else None,f1=2*tp/(2*tp+fp+fn) if 2*tp+fp+fn else None)
def key(a,b):return tuple(sorted((a,b)))
def index_groups(groups):return {m:k for k,ms in groups.items() for m in ms}
def load_inputs(root,data,score_zip,token):
    man,rows,models=A.load(score_zip);raw=data.read_bytes();need(hashlib.sha256(raw).hexdigest()==man['data_sha256'],'DATA_SHA');p=json.loads(raw);need(p['source_revision']==E.REV and p['base_revision']==man['base_revision'],'REVISION');ds=p['sets'][SCOPE];del p,raw
    h1,h2,nd,nm=E.HASHES['synth3'];docs=E.read(root/'synth3/synth3_labeled.jsonl',h1);gold=E.read(root/'synth3/synth3_persons_gold.jsonl',h2)
    pg={str(d['id']):{(e['start'],e['end']):e['person_id'] for e in d['persons']} for d in gold};bytext={d['text']:d for d in docs};need(len(bytext)==len(pg)==len(ds)==nd,'DOC_COUNT_OR_DUP_TEXT');need(set(pg)=={str(d['id']) for d in docs},'GOLD_DOC_IDS')
    nodes={};truth={};attrs={};owner={};queries={};local={};inputs={};spans={};seen=set();rr=rows[SCOPE];model=models[MODEL];scores=model['scopes'][SCOPE]['probabilities'];secret=secrets.token_bytes(32)
    for di,d in enumerate(ds):
        text=d['text'];need(text in bytext,'TEXT_JOIN');orig=bytext[text];did=str(orig['id']);need(did not in seen,'DUP_DOC');seen.add(did);gt=pg[did];inputs[did]={'id':did,'text':text};spans[did]=[];attrmap={}
        for e in orig['entities']:
            lab,a,b=e['label'],e['start'],e['end'];need(0<=a<b<=len(text) and text[a:b]==e['text'],'SPAN_TEXT');spans[did].append(dict(label=lab,start=a,end=b))
            if lab=='person':
                m=(did,a,b);need(m not in nodes and gt.get((a,b))==e['person_id'],'PERSON_GOLD_PARITY');nodes[m]=norm_name(text[a:b]);truth[m]=gt[a,b]
            else:
                v=(did,lab,a,b);need(v not in attrs,'DUP_ATTR');attrs[v]=(lab,token(secret,lab,text[a:b])[0]);owner[v]=e['person_id'];attrmap[lab,a,b]=v
        spans[did].sort(key=lambda e:(e['start'],e['end'],e['label']));need({m[1:] for m in nodes if m[0]==did}==set(gt),'MENTION_SET')
        canon=None;rowattrs=set()
        for q in d['rows']:
            i=q['index'];need(0<=i<len(rr) and i not in queries and rr[i]['doc_index']==di,'ROW_INDEX');need(all(q.get(k)==rr[i].get(k) for k in ('index','gold','groups','label','state','family','contrast_group')),'ROW_PARITY');pairs=q['pairs'];ms=[(did,*x['p']) for x in pairs];need(len(set(ms))==len(ms) and {m[1:] for m in ms}==set(gt),'CANDIDATE_SPANS');need(len({tuple(x['v']) for x in pairs})==1,'ATTR_SPAN');v=attrmap[q['label'],*pairs[0]['v']];need(v not in rowattrs,'DUP_ROW_ATTR');rowattrs.add(v)
            need([truth[m]==owner[v] for m in ms]==q['gold'],'OWNER_GOLD_PARITY');gs=tuple(sorted(tuple(sorted(ms[j] for j in g)) for g in q['groups']));need(canon is None or canon==gs,'LOCAL_GROUP_PARITY');canon=gs
            j,s,gap=A.candidate(q,__import__('numpy').array([max(scores[i][k] for k in g) for g in q['groups']]));selected=tuple(ms[k] for k in q['groups'][j]) if j>=0 else ();queries[i]=dict(v=v,selected=selected,score=s,gap=gap)
        need(rowattrs==set(attrmap.values()) and canon is not None,'ATTR_COVERAGE');local.update({min(g):set(g) for g in canon})
    need(len(nodes)==nm==890 and len(queries)==len(attrs)==755 and set(queries)==set(range(755)),'CORPUS_PARITY');need(set(index_groups(local))==set(nodes),'GROUP_COVERAGE')
    return dict(nodes=nodes,truth=truth,attrs=attrs,owner=owner,queries=queries,local=local,inputs=inputs,spans=spans,model=model,manifest=man)

def proposals(d,policy):
    t,m=d['model']['locked_policies']['unique_alias'][[x[0] for x in d['model']['locked_policies']['unique_alias']].index(policy)][1][:2]
    return {q['v']:q['selected'] for q in d['queries'].values() if q['selected'] and q['score']>=t and q['gap']>=m}
def own_score(d,links):
    tp=sum(all(d['truth'][m]==d['owner'][v] for m in ms) for v,ms in links.items());vis={v for v in d['attrs'] if any(m[0]==v[0] and p==d['owner'][v] for m,p in d['truth'].items())};fp=len(links)-tp
    return dict(metric(tp,fp,len(vis)-tp),negative_false_link=len(set(links)-vis),negative=len(d['attrs'])-len(vis),abstain=len(d['attrs'])-len(links))
def seed_groups(d):return {k:set(ms) for k,ms in d['local'].items()}
def name_groups(d):
    out=defaultdict(set)
    for m,n in d['nodes'].items():out[n].add(m)
    return dict(out)
def team4_groups(d,cache):
    import copy
    res,norm=E.team4_source(cache,False);out,_=res.resolve([d['inputs'][k] for k in sorted(d['inputs'])],{k:copy.deepcopy(d['spans'][k]) for k in sorted(d['spans'])});groups=defaultdict(set)
    for did,ss in out.items():
        for e in ss:
            if e['label']=='person':
                m=(did,e['start'],e['end']);name=e.get('normalized') or norm.normalize('person',d['inputs'][did]['text'][m[1]:m[2]]);groups[name,e.get('person_key') or None].add(m)
    need(set(index_groups(groups))==set(d['nodes']),'TEAM4_COVERAGE');return dict(groups)
def identity_groups(d,links,suffix,mode):
    # Only directly assigned evidence; never recursively promote propagated attributes.
    local=seed_groups(d);lookup=index_groups(local);evidence=defaultdict(set);names={k:{d['nodes'][m] for m in ms} for k,ms in local.items()}
    for v,ms in links.items():
        ks={lookup[m] for m in ms};need(len(ks)==1,'ASSIGNMENT_GROUP');evidence[next(iter(ks))].add(d['attrs'][v])
    # Suppress anchors shared by incompatible name sets anywhere in corpus.
    def name_compatible(a,b):return all(x==y or suffix(x,y) for x in names[a] for y in names[b])
    inv=defaultdict(set)
    for k,vs in evidence.items():
        for v in vs:
            if v[0] in CONTACT|{RRN}:inv[v].add(k)
    shared_ambiguous={v for v,ks in inv.items() if any(not name_compatible(a,b) for a,b in combinations(ks,2))}
    ev={k:evidence[k]-shared_ambiguous for k in local}
    def conflict(a,b):
        x={v for l,v in evidence[a] if l==RRN};y={v for l,v in evidence[b] if l==RRN}
        return len(x)>1 or len(y)>1 or bool(x and y and x.isdisjoint(y))
    scores={}
    for a,b in combinations(sorted(local),2):
        if a[0]==b[0] or not name_compatible(a,b) or conflict(a,b):continue
        common=ev[a]&ev[b];labels={l for l,v in common};rrn=RRN in labels;two=CONTACT<=labels;one=bool(labels&CONTACT)
        if rrn or two or (mode=='single_contact' and one):scores[key(a,b)]=3 if rrn else 2 if two else 1
    g=E.Groups(local);blocked=0
    for (a,b),score in sorted(scores.items(),key=lambda x:(-x[1],x[0])):
        u,w=g.find(a),g.find(b)
        if u==w:continue
        cross=list(product(g.members[u],g.members[w]));
        # All cross pairs must have compatible names and no RRN contradiction.
        # Never merge two separate local groups in one document via an indirect path.
        if any(x[0]==y[0] or conflict(x,y) or not name_compatible(x,y) for x,y in cross):blocked+=1;continue
        if mode=='complete_link' and any(key(x,y) not in scores for x,y in cross):blocked+=1;continue
        g.join(u,w)
    return {k:set().union(*(local[x] for x in ms)) for k,ms in g.members.items()},dict(candidate_edges=len(scores),blocked_edges=blocked,ambiguous_anchor_values=len(shared_ambiguous))

def registry_metrics(d,groups,links):
    truth=d['truth'];attrs=d['attrs'];owner=d['owner'];lookup=index_groups(groups);need(set(lookup)==set(truth) and sum(map(len,groups.values()))==len(truth),'CLUSTER_PARTITION');pids={k:{truth[m] for m in ms} for k,ms in groups.items()};gold_by_pid=defaultdict(set);direct_by_doc=defaultdict(set)
    for v,val in attrs.items():gold_by_pid[owner[v]].add(val);direct_by_doc[v[0],owner[v]].add(val)
    observed=defaultdict(set);sources=defaultdict(set)
    for v,ms in links.items():
        for k in {lookup[m] for m in ms}:observed[k].add(attrs[v]);sources[k,attrs[v]].add(v)
    # Evaluate full dictionary rows conservatively: mixed identity clusters receive no TP credit.
    gold={(p,val) for p in set(truth.values()) for val in gold_by_pid[p]};correct=set();fp=0;bad_source=0;bad_cluster=0;duplicate=0
    for k,vs in observed.items():
        for val in vs:
            ps=pids[k];src=sources[k,val]
            if len(ps)!=1:fp+=1;bad_cluster+=1;continue
            p=next(iter(ps));t=(p,val)
            if t not in gold:fp+=1;continue
            if not all(owner[v]==p for v in src):bad_source+=1;fp+=1;continue
            if t in correct:duplicate+=1
            correct.add(t)
    # Count cluster fragmentation separately, plus inferred links at distinct mention/attribute-value level.
    mtp=mfp=mfn=0;xtp=xfp=xfn=0;wrong_source_transfer=0;homonym_pairs=0;homonym_false_merge=0
    byname=defaultdict(list)
    for m,n in d['nodes'].items():byname[n].append(m)
    for ms in byname.values():
        for a,b in combinations(ms,2):
            if a[0]!=b[0] and truth[a]!=truth[b]:homonym_pairs+=1;homonym_false_merge+=int(lookup[a]==lookup[b])
    for m,p in truth.items():
        k=lookup[m];pred=observed[k];want=gold_by_pid[p];direct=direct_by_doc[m[0],p];mtp+=len(pred&want);mfp+=len(pred-want);mfn+=len(want-pred)
        # New-to-document knowledge only, exclude attribute value already present for this PID in doc.
        newpred={v for v in pred if v not in direct and any(src[0]!=m[0] for src in sources[k,v])};newgold=want-direct
        xtp+=len(newpred&newgold);xfp+=len(newpred-newgold);xfn+=len(newgold-newpred)
        wrong_source_transfer+=sum(any(owner[v]!=p for v in sources[k,val] if v[0]!=m[0]) for val in newpred)
    return dict(identity=E.pair_score(truth,E.pairs_for(groups)),clusters=E.cluster_stats(truth,groups),dictionary=dict(metric(len(correct),fp,len(gold)-len(correct)),duplicate_correct_entries=duplicate,mixed_cluster_entries=bad_cluster,wrong_source_entries=bad_source,nonempty_clusters=len(observed),gold_unique_values=len(gold)),mention_attribute=metric(mtp,mfp,mfn),cross_doc_new_attribute=dict(metric(xtp,xfp,xfn),wrong_source_transfer=wrong_source_transfer),homonym_cross_doc=dict(negative_pairs=homonym_pairs,false_merge_pairs=homonym_false_merge,false_merge_rate=homonym_false_merge/homonym_pairs if homonym_pairs else None))
def self_test():
    a=('a',0,1);b=('b',0,1);c=('c',0,1);va=('a','phone_number',2,3);vb=('b','phone_number',2,3);vc=('c','phone_number',2,3);d=dict(nodes={a:'가상민',b:'가상민',c:'가상민'},truth={a:'1',b:'1',c:'2'},attrs={va:('phone_number','x'),vb:('phone_number','x'),vc:('phone_number','y')},owner={va:'1',vb:'1',vc:'2'},local={m:{m} for m in (a,b,c)});links={va:(a,),vb:(b,),vc:(c,)};s=lambda x,y:False
    g,_=identity_groups(d,links,s,'single_contact');need(E.pair_score(d['truth'],E.pairs_for(g))['cross_doc']['tp']==1,'SINGLE_TEST');g,_=identity_groups(d,links,s,'complete_link');need(len(g)==3,'STRICT_TEST');r=registry_metrics(d,name_groups(d),links);need(r['clusters']['mixed_clusters']==1 and r['dictionary']['tp']==0 and r['dictionary']['fp']==2,'MIXED_TEST');r=registry_metrics(d,seed_groups(d),links);need(r['dictionary']['tp']==2 and r['dictionary']['duplicate_correct_entries']==1,'DICT_TEST');emit('EPR18_SELF_TEST',passed=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data',type=Path);p.add_argument('--scores',type=Path);p.add_argument('--out',type=Path);p.add_argument('--root',type=Path,default=Path.home()/'aegis_private_audit/external_datasets/team4'/E.REV);p.add_argument('--self-test',action='store_true');a=p.parse_args();self_test()
    if a.self_test:return
    need(a.data and a.scores and a.out,'REQUIRED_ARGUMENTS');sys.path.insert(0,str(Path.cwd()));from starter.s2_pseudonymizer import make_hmac_token
    from tools.benchmark_s2_identity_graph import suffix
    t=time.perf_counter();d=load_inputs(a.root,a.data,a.scores,make_hmac_token);emit('EPR18_INPUT_OK',docs=len(d['inputs']),mentions=len(d['nodes']),attributes=len(d['attrs']),persons=len(set(d['truth'].values())),checkpoint_sha256=d['manifest']['models'][MODEL]['checkpoint_sha256'])
    out=dict(development_only=True,gold_spans=True,source_revision=E.REV,data_sha256=d['manifest']['data_sha256'],checkpoint_sha256=d['manifest']['models'][MODEL]['checkpoint_sha256'],results={});baselines={'local_only':seed_groups(d),'exact_name':name_groups(d)}
    cache=Path.home()/'aegis_private_audit/source_cache/team4'/E.REV
    if all((cache/n).is_file() for n in E.BLOBS):baselines['team4_token_equivalent']=team4_groups(d,cache)
    else:emit('EPR18_BASELINE_SKIPPED',mode='team4_token_equivalent',reason='pinned source cache missing')
    for policy in ('best_f1','p95'):
        links=proposals(d,policy);o=own_score(d,links);emit('EPR18_OWNERSHIP',policy=policy,**o);expected={'best_f1':(683,58,8),'p95':(629,42,6)}[policy];need((o['tp'],o['fp'],o['negative_false_link'])==expected,'LOCKED_F2_REPLAY_MISMATCH')
        variants={k:(v,{}) for k,v in baselines.items()}
        oracle=defaultdict(set)
        for m,pid in d['truth'].items():oracle[pid].add(m)
        variants['oracle_identity_diagnostic']=(dict(oracle),{'oracle_gold_used_for_clustering':True})
        for mode in ('single_contact','strong_guarded','complete_link'):variants[mode]=identity_groups(d,links,suffix,mode)
        for name,(groups,extra) in variants.items():
            r=registry_metrics(d,groups,links);r.update(extra);out['results'][policy+'/'+name]=r;emit('EPR18_RESULT',policy=policy,mode=name,**r)
    out.update(seconds=time.perf_counter()-t,db_writes=False,holdout2_accessed=False,external_model_calls=False,production_registry_written=False);a.out.parent.mkdir(parents=True,exist_ok=True);tmp=a.out.with_suffix('.tmp');tmp.write_text(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False));tmp.replace(a.out);emit('EPR18_COMPLETE',seconds=out['seconds'],output=str(a.out),db_writes=False,holdout2_accessed=False)
if __name__=='__main__':os.umask(0o077);main()
