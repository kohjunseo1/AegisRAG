"""Local candidate ranking evidence; no identity/restore authorization."""
from collections import Counter, defaultdict
from .v7_ranking import suffix

ANCHORS={'phone_number','email','resident_registration_number'}

def require(ok, reason):
    if not ok: raise RuntimeError(reason)

class Evidence:
    def __init__(self, rows, mapping, allowed):
        self.mentions={}; self.by_doc=defaultdict(list); self.occurrences={}; self.groups=defaultdict(set); self.profiles={}
        self.stats=Counter(); orphan={}
        for doc,mt,g,nt,ev in rows:
            require(doc in allowed and isinstance(ev,dict),'EVIDENCE_SCOPE')
            if mt is None:
                # Staging uses orphan rows only for missing or multi-Mention attributes.
                self.stats['orphan_rows']+=1
                continue
            require(mt not in self.mentions and nt in mapping and mapping[nt][0]=='person' and g,'MENTION_EVIDENCE')
            self.mentions[mt]=(doc,g,mapping[nt][1]);self.by_doc[doc].append(mt);self.groups[g].add(doc)
            profile=ev.get('profile_observation',{})
            if isinstance(profile,dict) and profile.get('status')=='PROVISIONAL':
                self.profiles[mt]={k:tuple(v for v in profile.get(k,[]) if isinstance(v,str)) for k in ('role','rank','org') if isinstance(profile.get(k,[]),list)}
            for e in ev.get('ownership',[]):
                k=(e['doc_id'],e['label'],e['start'],e['end']);v=e['value_token'];owners=tuple(sorted(e['owner_mention_candidates']))
                require(k[0]==doc and mt in owners and v in mapping and mapping[v][0]==k[1] and e['status']=='PROVISIONAL' and e['restore_authorized'] is False,'OWNERSHIP_EVIDENCE')
                item=(v,owners)
                require(self.occurrences.setdefault(k,item)==item,'EVIDENCE_DISAGREEMENT')
        self.direct=defaultdict(set)
        for (doc,label,a,b),(value,owners) in self.occurrences.items():
            require(owners and all(m in self.mentions and self.mentions[m][0]==doc for m in owners),'OWNER_SCOPE')
            gs={self.mentions[m][1] for m in owners}
            self.stats['single_mention' if len(owners)==1 else 'multiple_mentions']+=1
            if len(owners)>1:self.stats['multi_same_candidate_group' if len(gs)==1 else 'multi_split_candidate_groups']+=1
            # Multiple mentions in same graph group are still tentative, not proof.
            # Avoid using split-group links as evidence to boost any individual group.
            if len(gs)==1:
                for m in owners:self.direct[m].add((label,value))
        self.stats.update(mentions=len(self.mentions),ownership_occurrences=len(self.occurrences),candidate_groups=len(self.groups),no_owner_rows=self.stats['orphan_rows']-self.stats['multiple_mentions'])
        require(self.stats['no_owner_rows']>=0,'ORPHAN_COUNT')

    def features(self, names, manifest, base):
        # Single name only; no AND/OR inference for multi-person requests.
        attrs={(e['label'],e['token']) for e in manifest if e['label']!='person'}
        anchors={v for v in attrs if v[0] in ANCHORS}
        if len(names)!=1 or not anchors:return {},{},False
        name=names[0];matches={m for m,(d,g,n) in self.mentions.items() if n==name or suffix(n,name)}
        scores=defaultdict(int);support=defaultdict(int);exact_groups=set();hits=defaultdict(set)
        for m in matches:
            d,g,n=self.mentions[m];owned=self.direct[m];scores[d]=max(scores[d],len(attrs&owned))
            # Only exact-name, same-mention explicit anchor evidence can seed a group.
            if n==name:
                for v in anchors&owned:hits[v].add(g)
        # Do not resolve if any supplied anchor lacks a source or points to >1 group.
        if all(len(hits[v])==1 for v in anchors):
            exact_groups=set.union(*(hits[v] for v in anchors))
        if len(exact_groups)==1:
            g=next(iter(exact_groups))
            for m in matches:
                d,mg,n=self.mentions[m]
                if mg==g:support[d]=1
        return dict(scores),dict(support),len(exact_groups)==1

def reorder(rank, condition, direct, group=None, k=8):
    group=group or {};prefix=rank[:k];pos={d:i for i,d in enumerate(prefix)}
    return sorted(prefix,key=lambda d:(tuple(-x for x in condition(d)),-direct.get(d,0),-group.get(d,0),pos[d]))+rank[k:]

def consensus(r2,r4,condition,k=8):
    # Compare rank fusion with no group evidence; equal ranks have same score.
    require(set(r2[:k])==set(r4[:k]) and r2[k:]==r4[k:],'PREFIX_PARITY')
    a={d:i for i,d in enumerate(r2[:k],1)};b={d:i for i,d in enumerate(r4[:k],1)}
    return sorted(a,key=lambda d:(tuple(-x for x in condition(d)),-(1/(60+a[d])+1/(60+b[d])),a[d]))+r2[k:]

def self_test():
    mp={'n':('person','가상민'),'p':('phone_number','01000000000')}
    e=dict(doc_id='A',label='phone_number',start=7,end=18,value_token='p',owner_mention_candidates=['m1','m2'],status='PROVISIONAL',restore_authorized=False)
    rows=[('A','m1','g','n',{'ownership':[e]}),('A','m2','g','n',{'ownership':[e]}),('B','m3','h','n',{}),('C','m4','g','n',{}),('A',None,None,None,{})]
    E=Evidence(rows,mp,{'A','B','C'});assert E.stats['multiple_mentions']==1 and E.stats['multi_same_candidate_group']==1 and E.stats['no_owner_rows']==0
    d,g,u=E.features(['가상민'],[{'label':'phone_number','token':'p'}],['B','A','C']);assert d['A']==1 and u and g=={'A':1,'C':1}
    assert reorder(['B','C','A'],lambda _: (1,),d,g)==['A','C','B']
    assert reorder(['B','C','A'],lambda x:(int(x=='B'),),d,g)[0]=='B'
    assert E.features(['가상민'],[],['A'])==({},{},False)
    rows[1]=('A','m2','h','n',{'ownership':[e]});E=Evidence(rows,mp,{'A','B','C'});assert E.stats['multi_split_candidate_groups']==1 and not E.features(['가상민'],[{'label':'phone_number','token':'p'}],['A'])[2]
    assert consensus(['A','B','C'],['B','A','C'],lambda _: (1,))==['A','B','C']
    print('V7_EVIDENCE_SELF_TEST_PASS',flush=True)
