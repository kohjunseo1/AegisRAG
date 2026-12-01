"""Extract previously tested ranking primitives and frozen V7 runtime, no benchmark dependencies."""
import ast, subprocess
from pathlib import Path
ROOT=Path.cwd(); REF='6dd90395376f70bac187912be183c285661ed541'
assert ROOT.name=='privacy-rag-e2e'
def src(path):return subprocess.check_output(['git','show',REF+':'+path],text=True)
files=['starter/v7_frozen.py','starter/v7_onepass.py','starter/v7_validated.py','starter/v7_context_validated.py','starter/v7_model_store.py','starter/s2_numeric_recovery.py','starter/s2_query_controller.py','starter/s2_project_projection.py','models/v7_model_release.json']
for path in files:
    p=ROOT/path; t=src(path)
    if p.exists() and p.read_text()!=t:raise RuntimeError('existing file differs: '+path)
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(t)
source=src('tools/benchmark_s2_local_rerank.py')
want={'terms','Lexical','ranked','rrf','kiwi_terms','fusion','condition_ranks','equal_rank_rrf','cov','LocalCE','rerank_modes','RR_REPO','RR_REV','rr_self_test','marked_view'}
parts={}
for n in ast.parse(source).body:
    name=getattr(n,'name',None)
    if isinstance(n,ast.Assign) and len(n.targets)==1 and isinstance(n.targets[0],ast.Name):name=n.targets[0].id
    if name in want:parts[name]=ast.get_source_segment(source,n)
assert set(parts)==want
s=src('tools/benchmark_s2_identity_graph.py');suffix=next(ast.get_source_segment(s,n) for n in ast.parse(s).body if isinstance(n,ast.FunctionDef) and n.name=='suffix')
header='''# Extracted from pinned AegisRAG commit 6dd9039; no Gold/runtime benchmark imports.\nimport math,re,time,json\nfrom collections import Counter,defaultdict\nfrom pathlib import Path\nfrom .s2_pseudonymizer import canonicalize\ndef require(ok,reason):\n    if not ok: raise RuntimeError(reason)\ndef emit(tag,**v):print(tag,json.dumps(v,ensure_ascii=False),flush=True)\n'''
output=header+suffix+'\n\n'+'\n\n'.join(parts.values())+'\n';compile(output,'v7_ranking.py','exec')
(ROOT/'starter/v7_ranking.py').write_text(output)
print('V7_RETRIEVAL_MODULES_READY')
