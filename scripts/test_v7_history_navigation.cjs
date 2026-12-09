// Dependency-free regression for the shared history/navigation functions.
// node scripts/test_v7_history_navigation.cjs
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict"),path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,"../web/v7_history.js"),"utf8");
let handler, navigations=[],focusOptions,focusCount=0,linkPresent=true;
const link={addEventListener:(type,fn)=>{assert.equal(type,"click");handler=fn}};
const ctx=vm.createContext({
  document:{getElementById:id=>id==="adminLink"&&linkPresent?link:null},
  window:{location:{assign:p=>navigations.push(p)}},
  q:{focus:o=>{focusCount++;focusOptions=o}}
});
vm.runInContext(source,ctx);
vm.runInContext("bindAdminNavigation({can_manage_users:false})",ctx);
assert.equal(handler,undefined);
linkPresent=false;vm.runInContext("bindAdminNavigation({can_manage_users:true})",ctx);
assert.equal(handler,undefined);linkPresent=true;
vm.runInContext("bindAdminNavigation({can_manage_users:true})",ctx);
for(const state of [false,true]){
  vm.runInContext("historyBusy="+state+";focusChatInput()",ctx);
  let prevented=false;
  handler({button:0,preventDefault(){prevented=true}});
  assert.equal(prevented,true);assert.equal(navigations.at(-1),"/admin");
}
assert.equal(focusCount,2);assert.equal(focusOptions.preventScroll,true);
let prevented=false;handler({button:0,metaKey:true,preventDefault(){prevented=true}});
assert.equal(prevented,false);assert.equal(navigations.length,2);
assert.match(source,/historyBusy=false;send\.disabled=false;historyControls\(false\);focusChatInput\(\)/);
assert.match(source,/\.history-on #log\{[^}]*isolation:isolate/);
console.log("V7_HISTORY_NAVIGATION_TEST_PASS");
