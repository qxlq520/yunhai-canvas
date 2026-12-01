/* 分镜台左侧栏：参考 libtv 的资源面板形态（补丁层，不动 R3 基线）
 *
 * 用户口径（2026-11-21）：
 *   「进入分镜台后，左上的菜单默认就不要了，缩到云海那个 logo 处，有个小三角，可以下拉」
 *   「节点不用隐藏，默认显示节点信息」+ libtv 侧栏截图（logo 下拉 / tab / 搜索 / 分组树 / 节点计数）
 *
 * 做法（全部在补丁层，h3-canvas.js / h3-canvas.css 一字未改）：
 *   1. .h3-side-scroll（导航菜单）与 .h3-side-foot 隐藏，收进 logo 小三角的下拉浮层；
 *   2. .h3-side-nodes（节点列表）默认可见并占满侧栏，宽度放到资源面板尺寸；
 *   3. 顶部补画布名 + 画布/资产 tab，节点区补搜索框，分组标题可点折叠；
 *   4. 全部过滤只改 DOM 的 style / class，不碰基线 innerHTML 缓存 sideHTML；
 *   5. 下拉浮层挂 body，克隆体去 id，data-act / data-clip / href 继续走基线委托。
 */
(function () {
  'use strict';

  var STYLE_ID = 'canvasSideDropdownStyle';
  var SEARCH_ID = 'sdmSearchInput';
  var STATE_KEY = 'h3.sidePanel';

  /* 侧栏状态（折叠 / 当前 tab）落 localStorage：用户 2026-11-21「左侧缩放后，刷新也需要保持」 */
  function readState() {
    try { return JSON.parse(localStorage.getItem(STATE_KEY) || 'null') || {}; }
    catch (e) { return {}; }
  }
  function saveState(patch) {
    try {
      var s = readState();
      for (var k in patch) if (Object.prototype.hasOwnProperty.call(patch, k)) s[k] = patch[k];
      localStorage.setItem(STATE_KEY, JSON.stringify(s));
    } catch (e) { /* 隐私模式写不进去就算了，不影响交互 */ }
  }

  function css() {
    return [
      /* 侧栏 = 资源面板：宽度放到能读节点名 / 放得下素材网格，节点区占满 */
      '#h3app.side-drop{--h3-side-w:300px}',
      '#h3app.side-drop.sdm-assets{--h3-side-w:360px}',
      '#h3app.side-drop .h3-side-scroll,',
      '#h3app.side-drop .h3-side-foot{display:none}',
      /* 云海字标：基线里本来就有，别藏（用户 2026-11-21：logo 旁边要有「云海」汉字） */
      '#h3app.side-drop .h3-side-name{display:block;flex:1 1 auto;min-width:0;',
      'font-size:13px;letter-spacing:2.4px}',
      '#h3app.side-drop .h3-side-nodes{flex:1 1 auto;max-height:none;margin-top:0}',
      '#h3app.side-drop .h3-side-top{gap:7px;padding:2px 4px 9px}',

      /* tab 显隐：画布=节点树，资产=内嵌素材面板 */
      '#h3app.side-drop.sdm-assets .h3-side-nodes{display:none}',
      '#side > .ab-panel.sdm-asset-dock{display:none;flex:1 1 auto;min-height:0}',
      '#h3app.side-drop.sdm-assets #side > .ab-panel.sdm-asset-dock{display:flex}',

      /* logo 旁小三角 */
      '.h3-side-caret{display:grid;place-items:center;width:20px;height:20px;border-radius:6px;',
      'color:var(--h3-text-3);transition:background .14s,color .14s;flex:none}',
      '.h3-side-caret:hover{background:rgba(255,255,255,.07);color:var(--h3-text)}',
      '.h3-side-caret svg{width:12px;height:12px;transition:transform .16s}',
      '.h3-side-caret.open svg{transform:rotate(180deg)}',

      /* 画布名 + tab */
      '.sdm-head{padding:0 2px 8px;border-bottom:1px solid var(--h3-line);margin-bottom:4px}',
      '.sdm-crumb{display:flex;align-items:center;gap:6px;padding:2px 3px 8px;font-size:11px;',
      'color:var(--h3-text-3)}',
      '.sdm-crumb b{color:var(--h3-text-2);font-weight:600;overflow:hidden;',
      'text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0}',
      '.sdm-crumb svg{width:11px;height:11px;flex:none}',
      '.sdm-tabs{display:flex;gap:3px;padding:3px;border-radius:8px;background:rgba(255,255,255,.045)}',
      '.sdm-tabs button{flex:1;height:25px;border-radius:6px;font-size:11.5px;',
      'color:var(--h3-text-3);transition:background .14s,color .14s}',
      '.sdm-tabs button:hover{color:var(--h3-text-2)}',
      '.sdm-tabs button.on{background:rgba(255,255,255,.1);color:var(--h3-text);font-weight:600}',

      /* 搜索框 */
      '.sdm-search{position:relative;margin:4px 2px 6px;flex:none}',
      '.sdm-search svg{position:absolute;left:8px;top:8px;width:13px;height:13px;',
      'color:var(--h3-text-3);pointer-events:none}',
      '.sdm-search input{width:100%;height:29px;border-radius:7px;padding:0 8px 0 27px;',
      'font-size:11.5px;color:var(--h3-text);background:rgba(255,255,255,.045);',
      'border:1px solid transparent;outline:none;transition:border-color .14s}',
      '.sdm-search input:focus{border-color:var(--h3-line)}',
      '.sdm-search input::placeholder{color:var(--h3-text-3)}',

      /* 分组标题可折叠 */
      '#h3app.side-drop .h3-side-nodes .h3-clip-group{cursor:pointer}',
      '#h3app.side-drop .h3-side-nodes .h3-clip-group::before{content:"\\25BE";display:inline-block;',
      'margin-right:6px;font-size:9px;transition:transform .16s;color:var(--h3-text-3)}',
      '#h3app.side-drop .h3-side-nodes .h3-clip-group.collapsed::before{transform:rotate(-90deg)}',

      /* 底部：节点计数 + 折叠 */
      '.sdm-foot{display:flex;align-items:center;gap:6px;flex:none;margin-top:6px;',
      'padding-top:7px;border-top:1px solid var(--h3-line);font-size:10px;color:var(--h3-text-3)}',
      '.sdm-foot .sdm-count{flex:1;text-align:right;font-variant-numeric:tabular-nums}',
      '.sdm-foot button{width:24px;height:22px;border-radius:6px;display:grid;place-items:center;',
      'color:var(--h3-text-3);transition:background .14s,color .14s}',
      '.sdm-foot button:hover{background:rgba(255,255,255,.07);color:var(--h3-text)}',
      '.sdm-foot button svg{width:13px;height:13px}',

      /* 折叠成只剩 logo 条（多带一个 .side-drop 压过 .sdm-assets 的 360px） */
      '#h3app.side-drop.side-drop-fold{--h3-side-w:52px}',
      '#h3app.side-drop.side-drop-fold #side > .ab-panel.sdm-asset-dock{display:none}',
      '#h3app.side-drop-fold .h3-side-nodes,',
      '#h3app.side-drop-fold .h3-side-name,',
      '#h3app.side-drop-fold .sdm-head,',
      '#h3app.side-drop-fold .sdm-search,',
      '#h3app.side-drop-fold .sdm-foot .sdm-count{display:none}',
      '#h3app.side-drop-fold .h3-side-top{justify-content:center;flex-direction:column;gap:7px;',
      'padding:6px 0 8px;border-bottom:0}',
      '#h3app.side-drop-fold .sdm-foot{justify-content:center;border-top:0;margin-top:auto}',
      '#h3app.side-drop-fold .sdm-foot button svg{transform:rotate(180deg)}',

      /* 资产面板内嵌到左侧后的定位覆盖：从 fixed 浮层变成侧栏内块 */
      '#side > .ab-panel.sdm-asset-dock{position:static;inset:auto;width:auto;min-width:0;',
      'max-width:none;z-index:auto;border:0;border-radius:0;box-shadow:none;',
      'background:transparent;padding:0 2px;overflow:hidden}',
      '#side > .ab-panel.sdm-asset-dock .ab-head{display:none}',
      '#side > .ab-panel.sdm-asset-dock .ab-resize{display:none}',
      '#side > .ab-panel.sdm-asset-dock .ab-grid{grid-template-columns:repeat(2,minmax(0,1fr))}',
      '#abOpenBtn{display:none!important}',

      /* logo 下拉浮层 */
      '.h3-side-dropmenu{position:fixed;z-index:95;width:214px;max-height:72vh;overflow-y:auto;',
      'padding:6px;background:var(--h3-bg-2);border:1px solid var(--h3-line);',
      'border-radius:11px;box-shadow:0 16px 40px rgba(0,0,0,.45)}',
      '.h3-side-dropmenu[hidden]{display:none}',
      '.h3-side-dropmenu .h3-side-group{padding:8px 9px 4px}',
      '.h3-side-dropmenu .h3-nav{height:33px}',
      '.h3-side-dropmenu .sdm-title{font-size:10px;color:var(--h3-text-3);',
      'letter-spacing:.1em;padding:10px 9px 3px;text-transform:uppercase}',
      '.h3-side-dropmenu::-webkit-scrollbar{width:5px}',
      '.h3-side-dropmenu::-webkit-scrollbar-thumb{background:rgba(255,255,255,.14);border-radius:5px}'
    ].join('');
  }

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var s = document.createElement('style');
    s.id = STYLE_ID;
    s.textContent = css();
    document.head.appendChild(s);
  }

  function caretHtml() {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">' +
      '<path d="M6 9l6 6 6-6"/></svg>';
  }
  function iconHtml(path) {
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' + path + '</svg>';
  }
  function titleOf() {
    var el = document.querySelector('.h3-title-wrap input, .h3-title-wrap .h3-title, #canvasTitle');
    return (el && (el.value || el.textContent) || '').trim() || '画布';
  }

  /* 面包屑同步当前画布名。
     注意：画布名是异步的——h3-canvas.js 拉回画布数据后才把 title 写进 #canvasTitle，
     组件初始化时那个输入框还是 HTML 里的默认值「未命名画布」，所以不能只读一次。 */
  function syncCrumb() {
    var app = document.getElementById('h3app');
    if (app && app.classList.contains('sdm-assets')) return;   // 资产 tab 固定显示「资产库」
    var el = document.getElementById('sdmCrumbName');
    if (!el) return;
    var t = titleOf();
    if (el.textContent !== t) el.textContent = t;
  }

  function buildHead(side, top, onTab) {
    var head = document.createElement('div');
    head.className = 'sdm-head';
    head.innerHTML =
      '<div class="sdm-crumb" data-act="nav-list" title="画布管理">' +
      '<span>工作区</span><span>/</span><b id="sdmCrumbName"></b>' +
      iconHtml('<path d="M6 9l6 6 6-6"/>') + '</div>' +
      '<div class="sdm-tabs">' +
      '<button type="button" class="on" data-sdm-tab="canvas">画布</button>' +
      '<button type="button" data-sdm-tab="assets">资产</button></div>';
    side.insertBefore(head, top.nextSibling);
    // 画布名走 textContent，标题里的 < & 之类不会把面包屑打断
    var crumbEl = document.getElementById('sdmCrumbName');
    if (crumbEl) crumbEl.textContent = titleOf();
    head.addEventListener('click', function (e) {
      var btn = e.target.closest('[data-sdm-tab]');
      if (!btn) return;
      // 挡住基线 h3-canvas.js 的 nav-assets 整页跳转，tab 只在侧栏内切换
      e.stopPropagation();
      onTab(btn.getAttribute('data-sdm-tab'));
    });
    return head;
  }

  /* 节点区搜索：canvas-side-search.js 已经有一套（能搜名称/提示词、回车打开、空态），
     别再造第二个框。它可能比我们晚 boot，所以先看它有没有，再延时复检一次自撤。 */
  function buildSearch(nodes) {
    function theirs() {
      return nodes.querySelector('.ss-search .ss-input') || window.__sideSearch || null;
    }
    if (theirs()) return null;
    var box = document.createElement('div');
    box.className = 'sdm-search';
    box.innerHTML = iconHtml('<circle cx="11" cy="11" r="7"/><path d="M16 16l5 5"/>') +
      '<input id="' + SEARCH_ID + '" type="search" placeholder="搜索节点" aria-label="搜索节点">';
    var filter = document.getElementById('sideFilter');
    if (filter) nodes.insertBefore(box, filter); else nodes.appendChild(box);
    setTimeout(function () {
      if (theirs() && box.parentNode) box.parentNode.removeChild(box);
    }, 800);
    return document.getElementById(SEARCH_ID);
  }

  function buildFoot(side, app) {
    var foot = document.createElement('div');
    foot.className = 'sdm-foot';
    // 只留一个 chevron（左端 = 折叠按钮），计数靠右。两个同样的箭头会让人以为各干各的。
    foot.innerHTML = '<button type="button" id="sdmFold" title="折叠侧栏" aria-label="折叠侧栏">' +
      iconHtml('<path d="M15 6l-6 6 6 6"/>') + '</button>' +
      '<span class="sdm-count" id="sdmCount">共 0 节点</span>';
    side.appendChild(foot);
    document.getElementById('sdmFold').addEventListener('click', function (e) {
      e.stopPropagation();
      var fold = app.classList.toggle('side-drop-fold');
      saveState({ fold: fold });
    });
    return foot;
  }

  /* 把 #abPanel（body 上的 fixed 浮层）整棵 move 进左侧 #side。
     id 全部保留，canvas-asset-bridge.js 的 renderGrid / 事件委托照常工作。 */
  function dockAssetPanel(side) {
    var ab = window.__ab;
    if (!ab || typeof ab.buildPanel !== 'function') return null;
    var panel = ab.buildPanel();
    if (!panel) return null;
    if (panel.parentNode !== side) side.appendChild(panel);
    panel.classList.add('sdm-asset-dock');
    panel.hidden = true;  // 默认不显示，只由 tab 控制；不走 togglePanel 免得触发整页逻辑
    var openBtn = document.getElementById('abOpenBtn');
    if (openBtn) openBtn.classList.remove('is-on');
    return panel;
  }

  function buildTabs(app, side, panel) {
    function select(which) {
      var assets = which === 'assets';
      app.classList.toggle('sdm-assets', assets);
      // tab 按钮是 buildHead 之后才有的，必须现查——提前查会拿到空 NodeList，高亮永远不动
      var tabs = document.querySelectorAll('.sdm-tabs [data-sdm-tab]');
      for (var i = 0; i < tabs.length; i++) {
        var on = tabs[i].getAttribute('data-sdm-tab') === which;
        tabs[i].classList.toggle('on', on);
        tabs[i].setAttribute('aria-selected', on ? 'true' : 'false');
      }
      // 面包屑跟着 tab 走：画布=画布名，资产=资产库
      var crumb = document.getElementById('sdmCrumbName');
      if (crumb) crumb.textContent = assets ? '资产库' : titleOf();
      if (panel) {
        panel.hidden = !assets;
        // 首次切到资产 tab 时拉数据（loadAssets/loadTags 幂等，重复点也无妨）
        if (assets && window.__ab && typeof window.__ab.loadAssets === 'function') {
          window.__ab.loadAssets();
          if (typeof window.__ab.loadTags === 'function') window.__ab.loadTags();
        }
      }
      saveState({ tab: which });
    }
    return select;
  }

  function fillMenu(menu) {
    var nav = document.querySelector('#side .h3-side-scroll');
    var html = nav ? nav.innerHTML : '';
    menu.innerHTML = html;
    // 克隆体不能留 id：基线靠 #assetNav 做 observer
    var withId = menu.querySelectorAll('[id]');
    for (var i = 0; i < withId.length; i++) withId[i].removeAttribute('id');
  }

  function buildDropdown(top) {
    var caret = document.createElement('button');
    caret.className = 'h3-side-caret';
    caret.type = 'button';
    caret.title = '展开菜单';
    caret.setAttribute('aria-label', '展开菜单');
    caret.innerHTML = caretHtml();
    top.appendChild(caret);

    var menu = document.createElement('div');
    menu.className = 'h3-side-dropmenu';
    menu.hidden = true;
    document.body.appendChild(menu);

    function place() {
      var r = caret.getBoundingClientRect();
      menu.style.left = Math.max(6, r.left - 8) + 'px';
      menu.style.top = (r.bottom + 6) + 'px';
    }
    function open() {
      fillMenu(menu);
      place();
      menu.hidden = false;
      caret.classList.add('open');
      caret.title = '收起菜单';
    }
    function close() {
      menu.hidden = true;
      caret.classList.remove('open');
      caret.title = '展开菜单';
    }
    caret.addEventListener('click', function (e) {
      e.stopPropagation();
      if (menu.hidden) open(); else close();
    });
    menu.addEventListener('click', function () {
      // 不 stopPropagation：data-act / href 继续走基线委托
      close();
    });
    document.addEventListener('click', function (e) {
      if (menu.hidden) return;
      if (e.target.closest('.h3-side-dropmenu') || e.target.closest('.h3-side-caret')) return;
      close();
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });
    window.addEventListener('resize', function () { if (!menu.hidden) place(); });
    return { open: open, close: close, isOpen: function () { return !menu.hidden; } };
  }

  function syncCount() {
    var out = document.getElementById('sdmCount');
    if (!out) return;
    var src = document.getElementById('sideCount');
    var n = ((src && src.textContent) || '').trim() || '0';
    out.textContent = '共 ' + n + ' 节点';
  }

  function watchList(input) {
    var box = document.getElementById('sideClips');
    var collapsed = Object.create(null);
    var kw = '';
    if (!box) return;

    function apply() {
      var group = null, pending = null;
      var kids = box.children;
      for (var i = 0; i < kids.length; i++) {
        var el = kids[i];
        if (el.className.indexOf('h3-clip-group') >= 0) {
          if (pending) pending.el.style.display = pending.has ? '' : 'none';
          group = el.textContent.trim();
          pending = { el: el, has: false };
        } else if (el.className.indexOf('h3-clip') >= 0 && el.hasAttribute('data-clip')) {
          var fold = !!group && !!collapsed[group];
          var hit = !kw || ((el.getAttribute('title') || '') + ' ' + (el.textContent || ''))
            .toLowerCase().indexOf(kw) >= 0;
          // 只接管自己藏过的条目：canvas-side-search 隐藏的不动，两套过滤不会互相打架
          if (fold || !hit) {
            el.style.display = 'none';
            el.setAttribute('data-sdm-hidden', '1');
          } else if (el.getAttribute('data-sdm-hidden')) {
            el.style.display = '';
            el.removeAttribute('data-sdm-hidden');
          }
          if (el.style.display !== 'none' && pending) pending.has = true;
        }
      }
      if (pending) pending.el.style.display = pending.has ? '' : 'none';
      syncCount();
    }

    if (input) {
      input.addEventListener('input', function () {
        kw = (input.value || '').trim().toLowerCase();
        apply();
      });
    }
    box.addEventListener('click', function (e) {
      var g = e.target.closest('.h3-clip-group');
      if (!g) return;
      var key = g.textContent.trim();
      if (collapsed[key]) delete collapsed[key]; else collapsed[key] = 1;
      g.classList.toggle('collapsed');
      apply();
    });
    if (window.MutationObserver) {
      new MutationObserver(apply).observe(box, { childList: true });
      // 底栏计数跟着 #sideCount 走：搜索过滤后基线的计数会变
      var src = document.getElementById('sideCount');
      if (src) new MutationObserver(syncCount).observe(src, {
        childList: true, characterData: true, subtree: true
      });
    }
    apply();
  }

  function build() {
    var app = document.getElementById('h3app');
    var side = document.getElementById('side');
    var top = document.querySelector('.h3-side-top');
    var nodes = document.querySelector('.h3-side-nodes');
    if (!app || !side || !top || !nodes || top.querySelector('.h3-side-caret')) return;

    injectStyle();
    app.classList.remove('side-min');
    app.classList.add('side-drop');

    var panel = dockAssetPanel(side);
    var select = buildTabs(app, side, panel);
    var api = buildDropdown(top);
    buildHead(side, top, select);
    var input = buildSearch(nodes);
    buildFoot(side, app);
    watchList(input);

    // 恢复上次状态：折叠 + 当前 tab（用户口径：左侧缩放后刷新要保持在原来的样子）
    var saved = readState();
    if (saved.fold) app.classList.add('side-drop-fold');
    select(saved.tab === 'assets' ? 'assets' : 'canvas');

    // 画布改名 / 载入完成都要把面包屑拉回来；在资产 tab 下不覆盖「资产库」
    watchTitle();

    window.__sideDropdown = api;
    window.__sideDropdown.selectTab = select;
  }

  function watchTitle() {
    var titleEl = document.getElementById('canvasTitle');
    if (titleEl) titleEl.addEventListener('input', syncCrumb);
    var meta = document.getElementById('canvasMeta');
    if (meta && window.MutationObserver) {
      // 基线 render() 回来才写 #canvasMeta（「N 个节点 · N 段」），这是载入完成的现成信号
      new MutationObserver(syncCrumb).observe(meta, {
        childList: true, characterData: true, subtree: true
      });
    }
    // 兜底：信号万一没触发，首屏几秒内补几次，读到真名就停
    var n = 0;
    var t = setInterval(function () {
      syncCrumb();
      n += 1;
      if (n >= 12 || (titleEl && titleEl.value && titleEl.value !== '未命名画布')) clearInterval(t);
    }, 400);
  }

  function start() {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', function () { setTimeout(build, 0); });
    } else {
      setTimeout(build, 0);
    }
  }
  start();
})();
