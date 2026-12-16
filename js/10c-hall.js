// js/10c-hall.js — 议事大厅（v1.0.801 多模型合议 / 打分）前端层
// ─────────────────────────────────────────────────────────────────────────
// 一个模型可能分析错，两个也可能错——议事大厅让 ≥2 个模型对同一问题各出一份
// 「纯分析」回答（后端 tools=None，绝不跑 N 个 agent 工具循环抢桌面），再每个
// 模型当一次评审席给所有回答打分，加权聚合出每份回答的准确性（合理性）。
//
// 两种模式：
//   · 全程：composer 栏「🏛 全程」开关（按 工作台 / 助手对话 各一个）。打开后本 pane
//     的每次发送都走 /api/chat/hall（N 份回答并列 + 评分面板 + 最高分高亮）。
//   · 针对：任一 agent 回答操作栏「🏛 议事」钮 → /api/chat/hall/audit（N 模型各审
//     这一次回答 → 评分 + 问题清单，挂在该回答下方）。
//
// 跨模块：本文件与 10-chat / 09-chat-render 成循环 import（同 10b↔10-chat 先例），
// 只**在函数体内**引用对方符号，顶层不读对方 const——ESM 实例化语义下安全。
import { _normKey, setChatState, setStop, finalizeChat,
         __chipState, __metaState, updateModelChip } from "./10-chat.js";
import { renderRich, _msgRaw, stripFinishMark, activeControllers } from "./09-chat-render.js";
import { toast, escapeHtml } from "./01-core.js";
import { icon } from "./16-icons.js";

// ── 全程开关状态（按 工作台 / 助手对话 两份，localStorage 持久）────────────────
const __hallOn = { op:false, set:false };
try{
  ["op","set"].forEach(function(k){ __hallOn[k] = (localStorage.getItem("hall_on_"+k)==="1"); });
}catch(e){}
// 已选进大厅的模型列表（07-usage-models 加载 config 后经 hallSetModelIds 注入）。
let __hallIds = [];
// v1.0.833（用户需求）：议事大厅总闸（config.feature_flags.hall，默认关）。
// 关时：全程开关不注入、议事按钮不渲染、发送不改走大厅——所有任务都不触发合议。
// hallSetFlag 由 07-usage-models / 05-connectors-status 加载 config 后注入。
let __hallFlag = false;
// v1.0.833（用户需求 3）：单模型/未就绪提醒节流——旧逻辑每次点开关都 toast 一遍
// 「需至少 2 个模型」，开关还照样翻开，之后每条消息都走大厅被后端 400，形成
// 反复提醒。现在：①开关在模型 <2 时不再翻开（直接弹回）；②toast 同一提示
// 60s 内只弹一次（会话级节流，重开软件可再见）。
let __hallWarnAt = 0;
function _hallWarnOnce(msg){
  const now = Date.now();
  if(now - __hallWarnAt < 60000) return;
  __hallWarnAt = now;
  toast(msg, "warn", 5200);
}

function _routeKey(paneId){
  try{ return (_normKey(paneId)==="setChatPane") ? "set" : "op"; }catch(e){ return "op"; }
}
function hallShouldRoute(paneId){
  // v1.0.833：总闸关 = 任何 pane 都不改走大厅（用户没开议事大厅，任务绝不触发合议）。
  if(!__hallFlag) return false;
  try{ return !!__hallOn[_routeKey(paneId)]; }catch(e){ return false; }
}
function hallGetState(){ return { op:!!__hallOn.op, set:!!__hallOn.set, flag:__hallFlag }; }
function hallSetModelIds(ids){ __hallIds = Array.isArray(ids) ? ids.slice() : []; hallSyncButtons(); }
// v1.0.833：总闸状态注入（07-usage-models / 05-connectors-status 加载 config 后调用）。
// 开→开时补注入开关按钮（启动时总闸还没读到、hallInjectToggle 空转过一次的场景）。
function hallSetFlag(on){
  const was = __hallFlag;
  __hallFlag = on === true;
  if(__hallFlag && !was){ try{ hallInjectToggle(); }catch(e){} }
  else if(!__hallFlag){ hallSyncButtons(); }
}
function hallModelsCount(){ return __hallIds.length; }

function hallTogglePane(paneId){
  const k=_routeKey(paneId);
  // v1.0.833（用户需求 3）：模型 <2 时开关不翻开——旧逻辑先翻再提醒，开关开着
  // 但合议跑不起来，之后每条消息都撞 400，提醒反复出现。现在直接弹回并节流提示。
  if(!__hallOn[k] && hallModelsCount()<2){
    _hallWarnOnce("议事大厅需至少 2 个启用模型——请先在 设置 → 模型管理 给 ≥2 个模型点「议事」");
    hallSyncButtons();
    return false;
  }
  __hallOn[k]=!__hallOn[k];
  try{ localStorage.setItem("hall_on_"+k, __hallOn[k]?"1":"0"); }catch(e){}
  hallSyncButtons();
  return __hallOn[k];
}

// ── composer「🏛 全程」开关按钮（注入两个 composer 栏）────────────────────────
function hallInjectToggle(){
  // v1.0.833：总闸关 = 不注入「🏛 全程」开关（入口整个隐藏，同功能管理其他总闸口径）。
  if(!__hallFlag) return;
  [["composer_op","opPane"],["composer_set","setChatPane"]].forEach(function(pair){
    const host=document.getElementById(pair[0]); if(!host) return;
    const bar=host.querySelector(".composer-bar"); if(!bar||bar.querySelector(".hall-toggle")) return;
    const b=document.createElement("button");
    b.type="button"; b.className="ghost hall-toggle"; b.dataset.pane=pair[1];
    b.title="议事大厅 · 全程（本工作台：≥2 模型合议回答 + 互评打分；纯分析不碰桌面）";
    b.innerHTML=(typeof icon==="function"?icon("users"):"🏛")+" 全程";
    b.onclick=function(){ hallTogglePane(pair[1]); };
    const send=bar.querySelector(".composer-send");
    if(send) bar.insertBefore(b, send); else bar.appendChild(b);
  });
  hallSyncButtons();
}
function hallSyncButtons(){
  document.querySelectorAll(".hall-toggle").forEach(function(b){
    const k=(b.dataset.pane==="setChatPane")?"set":"op";
    b.classList.toggle("on", !!__hallOn[k]);
    const n=hallModelsCount();
    if(n===0){ b.disabled=true; b.title="议事大厅未选模型——设置 → 模型管理 给 ≥2 个模型点「议事」"; }
    else { b.disabled=false; }
  });
}

// ── 全程模式：把一次发送改走 /api/chat/hall（由 streamChat 委托进来）──────────
async function hallRunStream(paneId, agentEl, ctrl, body, text){
  paneId=_normKey(paneId);
  const root=agentEl.querySelector(".mc");
  const wrap=document.createElement("div"); wrap.className="hall-wrap";
  const colsBox=document.createElement("div"); colsBox.className="hall-cols";
  const scoreBox=document.createElement("div"); scoreBox.className="hall-score"; scoreBox.style.display="none";
  wrap.appendChild(colsBox); wrap.appendChild(scoreBox);
  if(root) root.innerHTML="";
  root && root.appendChild(wrap);
  agentEl.classList.add("typing");
  const byModel={}, modelList=[];
  setChatState(paneId,"🏛 议事大厅合议中（≥2 模型并行纯分析）…","on");
  const cs=__chipState[paneId]; if(cs) cs.phase="think";
  try{
    const resp=await fetch("/api/chat/hall",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({pane_id:paneId, conv_id:body.conv_id||"", user_text:text}),
      signal:ctrl.signal});
    if(!resp.ok){
      let msg="HTTP "+resp.status;
      try{ const j=await resp.json(); if(j&&j.error) msg=j.error; }catch(e){}
      return _hallFinish(agentEl,paneId,"❌ "+msg,true);
    }
    await _hallConsume(resp.body.getReader(), {
      paneId, agentEl, colsBox, scoreBox, byModel, modelList,
    });
  }catch(e){
    if(e&&e.name==="AbortError") return _hallFinish(agentEl,paneId,"⏹ 已停止（保留已完成部分）",false);
    return _hallFinish(agentEl,paneId,"❌ 请求失败："+(e&&e.message?e.message:e),true);
  }
  _hallFinish(agentEl,paneId,"",false);
}
function _hallFinish(agentEl,paneId,tail,failed){
  agentEl.classList.remove("typing"); agentEl.classList.remove("streaming");
  if(tail){ const mc=agentEl.querySelector(".mc");
    if(mc){ const d=document.createElement("div"); d.textContent=tail;
      d.style.color=failed?"var(--err-fg)":"var(--muted)"; d.style.fontSize="var(--fs-xs)"; mc.appendChild(d); } }
  setChatState(paneId, failed?"❌ 议事大厅出错":"🏛 议事大厅完成","off");
  const cs=__chipState[paneId]; if(cs) cs.phase=failed?"err":"done";
  updateModelChip(paneId, __metaState[paneId]);
  setStop(paneId,false);
  try{ delete activeControllers[paneId]; }catch(e){}
  finalizeChat(paneId);
}
// 大厅 SSE 消费者（独立于 agent 的 consumeStream——事件词汇不同：hall_*）
async function _hallConsume(reader, h){
  const dec=new TextDecoder(); let buf="";
  const addCol=function(m){ const col=_hallAddCol(h.colsBox, h.byModel, m); h.modelList.push({model:m.model,name:m.name}); return col; };
  while(true){
    const {value,done}=await reader.read();
    if(done) break;
    buf+=dec.decode(value,{stream:true});
    let idx;
    while((idx=buf.indexOf("\n\n"))>=0){
      const frame=buf.slice(0,idx); buf=buf.slice(idx+2);
      const line=frame.trim();
      if(!line.startsWith("data:")) continue;
      let j; try{ j=JSON.parse(line.slice(5).trim()); }catch(e){ continue; }
      const t=j.type;
      if(t==="hall_start"){ /* 列在 answer_start 时才建（顺序稳定） */ }
      else if(t==="hall_answer_start"){ addCol({model:j.model,name:j.name}); }
      else if(t==="hall_answer_done"){ _hallFillCol(h.byModel[j.model], j.text||""); }
      else if(t==="hall_answer_error"){ _hallErrCol(h.byModel[j.model], j.error||"生成失败"); }
      else if(t==="hall_score"){ _hallScoreRow(h.scoreBox, j, h.modelList); }
      else if(t==="hall_aggregate"){ _hallAggregate(h.scoreBox, j.aggregate||{}, j.best, j.answers||[], h.byModel, h.modelList); }
      else if(t==="error"){ _hallErrText(h.agentEl, j.text||"议事大厅出错"); }
      // hall_done / hall_review_error 忽略（收尾由 _hallFinish；剔除席不显示）
    }
  }
}
function _hallErrText(agentEl, text){
  const mc=agentEl.querySelector(".mc"); if(!mc) return;
  const d=document.createElement("div"); d.textContent=text;
  d.style.color="var(--err-fg)"; d.style.fontSize="var(--fs-xs)"; mc.appendChild(d);
}
function _hallAddCol(colsBox, byModel, m){
  const col=document.createElement("div"); col.className="hall-col hall-col-streaming";
  const head=document.createElement("div"); head.className="hall-col-head";
  const name=document.createElement("span"); name.className="hall-name"; name.textContent=m.name||m.model;
  const spin=document.createElement("span"); spin.className="hall-spin";
  const best=document.createElement("span"); best.className="hall-best-tag"; best.style.display="none"; best.textContent="★ 最高分";
  head.appendChild(name); head.appendChild(spin); head.appendChild(best);
  const body=document.createElement("div"); body.className="hall-col-body";
  col.appendChild(head); col.appendChild(body);
  colsBox.appendChild(col);
  byModel[m.model]=col;
  return col;
}
function _hallFillCol(col, text){
  if(!col) return;
  col.classList.remove("hall-col-streaming");
  const spin=col.querySelector(".hall-spin"); if(spin) spin.remove();
  const body=col.querySelector(".hall-col-body"); if(!body) return;
  if(!text){ body.classList.add("hall-err"); body.textContent="（无有效回答）"; return; }
  body.innerHTML=renderRich(stripFinishMark(text));
}
function _hallErrCol(col, err){
  if(!col) return;
  col.classList.remove("hall-col-streaming");
  const spin=col.querySelector(".hall-spin"); if(spin) spin.remove();
  const body=col.querySelector(".hall-col-body");
  if(body){ body.classList.add("hall-err"); body.textContent="⚠️ "+(err||"生成失败"); }
}
const _BAND_TXT={high:"高可信",ok:"基本可信",low:"建议重问",no_score:"无有效分"};
const _BAND_CLS={high:"hall-band-high",ok:"hall-band-ok",low:"hall-band-low",no_score:"hall-band-no"};
function _hallScoreRow(scoreBox, ev, modelList){
  scoreBox.style.display="block";
  const title=scoreBox.querySelector(".hall-score-title");
  if(!title){ const t=document.createElement("div"); t.className="hall-score-title";
    t.textContent="🏛 合议评分（各模型互评 · 自评按 0.5 权重 · 解析失败的评审席剔除不计）"; scoreBox.appendChild(t); }
  const nm=(modelList.find(function(x){return x.model===ev.model;})||{}).name||ev.model;
  const line=document.createElement("div"); line.className="hall-review-line";
  line.textContent="🔎 "+nm+" 评审完成";
  scoreBox.appendChild(line);
}
function _hallAggregate(scoreBox, agg, best, answers, byModel, modelList){
  scoreBox.style.display="block";
  // 清掉逐行的「评审完成」轻提示，换成正式评分面板
  scoreBox.querySelectorAll(".hall-review-line").forEach(function(n){ n.remove(); });
  const order=(answers&&answers.length)? answers
    : (modelList||[]).map(function(m){return {model:m.model,name:m.name,ok:true};});
  order.forEach(function(a,idx){
    const i=idx+1; const cell=(agg||{})[i]||{};
    const final=cell.final; const band=cell.band||"no_score";
    const row=document.createElement("div"); row.className="hall-score-row"+(i===best?" best":"");
    const nm=a.name||a.model;
    const num=(final==null)?"—":Number(final).toFixed(1);
    const name=document.createElement("span"); name.className="hs-name"; name.textContent=(i===best?"★ ":"")+nm;
    const score=document.createElement("span"); score.className="hs-score";
    score.innerHTML='<span class="hall-score-num">'+num+'</span> / 10 · '+( _BAND_TXT[band]||band );
    const bandEl=document.createElement("span"); bandEl.className=(_BAND_CLS[band]||"hall-band-no");
    bandEl.textContent=" ";
    const issues=document.createElement("span"); issues.className="hs-issues";
    const votes=(cell.votes||[]);
    issues.textContent=(votes.length? ("共 "+votes.length+" 席投票") : "无有效投票");
    row.appendChild(name); row.appendChild(score); row.appendChild(issues);
    scoreBox.appendChild(row);
    if(byModel[a.model]) byModel[a.model].classList.toggle("best", i===best);
  });
}

// ── 针对模式：对某条回答做 N 模型审计（操作栏「🏛 议事」）────────────────────
async function hallAuditMsg(el, paneId){
  // v1.0.833：总闸关 = 针对审计也不发起（按钮本就不渲染，这里兜底防硬调）。
  if(!__hallFlag){ _hallWarnOnce("议事大厅未开启——请到「设置 → 功能管理」勾选「议事大厅」"); return; }
  const mc=el.querySelector(".mc"); if(!mc) return;
  if(mc.querySelector(".hall-audit")){ toast("这条已在议事","warn"); return; }
  const raw=_msgRaw(el)||"";
  if(!raw.trim()){ toast("这条回答没有可审的内容","warn"); return; }
  const question=_hallPrevUserQ(el);
  const box=document.createElement("div"); box.className="hall-audit";
  box.innerHTML='<div class="hall-review-line">🏛 议事大厅针对审计中（≥2 模型各审一次）… <span class="hall-spin"></span></div>';
  mc.appendChild(box);
  try{
    const resp=await fetch("/api/chat/hall/audit",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({pane_id:_normKey(paneId), question:question, answer_text:raw.slice(0,6000)})});
    if(!resp.ok){ box.innerHTML='<span style="color:var(--err-fg)">⚠️ HTTP '+resp.status+'</span>'; return; }
    const notes=[]; let agg=null;
    const dec=new TextDecoder(); let buf="";
    const reader=resp.body.getReader();
    while(true){
      const {value,done}=await reader.read(); if(done) break;
      buf+=dec.decode(value,{stream:true}); let idx;
      while((idx=buf.indexOf("\n\n"))>=0){
        const frame=buf.slice(0,idx); buf=buf.slice(idx+2);
        const line=frame.trim(); if(!line.startsWith("data:")) continue;
        let j; try{ j=JSON.parse(line.slice(5).trim()); }catch(e){ continue; }
        if(j.type==="audit_score"){ notes.push({model:j.model, score:j.score, issues:j.issues||[], verdict:j.verdict||""}); }
        else if(j.type==="audit_review_error"){ notes.push({model:j.model, error:j.error||"评审失败（已剔除）"}); }
        else if(j.type==="audit_aggregate"){ agg=j.aggregate; }
        else if(j.type==="error"){ notes.push({model:"?", error:j.text||"出错"}); }
      }
    }
    _hallRenderAudit(box, notes, agg);
  }catch(e){
    box.innerHTML='<span style="color:var(--err-fg)">⚠️ 审计失败：'+escapeHtml(e&&e.message?e.message:e)+'</span>';
  }
}
function _hallPrevUserQ(agentEl){
  let prev=agentEl.previousElementSibling;
  while(prev){
    if(prev.classList.contains("user")){
      const mc=prev.querySelector(".mc"); return (mc?mc.textContent:"").slice(0,1500);
    }
    prev=prev.previousElementSibling;
  }
  return "";
}
function _hallRenderAudit(box, notes, agg){
  const cell=(agg||{})[1]||{};
  const final=cell.final; const band=cell.band||"no_score";
  const num=(final==null)?"—":Number(final).toFixed(1);
  let html='<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">'+
    '<span style="font-weight:700">🏛 针对审计 · 综合 <span class="hall-score-num">'+num+'</span>/10</span>'+
    '<span class="'+(_BAND_CLS[band]||"hall-band-no")+'" style="font-weight:600">'+(_BAND_TXT[band]||band)+'</span></div>';
  notes.forEach(function(n){
    if(n.error){ html+='<div class="hall-review-line">⚠️ '+escapeHtml(n.model)+'：'+escapeHtml(n.error)+'</div>'; return; }
    const iss=(n.issues&&n.issues.length)
      ?("<span style='color:var(--muted)'> · 问题："+escapeHtml(n.issues.slice(0,3).join("；").slice(0,160))+"</span>"):"";
    html+='<div class="hall-review-line">🔎 <b>'+escapeHtml(n.model)+'</b> 给 '+(n.score==null?"—":Number(n.score).toFixed(1))+' 分'+iss+
      (n.verdict?(' <span style="color:var(--muted2)">（'+escapeHtml(String(n.verdict).slice(0,80))+'）</span>'):"")+'</div>';
  });
  box.innerHTML=html;
}

// ── 会话重放：把落库的 hall blocks 重新画成大厅版式 ─────────────────────────
// blocks（后端 _hall_run_to_sse 累积）：
//   hall_answer{name,text} / hall_ans_err{name,text} / hall_agg{text:JSON} / hall_best{n}
function hallReplayBlocks(blocks, hostEl){
  if(!Array.isArray(blocks)||!blocks.length) return false;
  const hasHall=blocks.some(function(b){ return b && String(b.k||"").indexOf("hall_")===0; });
  if(!hasHall) return false;
  const wrap=document.createElement("div"); wrap.className="hall-wrap";
  const colsBox=document.createElement("div"); colsBox.className="hall-cols";
  const scoreBox=document.createElement("div"); scoreBox.className="hall-score"; scoreBox.style.display="none";
  wrap.appendChild(colsBox); wrap.appendChild(scoreBox);
  if(hostEl){ hostEl.innerHTML=""; hostEl.appendChild(wrap); }
  const byModel={}, answers=[];
  let agg=null, best=null;
  blocks.forEach(function(b){
    const k=b.k;
    if(k==="hall_answer"||k==="hall_ans_err"){
      const col=_hallAddCol(colsBox, byModel, {model:"r"+answers.length, name:b.name});
      if(k==="hall_answer") _hallFillCol(col, b.text||"");
      else _hallErrCol(col, b.text||"");
      answers.push({model:"r"+(answers.length-1), name:b.name, ok:(k==="hall_answer")});
    } else if(k==="hall_agg"){
      try{ agg=JSON.parse(b.text||"{}"); }catch(e){ agg=null; }
    } else if(k==="hall_best"){
      best=Number(b.n)||null;
    }
  });
  if(agg) _hallAggregate(scoreBox, agg, best, answers, byModel, answers.map(function(a){return {model:a.model,name:a.name};}));
  return true;
}

// 自初始化：composer 已由 17-composer（先于本模块求值）渲染 → 注入「🏛 全程」开关。
(function initHall(){
  try{
    if(document.readyState==="loading") document.addEventListener("DOMContentLoaded", hallInjectToggle, {once:true});
    else hallInjectToggle();
  }catch(e){ console.error("[hall] 注入全程开关失败", e); }
})();
/* ===== v1.0.756 ESM BRIDGE BEGIN (auto-generated; do not hand-edit) ===== */
/* classic <script> 时代顶层声明自动成为全局绑定，index.html 的 211 处内联
 * on*= 处理器与跨文件调用都依赖这一语义。迁移到 <script type="module"> 后
 * 符号收进模块作用域，故显式 export 并用 getter/setter 镜像回 window：
 * 读走 getter、写走 setter，共享可变全局的状态与 classic 完全等价。
 * 清单由 tools/esm_bridge.py 生成并由 node --check 校验，勿手改。 */
export {
  _BAND_CLS, _BAND_TXT, __hallFlag, __hallIds, __hallOn, __hallWarnAt,
  _hallAddCol, _hallAggregate, _hallConsume, _hallErrCol, _hallErrText, _hallFillCol,
  _hallFinish, _hallPrevUserQ, _hallRenderAudit, _hallScoreRow, _hallWarnOnce, _routeKey,
  hallAuditMsg, hallGetState, hallInjectToggle, hallModelsCount, hallReplayBlocks, hallRunStream,
  hallSetFlag, hallSetModelIds, hallShouldRoute, hallSyncButtons, hallTogglePane
};
Object.defineProperties(window, {
  _BAND_CLS: { configurable: true, enumerable: true, get(){ return _BAND_CLS; }, set(v){ _BAND_CLS = v; } },
  _BAND_TXT: { configurable: true, enumerable: true, get(){ return _BAND_TXT; }, set(v){ _BAND_TXT = v; } },
  __hallFlag: { configurable: true, enumerable: true, get(){ return __hallFlag; }, set(v){ __hallFlag = v; } },
  __hallIds: { configurable: true, enumerable: true, get(){ return __hallIds; }, set(v){ __hallIds = v; } },
  __hallOn: { configurable: true, enumerable: true, get(){ return __hallOn; }, set(v){ __hallOn = v; } },
  __hallWarnAt: { configurable: true, enumerable: true, get(){ return __hallWarnAt; }, set(v){ __hallWarnAt = v; } },
  _hallAddCol: { configurable: true, enumerable: true, get(){ return _hallAddCol; }, set(v){ _hallAddCol = v; } },
  _hallAggregate: { configurable: true, enumerable: true, get(){ return _hallAggregate; }, set(v){ _hallAggregate = v; } },
  _hallConsume: { configurable: true, enumerable: true, get(){ return _hallConsume; }, set(v){ _hallConsume = v; } },
  _hallErrCol: { configurable: true, enumerable: true, get(){ return _hallErrCol; }, set(v){ _hallErrCol = v; } },
  _hallErrText: { configurable: true, enumerable: true, get(){ return _hallErrText; }, set(v){ _hallErrText = v; } },
  _hallFillCol: { configurable: true, enumerable: true, get(){ return _hallFillCol; }, set(v){ _hallFillCol = v; } },
  _hallFinish: { configurable: true, enumerable: true, get(){ return _hallFinish; }, set(v){ _hallFinish = v; } },
  _hallPrevUserQ: { configurable: true, enumerable: true, get(){ return _hallPrevUserQ; }, set(v){ _hallPrevUserQ = v; } },
  _hallRenderAudit: { configurable: true, enumerable: true, get(){ return _hallRenderAudit; }, set(v){ _hallRenderAudit = v; } },
  _hallScoreRow: { configurable: true, enumerable: true, get(){ return _hallScoreRow; }, set(v){ _hallScoreRow = v; } },
  _hallWarnOnce: { configurable: true, enumerable: true, get(){ return _hallWarnOnce; }, set(v){ _hallWarnOnce = v; } },
  _routeKey: { configurable: true, enumerable: true, get(){ return _routeKey; }, set(v){ _routeKey = v; } },
  hallAuditMsg: { configurable: true, enumerable: true, get(){ return hallAuditMsg; }, set(v){ hallAuditMsg = v; } },
  hallGetState: { configurable: true, enumerable: true, get(){ return hallGetState; }, set(v){ hallGetState = v; } },
  hallInjectToggle: { configurable: true, enumerable: true, get(){ return hallInjectToggle; }, set(v){ hallInjectToggle = v; } },
  hallModelsCount: { configurable: true, enumerable: true, get(){ return hallModelsCount; }, set(v){ hallModelsCount = v; } },
  hallReplayBlocks: { configurable: true, enumerable: true, get(){ return hallReplayBlocks; }, set(v){ hallReplayBlocks = v; } },
  hallRunStream: { configurable: true, enumerable: true, get(){ return hallRunStream; }, set(v){ hallRunStream = v; } },
  hallSetFlag: { configurable: true, enumerable: true, get(){ return hallSetFlag; }, set(v){ hallSetFlag = v; } },
  hallSetModelIds: { configurable: true, enumerable: true, get(){ return hallSetModelIds; }, set(v){ hallSetModelIds = v; } },
  hallShouldRoute: { configurable: true, enumerable: true, get(){ return hallShouldRoute; }, set(v){ hallShouldRoute = v; } },
  hallSyncButtons: { configurable: true, enumerable: true, get(){ return hallSyncButtons; }, set(v){ hallSyncButtons = v; } },
  hallTogglePane: { configurable: true, enumerable: true, get(){ return hallTogglePane; }, set(v){ hallTogglePane = v; } },
});
/* ===== v1.0.756 ESM BRIDGE END ===== */
