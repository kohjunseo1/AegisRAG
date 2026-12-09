/* Shared V7 history UI. Only opaque conversation IDs are stored in the tab. */
const HISTORY_KEY="aegis-v7-active-chat";
let historyPanel=null,historyItems=null,historyStatus=null,historyBusy=false;
const newConversationId=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,"0")).join("");
function rememberActive(){try{sessionStorage.setItem(HISTORY_KEY,conversationId)}catch{}}
// Focus must not scroll a clipped ancestor when a long history is restored.
function focusChatInput(){q.focus({preventScroll:true})}
function bindAdminNavigation(me){
  const link=document.getElementById("adminLink");
  if(!link||!me?.can_manage_users)return;
  // Independent of historyBusy, the selected conversation, and chat send state.
  // The /admin route still authenticates and authorizes every request.
  link.addEventListener("click",event=>{
    if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;
    event.preventDefault();
    window.location.assign("/admin");
  });
}
function historyElement(tag,text,cls){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e}
function historyNote(text){if(historyStatus)historyStatus.textContent=text}
async function historyApi(path,method="GET"){
  const r=await fetch(path,{method,cache:"no-store",headers:{"X-CSRF-Token":staffCsrf}});
  if(r.status===401){location.replace("/login");throw Error("로그인 세션이 만료되었습니다.")}
  const data=await r.json();
  if(!r.ok)throw Error(data.detail||"대화 기록을 불러오지 못했습니다.");
  return data;
}
function historyBlank(){
  log.replaceChildren();shown={};q.value="";
  row("bot","궁금한 업무 기록을 물어보세요. 이전 대화는 왼쪽 목록에서 다시 열 수 있습니다.");
}
function historyControls(disabled){
  if(!historyPanel)return;
  historyPanel.querySelectorAll("button").forEach(b=>b.disabled=disabled);
}
async function historyRefresh(){
  if(!historyPanel)return [];
  const data=await historyApi("/api/v7-history");
  historyItems.replaceChildren();
  for(const item of data.items||[]){
    const wrap=historyElement("div",undefined,"history-entry");
    const b=historyElement("button",item.title||"업무 대화","history-open");
    b.type="button";b.title=item.title||"업무 대화";b.setAttribute("aria-current",String(item.id===conversationId));
    b.onclick=()=>historyOpen(item.id);
    const del=historyElement("button","×","history-delete");del.type="button";del.setAttribute("aria-label","대화 삭제");
    del.onclick=async()=>{
      if(send.disabled||historyBusy||!confirm("이 대화 기록을 삭제할까요?"))return;
      historyBusy=true;historyControls(true);send.disabled=true;
      try{await historyApi("/api/v7-history/"+encodeURIComponent(item.id),"DELETE");
        if(conversationId===item.id){conversationId=newConversationId();rememberActive();historyBlank()}
        await historyRefresh();
      }catch(e){historyNote(e.message)}
      finally{historyBusy=false;send.disabled=false;historyControls(false)}
    };
    wrap.append(b,del);historyItems.append(wrap);
  }
  if(!historyItems.children.length)historyItems.append(historyElement("p","저장된 대화가 없습니다.","history-empty"));
  return data.items||[];
}
async function historyOpen(id,initial=false){
  if(!historyPanel||historyBusy||(!initial&&send.disabled))return;
  historyBusy=true;send.disabled=true;historyControls(true);historyNote("대화 기록 불러오는 중…");
  try{
    const data=await historyApi("/api/v7-history/"+encodeURIComponent(id));
    conversationId=id;rememberActive();log.replaceChildren();shown={};
    for(const t of data.turns){row("me",esc(t.query));row("bot",t.response.error?esc(t.response.error):answerHtml(t.response))}
    if(!data.turns.length)historyBlank();
    historyNote(data.context_available?"":"이전 답변은 볼 수 있지만 후속 질문의 문맥은 만료되었습니다.");
    await historyRefresh();
  }catch(e){
    conversationId=newConversationId();rememberActive();historyBlank();historyNote(e.message);
    try{await historyRefresh()}catch{}
  }finally{historyBusy=false;send.disabled=false;historyControls(false);focusChatInput()}
}
async function historyAfterTurn(){
  if(!historyPanel)return;
  try{await historyRefresh()}catch(e){historyNote(e.message)}
}
async function initHistory(me){
  if(!window.V7_HISTORY_ENABLED||!me)return;
  bindAdminNavigation(me);
  const app=document.querySelector(".app");
  historyPanel=historyElement("aside",undefined,"chat-history");
  historyPanel.setAttribute("aria-label","대화 기록");
  const head=historyElement("div",undefined,"history-head");
  head.append(historyElement("strong","대화 기록"));
  const add=historyElement("button","+ 새 대화","history-new");add.type="button";
  add.onclick=async()=>{
    if(send.disabled||historyBusy)return;
    conversationId=newConversationId();rememberActive();historyBlank();historyNote("");
    try{await historyRefresh()}catch(e){historyNote(e.message)}
    focusChatInput();
  };
  head.append(add);historyItems=historyElement("div",undefined,"history-items");
  historyStatus=historyElement("div","","history-status");historyStatus.setAttribute("role","status");
  historyPanel.append(head,historyItems,historyStatus,historyElement("p","현재 로그인 세션에서만 보관됩니다.","history-foot"));
  if(!document.getElementById("stage")){
    const main=historyElement("section",undefined,"history-main");
    while(app.firstChild)main.append(app.firstChild);
    app.append(main);
  }
  app.prepend(historyPanel);app.classList.add("history-on");
  const style=document.createElement("style");style.textContent=CSS;document.head.append(style);
  let previous="";try{previous=sessionStorage.getItem(HISTORY_KEY)||""}catch{}
  try{
    const items=await historyRefresh();
    if(items.some(x=>x.id===previous))await historyOpen(previous,true);
    else{rememberActive();if(previous)historyNote("이전 대화가 만료되었거나 권한이 변경되었습니다.")}
  }catch(e){historyNote(e.message)}
}
const CSS=".app.history-on{overflow:clip;isolation:isolate}.history-on>.chat,.history-on>.history-main{height:100%;min-height:0;min-width:0;overflow:clip;isolation:isolate}.history-on .top,.history-on .history-main>header{position:relative;z-index:20;flex:0 0 auto;flex-wrap:wrap;background:var(--bg)}.history-on #adminLink{position:relative;z-index:21;flex:none;pointer-events:auto}.history-on #log{position:relative;z-index:0;isolation:isolate;min-height:0;min-width:0;flex:1 1 0;overflow-y:auto}.history-on #log>.row{flex-shrink:0}.app.history-on{display:grid;grid-template-columns:220px minmax(240px,340px) minmax(0,1fr);grid-template-rows:minmax(0,1fr)}.app.history-on:has(.history-main){max-width:1200px;grid-template-columns:220px minmax(0,1fr);gap:16px}.history-main{min-width:0;min-height:0;display:flex;flex-direction:column}.chat-history{min-width:0;min-height:0;display:flex;flex-direction:column;background:var(--card);border-right:1px solid var(--line);padding:16px 10px;gap:10px;font-size:13px;color:var(--ink)}.history-head{display:flex;flex-direction:column;gap:8px;padding:0 4px}.chat-history button{font:inherit;color:var(--ink);cursor:pointer;border:1px solid var(--line);background:var(--card);border-radius:8px;padding:7px 9px}.chat-history button:disabled{opacity:.5;cursor:default}.history-new{font-weight:700!important;border-color:var(--accent)!important}.history-items{overflow:auto;min-height:0;flex:1}.history-entry{display:flex;gap:3px;margin:4px 0}.history-open{flex:1;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;text-align:left}.history-open[aria-current=\"true\"]{background:var(--chip);border-color:var(--accent)}.history-delete{border-color:transparent!important;padding:3px 7px!important}.history-status,.history-foot,.history-empty{font-size:12px;color:var(--ink2);margin:4px}.history-status:empty{display:none}@media(max-width:1050px){.app.history-on:not(:has(.history-main)){grid-template-columns:180px minmax(0,1fr);grid-template-rows:auto minmax(0,1fr)}.history-on>.chat-history{grid-row:1/-1}.history-on>.stage{grid-column:2;flex-direction:row;justify-content:flex-start;padding:8px 12px;gap:12px;border-right:0;border-bottom:1px solid var(--line)}.history-on>.stage h1,.history-on>.stage .ground{display:none}.history-on>.stage .lionWrap{width:80px;flex:none}.history-on>.stage .back{position:static;flex:none;order:-2}.history-on>.stage .speech{min-height:0;font-size:14px;box-shadow:none;padding:8px;max-width:none}.history-on>.stage .speech::after{display:none}.history-on>.chat{grid-column:2;min-width:0}}@media(max-width:600px){.app.history-on,.app.history-on:has(.history-main){grid-template-columns:minmax(0,1fr);grid-template-rows:auto auto minmax(0,1fr);gap:0}.app.history-on:has(.history-main){grid-template-rows:auto minmax(0,1fr)}.history-on>.chat-history{grid-row:auto;max-height:130px;padding:6px 8px;border-right:none;border-bottom:1px solid var(--line)}.history-head{flex-direction:row;justify-content:space-between;align-items:center}.history-items{display:flex;gap:5px;overflow-x:auto;min-height:36px}.history-entry{flex:none;max-width:180px;margin:0}.history-foot{display:none}.history-on>.stage,.history-on>.chat{grid-column:1}}";
