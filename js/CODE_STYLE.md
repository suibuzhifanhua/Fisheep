# js/ 模块风格规范（v1.0.800 起生效）

> 适用对象：`js/` 下所有 `.js` 文件、`index.html` 内联脚本。
> 验证链：`node --check` → `node --experimental-vm-modules tools/esm_verify.js` → `tools/esm_bridge.py --check`（经 `tests/contract/test_esm_migration.py`）→ `core/frontend_check.py::check_js_load_order`。

## 规则

### R1. 跨模块引用一律显式 import（新代码）

新写代码引用其他模块的符号，**只能**用显式 `import { x } from './01-core.js'`（相对路径、花括号解构）。

正确示例（`js/10b-tw-follow.js`，v1.0.800 拆分试点）：

```js
import { toast } from "./01-core.js";
import { _paneEl, _normKey } from "./10-chat.js"; // 函数、仅运行时使用（循环 import 合法，ESM 实例化语义保证安全）
```

禁止写法：

```js
// ❌ 依赖"别的文件顶层声明碰巧在 window 上"来用 —— 这正是 ESM 迁移要消灭的隐式耦合
// ❌ 用 window.xxx / globalThis.xxx 读其他模块的符号（新代码）
const pane = window._paneEl(key);
```

> 既有代码里大量 `window.xxx` / 裸全局调用是 classic `<script>` 时代遗产，随重构逐步替换，不在本次要求内；**新增**代码必须遵守 R1。

### R2. 不再新增 `Object.defineProperties(window, …)` 桥接块

- 现有 18 个模块尾部的 `/* ===== v1.0.756 ESM BRIDGE BEGIN … ESM BRIDGE END ===== */` 块**原样保留**：index.html 的 211 处内联 `on*= 处理器`（如 `onclick="__benchCheckAll(true)"`）和大量跨文件调用仍靠它工作，动它等于全站回归。
- **禁止**手写新的 `Object.defineProperties(window, …)` 块、禁止往现有桥接块里手工加符号。桥接块是 `tools/esm_bridge.py` 的产物，符号清单变化只能由拆分/重构后经该工具重新生成。
- 拆模块时：移走的符号随模块搬家，新模块生成自己的桥接块、旧模块块内删除对应行（桥接符号**总数只减不增**，构建棘轮 `buildlib/gates.py` 按总行数把守，只允许持平或下降）。

现有桥接块的真实形态（`js/01-core.js` 尾部，节选）：

```js
/* ===== v1.0.756 ESM BRIDGE BEGIN (auto-generated; do not hand-edit) ===== */
export {
  $, STATUS_ICON, STATUS_WORD, __hbFails, __hbSave, __hbState,
  __hbTick, __opPick, _si, api, apiToast, autoResize,
  /* …其余符号… */
  showLoading, toast
};
Object.defineProperties(window, {
  $: { configurable: true, enumerable: true, get(){ return $; }, set(v){ $ = v; } },
  api: { configurable: true, enumerable: true, get(){ return api; }, set(v){ api = v; } },
  /* …每个符号一行，getter/setter 镜像模块绑定，读走 getter、写走 setter，
     与 classic 时代的共享可变全局完全等价… */
});
/* ===== v1.0.756 ESM BRIDGE END ===== */
```

### R3. 违反示例（评审时按此判红）

```js
// ❌ 违反 R2：新代码手工加桥接块 / 手工加符号
Object.defineProperties(window, {
  myNewHelper: { configurable: true, enumerable: true,
                 get(){ return myNewHelper; }, set(v){ myNewHelper = v; } }
});

// ❌ 违反 R1：跨模块用裸全局而非 import
//   （09-chat-render.js 里调用 01-core.js 的 escapeHtml）
function renderRich(t){ return escapeHtml(t); }          // 旧代码可以容忍，新代码不行
import { escapeHtml } from "./01-core.js";               // ✅ 正确做法
function renderRich(t){ return escapeHtml(t); }
```

## 自检清单（提交前）

1. 新文件是否登记进 `core/frontend_check.py::JS_LOAD_ORDER` 并同步 `js/_entry.js` import 序列？（未登记 → 门禁红）
2. `node --check <file>` 通过？
3. `tools/esm_bridge.py --check` 通过（桥接符号 = export 符号，无跨模块重复）？
4. 桥接符号总数没有增加？
5. 注释用中文；`v1.0.800` 新逻辑带版本前缀注释。
