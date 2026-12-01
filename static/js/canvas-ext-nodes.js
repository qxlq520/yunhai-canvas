/* 画布补丁：把「自己上传的节点类型」挂进「添加节点」菜单，并按声明渲染卡片。
 *
 * 基线（h3-canvas.js）的添加节点菜单是写死的六项，类型目录里的扩展类型它一个都不认；
 * 类型声明本身早就有地方放（data/canvas-node-types/*.json，或插件 manifest.nodes，
 * 或画布文档自带），缺的只是「上架」这一步。这份补丁补三件事，一行基线都不动：
 *
 *   1. 菜单：往 .h3-createmenu 里追加一组「自定义」，条目来自 /api/canvas/node-types
 *      里 source 非 builtin 的类型；末尾一条「上传节点类型…」，选一个 .json 直接装。
 *   2. 卡片：声明里写 x-render=markdown 的类型，卡片正文按 Markdown 渲染
 *      （源码仍存在节点的 prompt 字段，面板里改字，卡片实时重画）。
 *   3. 面板：这类节点没有模型/画幅/参考图，把不相关的工具条和参考条收起来，
 *      标题改成类型名 —— 否则用户会以为它是内置的图片生成节点。
 *
 * 关掉：window.__extNodes.off = true。
 */
(function () {
  'use strict';

  var CSS_HREF = '/static/css/canvas-ext-nodes.css?v=' + (window.__ASSET_V__ || '');
  var SAMPLE = '# 新节点\n\n双击卡片写正文。\n\n- 支持 **粗体**、*斜体*、`行内代码`\n- 支持 `# 标题`、列表、引用、代码块';

  /* 基线「添加节点」菜单写死六项，每项都配一个专用创建函数（带默认模型/画幅）：
     video→minimax、image-gen/image-edit→image、prompt→prompt、audio→voice、
     上传素材→image；output 是汇总节点，菜单里没有。
     这五个 id 已经由基线负责上架，别再重复一次；**其余内置 id（以后新增的）
     和扩展类型一样，进「自定义」组用通用创建函数建** —— 否则往 node_types.json
     里加一条新类型，菜单上什么都不会出现。 */
  var ON_BASELINE_MENU = { image: 1, minimax: 1, voice: 1, prompt: 1, output: 1 };

  var en = {
    off: false,
    ready: false,
    types: {},          /* typeId -> 扩展类型声明 */
    disabled: {},       /* typeId -> {label, at}：被禁用（文件在、不上架）的类型 */
    problems: [],
    warnings: [],       /* 声明里「能装上、但界面不按预期生效」的项（不拦安装） */
    reload: load,
    create: createNode,
    decorate: function () { decorate(); },
    open: pickTypeFile,
    list: function () { return Object.keys(en.types).map(function (id) { return en.types[id]; }); },
    /* 给别的补丁问一句「这个类型是不是纯展示节点」（dock 要靠它放行素材卡判定） */
    isPlain: function (typeId) {
      var decl = en.types[String(typeId || '')];
      return !!decl && displayOnly(decl);
    },
    /* 给别的补丁问一句「这个类型是不是被我禁用了」：禁用的类型不在 types 里，
     * 卡片会被基线当未知类型画成空图 —— 谁需要提示用户就查这里。 */
    isOff: function (typeId) { return !!en.disabled[String(typeId || '')]; },
    /* 这个类型要不要「提示词」：声明里有 prompt 字段才算（笔记卡的正文就是 prompt）。
     * 没声明的类型一律不认 —— 与其猜「kind=gen 应该有词」，不如让声明自己讲。 */
    takesPrompt: function (typeId) {
      var decl = en.types[String(typeId || '')];
      if (!decl) return false;
      return (decl.fields || []).some(function (f) { return f && f.key === 'prompt'; });
    },
    /* 工具型自定义节点：有 runtime.driver（能跑），但没有提示词语义。
     * 合成台就是这一类 —— 坞里不该出现「这一镜要发生什么…」的输入框，
     * 更不该挂着生图模型档位（2026-11-20 用户截图：「视频合成节点怎么底下还有生成图片的」）。
     * 判据只看声明，不看 type id 前缀：以后加导出/批处理节点自动适用。 */
    isTool: function (typeId) {
      var decl = en.types[String(typeId || '')];
      return !!decl && !!(decl.runtime && decl.runtime.driver) && !en.takesPrompt(typeId);
    }
  };
  window.__extNodes = en;

  function h3() { return window.__h3 || null; }
  function stateOf() { var x = h3(); return x && x.state ? x.state : null; }
  function nodeById(id) {
    var st = stateOf();
    if (!st || !Array.isArray(st.nodes)) return null;
    for (var i = 0; i < st.nodes.length; i += 1) {
      if (st.nodes[i] && String(st.nodes[i].id) === String(id)) return st.nodes[i];
    }
    return null;
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function toast(msg, bad) {
    var x = h3();
    if (x && x.toast) x.toast(msg, bad);
    else console.warn('[ext-nodes] ' + msg);
  }
  function hash(s) {
    var h = 5381;
    for (var i = 0; i < s.length; i += 1) h = ((h << 5) + h + s.charCodeAt(i)) & 0x7fffffff;
    return h.toString(36);
  }

  function injectCss() {
    if (document.querySelector('link[data-en-css]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_HREF;
    link.setAttribute('data-en-css', '1');
    document.head.appendChild(link);
  }

  /* ------------------------------------------------------------ 目录 */

  function load() {
    /* 两份数据缺一不可：类型目录决定「能建什么」，禁用清单决定「哪些装了但不给建」。
       分开取是刻意的 —— 禁用状态归 node-type-pack 管（卸载/禁用/恢复都在那一组接口），
       类型目录是归一化后的渲染契约，不掺运行态。任一失败都退回空表，画布照旧。 */
    var typesP = fetch('/api/canvas/node-types')
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; });
    var packP = fetch('/api/canvas/node-type-pack')
      .then(function (res) { return res.ok ? res.json() : null; })
      .catch(function () { return null; });
    return Promise.all([typesP, packP]).then(function (res) {
        var data = res[0];
        var pack = res[1];
        var types = {};
        ((data && data.types) || []).forEach(function (item) {
          if (!item || !item.id) return;
          if (item.external) return;               /* 没有定义的兜底描述，不给上架 */
          if (item['x-menu'] === false) return;    /* 显式要求不进菜单 */
          /* 内置类型里，基线菜单已经有的五项跳过（它们有专用创建函数）；
             基线没接的新内置类型照常上架，别让「往目录里加一条」变成静默消失。 */
          if (item.source === 'builtin' && ON_BASELINE_MENU[item.id]) return;
          types[item.id] = item;
        });
        var off = {};
        ((pack && pack.disabled) || []).forEach(function (row) {
          if (row && row.id) off[row.id] = row;
        });
        /* 目录里已经有定义的类型不该同时在「已禁用」里（禁用清单是持久化的，
           文件被删掉后 describe 也看不到它，但清单可能还没清）——以目录为准。 */
        Object.keys(off).forEach(function (id) {
          if (types[id]) delete off[id];
        });
        en.types = types;
        en.disabled = off;
        en.problems = (data && data.problems) || [];
        en.warnings = (data && data.warnings) || [];
        en.ready = true;
        injectCss();
        paintMenu(true);
        decorate();
        reportWarnings();
      })
      .catch(function () { /* 目录不可用：不接管，画布照旧 */ });
  }

  /* 声明「能装上、但界面上不会按预期生效」的地方（分组写错、字段没被引用……）。
     以前这类问题完全静默 —— 分组写成 ui.groups 的结果是参数区一个控件都没有，
     problems 里却空空如也。这里只在首次加载时提示一次，详情进控制台，不打扰操作。 */
  function reportWarnings() {
    var warns = (en.warnings || []).filter(function (row) { return row && row.level === 'warn'; });
    if (!warns.length) return;
    if (window.console && console.warn) {
      console.warn('[ext-nodes] 节点类型声明有 ' + warns.length + ' 处不会按预期生效：', warns);
    }
    if (window.__extWarned) return;
    window.__extWarned = 1;
    var ids = {};
    warns.forEach(function (row) { if (row.id) ids[row.id] = 1; });
    var names = Object.keys(ids).join('、');
    toast('有 ' + warns.length + ' 处节点声明不会按预期生效（'
      + names + '），详情见控制台', true);
  }

  /* 安装接口回的是 {typeId: [行]}，摊平成 warn 级的一列方便提示。 */
  function flatWarnings(bag) {
    var out = [];
    Object.keys(bag || {}).forEach(function (id) {
      (bag[id] || []).forEach(function (row) {
        if (row && row.level === 'warn') out.push({ id: id, message: row.message });
      });
    });
    return out;
  }

  /* 菜单 */

  function ico(item) {
    var name = String(item['x-icon'] || 'text');
    var paths = {
      text: 'M4 6h16M4 12h10M4 18h13',
      note: 'M6 3h9l4 4v14H6zM14 3v5h5M9 13h6M9 17h4',
      image: 'M3 4h18v16H3zM8.5 10a1.6 1.6 0 100-3.2 1.6 1.6 0 000 3.2M4 17l5-4 4 3 3-2 4 3'
    };
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
      + '<path d="' + (paths[name] || paths.text) + '"/></svg>';
  }

  function groupHtml() {
    var ids = Object.keys(en.types).sort();
    var offIds = Object.keys(en.disabled).sort();
    var html = '<div class="h3-cm-hint en-cm-hint">自定义</div>';
    ids.forEach(function (id) {
      var item = en.types[id];
      /* 只有本机扩展目录里的类型能卸/能禁（删的、禁的都是磁盘上那个文件）；
         插件声明的随插件启停，文档自带的只在内存，都没有可操作的落点。
         插件类型要停用请走插件管理 —— 两套开关并存只会让人搞不清哪个生效。 */
      var local = String(item.source || '').indexOf('extension:') === 0;
      html += '<div class="en-cm-row">'
        + '<button type="button" class="en-cm-item" data-ext="' + esc(id) + '"'
        + ' title="' + esc(item.note || id) + '">'
        + ico(item) + '<span>' + esc(item.label || id) + '</span></button>'
        + (local
          ? '<button type="button" class="en-cm-act" data-ext-off="' + esc(id) + '"'
            + ' title="禁用：从菜单里收起来，文件保留，随时可恢复（已建的节点不删数据）"'
            + ' aria-label="禁用">⊘</button>'
            + '<button type="button" class="en-cm-del" data-ext-del="' + esc(id) + '"'
            + ' title="卸载：从本机删掉类型文件（已建的节点数据不丢）"'
            + ' aria-label="卸载">×</button>'
          : '')
        + '</div>';
    });
    /* 已禁用分组必须有：禁用的类型不在 types 里，不给这一组就再也恢复不回来了。 */
    if (offIds.length) {
      html += '<div class="h3-cm-hint en-cm-hint en-cm-hint-off">已禁用</div>';
      offIds.forEach(function (id) {
        var row = en.disabled[id] || {};
        html += '<div class="en-cm-row en-cm-row-off">'
          + '<button type="button" class="en-cm-item" data-ext-on="' + esc(id) + '"'
          + ' title="点一下恢复：' + esc(id) + '">'
          + ico({}) + '<span>' + esc(row.label || id) + '</span></button>'
          + '<button type="button" class="en-cm-del" data-ext-del="' + esc(id) + '"'
          + ' title="卸载：从本机删掉类型文件" aria-label="卸载">×</button>'
          + '</div>';
      });
    }
    html += '<button type="button" class="en-cm-item en-cm-import" data-ext-import="1"'
      + ' title="选一个节点类型 .json 装到本机（data/canvas-node-types/）">'
      + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">'
      + '<path d="M12 5v14M5 12h14"/></svg><span>上传节点类型…</span></button>';
    html += '<button type="button" class="en-cm-item en-cm-import" data-ext-tool="1"'
      + ' title="上传一个工具包 .zip：节点声明 + 本机 ffmpeg 配方，连线视频即可合成">'
      + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">'
      + '<path d="M12 3v12M7 10l5 5 5-5M4 20h16"/></svg><span>上传工具包(zip)…</span></button>';
    /* 装了才给导出：一台没装过类型的机器上没有可打包的东西，多一条按钮只会让人点空。
       已禁用的也算「装过」—— 文件在，导出照样把它带走（禁用不随包传播）。 */
    var total = ids.length + offIds.length;
    if (total) {
      html += '<button type="button" class="en-cm-item en-cm-import" data-ext-export="1"'
        + ' title="把本机装过的 ' + total + ' 个类型打包成一份 json，换台机器直接装">'
        + '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">'
        + '<path d="M12 5v11M7 12l5 5 5-5M5 20h14"/></svg>'
        + '<span>导出我的节点类型…</span></button>';
    }
    return html;
  }

  function menuEl() { return document.querySelector('.h3-createmenu'); }

  function paintMenu(force) {
    if (en.off) return;
    var menu = menuEl();
    if (!menu) return;
    var sig = Object.keys(en.types).sort().join(',')
      + '|' + Object.keys(en.disabled).sort().join(',');
    var box = menu.querySelector('.en-cm');
    var stale = !box || force || box.getAttribute('data-sig') !== sig;
    if (stale) {
      if (box) box.remove();
      box = document.createElement('div');
      box.className = 'en-cm';
      box.setAttribute('data-sig', sig);
      box.innerHTML = groupHtml();
      menu.appendChild(box);
      menu.classList.add('en-cm-host');
    }
    fitMenu(menu);
  }

  /* 基线按「六项约 260px 高」算菜单落点，加上自定义分组会溢出屏幕底部：
     量一次实际高度，超了就往上挪，别让最后一条「上传节点类型…」掉出视口。 */
  function fitMenu(menu) {
    var rect = menu.getBoundingClientRect();
    var over = rect.bottom - (window.innerHeight - 8);
    if (over <= 0) return;
    var top = parseFloat(menu.style.top || '0') - over;
    menu.style.top = Math.max(8, Math.round(top)) + 'px';
  }

  function closeMenu() {
    var menu = menuEl();
    if (menu) menu.hidden = true;
  }

  /* 菜单里的落点：把屏幕坐标换算成画布世界坐标。
     #world 的 transform 是 translate(view.x,view.y) scale(s)，
     所以世界坐标 = (屏幕点 - world 包围盒左上) / 缩放。 */
  function worldAt(clientX, clientY) {
    var st = stateOf();
    var world = document.getElementById('world');
    var s = (st && st.view && st.view.s) || 1;
    var left = 0, top = 0;
    if (world) { var r = world.getBoundingClientRect(); left = r.left; top = r.top; }
    return { x: (clientX - left) / s, y: (clientY - top) / s };
  }

  /* ------------------------------------------------------------ 建节点 */

  /* UUIDv4：旧的时间戳+3 位随机批量建节点会撞（2026-11-22 画布断头线事故） */
  function uuid4() {
    var c = window.crypto || {};
    if (typeof c.randomUUID === 'function') return c.randomUUID().replace(/-/g, '');
    var b = new Uint8Array(16);
    if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
    else for (var i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    return Array.from(b, function (x) { return x.toString(16).padStart(2, '0'); }).join('');
  }

  function newId(typeId) {
    var slug = String(typeId || 'node').replace(/[^a-z0-9]+/g, '-');
    return slug + '-' + uuid4();
  }

  function createNode(typeId, at) {
    var H = h3();
    var st = stateOf();
    if (!H || !st || !Array.isArray(st.nodes)) return null;
    var decl = en.types[String(typeId || '')];
    if (!decl) { toast('这个节点类型没装上：' + typeId, true); return null; }
    var size = Array.isArray(decl['x-size']) ? decl['x-size'] : [];
    var point = at || (H.boardCenter ? H.boardCenter() : { x: 0, y: 0 });
    /* nodeKind 决定「素材 / 生成」角标、坞的显隐、模型菜单能吃哪种产物。
       纯展示节点**一律按生成节点落地**：素材卡在坞里不出现（canvas-node-dock.js 的
       isAssetCard 直接 return），而笔记卡的正文就靠坞里那个提示词框编辑 ——
       标成 asset 等于把这个节点变成不可编辑。带 generate 能力 / runtime 的类型
       才按声明走：asset 就是素材，gen/media 就是生成节点。 */
    var isAsset = !displayOnly(decl)
      && (decl['x-nodekind'] === 'asset' || decl.kind === 'asset');
    var nodeKind = isAsset ? 'asset' : 'gen';
    var n = {
      id: newId(typeId),
      type: decl.id,
      x: Math.round(Number(point.x) || 0),
      y: Math.round(Number(point.y) || 0),
      nodeKind: nodeKind,
      title: String(decl.label || decl.id).slice(0, 24),
      prompt: String(decl['x-sample'] || SAMPLE),
      cardW: Number(size[0]) || 380,
      cardH: Number(size[1]) || 240
    };
    st.nodes.push(n);
    st.selId = n.id;
    if (H.render) H.render();
    if (H.scheduleSave) H.scheduleSave();
    if (H.openPanel) H.openPanel(n.id);
    setTimeout(function () { paintMenu(false); decorate(); }, 120);
    return n;
  }

  /* ------------------------------------------------------------ 卡片 */

  /* x-render → 绘制函数。加一种画法只在这里登记一行，decorate 不用改。
     没登记的取值不会静默失败：卡片空态会写「画法「xx」本机没有实现」，
     控制台只警告一次 —— 声明里拼错一个字母不该看起来像「功能没做」。 */
  var RENDERERS = { markdown: paintMarkdown };
  var warnedRender = {};

  function warnRender(render, decl) {
    if (warnedRender[render]) return;
    warnedRender[render] = 1;
    var known = Object.keys(RENDERERS).join(' / ') || '（无）';
    console.warn('[ext-nodes] 类型 ' + decl.id + ' 的 x-render「' + render
      + '」本机没有实现，已按空卡显示。已支持：' + known);
  }

  /* 「纯展示」= 不生成、也不跑外部任务。只有这类节点才收工具条、换面板标题；
     带 runtime.driver 的类型由 canvas-custom-node.js 接管参数区与提交，
     带 generate 能力的类型仍要留生成按钮 —— 别把以后的生成型扩展节点按笔记卡处理。 */
  function displayOnly(decl) {
    if (!decl) return false;
    if (decl.runtime && decl.runtime.driver) return false;
    var caps = decl.caps || [];
    for (var i = 0; i < caps.length; i += 1) {
      if (String(caps[i]) === 'generate') return false;
    }
    return true;
  }

  function decorate() {
    if (en.off) return;
    var st = stateOf();
    var layer = document.getElementById('nodeLayer');
    if (!st || !layer) return;
    var els = layer.querySelectorAll('.h3-node');
    for (var i = 0; i < els.length; i += 1) {
      var el = els[i];
      var n = nodeById(el.getAttribute('data-id') || el.dataset.id);
      if (!n) continue;
      var typeId = String(n.type || '');
      var decl = en.types[typeId];
      /* 被禁用（或已被卸载）的类型不在 en.types 里：不接管渲染、不接管面板，
         正是「禁用」要达到的效果。但要留一个标记说明「为什么它停了」——
         否则卡片退回基线空图卡，看起来像坏了而不是被关掉了。 */
      if (!decl) {
        el.classList.remove('h3-extnode');
        paintOffTag(el, en.disabled[typeId] ? typeId : '');
        continue;
      }
      paintOffTag(el, '');
      if (displayOnly(decl)) el.classList.add('h3-extnode');
      else el.classList.remove('h3-extnode');
      var render = String(decl['x-render'] || '').toLowerCase();
      if (render) {
        var paint = RENDERERS[render];
        if (paint) paint(el, n);
        else warnRender(render, decl);
      }
      paintPlaceholder(el, decl);
    }
    paintPanel();
    paintDock(st);
    paintFields();
  }

  /* 卡片上的「已禁用」角标。传空 typeId 就是撤掉标记。
     标签挂在 .h3-node 上（而不是 .h3-card 里），这样不受卡片淡化 opacity 的影响；
     但位置要落在卡片内部 —— 卡片上方还有一行标题，写死像素基线一改标题高度就错位，
     所以按 .h3-card 的 offsetTop/Left 现算。 */
  function paintOffTag(el, typeId) {
    var tag = el.querySelector('.en-off-tag');
    if (!typeId) {
      if (tag) tag.remove();
      el.classList.remove('h3-extoff');
      return;
    }
    el.classList.add('h3-extoff');
    if (!tag) {
      tag = document.createElement('span');
      tag.className = 'en-off-tag';
      tag.textContent = '已禁用';
      tag.title = '这个节点类型已被禁用：在「添加节点」菜单的「已禁用」分组里点它即可恢复。数据仍在这个画布里。';
      el.appendChild(tag);
    }
    var card = el.querySelector('.h3-card');
    tag.style.left = ((card ? card.offsetLeft : 0) + 8) + 'px';
    tag.style.top = ((card ? card.offsetTop : 0) + 8) + 'px';
  }

  /* 节点坞（canvas-node-dock.js）是另一套界面：它按内置节点给上传/模板/媒体工具，
     纯展示节点用不上。只打标记，不动它的 DOM 结构。 */
  function paintDock(st) {
    var dock = document.querySelector('.nd-dock');   /* 坞是 class 不是 id */
    if (!dock) return;
    var n = nodeById(st && st.selId);
    var decl = n && en.types[String(n.type || '')];
    if (decl && displayOnly(decl)) {
      if (dock.getAttribute('data-ext-type') !== decl.id) {
        dock.setAttribute('data-ext-type', decl.id);
        dock.setAttribute('data-ext-label', decl.label || decl.id);
      }
    } else if (dock.hasAttribute('data-ext-type')) {
      dock.removeAttribute('data-ext-type');
      dock.removeAttribute('data-ext-label');
    }
  }

  function paintMarkdown(el, n) {
    var media = el.querySelector('.h3-media');
    if (!media) return;
    var src = String(n.prompt || n.text || '');
    var sig = 'md|' + src.length + '|' + hash(src);
    if (media.getAttribute('data-en-sig') === sig) return;
    media.setAttribute('data-en-sig', sig);
    media.classList.add('en-doc');   /* 只有文档型卡片改成可滚动的版面 */
    media.innerHTML = '<div class="en-md">' + mdHtml(src) + '</div>'
      + '<span class="h3-tag tl en-md-tag">MD</span>';
  }

  /* 没有专门画法的扩展类型，基线会按图片卡画空态：一个相框 +「待生成图片」，
     用户会以为它坏了。这里只换空态里那行字（和图标），不动卡片结构；
     一旦它有了媒体，或声明了能用的 x-render，就不该再介入。 */
  function paintPlaceholder(el, decl) {
    if (!displayOnly(decl)) return;   /* 生成型节点保持基线的「待生成」文案 */
    var media = el.querySelector('.h3-media');
    if (!media || media.querySelector('.en-md')) return;
    var ph = media.querySelector('.h3-ph');
    if (!ph) return;
    var render = String(decl['x-render'] || '').toLowerCase();
    var text = render && !RENDERERS[render]
      ? '画法「' + render + '」本机没有实现'
      : String(decl['x-empty'] || ((decl.label || decl.id) + ' · 双击写正文'));
    var sig = 'ph|' + decl.id + '|' + text;
    if (ph.getAttribute('data-en-ph') === sig) return;
    ph.setAttribute('data-en-ph', sig);
    ph.innerHTML = ico(decl) + '<span>' + esc(text) + '</span>';
  }

  /* 面板：纯展示节点没有模型/画幅/参考图，别让内置那套工具条误导人。
     生成型 / 有 runtime 的扩展类型不动面板 —— 它们的参数区归 canvas-custom-node.js。 */
  function paintPanel() {
    if (en.off) return;
    var st = stateOf();
    var panel = document.getElementById('panel');
    if (!st || !panel || panel.hidden) return;
    var n = nodeById(st.panelId);
    var decl = n && en.types[String(n.type || '')];
    var plain = displayOnly(decl);
    var tools = document.getElementById('panelTools');
    var refs = document.getElementById('panelRefs');
    if (tools) tools.style.display = plain ? 'none' : '';
    if (refs) refs.style.display = plain ? 'none' : '';
    if (!plain) {
      var NF = window.__nodeFields;
      if (NF) NF.unmount('enFields');
      return;
    }
    var title = document.getElementById('panelTitle');
    if (title) {
      title.textContent = decl.label || decl.id;
      title.title = decl.id + '（自定义节点）';
    }
    var box = document.getElementById('promptBox');
    if (box && String(decl['x-render'] || '').toLowerCase() === 'markdown') {
      box.setAttribute('data-placeholder', '写 Markdown：卡片会照着渲染。');
    }
  }

  /* ------------------------------------------------------- 面板字段区
   * 声明里的 fields 只渲染 prompt 之外的项（prompt 归基线那个编辑框，
   * 出现两个输入口最坑）。渲染交给 canvas-node-fields.js —— 与带 runtime 的
   * 自定义节点同一份实现，控件类型与后端 FIELD_TYPES 一一对应，不再两边各写一套。
   */
  function paintFields() {
    var NF = window.__nodeFields;
    var st = stateOf();
    var n = st && (nodeById(st.panelId) || nodeById(st.selId));
    var decl = n && en.types[String(n.type || '')];
    if (!NF) return;
    if (!decl || !displayOnly(decl)) { NF.unmount('enFields'); return; }
    NF.mount('enFields', { decl: decl, node: n, className: 'en-fields' });
  }

  /* ------------------------------------------------------------ Markdown
   * 只认常见块级语法，先整体转义再套标签 —— 原文里的 HTML 一律当文字，
   * 链接只放行 http(s)。够卡片预览用，不做完整 CommonMark。 */

  function inline(s) {
    var out = esc(s);
    out = out.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    out = out.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
    out = out.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
    out = out.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\w)/g, '$1<i>$2</i>');
    out = out.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return out;
  }

  function mdHtml(src) {
    var lines = String(src == null ? '' : src).replace(/\r\n?/g, '\n').split('\n');
    var out = [];
    var para = [];
    var i = 0;
    function flush() {
      if (para.length) { out.push('<p>' + para.join('<br>') + '</p>'); para = []; }
    }
    while (i < lines.length) {
      var line = lines[i];
      if (/^\s*```/.test(line)) {
        flush();
        var fence = [];
        i += 1;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { fence.push(lines[i]); i += 1; }
        i += 1;
        out.push('<pre><code>' + esc(fence.join('\n')) + '</code></pre>');
        continue;
      }
      if (/^\s*$/.test(line)) { flush(); i += 1; continue; }
      var head = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/);
      if (head) {
        flush();
        var lv = Math.min(4, head[1].length);
        out.push('<h' + lv + '>' + inline(head[2].trim()) + '</h' + lv + '>');
        i += 1;
        continue;
      }
      if (/^\s{0,3}([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) { flush(); out.push('<hr>'); i += 1; continue; }
      if (/^\s{0,3}>/.test(line)) {
        flush();
        var quote = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) {
          quote.push(inline(lines[i].replace(/^\s{0,3}>\s?/, '')));
          i += 1;
        }
        out.push('<blockquote>' + quote.join('<br>') + '</blockquote>');
        continue;
      }
      if (/^\s{0,6}[-*+]\s+/.test(line)) {
        flush();
        var items = [];
        while (i < lines.length && /^\s{0,6}[-*+]\s+/.test(lines[i])) {
          items.push('<li>' + inline(lines[i].replace(/^\s{0,6}[-*+]\s+/, '')) + '</li>');
          i += 1;
        }
        out.push('<ul>' + items.join('') + '</ul>');
        continue;
      }
      if (/^\s{0,6}\d+[.)]\s+/.test(line)) {
        flush();
        var oitems = [];
        while (i < lines.length && /^\s{0,6}\d+[.)]\s+/.test(lines[i])) {
          oitems.push('<li>' + inline(lines[i].replace(/^\s{0,6}\d+[.)]\s+/, '')) + '</li>');
          i += 1;
        }
        out.push('<ol>' + oitems.join('') + '</ol>');
        continue;
      }
      para.push(inline(line));
      i += 1;
    }
    flush();
    if (!out.length) out.push('<p class="en-md-empty">空节点：双击卡片写正文</p>');
    return out.join('');
  }

  /* ------------------------------------------------------------ 上传类型 */

  function pickTypeFile() {
    var input = document.createElement('input');
    input.type = 'file';
    input.accept = '.json,application/json';
    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) return;
      file.text().then(function (text) {
        var doc;
        try { doc = JSON.parse(text); }
        catch (err) { throw new Error('不是合法 JSON：' + err.message); }
        return fetch('/api/canvas/node-type-pack/install', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(doc)
        }).then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            if (!res.ok) {
              var detail = data.detail || {};
              var why = (detail.rejected || []).map(function (row) {
                return (row.id || '') + '：' + (row.reason || '');
              }).join('；');
              throw new Error(detail.message || why || ('HTTP ' + res.status));
            }
            return data;
          });
        }).then(function (data) {
          var ids = (data.installed || []).join('、');
          var left = (data.rejected || []).length;
          toast('已装上：' + ids + (left ? '（另有 ' + left + ' 条没通过）' : ''));
          /* 装了不等于生效：分组引用错、字段没被任何分组收进去，都会让参数区缺项。
             这些不拦安装，但必须当场说，别等用户自己发现「我写的没出现」。 */
          var warn = flatWarnings(data.warnings);
          if (warn.length) {
            setTimeout(function () {
              toast('注意：有 ' + warn.length + ' 处不会按预期生效 —— '
                + warn[0].message, true);
            }, 900);
          }
          return load();
        });
      }).catch(function (err) {
        toast('安装失败：' + (err && err.message || err), true);
      });
    });
    input.click();
  }

  /* 上传「画布工具包」zip：包里是节点声明 + 声明式 ffmpeg 配方，
     装完画布就多一个自带工具的节点（连线视频 → 本机合成，不依赖 ComfyUI）。 */
  function pickToolPack() {
    var input = document.createElement('input');
    input.type = 'file';
    input.accept = '.zip,application/zip';
    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) return;
      var fd = new FormData();
      fd.append('file', file);
      toast('正在安装工具包…');
      fetch('/api/canvas/tools/install', { method: 'POST', body: fd })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            if (!res.ok) {
              var detail = data.detail || {};
              throw new Error(detail.message || detail || ('HTTP ' + res.status));
            }
            return data;
          });
        })
        .then(function (data) {
          toast('已装工具：' + (data.name || data.installed)
            + (data.node_disabled
              ? '。注意：这个类型此前被禁用，需到「已禁用」分组里恢复才能用'
              : '。菜单里新增入口，可直接使用'));
          return load();
        })
        .catch(function (err) {
          toast('安装失败：' + (err && err.message || err), true);
        });
    });
    input.click();
  }

  /* 把本机装过的类型打包带走：换台机器、或者把一整套自制节点发给同事，
     不用一个个翻 data/canvas-node-types/。导出的是原始声明（note / x- 键都在），
     装回去与原来逐字一致。 */
  function packName() {
    var d = new Date();
    var p = function (n) { return String(n).padStart(2, '0'); };
    return 'canvas-node-types-' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '.json';
  }

  function exportPack() {
    fetch('/api/canvas/node-type-pack/export')
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (doc) {
          if (res.ok) return doc;
          var detail = doc.detail || {};
          throw new Error(detail.message || ('HTTP ' + res.status));
        });
      })
      .then(function (doc) {
        var types = (doc && doc.types) || [];
        if (!types.length) { toast('本机还没装过节点类型', true); return; }
        var body = JSON.stringify(
          { format: doc.format, version: doc.version, types: types }, null, 2);
        if (window.TingyinSave) {
          window.TingyinSave.text(body, packName());
        } else {
          var blob = new Blob([body], { type: 'application/json' });
          var url = URL.createObjectURL(blob);
          var a = document.createElement('a');
          a.href = url;
          a.download = packName();
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
        }
        toast('已导出 ' + types.length + ' 个节点类型');
      })
      .catch(function (err) {
        toast('导出失败：' + (err && err.message || err), true);
      });
  }

  /* 禁用 / 恢复：都不动磁盘上的文件，只改一份清单。
   * 禁用的效果是「菜单里不出现 + 已有节点不再被接管（不会自动执行）」，
   * 与卸载的区别只在于文件还在不在 —— 所以恢复一次就全回来，没有副作用。 */
  function toggleType(id, off) {
    var row = en.types[id] || en.disabled[id] || {};
    var name = row.label || id;
    fetch('/api/canvas/node-type-pack/' + encodeURIComponent(id)
      + (off ? '/disable' : '/enable'), { method: 'POST' })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (res.ok) return data;
          var detail = data.detail || {};
          throw new Error(detail.message || ('HTTP ' + res.status));
        });
      })
      .then(function () {
        toast(off ? ('已禁用 ' + name + '（文件保留，随时可恢复）') : ('已恢复 ' + name));
        return load();
      })
      .catch(function (err) {
        toast((off ? '禁用' : '恢复') + '失败：' + (err && err.message || err), true);
      });
  }

  function uninstallType(id) {
    var decl = en.types[String(id || '')] || en.disabled[String(id || '')] || {};
    var name = decl.label || id;
    var note = '类型文件会从本机删除（工具包还会连带删掉它的配方）。'
      + '已建的节点会变成「本机没有定义」：数据不丢、导出仍带着类型，重新装上就好。'
      + '想暂时停用又不想删文件，用 ⊘ 禁用。';
    var ask = window.siteConfirm
      ? window.siteConfirm({ title: '卸载节点类型', message: '卸载「' + name + '」？',
                             note: note, okText: '卸载' })
      : Promise.resolve(window.confirm('卸载「' + name + '」？\n' + note));
    ask.then(function (ok) {
      if (!ok) return null;
      return fetch('/api/canvas/node-type-pack/' + encodeURIComponent(id), { method: 'DELETE' })
        .then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) {
            if (res.ok) return data;
            var detail = data.detail || {};
            throw new Error(detail.message || ('HTTP ' + res.status));
          });
        })
        .then(function (data) {
          var tools = (data && data.removed_tools) || [];
          toast('已卸载 ' + name + (tools.length ? '（连带 ' + tools.length + ' 个工具包配方）' : ''));
          return load();
        });
    }).catch(function (err) {
      toast('卸载失败：' + (err && err.message || err), true);
    });
  }

  /* ------------------------------------------------------------ 接线 */

  /* 菜单是基线的点击处理先跑（它只认 data-new，认不出就 return），
     这里在 document 上补一刀，只接自己的按钮。 */
  document.addEventListener('click', function (ev) {
    if (en.off) return;
    var target = ev.target;
    if (!target || !target.closest) return;
    var del = target.closest('[data-ext-del]');
    if (del) {
      ev.preventDefault();
      ev.stopPropagation();      /* 别让这一下顺带把节点建出来 */
      closeMenu();
      uninstallType(del.getAttribute('data-ext-del'));
      return;
    }
    /* 禁用 / 恢复必须排在 data-ext 之前判：data-ext-off / data-ext-on 是另一个属性，
       closest('[data-ext]') 不会误命中，但先判能保证将来加 `data-ext-*` 时不出错。 */
    var offBtn = target.closest('[data-ext-off]');
    if (offBtn) {
      ev.preventDefault();
      ev.stopPropagation();
      closeMenu();
      toggleType(offBtn.getAttribute('data-ext-off'), true);
      return;
    }
    var onBtn = target.closest('[data-ext-on]');
    if (onBtn) {
      ev.preventDefault();
      ev.stopPropagation();
      closeMenu();
      toggleType(onBtn.getAttribute('data-ext-on'), false);
      return;
    }
    if (target.closest('[data-ext-export]')) {
      ev.preventDefault();
      closeMenu();
      exportPack();
      return;
    }
    if (target.closest('[data-ext-import]')) {
      ev.preventDefault();
      closeMenu();
      pickTypeFile();
      return;
    }
    if (target.closest('[data-ext-tool]')) {
      ev.preventDefault();
      closeMenu();
      pickToolPack();
      return;
    }
    var btn = target.closest('[data-ext]');
    if (!btn) return;
    ev.preventDefault();
    var menu = btn.closest('.h3-createmenu');
    var rect = menu ? menu.getBoundingClientRect() : null;
    var point = worldAt(rect ? rect.left + 8 : ev.clientX, rect ? rect.top : ev.clientY);
    closeMenu();
    createNode(btn.getAttribute('data-ext'), point);
  });

  /* 菜单、节点层、面板都是基线在画，用 DOM 变更当信号，40ms 合并一次 */
  var pending = 0;
  function schedule() {
    if (pending) return;
    pending = setTimeout(function () { pending = 0; paintMenu(false); decorate(); }, 40);
  }
  var observer = new MutationObserver(schedule);
  observer.observe(document.body, {
    childList: true, subtree: true
  });

  /* ---------------------------------------------------------- 导出带上类型 */

  /* 基线 buildCanvasDocument()（h3-canvas.js:6296）写的是 v1 文档，没有 nodeTypes：
   * 「导出画布」得到的 JSON 拿到别的机器上，自定义类型节点会退回一张空图卡。
   * 这里接管这个按钮，自己组一份字段相同的文档、多带一个 nodeTypes 段。
   * 只在「画布里真的用到非内置类型」时接管；其余情况一律让基线原样导出，
   * 免得把一份复刻实现的风险摊到所有画布上。
   */

  function asStr(v) { return v == null ? '' : String(v); }
  function asNum(v, d) { var n = Number(v); return Number.isFinite(n) ? n : d; }
  function guessKind(url) {
    var u = String(url || '').split('?')[0].toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(u)) return 'video';
    if (/\.(mp3|wav|m4a|aac|ogg|flac)$/.test(u)) return 'audio';
    return 'image';
  }
  function mediaUrl(it) {
    if (!it) return '';
    if (typeof it === 'string') return it;
    return it.url || it.path || it.src || '';
  }

  /* 以下四个 normalize* 逐字复刻基线同名函数（6229-6274）：导出的文档结构必须与
     基线一致，两边改一边就会漂 —— 动这里之前先看基线那几行。 */
  function normalizeNode(raw, usedIds) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    var node = {};
    Object.keys(raw).forEach(function (k) { node[k] = raw[k]; });
    var base = asStr(node.id).trim() || 'node';
    var id = base, i = 2;
    while (usedIds[id]) id = base + '-' + i++;
    usedIds[id] = 1;
    node.id = id;
    if (typeof node.type !== 'string' || !node.type.trim()) node.type = 'image';
    node.x = asNum(node.x, 0);
    node.y = asNum(node.y, 0);
    node.w = Math.max(60, asNum(node.w, 332));
    node.h = Math.max(50, asNum(node.h, 244));
    if (!Array.isArray(node.images)) node.images = [];
    if (Array.isArray(node.history)) {
      node.history = node.history.filter(function (x) { return x && typeof x === 'object'; });
    }
    if (Array.isArray(node.segments)) {
      node.segments = node.segments.filter(function (x) { return x && typeof x === 'object'; });
      node.segments.forEach(function (s) { if (!Array.isArray(s.results)) s.results = []; });
    }
    return node;
  }

  function normalizeConns(raw, ids) {
    var out = [], seen = {}, used = {};
    (Array.isArray(raw) ? raw : []).forEach(function (c, i) {
      if (!c || typeof c !== 'object') return;
      var from = asStr(c.from), to = asStr(c.to);
      if (!ids[from] || !ids[to] || from === to) return;
      var key = from + '>' + to;
      if (seen[key]) return;
      seen[key] = 1;
      var id = asStr(c.id).trim();
      if (!id || used[id]) id = 'conn_' + (i + 1);
      while (used[id]) id += '_';
      used[id] = 1;
      var item = {};
      Object.keys(c).forEach(function (k) { item[k] = c[k]; });
      item.id = id;
      item.from = from;
      item.to = to;
      out.push(item);
    });
    return out;
  }

  function viewportOf(raw) {
    var v = raw && typeof raw === 'object' ? raw : {};
    var s = asNum(v.s, 1);
    return { x: asNum(v.x, 90), y: asNum(v.y, 90), s: Math.min(4, Math.max(0.1, s)) };
  }

  function collectAssets(nodes) {
    var map = {}, order = [];
    function add(url, kind, name) {
      var u = String(url || '').trim();
      if (!u || /^data:/i.test(u)) return;
      if (!map[u]) { map[u] = { url: u, kind: kind || guessKind(u), name: String(name || '') }; order.push(u); }
    }
    (nodes || []).forEach(function (n) {
      (n.images || []).forEach(function (m) { if (m && typeof m === 'object') add(mediaUrl(m), m.kind, m.name); });
      (n.history || []).forEach(function (m) { if (m && typeof m === 'object') add(m.url, m.kind, m.name); });
      (n.segments || []).forEach(function (s) {
        var list = Array.isArray(s.results) ? s.results.slice() : [];
        if (s.result) list.unshift(s.result);
        list.forEach(function (r) { if (r && typeof r === 'object') add(r.url || r.path, r.kind, r.name); });
      });
    });
    return order.map(function (u) { return map[u]; });
  }

  /* 画布用到的「非内置」类型声明。目录里没有定义的类型（别人机器上的私有类型）
     不凭空编 —— 后端 embed() 会把它标成 external；内置类型不写，本仓库的
     node_types.json 就是权威。 */
  function exportTypes(nodes) {
    var std = window.__nodeStd;
    if (!std || !std.ready || !std.types) return [];
    var seen = {}, out = [];
    (nodes || []).forEach(function (n) {
      var id = n && n.type ? String(n.type) : '';
      if (!id || seen[id]) return;
      seen[id] = 1;
      var row = std.types[id];
      if (!row || row.source === 'builtin' || row.external) return;
      var copy = {};
      Object.keys(row).forEach(function (k) { if (k !== 'source') copy[k] = row[k]; });
      out.push(copy);
    });
    return out;
  }

  function buildDoc() {
    var st = stateOf();
    if (!st || !Array.isArray(st.nodes)) return null;
    var types = exportTypes(st.nodes);
    if (!types.length) return null;
    var usedIds = {}, nodes = [];
    st.nodes.forEach(function (n) {
      var item = normalizeNode(n, usedIds);
      if (item) nodes.push(item);
    });
    var canvas = st.canvas && typeof st.canvas === 'object' ? st.canvas : {};
    return {
      format: 'infinite-canvas',
      version: 1,
      kind: 'h3',
      exported_at: new Date().toISOString(),
      generator: { app: 'yunhai-canvas', surface: 'h3' },
      canvas: {
        title: String(st.title || canvas.title || '未命名画布').trim() || '未命名画布',
        icon: String(canvas.icon || '🎬'),
        viewport: viewportOf(st.view),
        settings: (canvas.settings && typeof canvas.settings === 'object') ? canvas.settings : {}
      },
      nodes: nodes,
      connections: normalizeConns(st.connections, (function () {
        var m = {};
        nodes.forEach(function (n) { m[n.id] = 1; });
        return m;
      })()),
      assets: collectAssets(nodes),
      nodeTypes: types
    };
  }

  function exportName(title) {
    var base = String(title || 'canvas').trim()
      .replace(/[\\/:*?"<>|\s]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .slice(0, 60) || 'canvas';
    var d = new Date();
    var p = function (n) { return String(n).padStart(2, '0'); };
    return base + '-' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate())
      + '-' + p(d.getHours()) + p(d.getMinutes()) + '.canvas.json';
  }

  function saveDoc(doc) {
    var body = JSON.stringify(doc, null, 2);
    if (window.TingyinSave) {
      window.TingyinSave.text(body, exportName(doc.canvas.title));
    } else {
      var blob = new Blob([body], { type: 'application/json' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = exportName(doc.canvas.title);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
    }
    toast('已导出 ' + doc.nodes.length + ' 个节点 · ' + doc.connections.length
      + ' 条连线 · 含 ' + doc.nodeTypes.length + ' 个自定义类型');
  }

  /* 捕获阶段拦下来：基线在 document 冒泡阶段接这个按钮，走到这里就先被我们截住，
     它那个 exportCanvasFile() 不会再跑第二遍。其余情况（没扩展类型、组装抛错）
     直接返回，交给基线，行为与改动前完全一致。 */
  document.addEventListener('click', function (ev) {
    if (en.off) return;
    var t = ev.target;
    var btn = t && t.closest ? t.closest('[data-act="export-canvas"]') : null;
    if (!btn) return;
    var doc = null;
    try {
      doc = buildDoc();
    } catch (err) {
      doc = null;
    }
    if (!doc) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    var more = document.getElementById('moreMenu');
    if (more) more.classList.remove('open');
    try {
      saveDoc(doc);
    } catch (err) {
      toast('导出失败：' + err.message, true);
    }
  }, true);

  en.exportDoc = buildDoc;

  /* ---------------------------------------------------------- 导入先登记类型 */

  /* 基线的 importCanvasFile()（h3-canvas.js:6386）走「前端建画布」那条路，
     parseCanvasDocument() 只认节点数据，文件里的 nodeTypes 会被丢掉 ——
     从别人机器导进来的笔记卡，本机没装类型就退回空图卡。

     这里不回退、不改基线：捕获到 change 先把事件截住，把文件里的 nodeTypes
     交给后端登记（只在内存），再把同一个文件放回 input、重放一次 change，
     让基线照着原来的流程跑完整个导入。登记失败也照样重放，最差只是回到
     改动前的表现，不会挡住宿主。 */
  var replaying = false;
  document.addEventListener('change', function (ev) {
    if (en.off || replaying) return;
    var input = ev.target;
    if (!input || input.id !== 'importCanvasFile') return;
    var file = input.files && input.files[0];
    if (!file || typeof file.text !== 'function') return;
    ev.stopImmediatePropagation();
    ev.preventDefault();
    file.text().then(function (text) {
      var types = null;
      try {
        var doc = JSON.parse(text);
        types = doc && doc.nodeTypes;
      } catch (err) {
        types = null;
      }
      if (!Array.isArray(types) || !types.length) return null;
      return fetch('/api/canvas/node-type-pack/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ types: types })
      }).catch(function () { return null; });
    }).catch(function () { /* 读不出来：交给基线，它会报「JSON 解析失败」 */ })
      .then(function () {
        try {
          var dt = new DataTransfer();
          dt.items.add(file);
          input.files = dt.files;
        } catch (err) { /* 放不回去就只剩空文件，基线会提示导入失败 */ }
        replaying = true;
        try {
          input.dispatchEvent(new Event('change', { bubbles: true }));
        } finally {
          replaying = false;
        }
      });
  }, true);

  load();
})();
