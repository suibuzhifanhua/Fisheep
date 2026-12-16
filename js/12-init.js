// init
try{ if(localStorage.getItem("liveFold")==="1"){ const _lc=$("liveCard"); if(_lc){ _lc.classList.add("collapsed"); const _wg=_lc.closest(".work-grid"); if(_wg) _wg.classList.add("folded"); const _bf=$("liveFoldBtn"); if(_bf){ _bf.title="展开窗口栏"; setFold(_bf,false); } } } }catch(e){}   // v1.0.635：恢复折叠态时同步箭头（否则 ▾ 还指着"展开"）
refreshStatus(); refreshWindows(); loadWecomOpt(); loadQuickLinks();   // v1.0.633：分组折叠函数随「收进更多」删除（loadQuickLinks 内部已渲染两组）
// v1.0.833（用户需求 4）：首次使用教程（快捷键 + 组件状态）优先弹——组件状态
// 已并入教程弹窗（showOnboarding 的「组件状态」区），不再被组件提醒顶掉。
// 旧时序：checkCompFirstRun 先弹组件提醒 → 教程 1.2s 后看到提醒在屏就 return
// → 首次使用只剩组件弹窗、快捷键教程从此不弹（用户实测抱怨）。
// 新时序：教程先弹（内含组件状态）；checkCompFirstRun 检测到教程未看过/在屏
// 时自己让位（js/11 内），教程看过的老用户仍能收到独立的组件首跑提醒。
setTimeout(function(){
  try{
    if(typeof showOnboarding === "function") showOnboarding();
  }catch(e){}
  try{ checkCompFirstRun(); }catch(e){}   // v1.0.704：组件首跑提醒（教程在屏时自动让位）
}, 1200);
try{ loadDashboard(); }catch(e){ console.warn('[dash] 看板加载失败(不影响主界面)', e); }   // v1.0.523-2：首次加载（防御：失败不中断初始化链）
initSidebarLayout();   // v1.0.499：侧栏折叠态/宽度恢复 + 拖拽条挂载
initSbDarkBtn();     // v1.0.505：侧栏深色切换按钮图标恢复
toggleFollow(); // 初始化「实时跟随」状态文本（默认开启）
checkCloseAsk(); // v1.0.581 启动关闭确认层常驻轮询；v1.0.741（界面审查 ⑤）频率 500ms→1000ms（点 X 后 ~1s 内弹层）
try{ if(localStorage.getItem("opTargetMin")==="1"){ const _ot=$("opTargetHint"); if(_ot){ _ot.dataset.min="1"; _ot.classList.add("min"); } } }catch(e){}   // v1.0.562：状态条收起态恢复
restoreHistory("opPane"); restoreHistory("setChatPane");
// v1.0.615：两个对话面版开屏就把滚动监听 + 「↓ 回到最新」挂上。
// 此前只有走 _paneEl 的路径（发消息/收流）才绑定，纯恢复历史的 #setChatPane
// 一辈子没有按钮（实测 C7：面板里 40 条消息、上翻后 querySelector 拿不到按钮）。
try{ __bindStick("setChatPane"); }catch(e){}
restoreOpMode();   // v1.0.485：恢复上次的工作模式（直接干/先出方案/只问答）
fillModelSels();   // v1.0.486：每任务独立模型选择器
loadPermDefault(); // v1.0.590：拉全局权限级别默认档并渲染两个 composer 的权限下拉
renderThinkDD();   // v1.0.601：恢复各任务记忆的思考档位标签（值本身在 localStorage 里）
// 实时跟随心跳的说明跟着 FOLLOW_MS 走：改了常量，标题与状态文字一起变，不会自相矛盾
(function(){ const lb=document.querySelector(".follow-toggle");
  if(lb) lb.title = "开启后每 " + (FOLLOW_MS/1000) + " 秒自动刷新选中窗口的截图/正文/可操作元素；"
                  + "关闭则仅在选中窗口、点「刷新」或 agent 操作完成后刷新"; })();
loadConvList();    // v1.0.489：任务栏数据源
// v1.0.660（审查修复 P1）：会话列表与全局状态两个轮询改为**按页面可见性调频**。
// 原实现是无条件 setInterval：窗口隐藏/最小化到托盘后仍每 10s / 8s 打一次后端，
// 而 js/06-windows.js 的 checkCloseAsk 早已有"隐藏时降频"（1000ms→3000ms，v1.0.741 前台 500→1000）——
// 同一份"别在看不见时打扰后端"的意图，两处口径不一致。
// 现在：document.hidden（整窗不可见）时拉到 60s 一轮，可见时恢复原频率。
// 注意 checkCloseAsk 的降频逻辑原样保留、未做任何改动。
const __POLL_FAST = { conv: 10000, status: 8000 };
const __POLL_SLOW = { conv: 60000, status: 60000 };
let __pollConvTimer = null, __pollStatusTimer = null;
function __pollDelay(kind){
  return (document.hidden ? __POLL_SLOW : __POLL_FAST)[kind];
}
// 注意：隐藏时**不请求但仍续链**——若隐藏就直接 return 不排下一轮，轮询链会彻底断掉，
// 只有靠 visibilitychange 救回来（漏一次事件就永久停摆）。续链但降频，两头都不误伤。
function __scheduleConvPoll(){
  if(__pollConvTimer) clearTimeout(__pollConvTimer);
  __pollConvTimer = setTimeout(function(){
    __pollConvTimer = null;
    if(!document.hidden){
      try{ loadConvList(true); }catch(e){}   // v1.0.493：任务栏标题/时间自动跟进（静默，失败不弹）
    }
    __scheduleConvPoll();
  }, __pollDelay("conv"));
}
function __scheduleStatusPoll(){
  if(__pollStatusTimer) clearTimeout(__pollStatusTimer);
  __pollStatusTimer = setTimeout(function(){
    __pollStatusTimer = null;
    if(!document.hidden){ try{ refreshStatus(); }catch(e){} try{ pollCompDemands(); }catch(e){} }   // v1.0.704：任务缺组件需求事件搭本链取
    __scheduleStatusPoll();
  }, __pollDelay("status"));
}
__scheduleConvPoll();
__scheduleStatusPoll();
// 可见性变化时立即重排：隐藏 → 切到长周期；恢复可见 → 立刻刷新一次并回到原频率
document.addEventListener("visibilitychange", function(){
  __scheduleConvPoll();
  __scheduleStatusPoll();
  if(!document.hidden){ try{ refreshStatus(); }catch(e){} try{ loadConvList(true); }catch(e){} }
});
// v1.0.615：「↓ 回到最新」按钮挂在宿主 opPane 上（宿主才是滚动容器，sticky 才生效），
// 它属于界面外壳、不是对话内容——判"对话是否为空"必须只数内容节点，
// 否则按钮一出现，这两处 clearChat 就永远不触发（空态占位不再渲染）。
const __chatKids = (el) => el ? [...el.children].filter(x => !x.classList.contains("jump-latest")) : [];
if(!__chatKids($("opPane")).length) clearChat("opPane");
if(!__chatKids($("setChatPane")).length) clearChat("setChatPane");
// v1.0.660（审查修复 P1）：原来的 `setInterval(refreshStatus, 8000)` 已由上方
// __scheduleStatusPoll() 取代（可见性感知调频），此处删除避免双重轮询。
// 窗口列表 + 选中窗口内容（正文/元素/截图）每 3 秒自动刷新
// v1.0.602（用户要求 5s→3s）：心跳变密后一轮没跑完就撞上下一轮的概率上升，
// refreshSelection 里加了 __selBusy 重入守卫 + updateScreenshot 的"最新帧才落屏"，
// 否则 3 秒心跳会堆叠 CDP 请求、旧截图反过来覆盖新截图。
// v1.0.471（UI#4）：视图感知暂停——工作台不是当前视图时窗口列表/内容区刷新对用户不可见，
// 仍照常打 CDP（含数百 KB 截图）纯浪费；status 常显在侧栏保持全局刷新。
setInterval(()=>{
  // v1.0.510 优化（P2-11）：窗口最小化/系统锁屏（document.hidden）时跳过工作台轮询——
  // 用户看不到画面时每 3s 打一次 CDP 截图（数百 KB base64 + WS 往返）纯浪费；
  // 视图切走已有 workActive 守卫（v1.0.471），这里补上"整窗不可见"这一层。
  if(document.hidden) return;
  const vw = $("view-work");
  const workActive = vw && vw.classList.contains("active");
  if(workActive) refreshWindows();
  // 内容区（截图/正文/元素）仅在「实时跟随」开启时自动刷新；关闭时由选中窗口、手动刷新、agent 完成后回看触发
  if(workActive && __followOn && __opPick!=null){
    // agent 运行中也不再跳过刷新：截图/正文/元素均为独立 CDP 只读连接，不会干扰 agent 的点击输入，
    // 避免 agent 长时间运行（如答题空转）时预览画面被永久冻结、看起来「坏了不更新」。
    // v1.0.592 删掉此处的「清理 activeControllers["opPane"] 残留」防御：本刷新路径根本不读该表，
    // 而且 streamChat 存的键是 _normKey 后的 scratch/conv_<id>/setChatPane（opPane 只是 hist 兼容名），
    // 那句恒 undefined、从未生效。也不能改成遍历全表按 _t 清——_t 只在创建时置一次、流中不续期，
    // 会把跑满 3 分钟的活任务控制器误删（连带放开「正在生成中」重复发起与停止按钮失效）。
    refreshSelection();
  }
}, FOLLOW_MS);
// 白屏自愈：WebView2 偶发首次加载竞态导致 127.0.0.1 没起来，窗口就卡白屏；
// 这里 2.5s 后若关键状态区还全是空，强制 reload 一次（sessionStorage 限一次防循环）
setTimeout(()=>{
  // v1.0.526 修复（QA）：connBadge 已随侧栏三点化删除（恒空）——白屏自愈
  // 的空态判定退化为只看 winList；现显式只用 winList，语义恢复。
  const wl=$("winList");
  const empty = (!wl || !wl.textContent.trim());
  if(empty){
    if(!sessionStorage.__wblank){ sessionStorage.__wblank="1"; location.reload(); }
  } else { sessionStorage.removeItem("__wblank"); }
}, 2500);

// v1.0.616（审查 P2）：JS 拼出来的可点行（侧栏快捷入口 / 窗口行 / 任务行）此前是裸
// div + onclick，键盘完全够不到；补了 tabindex 之后还差最后一步——Enter/Space 不会
// 自动触发 click。统一在这里转接，原生控件（input/button/a[href]）不碰。
document.addEventListener("keydown", function(e){
  if(e.key !== "Enter" && e.key !== " " && e.key !== "Spacebar") return;
  const t = e.target;
  if(!(t instanceof Element)) return;
  if(t.matches("input,textarea,select,button,a[href]")) return;
  if(t.getAttribute("tabindex") !== "0") return;
  e.preventDefault();                       // Space 默认是翻页滚动
  t.click();
});

// v1.0.471（UI#11）：全局快捷键——Esc 关闭弹层；Ctrl+1..9 按侧栏顺序切视图。
// 输入框/文本域内 Esc 也放行关弹层（弹层输入框 Esc 关闭是通用预期），但
// Ctrl+数字 在输入框内不拦截（避免干扰输入）。
document.addEventListener("keydown", function(e){
  if(e.key==="Escape"){
    // v1.0.602：实时预览大图优先关（它是最上层视图，Esc 关它符合预期）
    if(typeof shotViewerOpen === "function" && shotViewerOpen()){ closeShotViewer(); e.preventDefault(); return; }
    const open=document.querySelectorAll(".overlay.show");
    if(open.length){ open.forEach(o=>o.classList.remove("show")); e.preventDefault(); return; }
    // v1.0.614：JS 拼出来的弹窗（.modal-veil）原先不在 Esc 覆盖范围内。
    // 只接管"本来就允许点背景关闭"的那些（遮罩自身挂了 onclick 的），并用它自己的关闭路径触发
    // —— 审批弹窗没有背景关闭，绝不能被 Esc 顺手当成"拒绝"。
    const veils=[].slice.call(document.querySelectorAll(".modal-veil"))
      .filter(v=>v.offsetParent!==null && typeof v.onclick==="function");
    if(veils.length){
      const v=veils[veils.length-1];
      try{ v.onclick({target:v}); e.preventDefault(); }catch(err){}
    }
    return;
  }
  // v1.0.471（UI#16）：nav-item 聚焦时 Enter/Space 触发（div 无原生键盘行为）
  if((e.key==="Enter"||e.key===" ") && document.activeElement &&
     document.activeElement.classList && document.activeElement.classList.contains("nav-item")){
    e.preventDefault();
    const dv=document.activeElement.dataset.view;
    if(dv) openView(dv);
    return;
  }
  if(e.ctrlKey && !e.altKey && !e.shiftKey && e.key>="1" && e.key<="9"){
    const tag=(document.activeElement && document.activeElement.tagName)||"";
    if(tag==="INPUT"||tag==="TEXTAREA") return;
    const items=document.querySelectorAll(".nav-item");
    const it=items[parseInt(e.key,10)-1];
    if(it && it.dataset.view){ e.preventDefault(); openView(it.dataset.view); }
  }
});

// v1.0.493：聊天区滚轮兜底——WebView2 宿主下偶发滚轮默认行为被吞（必须拖滚动条），
// 这里显式接管 .chatpane 垂直滚轮（preventDefault + 手动 scrollTop），不依赖浏览器默认滚动。
// 事件委托挂在 document，动态创建的 conv-view 容器天然覆盖。
document.addEventListener("wheel", function(e){
  const t = e.target;
  if(!(t instanceof Element)) return;
  // v1.0.660（审查修复 U1）：气泡内的 <pre> 代码块自身是滚动容器（长输出可独立上下滚）。
  // 原实现对整份文档接管滚轮并 preventDefault，把 pre 内部的滚动也抢走——
  // 用户在代码块上滚，页面不动、代码块也不动（滚动条拖不动才动）。
  // 命中 pre（或其内部的滚动元素）时直接放行，让浏览器走默认滚动。
  if(t.closest("pre")) return;
  const pane = t.closest(".chatpane");
  if(!pane) return;
  // 注意：会话容器 cv_* 自 v1.0.495 起刻意不滚动（css:1103），它 scrollHeight==clientHeight
  // → 下面那句判据直接 return，滚轮交回浏览器默认滚动（滚宿主 opPane）。
  // 也就是说这条兜底只对「自己就是滚动容器」的面板生效（如 #setChatPane）。
  // v1.0.660（审查修复 U1）：消息内部的局部滚动区（长 tool 输出 <pre>）已在上面
  // 放行，不再被本兜底抢走滚轮。
  const scroller = pane;   // 滚动容器永远是 .chatpane 本体
  if(scroller.scrollHeight <= scroller.clientHeight) return;
  if(e.ctrlKey) return;   // Ctrl+滚轮留给缩放类功能
  e.preventDefault();
  let d = e.deltaY;
  if(e.deltaMode === 1) d *= 33;                 // 行模式 → 像素
  else if(e.deltaMode === 2) d *= scroller.clientHeight;  // 页模式
  scroller.scrollTop += d;
}, { passive: false });

// ---- v1.0.614：JS 拼出来的弹窗补无障碍语义（集中一处，7 个 .modal-veil 调用点不动）----
// 这些弹层此前既没有 role=dialog / aria-modal，也不会被屏幕阅读器当作对话层呈现；
// 键盘 Esc 的接管在同文件的 keydown 处理里（只接管允许点背景关闭的那些）。
function armDialogVeils(root){
  const scope = root || document;
  try{
    (scope.matches && scope.matches('.modal-veil') ? [scope] : []).forEach(v => { v.dataset.armed || (v.dataset.armed = '1', v.setAttribute('role', 'dialog'), v.setAttribute('aria-modal', 'true')); });
    scope.querySelectorAll('.modal-veil').forEach(v => {
      if (v.dataset.armed) return;
      v.dataset.armed = '1';
      if (!v.getAttribute('role')) v.setAttribute('role', 'dialog');
      if (!v.getAttribute('aria-modal')) v.setAttribute('aria-modal', 'true');
    });
  }catch(e){}
}
try{
  armDialogVeils(document);
  new MutationObserver(ms => ms.forEach(m => Array.prototype.forEach.call(m.addedNodes, n => { if (n.nodeType === 1) armDialogVeils(n); })))
    .observe(document.body, {childList: true, subtree: true});
}catch(e){}

// ---- v1.0.677（UI · 可访问性）：弹窗焦点管理（焦点陷阱 + 初始焦点 + 关闭归位）----
// 现状：弹窗创建后不 focus 任何元素、也不拦 Tab —— 键盘用户打开审批弹窗后焦点仍在
// 背景页，Tab 会跑到背景内容上去（审批这种安全确认流程尤其不能这样）。
// 这里提供两个工具：
//   focusInto(el)      —— 把焦点移进弹层（优先 [autofocus] → 可见可聚焦元素 → 容器本身）
//   trapFocus(veil, prevFocus) —— 监听 Tab/Shift+Tab 在弹层内循环；关闭时焦点归位
// 用法：弹层 append 到 body 之后调 focusInto(veil)；close 时调 trapFocus 返回的 cleanup。
function focusableIn(root){
  const sel = 'a[href],button:not([disabled]),input:not([disabled]):not([type=hidden]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  try{
    return Array.prototype.filter.call(root.querySelectorAll(sel), n => {
      if(n.offsetParent === null && getComputedStyle(n).position !== 'fixed') return false;
      return !n.closest('[hidden]');
    });
  }catch(e){ return []; }
}
function focusInto(root){
  try{
    if(!root) return;
    const list = focusableIn(root);
    const target = root.querySelector('[autofocus]') || list[0] || root;
    if(target && target.focus) target.focus();
  }catch(e){}
}
function trapFocus(veil, prevFocus){
  try{
    if(!veil) return function(){};
    const onKey = (e) => {
      if(e.key !== 'Tab') return;
      const list = focusableIn(veil);
      if(!list.length){ e.preventDefault(); return; }
      const first = list[0], last = list[list.length-1];
      const cur = document.activeElement;
      if(!veil.contains(cur)){ e.preventDefault(); (e.shiftKey ? last : first).focus(); return; }
      if(e.shiftKey && cur === first){ e.preventDefault(); last.focus(); }
      else if(!e.shiftKey && cur === last){ e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey, true);
    const cleanup = () => {
      document.removeEventListener('keydown', onKey, true);
      try{ if(prevFocus && prevFocus.focus) prevFocus.focus(); }catch(e){}
    };
    return cleanup;
  }catch(e){ return function(){}; }
}
// ══════ v1.0.807：迷你输入条 · 取件与派活 ══════
// 原生输入条（desktop/quick_input.py）只负责"收一句话"，它不碰 /api/chat——
// 那边要求 pane_id/会话/模式/模型一整套上下文，原生窗口手里一个都没有。所以：
//   ① 本模块低频轮询 /api/quick-input/poll 把话取走（取走即清，不会重复派）；
//   ② 取到后走**既有**发送路径，于是「在飞就排队/插队、空闲就新起任务」全部免费复用。
// 轮询频率跟 12-init 的可见性口径一致：可见 2s、隐藏 3s——隐藏时用户不在看界面，
// 但他刚按过热键说明他就在电脑前盯着浮窗等答案（v1.0.816 日志实测：10s 轮询让
// 「提交 → 开始回答」拖到 13 秒，用户观感就是"卡死"）。隐藏档比可见档略慢一点，
// 是给"人真的走了"的场景留的区分度；3s 对 WebView2 后台节流后的实际频率（~1s/次）
// 也留了余量。
const __QI_POLL_VISIBLE = 2000;
const __QI_POLL_HIDDEN = 3000;
let __qiTimer = null;
const __qiDispatched = new Set();   // 本次由迷你输入条派出、还没报完成的 paneKey
// v1.0.811：派活后每隔一会儿把「当前这轮对话」推给浮窗，用户能看着它长出来。
// 为什么用轮询而不是钩住流式回调：流式在 js/10-chat 的 consumeStream 里，那里
// 一个 token 就调一次；为了一个旁路浮窗去改主流程的渲染循环，风险远大于收益。
// 800ms 的节流肉眼已经够"实时"，而且浮窗本来就是「看一眼」的通道。
const __QI_POPUP_MS = 800;
const __qiPopupTimers = {};         // paneKey -> interval id（收尾时清）

// 派活那一刻就把浮窗展开：装「我说的话」+ 一行"正在处理"。
// 用户的原话是「输入完以后自动展开浮窗显示对话」——所以不等 agent 答完。
function __qiOpenDialog(key, text, opts){
  __qiPushDialog(key, [
    {role:"user", text:String(text||"")},
    {role:"agent", text:"正在处理…"}
  ], opts);
  __qiStartPopupLoop(key, text);
}

// 把「用户输入 + 当前 agent 正文」推给浮窗（同一份 content 覆盖，不叠加）。
// v1.0.825：opts.conv 告诉浮窗这是哪个会话（点「开 主界面」定位用），
// opts.status 是显式状态（queued/interjected/paused——排队/插队发生在开跑
// 之前，后端 is_pending 判不出来，得前端明说）。
function __qiPushDialog(key, turns, opts){
  try{
    const body = {title:"Fisheep", turns:turns};
    if(opts && opts.conv) body.conv = opts.conv;
    if(opts && opts.status) body.status = opts.status;
    postJson("/api/reply-popup", body).catch(()=>{});
  }catch(e){ /* 旁路，失败静默 */ }
}

// 生成期间定时刷新浮窗正文（拿不到正文就保持"正在处理…"，不要清空成空白）。
function __qiStartPopupLoop(key, text){
  __qiStopPopupLoop(key);
  let lastPushed = null;      // 上一帧推过的正文（v1.0.815：没变就别推）
  __qiPopupTimers[key] = setInterval(function(){
    const body = __qiLastAgentText(key);
    // v1.0.814（用户："这里会卡住软件那边显示是正常的"）：占位文案不能当正文推。
    // 主界面开跑时 agent 气泡里先塞的是「正在思考」（addMsg 把这句话写进了
    // dataset.raw），轮询把它当成回答推给浮窗，就把「正在处理…」覆盖成了
    // 「正在思考」——一个**既不是 pending 也不会更新**的死字符串，浮窗于是看着卡住，
    // 而主界面那边流式正常（用户看到的就是这个反差）。
    if(!body || __qiIsPlaceholderText(body)) return;   // 还没开始吐字：保留"正在处理…"
    // v1.0.815（用户："浮窗会不停闪烁然后没有反应"）：正文一字未变就不推。
    // agent 思考/调工具期间正文可能几十秒不动，而这里是 800ms 定时器——每次都
    // POST 一遍等于持续给浮窗制造重绘。去重后「有没有新内容」才决定要不要打扰它。
    if(body === lastPushed) return;
    lastPushed = body;
    __qiPushDialog(key, [{role:"user", text:text}, {role:"agent", text:body}]);
  }, __QI_POPUP_MS);
}

// 是否是「还没开始吐字」的占位文案（不是真回答）。
// 判据取"去空白后整段等于已知占位句"——不能用 indexOf，真回答里完全可能提到
// 「正在思考」（比如用户问的就是这个机制），那样会把真正文挡掉。
function __qiIsPlaceholderText(s){
  const t = String(s||"").replace(/[\s\u00a0\u3000…\.]+/g, "");
  if(!t) return true;
  return t === "正在思考" || t === "正在处理" || t === "（内容为空）"
      || t === "推理中" || t === "正在推理";
}

function __qiStopPopupLoop(key){
  const t = __qiPopupTimers[key];
  if(t){ clearInterval(t); delete __qiPopupTimers[key]; }
}

// 一轮收尾钩子（由 10-chat 的 finalizeChat 调用）：派出去的任务做完了要吭一声，
// 否则用户按完热键就再也没消息了。只报"done"，被中断/出错时如实说明。
// v1.0.824：区分 paused（need_continue 轮次上限）——那不是"停住了"，是"答到
// 轮次上限等你点继续"，报"任务停住了"会误导用户以为出了故障。
function __qiOnTurnEnd(paneId, phase){
  try{
    const k = (typeof _normKey === "function") ? _normKey(paneId) : String(paneId);
    if(!__qiDispatched.has(k)) return;
    __qiDispatched.delete(k);
    __qiStopPopupLoop(k);
    const ok = (phase === "done");
    const paused = (phase === "paused");
    const failMsg = paused
      ? "已达轮次上限，回主界面点「继续」接着跑。"
      : "任务停住了，回主界面看它停在哪一步。";
    // v1.0.825：浮窗可见时跳过系统通知——终稿马上就投进浮窗，同一件事
    // 报两遍（浮窗一份、通知中心一份）是 v1.0.815 用户明确嫌弃过的。
    postJson("/api/toast-tip", {
      title: ok ? "你交代的事做完了" : (paused ? "等你点继续" : "任务停住了"),
      msg: ok ? "点这里回到工作台看结果。" : failMsg,
      skip_if_popup: true
    }).catch(()=>{});
    // v1.0.810 起：回复正文投到浮窗——用户按热键交代一句话，答案直接在浮窗里读完，
    // 不必为一句问答打开整个主界面。系统通知只报"做完了"，浮窗装正文，各管一段。
    // v1.0.811：浮窗早在派活时就展开了，这里投的是**终稿**（含用户那句 + 完整回复），
    // 顺便把"正在处理…"换掉。正文拿不到时只投用户那句，别把浮窗清空。
    // v1.0.825：终稿带 conv（点「开 主界面」定位到本次会话）与 paused 状态
    // （浮窗状态行与通知文案三态对齐）。
    const text = __qiLastAgentText(k);
    const q = __qiPendingText(k);
    const turns = [];
    if(q) turns.push({role:"user", text:q});
    // v1.0.814：收尾时正文若还是占位文案（气泡没被正文覆写过），不能当终稿投——
    // 那会把「正在处理…」换成一句「正在思考」，看着像永远没答完。
    const body = __qiIsPlaceholderText(text) ? "" : text;
    turns.push({role:"agent", text: body || (ok ? "已完成，回主界面看详情。" : failMsg)});
    __qiPushDialog(k, turns, {conv:k, status: paused ? "paused" : null});
    __qiForgetText(k);      // 这轮已投终稿，原话不用再留着
  }catch(e){ /* 提醒是旁路，失败静默 */ }
}

// 取该会话最后一条 agent 回复的纯文本（去 markdown 装饰，浮窗是纯文本绘制）。
// 拿不到就返回空串——空正文不弹浮窗（一块白板没意义）。
function __qiLastAgentText(paneKey){
  try{
    const el = (typeof _paneEl === "function") ? _paneEl(paneKey) : null;
    if(!el) return "";
    const nodes = el.querySelectorAll(".msg.agent");
    const last = nodes && nodes.length ? nodes[nodes.length-1] : null;
    if(!last) return "";
    let raw = last.dataset && last.dataset.raw;
    if(!raw){
      const mc = last.querySelector(".mc");
      raw = (mc && mc.textContent) || last.textContent || "";
    }
    return __qiPlainText(raw);
  }catch(e){ return ""; }
}

// 纯文本化：浮窗用 DrawTextW 逐字画，markdown 记号只会变成噪音（**、```、#）。
function __qiPlainText(s){
  return String(s||"")
    .replace(/```[\s\S]*?```/g, function(m){ return m.replace(/```[a-zA-Z]*\n?/g,""); })
    .replace(/`([^`]*)`/g, "$1")
    .replace(/^#{1,6}\s*/gm, "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/^\s*[-*+]\s+/gm, "· ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

// 把一句话派出去。返回 true=已接单。
// v1.0.825：pane 参数——浮窗追问链路（quick_input.submit 带 pane）指定
// "这句话该发到哪个会话"；不传按当前活跃 pane（老行为）。
async function __qiDispatch(text, pane){
  const t = String(text||"").trim();
  if(!t) return false;
  const key = (pane && typeof pane === "string" && pane.trim())
    ? pane.trim()
    : ((typeof _activeKey === "function") ? _activeKey() : "opPane");
  const busy = (typeof activeControllers === "object") && activeControllers && activeControllers[key];
  if(busy){
    // 正在生成：按用户的默认发送偏好分流（排队/插队），与主输入框完全同一套语义
    const mode = (typeof sendModePref === "function") ? sendModePref() : "queue";
    if(mode === "interject"){
      try{
        await postJson("/api/chat/interject", {pane_id:key, text:t});
        toast("已插队（来自快速输入）","ok",2400);
        // v1.0.824：主界面补一个用户气泡。后端插队只把话塞进 loop_msgs（下一轮
        // 模型才看到），**不渲染**到前端——用户在浮窗里看到自己说了什么，切回
        // 主界面却找不到那句话。与主输入框 _interjectNow 同款：气泡 + 历史。
        if(typeof addMsg === "function"){
          addMsg(key,"user","（插队）"+t);
          if(typeof pushHistory === "function") pushHistory(key,{role:"user",text:"（插队）"+t});
        }
        __qiDispatched.add(key);
        __qiRememberText(key, t);
        // v1.0.825：status=interjected——插队发生在下一轮之前，is_pending 判不出
        // 来，浮窗状态行得明说"已插队"而不是含糊的"正在处理"。
        __qiOpenDialog(key, t, {conv:key, status:"interjected"});
        return true;
      }catch(e){
        // 后端说"没有在飞任务"（刚好看完）→ 退回排队，别把这句话吞了
        if(String(e.message||"").indexOf("没有进行中的生成") < 0){
          toast(fetchErr(e,"快速输入插队"),"err");
          return false;
        }
      }
    }
    if(typeof _enqueueSend === "function"){
      _enqueueSend(key, "opInput", t, []);
      toast("已排队（来自快速输入）：本轮答完自动发送","ok",2600);
      __qiDispatched.add(key);
      __qiRememberText(key, t);
      // v1.0.825：status=queued——排队的那句话在下一轮开始前没有任何回音，
      // 浮窗状态行明说"已排队"，用户才知道这句话没丢。
      __qiOpenDialog(key, t, {conv:key, status:"queued"});
      return true;
    }
  }
  // 空闲：走快捷任务入口（自动建会话、不弹模式选择弹窗——用户不在界面前，
  // 弹窗只会挂在那里等他回来点）
  try{
    if(typeof runQuickTask === "function"){
      __qiDispatched.add(key);
      __qiRememberText(key, t);
      // v1.0.811（用户："这里输入完以后自动展开浮窗显示对话"）：派活即展开浮窗，
      // 不等答完。runQuickTask 会建会话并换 pane——所以传 source=quick_input 让
      // 侧栏能单独分类；浮窗按**提交时的 paneKey** 挂轮询（那一轮就在这个 pane 里跑）。
      // v1.0.813 修三处（用户："这个界面会卡死"）：
      //  ① 参数错位：签名是 runQuickTask(prompt, maxRounds, opts)，原先把
      //     {source} 传给了 maxRounds，opts 恒为 undefined → source 永远 manual，
      //     侧栏的「⌨ 小窗对话」分类从来就没生效过；而且 maxRounds 变成对象，
      //     `if(maxRounds) body.max_rounds=对象` 会把对象塞进 JSON 请求体。
      //  ② key 失配：建会话后 paneKey 从 scratch 变成 conv_<新id>，派活前登记的
      //     key 收尾时永远查不中 → 浮窗停在「正在处理…」再也不动，这就是"卡死"。
      //  ③ 用 onPane 拿回真实 key，把已登记项迁移过去（旧 key 删掉，避免残留）。
      runQuickTask(t, null, {
        source: "quick_input",
        onPane: function(realKey){
          if(!realKey || realKey === key) return;
          __qiDispatched.delete(key);
          __qiDispatched.add(realKey);
          if(__qiTexts.has(key)){
            __qiTexts.set(realKey, __qiTexts.get(key));
            __qiTexts.delete(key);
          }
          // 轮询定时器也要跟着换 key，否则 __qiLastAgentText(旧key) 永远取不到正文。
          __qiStopPopupLoop(key);
          __qiStartPopupLoop(realKey, t);
        }
      });
      __qiOpenDialog(key, t, {conv:key});
      toast("已派给 agent（来自快速输入）","ok",2400);
      return true;
    }
  }catch(e){ toast(fetchErr(e,"快速输入派活"),"err"); }
  return false;
}

// 记住这个 pane 最近一次由迷你输入条发出的原话（收尾投浮窗时要用它拼对话）。
// 放 Map 而不是 DOM：用户可能很快切走视图，气泡被重渲染，原话就丢了。
const __qiTexts = new Map();
function __qiRememberText(key, text){
  try{
    // 上限保护：这个 Map 只该活到这一轮收尾，但万一收尾钩子没被调用（任务被强杀），
    // 也不该让它无限长——留最近 20 条足够，超了从最旧的开始丢。
    if(__qiTexts.size > 20 && !__qiTexts.has(key)){
      const oldest = __qiTexts.keys().next().value;
      __qiTexts.delete(oldest);
    }
    __qiTexts.set(key, String(text||""));
  }catch(e){}
}
function __qiPendingText(key){ try{ return __qiTexts.get(key) || ""; }catch(e){ return ""; } }
function __qiForgetText(key){ try{ __qiTexts.delete(key); }catch(e){} }

// v1.0.825：浮窗当前显示的会话（poll 从后端取，renderTaskRail 读它给
// 「⌨ 小窗对话」段打「浮窗中」标记）。null=浮窗没开/没带会话。
let __qiPopupConv = null;

async function __qiPoll(){
  if(__qiTimer){ clearTimeout(__qiTimer); __qiTimer = null; }
  try{
    const d = await getJson("/api/quick-input/poll");
    // v1.0.825：items 从 [str] 升级为 [{text, pane}]——pane 是浮窗追问时
    // 记下的目标会话；老后端/异常时退回字符串（兼容层，别把老部署弄断）。
    const items = (d && d.items) || [];
    for(const it of items){
      const item = (typeof it === "string") ? {text: it, pane: null} : (it || {});
      await __qiDispatch(item.text, item.pane || null);
    }
    // v1.0.825：浮窗联动状态。popup_conv 给侧栏标记；nav 是用户点了
    // 「开 主界面」后端记下的目标会话（取走即清）——switchConv 定位过去，
    // 原来按钮只唤主窗，落在哪个会话全凭运气。
    __qiPopupConv = (d && d.popup_conv) || null;
    const nav = (d && d.nav) || null;
    if(nav && typeof switchConv === "function"){
      try{
        if(nav === "scratch"){ if(typeof openScratchConv === "function") openScratchConv(); }
        else if(nav.indexOf("conv_") === 0) switchConv(nav.slice(5));
      }catch(e){ /* 跳转失败不影响轮询链 */ }
    }
  }catch(e){ /* 网络抖动忽略：下次轮询再来 */ }
  __qiTimer = setTimeout(__qiPoll, document.hidden ? __QI_POLL_HIDDEN : __QI_POLL_VISIBLE);
}
__qiPoll();
/* ===== v1.0.756 ESM BRIDGE BEGIN (auto-generated; do not hand-edit) ===== */
/* classic <script> 时代顶层声明自动成为全局绑定，index.html 的 211 处内联
 * on*= 处理器与跨文件调用都依赖这一语义。迁移到 <script type="module"> 后
 * 符号收进模块作用域，故显式 export 并用 getter/setter 镜像回 window：
 * 读走 getter、写走 setter，共享可变全局的状态与 classic 完全等价。
 * 清单由 tools/esm_bridge.py 生成并由 node --check 校验，勿手改。 */
export {
  __POLL_FAST, __POLL_SLOW, __QI_POLL_HIDDEN, __QI_POLL_VISIBLE, __QI_POPUP_MS, __chatKids,
  __pollConvTimer, __pollDelay, __pollStatusTimer, __qiDispatch, __qiDispatched, __qiForgetText,
  __qiIsPlaceholderText, __qiLastAgentText, __qiOnTurnEnd, __qiOpenDialog, __qiPendingText, __qiPlainText,
  __qiPoll, __qiPopupConv, __qiPopupTimers, __qiPushDialog, __qiRememberText, __qiStartPopupLoop,
  __qiStopPopupLoop, __qiTexts, __qiTimer, __scheduleConvPoll, __scheduleStatusPoll, armDialogVeils,
  focusInto, focusableIn, trapFocus
};
Object.defineProperties(window, {
  __POLL_FAST: { configurable: true, enumerable: true, get(){ return __POLL_FAST; }, set(v){ __POLL_FAST = v; } },
  __POLL_SLOW: { configurable: true, enumerable: true, get(){ return __POLL_SLOW; }, set(v){ __POLL_SLOW = v; } },
  __QI_POLL_HIDDEN: { configurable: true, enumerable: true, get(){ return __QI_POLL_HIDDEN; }, set(v){ __QI_POLL_HIDDEN = v; } },
  __QI_POLL_VISIBLE: { configurable: true, enumerable: true, get(){ return __QI_POLL_VISIBLE; }, set(v){ __QI_POLL_VISIBLE = v; } },
  __QI_POPUP_MS: { configurable: true, enumerable: true, get(){ return __QI_POPUP_MS; }, set(v){ __QI_POPUP_MS = v; } },
  __chatKids: { configurable: true, enumerable: true, get(){ return __chatKids; }, set(v){ __chatKids = v; } },
  __pollConvTimer: { configurable: true, enumerable: true, get(){ return __pollConvTimer; }, set(v){ __pollConvTimer = v; } },
  __pollDelay: { configurable: true, enumerable: true, get(){ return __pollDelay; }, set(v){ __pollDelay = v; } },
  __pollStatusTimer: { configurable: true, enumerable: true, get(){ return __pollStatusTimer; }, set(v){ __pollStatusTimer = v; } },
  __qiDispatch: { configurable: true, enumerable: true, get(){ return __qiDispatch; }, set(v){ __qiDispatch = v; } },
  __qiDispatched: { configurable: true, enumerable: true, get(){ return __qiDispatched; }, set(v){ __qiDispatched = v; } },
  __qiForgetText: { configurable: true, enumerable: true, get(){ return __qiForgetText; }, set(v){ __qiForgetText = v; } },
  __qiIsPlaceholderText: { configurable: true, enumerable: true, get(){ return __qiIsPlaceholderText; }, set(v){ __qiIsPlaceholderText = v; } },
  __qiLastAgentText: { configurable: true, enumerable: true, get(){ return __qiLastAgentText; }, set(v){ __qiLastAgentText = v; } },
  __qiOnTurnEnd: { configurable: true, enumerable: true, get(){ return __qiOnTurnEnd; }, set(v){ __qiOnTurnEnd = v; } },
  __qiOpenDialog: { configurable: true, enumerable: true, get(){ return __qiOpenDialog; }, set(v){ __qiOpenDialog = v; } },
  __qiPendingText: { configurable: true, enumerable: true, get(){ return __qiPendingText; }, set(v){ __qiPendingText = v; } },
  __qiPlainText: { configurable: true, enumerable: true, get(){ return __qiPlainText; }, set(v){ __qiPlainText = v; } },
  __qiPoll: { configurable: true, enumerable: true, get(){ return __qiPoll; }, set(v){ __qiPoll = v; } },
  __qiPopupConv: { configurable: true, enumerable: true, get(){ return __qiPopupConv; }, set(v){ __qiPopupConv = v; } },
  __qiPopupTimers: { configurable: true, enumerable: true, get(){ return __qiPopupTimers; }, set(v){ __qiPopupTimers = v; } },
  __qiPushDialog: { configurable: true, enumerable: true, get(){ return __qiPushDialog; }, set(v){ __qiPushDialog = v; } },
  __qiRememberText: { configurable: true, enumerable: true, get(){ return __qiRememberText; }, set(v){ __qiRememberText = v; } },
  __qiStartPopupLoop: { configurable: true, enumerable: true, get(){ return __qiStartPopupLoop; }, set(v){ __qiStartPopupLoop = v; } },
  __qiStopPopupLoop: { configurable: true, enumerable: true, get(){ return __qiStopPopupLoop; }, set(v){ __qiStopPopupLoop = v; } },
  __qiTexts: { configurable: true, enumerable: true, get(){ return __qiTexts; }, set(v){ __qiTexts = v; } },
  __qiTimer: { configurable: true, enumerable: true, get(){ return __qiTimer; }, set(v){ __qiTimer = v; } },
  __scheduleConvPoll: { configurable: true, enumerable: true, get(){ return __scheduleConvPoll; }, set(v){ __scheduleConvPoll = v; } },
  __scheduleStatusPoll: { configurable: true, enumerable: true, get(){ return __scheduleStatusPoll; }, set(v){ __scheduleStatusPoll = v; } },
  armDialogVeils: { configurable: true, enumerable: true, get(){ return armDialogVeils; }, set(v){ armDialogVeils = v; } },
  focusInto: { configurable: true, enumerable: true, get(){ return focusInto; }, set(v){ focusInto = v; } },
  focusableIn: { configurable: true, enumerable: true, get(){ return focusableIn; }, set(v){ focusableIn = v; } },
  trapFocus: { configurable: true, enumerable: true, get(){ return trapFocus; }, set(v){ trapFocus = v; } },
});
/* ===== v1.0.756 ESM BRIDGE END ===== */
