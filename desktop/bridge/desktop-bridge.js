/*!
 * 桌面壳桥接层（由壳通过 initialization_script 注入到每个页面）。
 *
 * 设计原则：**没有壳时什么都不做**。
 * 浏览器里 window.__TAURI_INTERNALS__ 不存在，脚本立刻返回，
 * __TINGYIN_CANVAS_DESKTOP__ 保持 undefined，页面走原有分支，不需要 try/catch。
 *
 * 页面用法：
 *   if (window.__TINGYIN_CANVAS_DESKTOP__) { ...原生命令... } else { ...老逻辑... }
 *   或监听一次就绪事件：
 *   window.addEventListener('yunhai-canvas-desktop-ready', e => console.log(e.detail));
 */
(function () {
  'use strict';

  var internals = window.__TAURI_INTERNALS__;
  if (!internals) {
    return; // 浏览器环境：不注册任何东西
  }

  function invoke(cmd, payload) {
    // withGlobalTauri 打开时用官方封装，否则直接用内部 IPC。
    if (window.__TAURI__ && window.__TAURI__.core && window.__TAURI__.core.invoke) {
      return window.__TAURI__.core.invoke(cmd, payload);
    }
    return internals.invoke(cmd, payload);
  }

  function call(name, payload) {
    return invoke('plugin:desktop|' + name, payload);
  }

  var bridge = {
    version: '1.0.0',
    isDesktop: true,

    /** 后端地址、数据根、版本。 */
    info: function () {
      return call('desktop_info');
    },

    /** 自检：壳日志里能看到这行就说明 IPC + ACL 通了。 */
    ping: function (phase) {
      return call('desktop_ping', { phase: phase || 'page' });
    },

    /** 在资源管理器里定位文件（或打开目录）。路径必须落在壳的白名单内。 */
    revealPath: function (path) {
      return call('reveal_path', { path: String(path) });
    },

    /**
     * 原生选择文件。
     * @param {{multiple?:boolean, directory?:boolean, name?:string, extensions?:string[]}} opts
     * @returns {Promise<string[]>} 绝对路径数组，取消则为空数组
     */
    pickFiles: function (opts) {
      var o = opts || {};
      return call('pick_files', {
        opts: {
          multiple: !!o.multiple,
          directory: !!o.directory,
          name: o.name || '',
          extensions: o.extensions || []
        }
      });
    },

    /**
     * 原生「另存为」。
     * @param {{defaultName:string, content:string, extension?:string, encoding?:string}} opts
     *        encoding='base64' 时 content 按 base64 解码写二进制（图片/视频/zip）。
     * @returns {Promise<string|null>} 写入的路径，取消为 null
     */
    saveTextAs: function (opts) {
      var o = opts || {};
      return call('save_text_as', {
        opts: {
          defaultName: o.defaultName || 'untitled.txt',
          content: o.content == null ? '' : String(o.content),
          extension: o.extension || '',
          encoding: o.encoding || ''
        }
      });
    },

    /**
     * 读 / 改应用窗口大小（设置 → 外观 → 应用窗口大小）。
     *
     * 不传参数 = 只读：返回当前档位与实际尺寸。传 width/height 则立即改窗并记住，
     * 下次启动按这一档开窗（比「上次关窗多大」优先）。
     *
     * @param {{width:number, height:number, ratio?:string}} [opts]
     * @returns {Promise<{targetWidth:number, targetHeight:number, width:number,
     *                    height:number, ratio:string, hasPrefs:boolean}>}
     */
    windowSize: function (opts) {
      var o = opts || null;
      return call('desktop_window_size', {
        req: o ? { width: o.width, height: o.height, ratio: o.ratio || '' } : null
      });
    },

    /** 用系统默认浏览器打开外链（只接受 http/https）。 */
    openExternal: function (url) {
      return call('open_external', { url: String(url) });
    },

    /**
     * 改数据根：只写指针文件，不搬数据。搬数据调后端 `/api/home/relocate`。
     * @param {string} path 绝对路径
     * @returns {Promise<{home:string, previous:string, pointer:string}>}
     */
    setHome: function (path) {
      return call('desktop_set_home', { path: String(path) });
    },

    /** 重启应用（数据根改动要重启才生效）。Promise 正常情况等不到 resolve。 */
    restart: function () {
      return call('desktop_restart');
    },

    /**
     * 检查更新。
     * @returns {Promise<{available:boolean, current:string, version:string, notes:string}>}
     *          手机热点、公司代理都会让这一步失败，所以调用方要把异常当「暂时查不到」，
     *          不要显示成「已是最新」—— 那是在替服务器撒谎。
     */
    checkUpdate: function () {
      return call('check_update');
    },

    /**
     * 下载并安装更新。装完安装器会重启应用，这个 Promise 通常等不到 resolve。
     * @param {(p:{downloaded:number,total:number|null}) => void} [onProgress]
     */
    installUpdate: function (onProgress) {
      var listening = Promise.resolve(null);
      if (typeof onProgress === 'function' && window.__TAURI__ && window.__TAURI__.event) {
        listening = window.__TAURI__.event
          .listen('desktop://update-progress', function (e) { onProgress(e.payload || {}); })
          .catch(function () { return null; });
      }
      return call('install_update').finally(function () {
        listening.then(function (off) { if (off) off(); });
      });
    }
  };

  window.__TINGYIN_CANVAS_DESKTOP__ = bridge;

  // 就绪通知带上 info，页面无需再发一次请求。
  // 注：注入发生在文档解析之前，页面脚本此时还没注册监听，
  // 所以同时把它挂在 bridge.ready 上供 awaited 使用。
  bridge.ready = bridge
    .info()
    .catch(function (err) {
      console.warn('[desktop-bridge] 读取桌面信息失败', err);
      return null;
    })
    .then(function (info) {
      if (!info) return null;
      window.dispatchEvent(new CustomEvent('yunhai-canvas-desktop-ready', { detail: info }));
      return info;
    });

  // 首屏自检放在微任务之后，避免和后端首帧抢带宽。
  setTimeout(function () {
    bridge.ping('page-load').catch(function () {
      /* 自检失败不影响页面使用 */
    });
  }, 0);
})();
