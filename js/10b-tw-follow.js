// v1.0.800（P1-8③ 拆分试点）：从 js/10-chat.js 拆出的「打字机 + 滚动跟随」状态层。
// 本文件只含顶层声明（无顶层可执行语句）；与 10-chat 的循环 import 在 ESM 实例化语义下
// 安全——双方都只在函数体里用对方符号，模块求值期不读对方 const（见 js/CODE_STYLE.md）。
// 顶层符号经文件末尾桥接块镜像回 window，跨模块与 index.html 内联 on*= 的可见性不变。
import { _paneEl, _normKey } from "./10-chat.js";
import { renderRich } from "./09-chat-render.js";

const LONG_TEXT_FLAT = 8000;   // v1.0.471（UI#3）：20000→8000——段落级增量渲染兜底阈值
const __tw = {};                // paneId -> {el, target, shown, timer, lastTokAt, gapEwma, rateEwma}
// ══ v1.0.664 打字机自适应速率（用户："出字速度根据模型返回速度自适应"）══
// 旧实现每个 tick 恒按 clamp(3, remain/6, 120) 吐字：不管模型 10ms 送一包还是 300ms
// 送一包，出字节奏都一样——快流时积压只能靠分母慢慢追，慢流/静默时反而继续空转把
// 已经缓冲的旧字匀速往外打（用户看到的是"模型停了，字还在冒"）。
// 新规则：每个 tick 同时看两个信号——「相邻 token 到达间隔 gapEwma（平滑值）」和
// 「当前积压 remain」，决定本次吐多少：
//   · 快流（gap ≤ TW_GAP_FAST，或 remain ≥ TW_FAST_BACKLOG）→ 快档 max(8, remain/3)；
//   · 中速（gap 在 TW_GAP_FAST..TW_GAP_IDLE 之间）→ 沿用旧曲线 max(3, remain/6)；
//   · 慢流（gap ≥ TW_GAP_IDLE）→ 慢档：只按模型实际供给速率吐字（不主动追积压，
//     但也不会比模型的到达速度更慢，避免 300ms 一包的中文流越落越远）；
//   · 静默（距上一枚 token > TW_PAUSE_MS）→ 暂停（0 字），等模型回来再继续；
//   · 积压 > TW_BACKLOG_MAX → 快进合并（shown 直接追到 target 尾部只留上限），
//     保证「模型越快，积压也不会越等越远」。
// 终止事件（done/aborted/need_continue）统一走 __tw_flush 全量放行，绝不截断。
// 调参口径：33ms 一 tick 是原观感基准（约 30 字/s），下面所有毫秒/字数都以此为基准；
// 改档位只动这几个常量，不要再去 tick 里写字面量。
const TW_TICK_MS = 33;        // 出字节拍（原 setInterval 周期）
const TW_GAP_FAST = 80;       // 相邻 token 间隔 ≤80ms（≥12.5 包/s）→ 快档
const TW_GAP_IDLE = 200;      // 相邻 token 间隔 ≥200ms → 慢档（用户口径的「慢流」阈值）
const TW_PAUSE_MS = 600;      // 距上一枚 token 超过 600ms → 完全暂停（不空转打旧字）
const TW_FAST_BACKLOG = 128;  // 积压 ≥128 字时即使 gap 未达标也按快档追
const TW_BACKLOG_MAX = 512;   // 积压硬上限：超过即快进合并（只保留最近 512 字待放）
const TW_STEP_SLOW = 1;       // 慢档下限：1 字/tick；慢档实际步长按模型供给速率算（见 __tw_set）
const TW_STEP_MIN = 3;        // 中速档下限（旧曲线下限）
const TW_STEP_FAST = 8;       // 快档下限
const TW_STEP_CAP = 120;      // 单 tick 上限（防大段闪现，沿用旧值）
// v1.0.341 智能跟随：仅当用户本就停在底部附近（±90px）时才强制滚到底；
// 流式输出中途上翻阅读历史时不再被拽回底部，翻回底部自动恢复跟随。
//
// ══ v1.0.615 根因修复：以下整套跟随/回到最新必须盯着「真正的滚动容器」══
// `.conv-view` 自 v1.0.495 起**刻意**不做滚动容器（css/style.css:1103：它的高度=内容高度，
// 永远滚不动，滚动条在宿主 #opPane 上——那是为了修「overscroll-behavior:contain 吞掉滚轮」）。
// 但 __nearBottom/__follow/「↓ 回到最新」/程序化滚底全都拿 cv_<key> 量，于是：
//   · 距离恒等于 0（实测 40 条消息把 pane 撑到 3172px，scrollHeight-scrollTop-clientHeight==0）
//     → 跟随永远算成「在底部」，上翻不再被承认；
//   · 按钮的显示条件永远不成立 → **翻上去以后没有回最新的入口**（用户本轮反馈）；
//   · `pane.scrollTop=pane.scrollHeight` 全成空写 → 新消息不会把视图带到最新。
function _scrEl(p){
  // 按 overflow 判定而非量高度：调用点就在滚动逻辑里，读 scrollHeight 会强制布局。
  if(!p || !p.closest) return p || null;
  const scrollable = (el) => {
    if(el.nodeType !== 1) return false;
    const c = getComputedStyle(el);
    return c.overflowY === "auto" || c.overflowY === "scroll";
  };
  if(scrollable(p)) return p;                     // #setChatPane / #opPane 自己就是容器
  let a = p.parentElement, guard = 0;
  while(a && guard++ < 25){ if(scrollable(a)) return a; a = a.parentElement; }
  return document.scrollingElement || p;          // 兜底：整页滚动
}
function __dist(p){                               // 距底部多少 px（一律按滚动容器量）
  const sc = _scrEl(p); if(!sc) return 0;
  return sc.scrollHeight - sc.scrollTop - sc.clientHeight;
}
function __nearBottom(paneId){
  const pane=_paneEl(paneId); if(!pane) return true;
  return __dist(pane) < 90;
}
// v1.0.594 跟读改成「用户意图」判定，不再用瞬时距离。
// 旧判据 `scrollHeight - scrollTop - clientHeight < 90` 有个致命场景：流式期间内容
// 一次性长高几百 px（工具卡出现、推理框展开、表格整块渲染）时，这个差值瞬间就超过 90，
// 于是被误判成「用户上翻了」——从此再也不跟随，用户只能自己滚轮往下找最新回复。
// 现在：只有【用户真的滚了】才改跟随状态（程序滚动期间用 __prog 屏蔽那一次 scroll 事件），
// 停回底部 24px 内自动恢复跟随；发消息/继续任务时强制跟随。
const __follow = {};              // paneId -> true/false（undefined=还没判定过）
// 全部按 _normKey 归一后再存：'opPane' 只是历史兼容名，真实容器是 scratch / conv_<id>。
// 不归一就会重演 v1.0.590b 那类 id 错位——写入用 'opPane'、读取用 'conv_x'，跟随状态永远读不到。
function __fk(paneId){ return _normKey(paneId); }
function __visibleKey(sc){
  // 工作台一个宿主装多个会话容器，同一时刻只有一个可见（_showPane 把其余设成 display:none）；
  // 滚动事件发生在宿主上，得把「用户滚了」记到当前那个会话的跟随状态上。
  if(sc.dataset && sc.dataset.jumpkey) return sc.dataset.jumpkey;   // 自身即容器（#setChatPane）
  const kids = [...sc.children].filter(x => x.dataset && x.dataset.panekey && x.offsetParent !== null);
  return kids.length ? kids[kids.length - 1].dataset.panekey : null;
}
function __bindStickEl(p, k){
  // 直接收元素、不再回头调 _paneEl：否则 _paneEl 里挂这个绑定会互相递归。
  // 由 _paneEl 在返回容器时调用，保证「容器一出现就有监听器」——
  // 拖到第一次查询才绑会漏掉用户第一次滚动，跟随状态就一直停在 undefined。
  if(!p || p.__stickBound) return;
  p.__stickBound = true;
  const sc = _scrEl(p); if(!sc) return;
  if(sc === p && k) p.dataset.jumpkey = k;
  if(sc.__scrBound){ __syncJump(sc); return; }
  sc.__scrBound = true;
  __jumpEl(sc);
  sc.addEventListener('scroll', function(){
    if(sc.__prog){ sc.__prog=false; return; }                  // 我们自己滚的，不算用户意图
    const d = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    const kk = __visibleKey(sc);
    if(kk) __follow[__fk(kk)] = d < 24;                          // 回到底部→继续跟；离开→停
    __syncJump(sc);
  }, {passive:true});
  __syncJump(sc);
}
// v1.0.595「↓ 回到最新」：用户翻上去看历史之后，跟随会停下（这是刻意的，见上），
// 但回到最新处就得手动滚很久。按钮挂在**滚动容器**末尾，离开底部 240px 以上才出现，
// 点一下回到底部并重新开启跟随。用 sticky 而不是 absolute，是为了不必给容器加
// position:relative（那会牵连一批既有绝对定位规则的锚点）。
function __jumpEl(sc){
  if(sc.__jump && sc.__jump.isConnected) return sc.__jump;
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'jump-latest'; b.textContent = '↓ 回到最新';
  b.title = '跳到对话最新处，并恢复自动跟随';
  b.setAttribute('aria-label', '跳到对话最新处');
  b.style.display = 'none';
  b.addEventListener('click', function(e){
    e.stopPropagation();
    const kk = __visibleKey(sc);
    if(kk) __follow[__fk(kk)] = true;
    __scrollBottom(kk || sc.id || 'opPane', true);
  });
  sc.appendChild(b); sc.__jump = b; return b;
}
function __syncJump(sc){
  if(!sc) return;
  // 自愈：clearChat / 恢复历史会整片重写容器的 innerHTML，按钮被连带抹掉，而绑定是一次性的
  // （p.__stickBound 已置）→ 不重建就那个面版永远再无回最新入口。这里发现掉线就补回。
  let b = sc.__jump;
  if(!b || !b.isConnected) b = __jumpEl(sc);
  if(!b) return;
  const show = (sc.scrollHeight - sc.scrollTop - sc.clientHeight) > 240;
  if(show){
    // sticky 只在元素自身流位置低于视口底时才"贴住"。容器末尾可能被新消息追在后面，
    // 所以每次要显示前把它挪到末尾（已在末尾时不重复 append，避免每帧 DOM 抖动）。
    if(sc.lastElementChild !== b) sc.appendChild(b);
    b.style.display = '';
  }else{
    b.style.display = 'none';
  }
}
function __bindStick(paneId){ const k=__fk(paneId); __bindStickEl(_paneEl(k), k); }
function __stick(paneId){
  const k=__fk(paneId);
  __bindStick(k);
  if(__follow[k] === undefined) return __nearBottom(k);   // 首次：沿用老判据
  return !!__follow[k];
}
function __scrollBottom(paneId, force){
  const k=__fk(paneId), p=_paneEl(k); if(!p) return;
  const sc=_scrEl(p); if(!sc) return;
  if(!force && !__stick(k)){ __syncJump(sc); return; }
  sc.__prog = true;
  sc.scrollTop = sc.scrollHeight;
  __syncJump(sc);
  // 已经贴在底部时赋值不触发 scroll 事件，__prog 会一直挂着、把用户下一次滚动误吞一次；
  // 补一个超时兜底清掉。
  setTimeout(function(){ sc.__prog = false; }, 120);
}

// v1.0.471（UI#3）：段落级增量渲染状态——paneId -> {el, doneHtml, doneLen}
const __tw_pc = {};
// 找最后一个「代码围栏外」的段落分隔（\n\n）位置，返回其后内容的起点下标；-1 表示没有。
// 围栏内可能有空行（代码空行），直接按 \n\n 切会破坏 ``` 代码块的富渲染。
function __last_safe_break(text){
  let inFence = false, pos = -1, offset = 0;
  const lines = text.split("\n");
  for(let i=0;i<lines.length;i++){
    const ln = lines[i];
    if(/^\s*```/.test(ln)) inFence = !inFence;
    if(!inFence && ln === "" && offset > 0) pos = offset;   // 空行后的起点
    offset += ln.length + 1;
  }
  return pos;
}
function __tw_render(st, paneId){
  const mc = st.el && st.el.querySelector(".mc");
  if(!mc) return;
  const shownText = st.target.slice(0, st.shown);
  const _rb = mc.querySelector(".reasoning-box");
  const _tm = mc.querySelector(".tm");
  if(st.target.length > LONG_TEXT_FLAT){ mc.textContent = shownText; }
  else {
    // v1.0.346 流式光标：内联插入到最后一个字符后（纯 CSS ::after 会落到块级元素下方，
    // 遇代码块时光标与正文脱节一行）。非流式态（补渲染/收尾）不插。
    const _caret = (st.el.classList && st.el.classList.contains("streaming"))
      ? '<span class="type-caret"></span>' : "";
    // v1.0.471（UI#3）：段落级增量渲染——原每 33ms 对从头到已显示位置的全部文本重跑
    // renderRich（逐行正则+全文 DOM 重建），长回答时主线程持续高负载、滚动抖动。
    // 现缓存「已完成段落」的 HTML（围栏外段落渲染结果不再变化），每 tick 只对
    // 尾部进行中段落（通常 ≤ 数百字）跑 renderRich；流结束由 __tw_stop 清缓存。
    let pc = __tw_pc[paneId];
    if(!pc || pc.el !== st.el){ pc = __tw_pc[paneId] = {el: st.el, doneHtml: "", doneLen: 0}; }
    const brk = __last_safe_break(shownText);
    if(brk > pc.doneLen){
      pc.doneHtml = renderRich(shownText.slice(0, brk));
      pc.doneLen = brk;
    } else if(brk >= 0 && brk < pc.doneLen){
      // 内容变短（新流/重发）→ 缓存失效重建
      pc.doneHtml = ""; pc.doneLen = 0;
    }
    if(pc.doneLen > 0){
      mc.innerHTML = pc.doneHtml + renderRich(shownText.slice(pc.doneLen)) + _caret;
    } else {
      mc.innerHTML = renderRich(shownText) + _caret;
    }
  }
  if(_rb) mc.prepend(_rb);
  if(_tm) mc.appendChild(_tm);
}
function __tw_set(paneId, el, target){
  const now = Date.now();
  let st = __tw[paneId];
  if(!st || st.el !== el){ __tw_stop(paneId); st = __tw[paneId] = {el: el, target: target, shown: 0, timer: null, lastTokAt: now, gapEwma: null, rateEwma: null}; }
  if(target.length > st.target.length){          // 真的来了新 token 才刷新到达信号
    const added = target.length - st.target.length;
    if(st.lastTokAt){
      const gap = now - st.lastTokAt;
      if(gap > TW_PAUSE_MS){
        // 空档（>暂停阈值）之后的那一包不代表模型速率：清空平滑值重新起步，
        // 否则一次 2s 静默会把 EWMA 拉到上千 ms，恢复后的前十几包全被误判成慢流。
        st.gapEwma = null; st.rateEwma = null;
      } else {
        st.gapEwma = st.gapEwma == null ? gap : st.gapEwma * 0.6 + gap * 0.4;
        // 供给速率 = 本包新增字数 / 间隔（字/ms）——慢档出字按它走，不靠"猜"
        const rate = added / Math.max(1, gap);
        st.rateEwma = st.rateEwma == null ? rate : st.rateEwma * 0.6 + rate * 0.4;
      }
    }
    st.lastTokAt = now;
  }
  st.target = target;
  if(st.shown > target.length) st.shown = 0;   // 新流（继续/重发）buf 从零重涨：揭示进度同步归零
  // v1.0.800 P2-5（可访问性）：系统开启「减弱动态效果」时跳过打字机逐字动画，
  // 每次 token 到达立即整段渲染（不建 33ms 定时器）。每包重查 matchMedia——
  // 用户在流式中途切换系统设置也能即时生效；成本可忽略（浏览器有 MQL 缓存）。
  let _rm = false;
  try{ _rm = matchMedia("(prefers-reduced-motion: reduce)").matches; }catch(e){}
  if(_rm){
    st.shown = target.length;
    __tw_render(st, paneId);
    __scrollBottom(paneId);
    return;
  }
  if(st.timer) return;
  st.timer = setInterval(function(){
    // v1.0.702（A2）：整窗隐藏（最小化到托盘）时不渲染打字机——省 CPU；
    // 状态全在 st 里，可见后从 st.shown 续打，不丢内容。
    if(document.hidden) return;
    const remain = st.target.length - st.shown;
    if(remain <= 0) return;                                // 已追平，等下一个 token
    const silent = st.lastTokAt ? (Date.now() - st.lastTokAt) : 0;
    if(silent > TW_PAUSE_MS) return;                       // 静默：暂停，等模型回来再打
    // 积压硬上限：超出部分不再排队，直接快进合并（中间那几屏字本来也来不及看）
    if(remain > TW_BACKLOG_MAX){
      st.shown = st.target.length - TW_BACKLOG_MAX;
      __tw_render(st, paneId);
      __scrollBottom(paneId);
      return;
    }
    const gap = st.gapEwma == null ? TW_GAP_IDLE : st.gapEwma;
    let step;
    if(gap <= TW_GAP_FAST || remain >= TW_FAST_BACKLOG){
      step = Math.max(TW_STEP_FAST, Math.round(remain / 3));   // 快流：追积压
    } else if(gap >= TW_GAP_IDLE){
      // 慢档：按模型供给速率（字/ms × 本 tick 时长）吐字，ceil 避免略快于 30 字/s 的
      // 300ms 流越落越远；不主动追积压——积压交给"静默暂停"和收尾 flush 兜底。
      const per = st.rateEwma == null ? 0 : st.rateEwma * TW_TICK_MS;
      step = Math.max(TW_STEP_SLOW, Math.ceil(per));
    } else {
      step = Math.max(TW_STEP_MIN, Math.round(remain / 6));    // 中速：旧曲线
    }
    st.shown = Math.min(st.target.length, st.shown + Math.min(TW_STEP_CAP, step));
    __tw_render(st, paneId);
    __scrollBottom(paneId);
  }, TW_TICK_MS);
}
// v1.0.664：终止事件统一全量放行——先把 target 全部画出来，再交给调用方写最终 UI。
// done/aborted/need_continue 分支虽然会用完整 buf 重画 .mc，但 __tw_render 里
// .reasoning-box/.tm 的保留逻辑与逐段渲染缓存都挂在它身上；先 flush 保证任何
// 「只读 shown 的收尾路径」（含未来改动）都不会截断已接收内容。
function __tw_flush(paneId){
  const st = __tw[paneId];
  if(!st) return;
  st.shown = st.target.length;
  __tw_render(st, paneId);
}
function __tw_stop(paneId){
  const st = __tw[paneId];
  if(!st) return;
  if(st.timer) clearInterval(st.timer);
  delete __tw[paneId];
  delete __tw_pc[paneId];   // v1.0.471（UI#3）：清段落渲染缓存
}
/* ===== v1.0.756 ESM BRIDGE BEGIN (auto-generated; do not hand-edit) ===== */
/* classic <script> 时代顶层声明自动成为全局绑定，index.html 的 211 处内联
 * on*= 处理器与跨文件调用都依赖这一语义。迁移到 <script type="module"> 后
 * 符号收进模块作用域，故显式 export 并用 getter/setter 镜像回 window：
 * 读走 getter、写走 setter，共享可变全局的状态与 classic 完全等价。
 * 清单由 tools/esm_bridge.py 生成并由 node --check 校验，勿手改。 */
export {
  LONG_TEXT_FLAT, TW_BACKLOG_MAX, TW_FAST_BACKLOG, TW_GAP_FAST, TW_GAP_IDLE, TW_PAUSE_MS,
  TW_STEP_CAP, TW_STEP_FAST, TW_STEP_MIN, TW_STEP_SLOW, TW_TICK_MS, __bindStick,
  __bindStickEl, __dist, __fk, __follow, __jumpEl, __last_safe_break,
  __nearBottom, __scrollBottom, __stick, __syncJump, __tw, __tw_flush,
  __tw_pc, __tw_render, __tw_set, __tw_stop, __visibleKey, _scrEl
};
Object.defineProperties(window, {
  LONG_TEXT_FLAT: { configurable: true, enumerable: true, get(){ return LONG_TEXT_FLAT; }, set(v){ LONG_TEXT_FLAT = v; } },
  TW_BACKLOG_MAX: { configurable: true, enumerable: true, get(){ return TW_BACKLOG_MAX; }, set(v){ TW_BACKLOG_MAX = v; } },
  TW_FAST_BACKLOG: { configurable: true, enumerable: true, get(){ return TW_FAST_BACKLOG; }, set(v){ TW_FAST_BACKLOG = v; } },
  TW_GAP_FAST: { configurable: true, enumerable: true, get(){ return TW_GAP_FAST; }, set(v){ TW_GAP_FAST = v; } },
  TW_GAP_IDLE: { configurable: true, enumerable: true, get(){ return TW_GAP_IDLE; }, set(v){ TW_GAP_IDLE = v; } },
  TW_PAUSE_MS: { configurable: true, enumerable: true, get(){ return TW_PAUSE_MS; }, set(v){ TW_PAUSE_MS = v; } },
  TW_STEP_CAP: { configurable: true, enumerable: true, get(){ return TW_STEP_CAP; }, set(v){ TW_STEP_CAP = v; } },
  TW_STEP_FAST: { configurable: true, enumerable: true, get(){ return TW_STEP_FAST; }, set(v){ TW_STEP_FAST = v; } },
  TW_STEP_MIN: { configurable: true, enumerable: true, get(){ return TW_STEP_MIN; }, set(v){ TW_STEP_MIN = v; } },
  TW_STEP_SLOW: { configurable: true, enumerable: true, get(){ return TW_STEP_SLOW; }, set(v){ TW_STEP_SLOW = v; } },
  TW_TICK_MS: { configurable: true, enumerable: true, get(){ return TW_TICK_MS; }, set(v){ TW_TICK_MS = v; } },
  __bindStick: { configurable: true, enumerable: true, get(){ return __bindStick; }, set(v){ __bindStick = v; } },
  __bindStickEl: { configurable: true, enumerable: true, get(){ return __bindStickEl; }, set(v){ __bindStickEl = v; } },
  __dist: { configurable: true, enumerable: true, get(){ return __dist; }, set(v){ __dist = v; } },
  __fk: { configurable: true, enumerable: true, get(){ return __fk; }, set(v){ __fk = v; } },
  __follow: { configurable: true, enumerable: true, get(){ return __follow; }, set(v){ __follow = v; } },
  __jumpEl: { configurable: true, enumerable: true, get(){ return __jumpEl; }, set(v){ __jumpEl = v; } },
  __last_safe_break: { configurable: true, enumerable: true, get(){ return __last_safe_break; }, set(v){ __last_safe_break = v; } },
  __nearBottom: { configurable: true, enumerable: true, get(){ return __nearBottom; }, set(v){ __nearBottom = v; } },
  __scrollBottom: { configurable: true, enumerable: true, get(){ return __scrollBottom; }, set(v){ __scrollBottom = v; } },
  __stick: { configurable: true, enumerable: true, get(){ return __stick; }, set(v){ __stick = v; } },
  __syncJump: { configurable: true, enumerable: true, get(){ return __syncJump; }, set(v){ __syncJump = v; } },
  __tw: { configurable: true, enumerable: true, get(){ return __tw; }, set(v){ __tw = v; } },
  __tw_flush: { configurable: true, enumerable: true, get(){ return __tw_flush; }, set(v){ __tw_flush = v; } },
  __tw_pc: { configurable: true, enumerable: true, get(){ return __tw_pc; }, set(v){ __tw_pc = v; } },
  __tw_render: { configurable: true, enumerable: true, get(){ return __tw_render; }, set(v){ __tw_render = v; } },
  __tw_set: { configurable: true, enumerable: true, get(){ return __tw_set; }, set(v){ __tw_set = v; } },
  __tw_stop: { configurable: true, enumerable: true, get(){ return __tw_stop; }, set(v){ __tw_stop = v; } },
  __visibleKey: { configurable: true, enumerable: true, get(){ return __visibleKey; }, set(v){ __visibleKey = v; } },
  _scrEl: { configurable: true, enumerable: true, get(){ return _scrEl; }, set(v){ _scrEl = v; } },
});
/* ===== v1.0.756 ESM BRIDGE END ===== */
