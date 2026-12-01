/*!
 * 云海：本版本独有的收口脚本（只读 DOM，不改 h3-canvas.js 的结构）。
 *
 * 画布界面沿用统一基线（补丁层见 AGENTS.md 第 2 节登记），这里只做三件事：
 *   1. 顶栏版本徽标：版本号统一由 /api/status 提供，前端不另存常量；
 *   2. 给 <html> 打 edition 标记，方便样式与本版本其它脚本识别；
 *   3. 侧栏补一个「资产管理」入口（h3.html 与完整版共用导航结构，不在静态文件里加分叉）。
 * 生成入口不再隐藏：后端已实装本地 ComfyUI / H3 引擎 / 模型接入登记的厂商，
 * 真正没实现的（提示词改写、AI 助手）会回 501 并带中文原因，交给画布自己提示。
 */
(function () {
'use strict';

const TITLE = '生成走本地 ComfyUI（H3 引擎 + 通用工作流）或模型接入登记的厂商';

function tagEdition() {
  var host = document.querySelector('.h3-top-right');
  if (!host || document.getElementById('editionTag')) return;
  var tag = document.createElement('span');
  tag.id = 'editionTag';
  tag.className = 'h3-pill';
  tag.textContent = '画布版';
  tag.title = TITLE;
  tag.style.cssText = 'font-size:11px;opacity:.62;';
  host.appendChild(tag);
  loadAbout(tag);
}

function loadAbout(tag) {
  fetch('/api/status', { headers: { 'Accept': 'application/json' } })
    .then(function (res) { return res.json(); })
    .then(function (info) {
      if (!info) return;
      var ver = info.version ? ' v' + info.version : '';
      tag.textContent = '画布版' + ver;
      var gen = info.generation ? '\n生成通道：已开启' : '\n生成通道：已关闭（SIMPLE_GENERATION_ENABLED=0）';
      tag.title = TITLE + gen;
    })
    .catch(function () { });
}

/* 侧栏「资产管理」入口：画布右键「保存到我的资产」写进去的东西在这里看。 */
function addAssetNav() {
  var scroll = document.querySelector('.h3-side-scroll');
  if (!scroll || document.getElementById('assetNav')) return;
  var btn = document.createElement('button');
  btn.id = 'assetNav';
  btn.className = 'h3-nav';
  btn.title = '资产管理（只收手动保存的素材）';
  btn.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
    + '<path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z"/></svg>'
    + '<span>资产管理</span>';
  btn.onclick = function () { location.href = '/asset-manager.html'; };
  var listBtn = scroll.querySelector('[data-act="nav-list"]');
  if (listBtn && listBtn.parentNode === scroll) {
    listBtn.parentNode.insertBefore(btn, listBtn.nextSibling);
  } else {
    scroll.insertBefore(btn, scroll.firstChild);
  }
}

function boot() {
  document.documentElement.dataset.storyboardEdition = 'simple';
  tagEdition();
  addAssetNav();
  if (document.body) {
    // 面板/菜单是按需重建的；只兜底补回导航入口，不做任何隐藏
    new MutationObserver(addAssetNav).observe(document.body, { childList: true, subtree: true });
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}
})();
