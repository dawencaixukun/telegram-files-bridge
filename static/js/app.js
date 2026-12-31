/* =====================================================================
   app.js — theme, drawer, toast, submit modal, logout, SSE helpers
   (Alpine glue lives inline in templates; this is plain vanilla glue)
   ===================================================================== */
(function () {
  'use strict';

  var TOAST_TTL = 3800;

  /* hx-boost 下 body 内容会被整体替换，而本脚本位于 body 内、每次切页都会重新执行。
     文档级监听与一次性初始化必须只做一次，其余 window.__* 重赋值是幂等的。 */
  var firstBoot = !window.__appGlueBooted;
  window.__appGlueBooted = true;

  /* 不支持 View Transitions API 的浏览器：标记后由 CSS 走 settling 淡入兜底 */
  if (!document.startViewTransition) {
    document.documentElement.classList.add('no-vt');
  }

  /* ---------------- 页面级清理注册（boost 切页时统一执行） ----------------
     boost 之后文档不再整页刷新：旧页面的 SSE 连接、图表实例、window 监听器
     若不显式清理，会随切换次数累积泄漏。页面脚本用 __pageOnLeave 注册清理函数。 */
  window.__pageCleanups = window.__pageCleanups || [];
  window.__pageOnLeave = function (fn) {
    if (typeof fn === 'function') window.__pageCleanups.push(fn);
  };
  function runPageCleanups() {
    var list = window.__pageCleanups;
    window.__pageCleanups = [];
    for (var i = 0; i < list.length; i++) {
      try { list[i](); } catch (e) { /* 单个清理失败不阻塞切页 */ }
    }
  }

  /* ---------------- 轮询门控：后台标签页不发请求 ----------------
     历史缺陷：全站多个轮询定时器（归档 2s / 取回 2s / FloodWait 30s /
     dashboard 测速 2s / 任务表 5s）都没有 visibilitychange 门控 —— 页面切到
     后台后仍在持续打后端，白耗带宽与服务端 CPU。
     这里不改定时器生命周期（避免引入清理复杂度），只让 tick 在隐藏时直接返回：
     定时器照常到期，但不产生任何网络请求；页面重新可见后下个周期自然恢复。 */
  function __pollAllowed() {
    return !document.hidden;
  }
  window.__pollAllowed = __pollAllowed;


  /* ---------------- 缩略图加载失败兜底 ----------------
     /preview 代理在 TDLib 未就绪 / Java 后端离线 / 补图失败时返回 404，
     历史缺陷：<img> 没有任何失败处理，用户看到的是破图图标。
     这里做统一降级：把破图换成「扩展名占位」（与模板无图分支同款 SVG + t-ext），
     事件委托在捕获阶段监听 img error（error 不冒泡，必须用捕获），覆盖
     首渲染与 htmx swap 动态插入的所有卡片，无需每个模板单独写 onerror。 */
  function thumbFallback(img) {
    /* 主缩略图（网盘原生 thumb）加载失败时，若模板给了 data-fb-src（TG /preview
       备用源），先换备用源；备用源也失败才降级为扩展名占位。 */
    var altSrc = img.getAttribute('data-fb-src');
    if (altSrc && !img.getAttribute('data-fb-tried')) {
      img.setAttribute('data-fb-tried', '1');
      img.removeAttribute('data-fb');
      img.src = altSrc;
      return;
    }
    if (img.getAttribute('data-fb')) return; // 已降级过，避免循环触发
    img.setAttribute('data-fb', '1');
    img.style.display = 'none';
    var host = img.parentNode;
    if (!host) return;
    /* t-bg 与 t-fg 是**同一个 URL** 的两层（模糊底 + 整帧前景）。后端离线时两张
       一起 404，若各自降级就会在同一张卡片上叠出两份图标。t-bg 只是铺底，
       隐藏即可，占位统一由前景层承担。 */
    if (img.classList && img.classList.contains('t-bg')) return;
    // 同一 .t-img 已经有占位了就不再追加（htmx swap 反复重建卡片时防重复）
    if (host.querySelector('svg[data-fb-holder]')) return;
    var card = img.closest('.thumb');
    /* 文件名来源依次退：卡片 data-name / data-filename → img 的 alt。
       _local_files 的卡片不带 data-filename，但前景 img 的 alt 一定是文件名，
       少了这层兜底就会把扩展名统一显示成「文件」。 */
    var name = (card && (card.getAttribute('data-name') || card.getAttribute('data-filename')))
      || img.getAttribute('alt') || '';
    var ext = name && name.indexOf('.') > -1 ? name.split('.').pop().toUpperCase().slice(0, 6) : '文件';
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.5');
    svg.setAttribute('data-fb-holder', '1');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#ic-file');
    svg.appendChild(use);
    var label = document.createElement('span');
    label.className = 't-ext';
    label.textContent = ext;
    host.appendChild(svg);
    host.appendChild(label);
  }
  document.addEventListener('error', function (e) {
    var t = e.target;
    if (t && t.tagName === 'IMG' && t.closest('.t-img')) thumbFallback(t);
  }, true);

  /* ---------------- 缩略图懒加载兜底 ----------------
     历史事故（线上可复现）：云端归档页 118 张缩略图 src 全部正确、直接请求 200，
     却一个网络请求都不发出（服务端日志零 /preview 记录），用户看到满屏空占位。
     根因是父级 content-visibility: auto 把卡片判定为 skipped subtree，其内的
     <img loading="lazy"> 永远不会进入「接近视口」状态（CSS 侧已移除该属性）。
     这里再加一层与样式无关的保底：页面稳定后把**已在视口附近却仍未开始加载**的
     缩略图强制置为 eager 并重挂 src，展开分组（details toggle）与 htmx swap 后同样执行。
     只处理 .thumb .t-img 内的图，不干扰其它图片的懒加载。 */
  function __thumbForceLoad(root) {
    try {
      var scope = (root && root.querySelectorAll) ? root : document;
      var imgs = scope.querySelectorAll('.thumb .t-img img[src]');
      var vh = window.innerHeight || document.documentElement.clientHeight || 0;
      for (var i = 0; i < imgs.length; i++) {
        var img = imgs[i];
        if (img.complete && img.naturalWidth > 0) continue;
        if (img.getAttribute('data-fb-tried') || img.getAttribute('data-fb')) continue;
        var box = img.getBoundingClientRect();
        // 没有尺寸 = 容器仍被隐藏/跳过，留给之后的 toggle 事件再试
        if (!box.width || !box.height) continue;
        if (box.bottom < -200 || box.top > vh + 900) continue;
        var src = img.getAttribute('src');
        if (!src) continue;
        img.setAttribute('loading', 'eager');
        img.removeAttribute('src');
        img.setAttribute('src', src);
      }
    } catch (e) { /* 保底逻辑失败不影响页面其它功能 */ }
  }
  function __thumbForceLoadSoon() {
    setTimeout(function () { __thumbForceLoad(document); }, 600);
  }
  window.__thumbForceLoad = __thumbForceLoad;
  document.addEventListener('toggle', function (e) {
    var t = e.target;
    if (t && t.tagName === 'DETAILS' && t.open) __thumbForceLoad(t);
  }, true);
  document.addEventListener('htmx:afterSwap', function (e) {
    __thumbForceLoad((e && e.detail && e.detail.target) || document);
  });
  if (document.readyState === 'complete') __thumbForceLoadSoon();
  else window.addEventListener('load', __thumbForceLoadSoon);

  /* ---------------- CSRF (double-submit) ---------------- */
  function csrfToken() {
    var m = document.cookie.match(/(?:^|;\s*)tf_portal_csrf=([^;]*)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  // 转义后端数据后再拼进 innerHTML。文件名/聊天标题/云端路径都来自 Telegram 与
  // OpenList，属不可信输入；直接拼接会造成存储型 XSS（含 onclick 属性内的引号逃逸）。
  function escHtml(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  window.__escHtml = escHtml;
  function postJSON(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
      body: JSON.stringify(body)
    });
  }
  /**
 * 带二次确认的 POST。
 *
 * 后端对批量破坏性操作（>=10 个目标）返回 428 + confirmToken：第一次只签发
 * 令牌、不执行；确认后带 confirmToken 重发才真删。单个删除不会命中 428，
 * 所以日常操作的手感不变。令牌绑定「勾选的这批 ID」的指纹 —— 确认之后
 * 又改了勾选，服务端会判 mismatch 并拒掉。
 */
function postJSONConfirmed(url, body, label) {
  return postJSON(url, body).then(function (resp) {
    if (resp.status !== 428) return resp;
    return resp.json().then(function (d) {
      if (!d || !d.confirmToken) return resp;
      var msg = (d.message || "破坏性操作需要二次确认") + "（" + (d.count || 0) + " 个对象）";
      var ask = window.__uiConfirm
        ? window.__uiConfirm({ title: label || "再次确认", danger: true, okText: "确认执行", warn: msg })
        : Promise.resolve(window.confirm(msg + "\n\n确定继续吗？"));
      return ask.then(function (ok) {
        if (!ok) {
          return { json: function () { return Promise.resolve({ ok: false, message: "已取消" }); } };
        }
        // ES5：手工拷贝字段，不引入 ES6 的对象合并写法（项目前端约定）
        var next = {};
        for (var k in body) {
          if (Object.prototype.hasOwnProperty.call(body, k)) next[k] = body[k];
        }
        next.confirmToken = d.confirmToken;
        return postJSON(url, next);
      });
    });
  });
}
window.__postJSONConfirmed = postJSONConfirmed;
window.__csrfToken = csrfToken;

  /* ---------------- Theme ---------------- */
  function currentTheme() {
    return document.documentElement.getAttribute('data-theme') || 'dark';
  }
  function applyTheme(t) {
    document.documentElement.setAttribute('data-theme', t);
    try { localStorage.setItem('tg-archive-theme', t); } catch (e) {}
    var ic = document.getElementById('themeIcon');
    if (ic) {
      ic.setAttribute('href', t === 'light' ? '#ic-moon' : '#ic-sun');
    }
    // notify pages (charts re-render) without a full reload
    try { window.dispatchEvent(new CustomEvent('themechange', { detail: t })); } catch (e) {}
  }
  function prefersReducedMotion() {
    try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
  }
  /* 主题圆形揭示：以主题按钮为圆心，新主题自点击处涟漪扩散铺满整页（View Transitions）。
     #content 有独立的 view-transition-name（导航滑动动画用），主题切换需要整页
     参与同一个过渡组，故切换期间临时摘掉命名，结束后恢复。 */
  function themeReveal(t) {
    var root = document.documentElement;
    var content = document.getElementById('content');
    var btn = document.getElementById('themeBtn');
    var r = btn && btn.getBoundingClientRect ? btn.getBoundingClientRect() : null;
    var cx = r ? r.left + r.width / 2 : window.innerWidth - 40;
    var cy = r ? r.top + r.height / 2 : 40;
    var radius = Math.hypot(Math.max(cx, window.innerWidth - cx), Math.max(cy, window.innerHeight - cy)) + 24;
    var restore = function () {
      if (content) content.style.viewTransitionName = '';
    };
    if (content) content.style.viewTransitionName = 'none';
    var vt = null;
    try {
      vt = document.startViewTransition(function () { applyTheme(t); });
    } catch (e) {
      restore();
      applyTheme(t);
      return;
    }
    vt.ready.then(function () {
      root.animate(
        { clipPath: [
            'circle(0px at ' + cx + 'px ' + cy + 'px)',
            'circle(' + radius + 'px at ' + cx + 'px ' + cy + 'px)'
          ] },
        { duration: 460, easing: 'ease-in-out', pseudoElement: '::view-transition-new(root)' }
      );
    }, function () { /* 过渡被新过渡顶替时 ready 会拒绝，忽略即可 */ });
    vt.finished.then(restore, restore);
  }
  window.__toggleTheme = function () {
    var t = currentTheme() === 'dark' ? 'light' : 'dark';
    if (document.startViewTransition && !prefersReducedMotion()) {
      themeReveal(t);
    } else if (prefersReducedMotion()) {
      applyTheme(t);   // 减弱动态效果：瞬时切换
    } else {
      // 无 View Transitions 的浏览器：全站色彩属性整体淡变兜底（CSS .theme-anim）
      var rootEl = document.documentElement;
      rootEl.classList.add('theme-anim');
      applyTheme(t);
      setTimeout(function () { rootEl.classList.remove('theme-anim'); }, 520);
    }
  };
  // sync icon on load (首次加载时；boost 重执行无需重复)
  if (firstBoot) applyTheme(currentTheme());

  /* ---------------- 安静模式（pm-001 · quiet mask） ----------------
     遮罩本身全是 CSS（html/body.mask-on），这里只负责：切 class、存 localStorage、
     改 <title>、换眼睛图标、快捷键 B。 */
  var MASK_KEY = 'tg-quiet-mask';
  function maskStored() {
    try { return localStorage.getItem(MASK_KEY) === '1'; } catch (e) { return false; }
  }
  // 眼睛按钮的状态（图标 / aria-pressed / 随状态变化的可访问名称）
  function syncMaskUi(on) {
    on = !!on;
    var btn = document.getElementById('maskBtn');
    if (btn) {
      var lbl = on ? '解除遮蔽' : '遮蔽名称与封面';
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      btn.setAttribute('aria-label', lbl);
      btn.setAttribute('title', lbl + '（B）');
    }
    var ic = document.getElementById('maskIcon');
    if (ic) ic.setAttribute('href', on ? '#ic-eye-off' : '#ic-eye');
  }
  // 遮蔽页（浏览下载 / 云端归档 / 本地缓存，含网格与列表）的卡片里，title / alt / aria-label
  // 都可能带片名：悬停会弹原生 tooltip、读屏会念出来。遮蔽期间把这些属性暂存到 data-mask-*
  // 再摘掉，解除时写回；htmx 局部刷新出的新卡片由 htmx:afterSwap 再扫一次。
  // 卡片之外，浏览页「已移除 N 条」popover 的片名（.bf-removed-name）同样带完整片名 title，
  // 一并纳入 MASK_CARD_SEL；popover 是打开时现铺 DOM 的，所以打开/重铺后要在模板里补扫一次。
  var MASK_PAGES = { 'browse': 1, 'library-cloud': 1, 'library-local': 1 };
  // 带片名属性、且遮蔽时会被 CSS 虚掉的节点：三页的卡片 + 浏览页「已移除 N 条」popover 的片名
  // （.bf-removed-name 的 title 也是完整片名，悬停会弹 tooltip —— pm-005 复验补上）。
  var MASK_CARD_SEL = '.browse-card, .cloud-card, .local-grid > .thumb, .local-row, .bf-removed-name';
  var MASK_ATTRS = ['title', 'alt', 'aria-label'];
  // scope（可选）：本次 htmx 交换收到的元素（htmx 1.9.10 的 afterSwap 是逐个 swapped-in 元素派发的，
  // detail.elt 就是它；outerHTML 追加新卡时每个新卡各自派发一次）。不传则扫整个 #content。
  function maskScrubAttrs(on, scope) {
    var page = (document.body && document.body.dataset) ? document.body.dataset.page : '';
    if (!MASK_PAGES[page]) return;
    var root = document.getElementById('content');
    if (!root) return;
    var i, k, el, a, nodes, list = [];
    if (on) {
      // 每次现查（不缓存节点列表）：只命中还带着属性的节点，已脱敏的节点属性已摘掉，不会再进结果集
      var host = (scope && scope.querySelectorAll) ? scope : root;
      if (host.nodeType === 1 && host.matches && host.matches('[title], [alt], [aria-label]')) list.push(host);
      nodes = host.querySelectorAll('[title], [alt], [aria-label]');
      for (i = 0; i < nodes.length; i++) list.push(nodes[i]);
      for (i = 0; i < list.length; i++) {
        el = list[i];
        if (!el.closest(MASK_CARD_SEL)) continue;
        for (k = 0; k < MASK_ATTRS.length; k++) {
          a = MASK_ATTRS[k];
          if (el.hasAttribute(a) && !el.hasAttribute('data-mask-' + a)) {
            el.setAttribute('data-mask-' + a, el.getAttribute(a) || '');
            el.removeAttribute(a);
          }
        }
      }
    } else {
      // 解除遮蔽：整页还原，不受 scope 限制
      for (k = 0; k < MASK_ATTRS.length; k++) {
        a = MASK_ATTRS[k];
        nodes = root.querySelectorAll('[data-mask-' + a + ']');
        for (i = 0; i < nodes.length; i++) {
          el = nodes[i];
          el.setAttribute(a, el.getAttribute('data-mask-' + a) || '');
          el.removeAttribute('data-mask-' + a);
        }
      }
    }
  }
  /* 页面脚本（如 browse.html 的「已移除 N 条」popover 打开时现铺 DOM）在插完节点后
     调这个补脱敏：按当前遮蔽状态扫 scope（省略则扫整个 #content）。未遮蔽时为空操作。 */
  window.__maskScrub = function (scope) {
    var on = !!(document.body && document.body.classList.contains('mask-on'));
    if (!on) return;
    maskScrubAttrs(true, scope || null);
  };
  function applyMask(on, persist) {
    var html = document.documentElement;
    on = !!on;
    if (html) html.classList.toggle('mask-on', on);
    if (document.body) document.body.classList.toggle('mask-on', on);
    if (on) {
      if (html && !html.dataset.maskOrigTitle) {
        html.dataset.maskOrigTitle = html.dataset.maskTitle || document.title;
      }
      document.title = 'tgb';
    } else {
      var orig = (html && html.dataset.maskOrigTitle) || (html && html.dataset.maskTitle) || 'TG 归档台';
      document.title = orig;
      if (html) html.dataset.maskOrigTitle = '';
    }
    syncMaskUi(on);
    maskScrubAttrs(on);
    if (persist) {
      try { localStorage.setItem(MASK_KEY, on ? '1' : '0'); } catch (e) { /* 无存储：仅本页生效 */ }
    }
  }
  /* 服务端为准：切换后 POST /api/ui/quiet-mask（带 CSRF）；连点去抖只发最后一次；
     失败时保持遮蔽并提示，不让用户误以为已保存。 */
  var maskSeq = 0;
  var maskTimer = null;
  var maskPending = null;
  function postMask(on) {
    maskSeq += 1;
    var seq = maskSeq;
    fetch('/api/ui/quiet-mask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken() },
      body: JSON.stringify({ quiet_mask: !!on })
    }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (d) {
      if (!d || !d.ok) throw new Error('bad response');
    }).catch(function () {
      if (seq !== maskSeq) return;   // 已连点出更新的状态，旧请求失败不再回滚/提示
      applyMask(true, true);         // 失败保持遮蔽（本地兜底同步为遮），刷新后以服务端值为准
      if (window.__toast) window.__toast('操作没成功', 'error', '遮蔽设置未保存成功，刷新后会恢复原状');
    });
  }
  function queueMaskSync(on) {
    maskPending = !!on;
    if (maskTimer) clearTimeout(maskTimer);
    maskTimer = setTimeout(function () { maskTimer = null; postMask(maskPending); }, 250);
  }
  /* 遮蔽小胶囊（⑥）：屏幕中间 1.5 秒提示；连点只留一枚、重置计时；只由 __toggleMask 调用，
     页面加载同步状态（applyMask 的 firstBoot 路径）不弹。 */
  var maskHintEl = null, maskHintTimer = null;
  window.__maskHint = function (on) {
    try {
      if (!maskHintEl || !maskHintEl.isConnected) {
        maskHintEl = document.createElement('div');
        maskHintEl.className = 'mask-hint';
        maskHintEl.setAttribute('role', 'status');
        maskHintEl.setAttribute('aria-live', 'polite');
        (document.body || document.documentElement).appendChild(maskHintEl);
      }
      maskHintEl.textContent = on ? '已开启遮蔽 · 名称和封面已隐藏' : '已解除遮蔽';
      maskHintEl.classList.remove('hide');
      // 强制回流后再加 .show，确保淡入过渡生效
      void maskHintEl.offsetWidth;
      maskHintEl.classList.add('show');
      if (maskHintTimer) clearTimeout(maskHintTimer);
      maskHintTimer = setTimeout(function () {
        if (maskHintEl) maskHintEl.classList.add('hide');
        maskHintTimer = setTimeout(function () {
          if (maskHintEl && maskHintEl.isConnected) maskHintEl.remove();
          maskHintEl = null; maskHintTimer = null;
        }, 250);
      }, 1500);
    } catch (e) { /* 提示失败不影响遮蔽本身 */ }
  };
  window.__toggleMask = function () {
    var on = !(document.body && document.body.classList.contains('mask-on'));
    applyMask(on, true);
    queueMaskSync(on);
    window.__maskHint(on);
  };
  // 首次加载：以服务端渲染的 data-quiet-mask 为准（localStorage 只作兜底），回写 localStorage，
  // 并把 <head> 引导加在 <html> 上的 mask-on 同步到 body、补齐图标 / 标题状态
  if (firstBoot) {
    var _html = document.documentElement;
    var _serverOn = _html.dataset.quietMask === '1';
    if (_html.dataset.quietMask === undefined) _serverOn = maskStored();
    applyMask(_serverOn, false);
    try { localStorage.setItem(MASK_KEY, _serverOn ? '1' : '0'); } catch (e) { /* 无存储：仅本页生效 */ }
  }

  // 快捷键 B 切换；焦点在输入控件里不触发（Ctrl / Alt / Meta 组合键也放行给浏览器）
  if (firstBoot && typeof document !== 'undefined') {
    document.addEventListener('keydown', function (ev) {
      if (ev.defaultPrevented || ev.ctrlKey || ev.metaKey || ev.altKey) return;
      if (ev.key !== 'b' && ev.key !== 'B') return;
      var t = ev.target || {};
      var tag = (t.tagName || '').toUpperCase();
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable) return;
      ev.preventDefault();
      window.__toggleMask();
    });
  }

  /* ---------------- htmx 生命周期 ---------------- */
  if (firstBoot && typeof document !== 'undefined') {
    // 离开当前页面前：断开 SSE、销毁图表等（注册表见文件头）
    document.addEventListener('htmx:beforeSwap', runPageCleanups);
    document.addEventListener('htmx:afterSwap', function (ev) {
      if (document.body) {
        document.body.style.overflow = '';
        document.body.classList.remove('drawer-open');
      }
      var ic = document.getElementById('themeIcon');
      if (ic) ic.setAttribute('href', currentTheme() === 'light' ? '#ic-moon' : '#ic-sun');
      // htmx boost 会把整段 body（含顶栏眼睛按钮）换成新页面，按当前遮罩状态把按钮同步回来；
      // 同时从整页响应里的 <html data-mask-title> 刷新「原始页面标题」，解除遮蔽时标题才对得上当前页。
      var xhr = ev && ev.detail && ev.detail.xhr;
      if (xhr && typeof xhr.responseText === 'string' && xhr.responseText.indexOf('data-mask-title') > -1) {
        try {
          var _doc = new DOMParser().parseFromString(xhr.responseText, 'text/html');
          var _mt = _doc.documentElement.getAttribute('data-mask-title');
          if (_mt) document.documentElement.dataset.maskTitle = _mt.trim();
        } catch (err) { /* 解析失败沿用旧标题 */ }
      }
      var masked = document.documentElement.classList.contains('mask-on');
      syncMaskUi(masked);
      // 局部刷新（加载更多 / 重渲染）：htmx 1.9.10 逐个 swapped-in 元素派发 afterSwap，
      // ev.detail.elt 就是本次换进来的元素（innerHTML/beforeend 时是目标容器本身，
      // outerHTML 追加新卡时每个新卡各自派发一次）——只扫它，新卡片就能自动脱敏。
      maskScrubAttrs(masked, (ev && ev.detail && ev.detail.elt) || null);
    });
  }

  /* ---------------- Drawer (mobile) ---------------- */
  window.__toggleDrawer = function () {
    document.body.classList.toggle('drawer-open');
  };
  window.__closeDrawer = function () {
    document.body.classList.remove('drawer-open');
  };

  /* ---------------- Toast ----------------
     opts（可选，pm-005 加的，默认行为不变）：
       { ttl: 毫秒, action: { text, onClick } }
     - ttl 缺省仍是 TOAST_TTL（3800），现有调用一个字都不用改；
     - action 给了就在 toast 里渲染一个按钮（如「撤销」），点它执行回调并关掉 toast；
     - 鼠标悬停在 toast 上时暂停计时，移开后再继续 —— 给用户时间点那个按钮。 */
  function toast(msg, type, sub, ttl, opts) {
    var stack = document.getElementById('toastStack');
    if (!stack) return;
    var o = (ttl && typeof ttl === 'object') ? ttl : (opts || {});
    var life = (ttl && typeof ttl === 'object') ? o.ttl : ttl;
    life = Number(life) || Number(o.ttl) || TOAST_TTL;
    var action = o.action || null;
    var el = document.createElement('div');
    el.className = 'toast ' + (type || 'success');
    if (type === 'error') el.setAttribute('role', 'alert');
    var icon = type === 'error' ? 'ic-alert' : (type === 'info' ? 'ic-info' : (type === 'warn' ? 'ic-alert' : 'ic-check'));
    // msg/sub 来自后端错误文本（不可信），必须用 textContent 注入，不能 innerHTML
    var box = document.createElement('div');
    var line = document.createElement('div');
    line.className = 't-msg';
    line.textContent = msg;
    box.appendChild(line);
    if (sub) {
      var subEl = document.createElement('div');
      subEl.className = 't-sub';
      subEl.textContent = sub;
      box.appendChild(subEl);
    }
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 't-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#' + icon);
    svg.appendChild(use);
    el.appendChild(svg);
    el.appendChild(box);

    var closeToast = function () {
      el.classList.remove('in');
      setTimeout(function () { el.remove(); }, 300);
    };
    var timer = null;
    var hideNow = function () {
      if (timer) { clearTimeout(timer); timer = null; }
      closeToast();
    };
    if (action && action.text) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 't-act';
      btn.textContent = String(action.text);
      btn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        hideNow();
        if (typeof action.onClick === 'function') {
          try { action.onClick(); } catch (err) { /* 回调自身异常不影响 toast 关闭 */ }
        }
      });
      el.appendChild(btn);
    }
    stack.appendChild(el);
    requestAnimationFrame(function () { el.classList.add('in'); });

    /* 悬停暂停计时：移上去记住剩余时间并清掉定时器，移开按剩余时间继续 */
    var deadline = Date.now() + life;
    var remaining = life;
    var startTimer = function () {
      timer = setTimeout(hideNow, Math.max(0, remaining));
    };
    var pauseTimer = function () {
      if (!timer) return;
      clearTimeout(timer);
      timer = null;
      remaining = Math.max(0, deadline - Date.now());
    };
    var resumeTimer = function () {
      if (timer) return;
      deadline = Date.now() + remaining;
      startTimer();
    };
    el.addEventListener('mouseenter', pauseTimer);
    el.addEventListener('mouseleave', resumeTimer);
    startTimer();
  }
  window.__toast = toast;

  /* ---------------- Submit modal ---------------- */
  window.__closeSubmit = function () {
    var b = document.getElementById('submitBackdrop');
    if (b) { b.classList.remove('show'); document.body.style.overflow = ''; }
  };
  // wire escape key to close modal/dropdowns
  if (firstBoot) {
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { window.__closeSubmit(); window.__closeArchive(); window.__closeDrawer(); }
    });
    // allow backdrop click to close
    document.addEventListener('click', function (e) {
      if (e.target && e.target.id === 'submitBackdrop') window.__closeSubmit();
      if (e.target && e.target.id === 'archiveBackdrop') window.__closeArchive();
    });
  }

  /* ---------------- Submit modal (real fetch) ---------------- */
  window.__submitLinks = function (evt) {
    evt.preventDefault();
    // 同一 form 上 htmx 也监听 submit（hx-trigger="submit from:#submitForm"），
    // 这里阻断后续监听器，避免与真实 fetch 双重提交
    if (evt && evt.stopImmediatePropagation) evt.stopImmediatePropagation();
    var ta = document.getElementById('submitLinks');
    var links = [];
    if (ta) {
      links = ta.value.split(/\n+/).map(function (l) { return l.trim(); }).filter(function (l) { return l; });
    }
    if (!links.length) {
      toast('没有可提交的链接', 'error');
      return;
    }
    postJSON('/tasks', { links: links }).then(function (r) { return r.json(); }).then(function (d) {
      if (d && d.ok) {
        window.__closeSubmit();
        if (ta) ta.value = '';
        toast('已提交 ' + links.length + ' 条链接', 'success', '已加入下载队列');
      } else {
        toast('提交失败', 'error', (d && d.message) || '后端返回错误');
      }
      return null;
    }).catch(function (e) {
      toast('提交失败', 'error', '网络错误');
      return null;
    });
  };


  /* ---------------- Archive modal (本地在存 → OpenList 云端归档) ----------------
     弹窗 partial: templates/partials/_archive_modal.html
     目标目录经 /openlist/dirs 逐级浏览（多网盘），默认记忆上次选择；
     提交 POST /archive/start（CSRF）；进度轮询 /archive/status。 */
  var archItem = null;        // 当前弹窗主文件 {uniqueId, filename, size, source}
  var archItems = [];         // 批量归档文件列表 [{uniqueId, filename, size, source}]
  var archDir = '';           // 已选定的目标目录（提交用）
  var archBrowsePath = '/';   // 目录浏览器当前所在路径
  var ARCH_DIR_KEY = 'tg-archive-last-dir';
  // 版本化键名：旧版本的键会在每次提交时无条件写入 '0'（复选框从未回填过），
  // 属于假记忆，不能当作「用户主动选择」；换键后旧值自动失效。
  var ARCH_DEL_LOCAL_KEY = 'tg-archive-del-local-v2';
  // 用户是否在归档弹窗内主动改过「删除本地原文件」勾选。
  // 未主动选择时提交体不带 deleteLocal，交由后端回落到设置页全局开关，
  // 避免弹窗复选框默认未勾导致「设置里已开启却仍保留本地文件」。
  var archDelLocalExplicit = false;

  window.__archDelLocalTouch = function (el) {
    archDelLocalExplicit = true;
    try { localStorage.setItem(ARCH_DEL_LOCAL_KEY, (el && el.checked) ? '1' : '0'); } catch (e) {}
  };

  function archSetLoginLine(ok, msg) {
    var el = document.getElementById('archLoginState');
    if (!el) return;
    el.textContent = ok ? '✓ OpenList 已登录，可以开始归档' : ('✗ ' + (msg || 'OpenList 未登录，请先到设置页登录'));
    el.style.color = ok ? 'var(--ok)' : 'var(--err)';
  }

  window.__openArchive = function (target) {
    if (!target) return;
    if (Array.isArray(target)) {
      archItems = target.filter(function (it) { return it && it.uniqueId; });
      archItem = archItems[0] || null;
    } else if (target.getAttribute) {
      var uid = target.getAttribute('data-unique-id');
      if (!uid) { window.__toast('该记录缺少 uniqueId，无法归档', 'error'); return; }
      archItem = {
        uniqueId: uid,
        filename: target.getAttribute('data-filename') || '',
        size: target.getAttribute('data-size') || '',
        source: target.getAttribute('data-source') || '',
        archDir: target.getAttribute('data-arch-dir') || ''
      };
      archItems = [archItem];
    } else if (target.uniqueId) {
      archItem = target;
      archItems = [target];
    }

    if (!archItems.length) {
      window.__toast('没有可归档的文件', 'error');
      return;
    }

    var nameEl = document.getElementById('archFileName');
    var metaEl = document.getElementById('archFileMeta');
    if (archItems.length === 1) {
      if (nameEl) nameEl.textContent = archItem.filename || ('文件 ' + archItem.uniqueId);
      if (metaEl) metaEl.textContent = [archItem.size, archItem.source].filter(Boolean).join(' · ');
    } else {
      if (nameEl) nameEl.textContent = '批量归档 ' + archItems.length + ' 个文件';
      if (metaEl) {
        var names = archItems.map(function (it) { return it.filename; }).filter(Boolean).slice(0, 3);
        metaEl.textContent = '包括：' + names.join('、') + (archItems.length > 3 ? ' 等' : '');
      }
    }

    var delLocalEl = document.getElementById('archDeleteLocal');
    if (delLocalEl) {
      archDelLocalExplicit = false;
      var storedDel = null;
      try {
        storedDel = localStorage.getItem(ARCH_DEL_LOCAL_KEY);
      } catch (e) {
        storedDel = null;
      }
      // 先按弹窗内上次的选择回填；从未在弹窗里选过（无记忆）时，以设置页
      // 全局开关「归档成功后自动删除本地文件」为准，避免设置里已开启、
      // 手动归档却因复选框默认不勾而静默保留本地文件。
      delLocalEl.checked = (storedDel === '1');
      // 有历史记忆 = 用户曾在弹窗里明确选择过，提交时显式携带；
      // 无记忆则提交体不带该字段，由后端回落设置页全局开关。
      archDelLocalExplicit = (storedDel !== null);
      if (storedDel === null) {
        fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d || !d.ok || !d.config || !delLocalEl) return null;
            var now = null;
            try { now = localStorage.getItem(ARCH_DEL_LOCAL_KEY); } catch (e) { now = null; }
            // 仅当用户在本次弹窗打开后仍未做过选择时才回填，避免覆盖用户刚改的勾选
            if (now === null) delLocalEl.checked = !!d.config.deleteLocal;
            return null;
          })
          .catch(function () { /* 读取失败则保持未勾选，提交时后端仍有全局兜底 */ });
      }
    }

    // 「重新归档」优先回到该文件上次的归档目录（来自后端 archive.remoteDir），
    // 避免用户整理过云端目录后又被全局「上次选择」带偏；批量仅在全部同目录时采用。
    var preferred = '';
    if (archItems.length === 1) {
      preferred = archItem.archDir || '';
    } else {
      var firstDir = (archItems[0] && archItems[0].archDir) || '';
      if (firstDir && archItems.every(function (it) { return it && it.archDir === firstDir; })) {
        preferred = firstDir;
      }
    }
    var last = preferred;
    if (!last) {
      try { last = localStorage.getItem(ARCH_DIR_KEY) || ''; } catch (e) {}
    }
    if (!last && window.__DEFAULT_ARCH_DIR) {
      last = window.__DEFAULT_ARCH_DIR;
    }
    archDir = last;
    var input = document.getElementById('archDirInput');
    if (input) input.value = last;
    archSetLoginLine(true, '');  // 先复位再异步检查
    fetch('/openlist/status', { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var ok = !!(d && d.ok && d.loggedIn && d.verified);
        archSetLoginLine(ok, ok ? '' : ((d && d.message) || 'OpenList 未登录，请先到设置页登录'));
        return null;
      })
      .catch(function () { archSetLoginLine(false, '无法连接服务，请稍后重试'); });
    var b = document.getElementById('archiveBackdrop');
    if (b) { b.classList.add('show'); document.body.style.overflow = 'hidden'; }
    // 弹窗打开时下拉保持初始闭合，预设好已选路径供展开时直达
    window.__archDropdownClose();
  };

  window.__closeArchive = function () {
    window.__archDropdownClose();
    var b = document.getElementById('archiveBackdrop');
    if (b) { b.classList.remove('show'); document.body.style.overflow = ''; }
  };

  function archSetArrow(open) {
    var a = document.getElementById('archDirArrow');
    if (a) a.classList.toggle('open', !!open);
  }
  window.__archDropdownClose = function () {
    var d = document.getElementById('archDropdown');
    if (d) d.style.display = 'none';
    archSetArrow(false);
  };
  // 展开下拉并加载目录（优先停在已选目录，与输入框内容一致；无则从根开始）
  window.__archOpen = function () {
    var d = document.getElementById('archDropdown');
    if (!d) return;
    d.style.display = 'block';
    archSetArrow(true);
    window.__archLoad(archDir || archBrowsePath || '/');
  };
  window.__archToggle = function () {
    var d = document.getElementById('archDropdown');
    if (!d) return;
    if (d.style.display === 'none' || !d.style.display) {
      window.__archOpen();
    } else {
      window.__archDropdownClose();
    }
  };

  // 点击下拉/输入框以外区域自动收起下拉（防范节点移出 DOM 后误判）
  if (!window.__archDropdownClickBound) {
    window.__archDropdownClickBound = true;
    document.addEventListener('click', function (e) {
      if (!window.__archDropdownClose) return;
      var d = document.getElementById('archDropdown');
      if (!d || d.style.display === 'none') return;
      var path = e.composedPath ? e.composedPath() : [];
      for (var i = 0; i < path.length; i++) {
        var el = path[i];
        if (el.classList && (el.classList.contains('arch-dir-field') || el.classList.contains('arch-dropdown'))) {
          return;
        }
      }
      var field = e.target && e.target.closest && e.target.closest('.arch-dir-field');
      if (!field) {
        window.__archDropdownClose();
      }
    });
  }

  // 加载某目录的子目录列表（根 "/" 起逐级进入各挂载网盘）
  var archLoadSeq = 0;
  window.__archLoad = function (path) {
    var list = document.getElementById('archDirList');
    var crumb = document.getElementById('archCrumb');
    if (!list || !crumb) return;
    archBrowsePath = path || '/';
    var curSeq = ++archLoadSeq;
    // 面包屑（文本注入一律 textContent，杜绝路径里的 HTML 逃逸）
    while (crumb.firstChild) crumb.removeChild(crumb.firstChild);
    (function buildCrumb() {
      var segs = (archBrowsePath || '/').split('/').filter(Boolean);
      var acc = '';
      function add(label, fullPath, isLast) {
        var a = document.createElement('a');
        a.className = isLast ? 'crumb-link cur' : 'crumb-link';
        a.textContent = label;
        if (!isLast) {
          a.setAttribute('href', 'javascript:void(0)');
          a.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            window.__archLoad(fullPath);
          });
        }
        crumb.appendChild(a);
        if (!isLast) {
          var sep = document.createElement('span');
          sep.className = 'crumb-sep';
          sep.textContent = '/';
          crumb.appendChild(sep);
        }
      }
      add('根目录', '/', segs.length === 0);
      for (var i = 0; i < segs.length; i++) {
        acc += '/' + segs[i];
        add(segs[i], acc, i === segs.length - 1);
      }
    })();
    list.innerHTML = '<div style="padding:10px 12px;color:var(--text-3);font-size:12px;">正在读取目录…</div>';
    var hint = document.getElementById('archEmptyHint');
    if (hint) hint.style.display = 'none';
    var pickBtn = document.querySelector('#archDropdown .arch-drop-foot button');
    if (pickBtn) {
      if (archBrowsePath === '/' || !archBrowsePath) {
        pickBtn.disabled = true;
        pickBtn.title = '根目录不可直接归档，请点击进入具体网盘';
        pickBtn.innerHTML = '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><use href="#ic-chevron"/></svg> 请选择网盘/文件夹';
      } else {
        pickBtn.disabled = false;
        pickBtn.title = '选定 ' + archBrowsePath;
        pickBtn.innerHTML = '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><use href="#ic-check"/></svg> 使用当前目录';
      }
    }
    function renderErr(msg) {
      list.textContent = '';
      var errRow = document.createElement('div');
      errRow.style.padding = '10px';
      errRow.style.color = 'var(--err)';
      errRow.style.fontSize = '12px';
      errRow.textContent = msg;
      list.appendChild(errRow);
    }
    fetch('/openlist/dirs?path=' + encodeURIComponent(archBrowsePath))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (curSeq !== archLoadSeq) return null;
        list.textContent = '';
        if (!d || !d.ok) { renderErr((d && d.message) || '读取目录失败'); return null; }
        var dirs = d.dirs || [];
        // 非根目录时，第一行始终显示显眼的「返回根目录 / 上一级」入口
        if (archBrowsePath && archBrowsePath !== '/') {
          var pSegs = archBrowsePath.split('/').filter(Boolean);
          pSegs.pop();
          var pPath = pSegs.length ? ('/' + pSegs.join('/')) : '/';
          var upRow = document.createElement('div');
          upRow.className = 'arch-dir-row arch-up-row';
          upRow.style.cssText = 'color:var(--brand);font-weight:600;background:var(--brand-wash);margin-bottom:4px;';
          var upSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
          upSvg.setAttribute('viewBox', '0 0 24 24'); upSvg.setAttribute('fill', 'none');
          upSvg.setAttribute('stroke', 'currentColor'); upSvg.setAttribute('stroke-width', '2');
          var upUse = document.createElementNS('http://www.w3.org/2000/svg', 'use');
          upUse.setAttribute('href', '#ic-chevron');
          upSvg.appendChild(upUse);
          upSvg.style.transform = 'rotate(90deg)';
          upRow.appendChild(upSvg);
          var upName = document.createElement('span');
          upName.className = 'd-name';
          upName.textContent = pPath === '/' ? '⮬ 返回根目录 (切换其他网盘)' : '⮬ 返回上一级';
          upRow.appendChild(upName);
          upRow.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            window.__archLoad(pPath);
          });
          list.appendChild(upRow);
        }
        if (!dirs.length && hint) hint.style.display = '';
        dirs.forEach(function (dir) {
          var row = document.createElement('div');
          row.className = 'arch-dir-row';
          var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
          svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('fill', 'none');
          svg.setAttribute('stroke', 'currentColor'); svg.setAttribute('stroke-width', '2');
          var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
          use.setAttribute('href', '#ic-folder');
          svg.appendChild(use);
          row.appendChild(svg);
          var name = document.createElement('span');
          name.className = 'd-name';
          name.textContent = dir.name;
          row.appendChild(name);
          row.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            window.__archLoad(dir.path);
          });
          list.appendChild(row);
        });
        return null;
      })
      .catch(function () {
        if (curSeq === archLoadSeq) renderErr('网络错误，读取目录失败');
      });
  };

  window.__archPick = function () {
    archDir = archBrowsePath || '/';
    var input = document.getElementById('archDirInput');
    if (input) input.value = archDir;
    try { localStorage.setItem(ARCH_DIR_KEY, archDir); } catch (e) {}
    window.__archDropdownClose();
  };

  window.__startArchive = function (evt) {
    evt.preventDefault();
    if (!archItems || !archItems.length) {
      window.__toast('没有可归档的文件', 'error');
      return;
    }
    var dir = (archDir || '').trim();
    if (!dir || dir === '/' || dir.charAt(0) !== '/') {
      window.__toast('请先选择目标目录', 'error');
      return;
    }
    var policyEl = document.querySelector('input[name="archPolicy"]:checked');
    var policy = policyEl ? policyEl.value : 'overwrite';
    var delLocalEl = document.getElementById('archDeleteLocal');
    var deleteLocal = !!(delLocalEl && delLocalEl.checked);
    // 用户在弹窗内未主动选择过时，不显式发送 deleteLocal，交由后端回落设置页全局开关。

    var uids = archItems.map(function (it) { return it.uniqueId; }).filter(Boolean);
    if (!uids.length) {
      window.__toast('没有有效的文件 ID', 'error');
      return;
    }
    var submitBtn = evt.target.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;

    var archBody = {
      uniqueIds: uids,
      remoteDir: dir,
      policy: policy
    };
    if (archDelLocalExplicit) archBody.deleteLocal = deleteLocal;

    postJSON('/archive/start', archBody).then(function (r) { return r.json(); }).then(function (d) {
      // 后端只要有一个任务成功就返回 ok:true，同时在 errors 里列出被跳过的文件。
      // 旧前端完全不读 errors —— 用户批量选 20 个、实际只进了 1 个，界面照样弹
      // 「已加入归档队列」，这正是「批量上传失败」的观感来源之一。必须报出来。
      var errs = (d && d.errors) || [];
      if (d && d.ok) {
        window.__closeArchive();
        // 本次实际提交的目录写回按钮/复选框：同一会话里再点「重新归档」时，
        // 旧的 data-arch-dir 不能把用户刚选的新目录顶掉。
        try { localStorage.setItem(ARCH_DIR_KEY, dir); } catch (e) {}
        var touched = {};
        uids.forEach(function (uid) { touched[uid] = true; });
        Array.prototype.forEach.call(
          document.querySelectorAll('[data-arch-btn][data-unique-id], .local-check[data-unique-id]'),
          function (el) {
            if (touched[el.getAttribute('data-unique-id')]) {
              el.setAttribute('data-arch-dir', dir);
            }
          }
        );
        var started = (typeof d.started === 'number') ? d.started : (uids.length - errs.length);
        var label = uids.length === 1 ? (archItems[0].filename || '文件') : ('批量 ' + uids.length + ' 个文件');
        if (errs.length) {
          // 部分成功：用 warn 级提示，并把首批被跳过文件的原因写给用户
          var head = errs.slice(0, 3).map(function (e) {
            var nm = archItems.filter(function (it) { return it.uniqueId === e.uniqueId; })[0];
            return (nm && nm.filename ? nm.filename : e.uniqueId) + '：' + (e.message || '未归档');
          }).join('\n');
          window.__toast(
            '部分文件未加入队列（' + started + '/' + uids.length + ' 已加入）',
            'warn',
            head + (errs.length > 3 ? ('\n…另有 ' + (errs.length - 3) + ' 个') : '')
          );
        } else {
          window.__toast('已加入归档队列', 'success', label + ' → ' + dir + (deleteLocal ? '（归档后将自动删除本地）' : ''));
        }
        if (window.__localClearSelection) window.__localClearSelection();
        __archPollStart();
      } else {
        var msg = (d && d.message) || '后端返回错误';
        if (errs.length) msg += '\n' + errs.slice(0, 3).map(function (e) { return e.message || ''; }).filter(Boolean).join('\n');
        window.__toast('归档提交失败', 'error', msg);
      }
      if (submitBtn) submitBtn.disabled = false;
      return null;
    }).catch(function () {
      if (submitBtn) submitBtn.disabled = false;
      window.__toast('归档提交失败', 'error', '网络错误');
    });
  };

  /* ---------------- 归档进度轮询 ---------------- */
  var archTimer = null;
  var archIdleCount = 0;
  var archPollSeq = 0;   /* 轮询请求序号：后发先至时旧响应不得覆盖新状态 */
  function archApplyButton(btn, j) {
    var st = j.state;
    if (st === 'uploading') { btn.textContent = '归档中 ' + (j.progress || 0) + '%'; btn.disabled = true; btn.title = j.remotePath || ''; }
    else if (st === 'queued') { btn.textContent = '排队中…'; btn.disabled = true; btn.title = j.remotePath || ''; }
    else if (st === 'done') {
      if (j.localDeleted) {
        btn.textContent = '已归档 (本地已删)';
        btn.disabled = true;
        btn.title = '已归档到 ' + (j.remotePath || '') + '，本地原文件已释放';
      } else if (j.localReappeared) {
        // 云端已有归档，磁盘上又出现同内容副本（重新下载/换账号目录）：
        // 只提示待自动清理，不给「重新归档」入口，避免把几个 GB 白传一遍。
        btn.textContent = '已归档 · 本地有新副本';
        btn.disabled = true;
        btn.title = '已归档到 ' + (j.remotePath || '') + '，本地这份副本会在下次对账核验云端一致后自动删除';
      } else if (j.deleteLocal) {
        // 请求了删本地但任务记录里没有 local_deleted：删除失败或尚未执行，
        // 不能宣称「本地已删」，保留按钮让用户可重试。
        btn.textContent = '已归档 (本地待清理)';
        btn.disabled = false;
        btn.title = '已归档到 ' + (j.remotePath || '') +
          (j.localDeleteError ? ('，删除本地失败：' + j.localDeleteError)
                              : '，本地文件尚未确认删除') + '，点击可重试';
      } else {
        btn.textContent = '重新归档';
        btn.disabled = false;
        btn.title = '已归档到 ' + (j.remotePath || '');
      }
    }
    else if (st === 'failed') { btn.textContent = '归档失败 · 重试'; btn.disabled = false; btn.title = j.error || '归档失败，点击重试'; }
    else if (st === 'cancelled') { btn.textContent = '重新归档'; btn.disabled = false; btn.title = '上次已取消，点击重新归档'; }
  }
  function archApplyPill(p, j) {
    p.className = 'pill ' + (j.pillCls || 'pending');
    while (p.firstChild) p.removeChild(p.firstChild);
    var dot = document.createElement('span');
    dot.className = 'p-dot';
    p.appendChild(dot);
    var label = document.createElement('span');
    label.textContent = j.pillLabel || '';
    p.appendChild(label);
  }
  function __archPollTick() {
    if (!__pollAllowed()) return;   // 后台标签页不轮询
    var seq = ++archPollSeq;
    fetch('/archive/status', { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (seq !== archPollSeq) return null;   // 已有更新的一跳在途/已落地，丢弃旧响应
        if (!d || !d.ok) return null;
        var jobs = d.jobs || [];
        var byUid = {};
        var active = false;
        jobs.forEach(function (j) {
          if (!j || !j.uniqueId) return;
          var cur = byUid[j.uniqueId];
          // 比较 createdAt，保留该文件最新的一条任务，绝不让历史旧任务覆盖新任务
          if (!cur || (j.createdAt || 0) > (cur.createdAt || 0)) {
            byUid[j.uniqueId] = j;
          }
          if (j.state === 'queued' || j.state === 'uploading') active = true;
        });
        var btns = document.querySelectorAll('[data-arch-btn][data-unique-id]');
        Array.prototype.forEach.call(btns, function (btn) {
          var j = byUid[btn.getAttribute('data-unique-id')];
          if (j) archApplyButton(btn, j);
        });
        var pills = document.querySelectorAll('[data-arch-pill][data-unique-id]');
        Array.prototype.forEach.call(pills, function (p) {
          var j = byUid[p.getAttribute('data-unique-id')];
          if (j) archApplyPill(p, j);
        });
        if (active) {
          archIdleCount = 0;
        } else {
          archIdleCount++;
          if (archIdleCount >= 3 && archTimer) {
            clearInterval(archTimer);
            archTimer = null;
            archIdleCount = 0;
          }
        }
        return null;
      })
      .catch(function () { /* 网络抖动忽略，下个周期再试 */ });
  }
  function __archPollStart() {
    archIdleCount = 0;
    if (!archTimer) {
      archTimer = setInterval(__archPollTick, 2000);
    }
    __archPollTick();
  }
  window.__archPollStart = __archPollStart;
  // boost 切页离开时停掉轮询，避免长寿命文档里定时器泄漏
  window.__pageOnLeave(function () {
    archPollSeq++;   // 作废在途响应，切回时不被离开前的慢响应覆盖
    if (archTimer) { clearInterval(archTimer); archTimer = null; }
  });

  /* ---------------- 本地在存增强：多选、批量归档、单项/批量删除 ---------------- */
  function safeSelectorVal(val) {
    if (window.CSS && typeof CSS.escape === 'function') {
      return CSS.escape(val);
    }
    return String(val).replace(/["\\]/g, '\\$&');
  }

  function removeLocalFileFromDom(uid) {
    var items = document.querySelectorAll('[data-unique-id="' + safeSelectorVal(uid) + '"]');
    Array.prototype.forEach.call(items, function (el) {
      if (el.tagName === 'TR') {
        el.remove();
      } else if (el.classList && el.classList.contains('thumb')) {
        el.remove();
      } else {
        var c = el.closest('tr, .thumb');
        if (c) c.remove();
      }
    });
  }

  function reloadLocalFiles() {
    var form = document.querySelector('form[hx-get="/partials/local-files"]');
    if (form && window.htmx) {
      htmx.trigger(form, 'change');
    }
  }

  function getCheckedUniqueIds() {
    var checked = document.querySelectorAll('.local-check:checked');
    var seen = {};
    var uids = [];
    Array.prototype.forEach.call(checked, function (c) {
      var uid = c.getAttribute('data-unique-id');
      if (uid && !seen[uid]) {
        seen[uid] = true;
        uids.push(uid);
      }
    });
    return uids;
  }

  window.__localCheckChange = function (cb) {
    var uid = cb.getAttribute('data-unique-id');
    var isChecked = !!cb.checked;
    if (uid) {
      var allWithUid = document.querySelectorAll('.local-check[data-unique-id="' + safeSelectorVal(uid) + '"]');
      Array.prototype.forEach.call(allWithUid, function (other) {
        if (other !== cb) other.checked = isChecked;
        var parent = other.closest('.thumb, tr');
        if (parent) parent.classList.toggle('selected', isChecked);
      });
    }
    var currentParent = cb.closest('.thumb, tr');
    if (currentParent) currentParent.classList.toggle('selected', isChecked);
    window.__localUpdateSelection();
  };

  window.__localUpdateSelection = function () {
    var uids = getCheckedUniqueIds();
    var count = uids.length;

    var allChecks = document.querySelectorAll('.local-check');
    var allUidsSeen = {};
    Array.prototype.forEach.call(allChecks, function (c) {
      var u = c.getAttribute('data-unique-id');
      if (u) allUidsSeen[u] = true;
    });
    var totalUniqueFiles = Object.keys(allUidsSeen).length;

    var bar = document.getElementById('localBatchBar');
    var countEl = document.getElementById('localSelectedCount');
    if (countEl) countEl.textContent = count;
    if (bar) bar.style.display = count > 0 ? '' : 'none';

    var isAll = totalUniqueFiles > 0 && count === totalUniqueFiles;
    var isIndet = count > 0 && count < totalUniqueFiles;
    var top = document.getElementById('localSelAllTop');
    var tbl = document.getElementById('localSelAllTable');
    [top, tbl].forEach(function (el) {
      if (el) {
        el.checked = isAll;
        el.indeterminate = isIndet;
      }
    });
  };

  window.__localSelAll = function (sourceCheckbox) {
    var isChecked = !!(sourceCheckbox && sourceCheckbox.checked);
    var checks = document.querySelectorAll('.local-check');
    Array.prototype.forEach.call(checks, function (c) {
      c.checked = isChecked;
      var parent = c.closest('.thumb, tr');
      if (parent) parent.classList.toggle('selected', isChecked);
    });
    var top = document.getElementById('localSelAllTop');
    var tbl = document.getElementById('localSelAllTable');
    if (top && top !== sourceCheckbox) { top.checked = isChecked; top.indeterminate = false; }
    if (tbl && tbl !== sourceCheckbox) { tbl.checked = isChecked; tbl.indeterminate = false; }
    window.__localUpdateSelection();
  };

  window.__localClearSelection = function () {
    var checks = document.querySelectorAll('.local-check');
    Array.prototype.forEach.call(checks, function (c) {
      c.checked = false;
      var parent = c.closest('.thumb, tr');
      if (parent) parent.classList.remove('selected');
    });
    var top = document.getElementById('localSelAllTop');
    var tbl = document.getElementById('localSelAllTable');
    if (top) { top.checked = false; top.indeterminate = false; }
    if (tbl) { tbl.checked = false; tbl.indeterminate = false; }
    window.__localUpdateSelection();
  };

  window.__localCardClick = function (evt, container) {
    if (evt.target.closest('button, a, label, input')) return;
    var cb = container.querySelector('.local-check');
    if (cb) {
      cb.checked = !cb.checked;
      window.__localCheckChange(cb);
    }
  };

  window.__bulkMoveLocal = function () {
    var sel = document.getElementById('moveDstSelect');
    var checked = document.querySelectorAll('.local-check:checked');
    var seen = {}, uids = [], paths = [], totalBytes = 0;
    Array.prototype.forEach.call(checked, function (c) {
      var uid = c.getAttribute('data-unique-id');
      if (!uid || seen[uid]) return;
      seen[uid] = true;
      uids.push(uid);
      paths.push(c.getAttribute('data-local-path') || '');
      totalBytes += Number(c.getAttribute('data-size-bytes') || 0) || 0;
    });
    if (!uids.length) { window.__toast('请先勾选要搬迁的文件', 'error'); return; }
    // §7.5.1：目标盘下拉只列其他已配置、已挂载、未满、且剩余 >= 所选文件总大小 + 余量的盘
    fetch('/api/storage/disks', { headers: { 'Accept': 'application/json' }, cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (info) {
        var disks = (info && info.disks) || [];
        var gb = 1024 * 1024 * 1024;
        var margin = Math.max(gb, Number((info && info.waterGB) || 5) * gb);
        var ownerOf = function (p) {
          var best = '';
          disks.forEach(function (d) {
            if (!d.path || !p) return;
            var root = String(d.path).replace(/[\\/]+$/, '');
            if (p === root || p.indexOf(root + '/') === 0 || p.indexOf(root + '\\') === 0) {
              if (root.length > best.length) best = root;
            }
          });
          return best;
        };
        var owners = {};
        paths.forEach(function (p) { var o = ownerOf(p); if (o) owners[o] = true; });
        var cands = disks.filter(function (d) {
          return d.exists && d.state !== 'full' && !owners[d.path] &&
                 Number(d.free || 0) >= totalBytes + margin;
        });
        if (sel) {
          while (sel.options.length > 1) sel.remove(1);
          cands.forEach(function (d) {
            var o = document.createElement('option');
            o.value = d.path;
            o.textContent = d.name + '（剩 ' + (Number(d.free || 0) / gb).toFixed(1) + ' GB）';
            sel.appendChild(o);
          });
        }
        if (!cands.length) {
          window.__toast('没有可用的目标盘', 'error', '需要另一块已挂载、未满，且剩余空间 ≥ 所选文件大小 + 余量的盘');
          return;
        }
        var dst = sel && sel.value && cands.some(function (d) { return d.path === sel.value; }) ? sel.value : cands[0].path;
        if (sel) sel.value = dst;
        var hit = cands.filter(function (d) { return d.path === dst; })[0] || cands[0];
        var go = function () {
          var start = function () {
            // 行内「搬迁中」标记（§7.5.6）：迁移期间该行置灰并禁止再勾选
            Array.prototype.forEach.call(checked, function (c) {
              var row = c.closest('tr') || c.closest('.thumb');
              if (row) {
                row.classList.add('is-migrating');
                row.style.opacity = '0.55';
                var pill = row.querySelector('[data-arch-pill]');
                if (pill) { pill.className = 'pill pending'; pill.innerHTML = '<span class="p-dot"></span>搬迁中'; }
              }
              c.disabled = true;
            });
            if (window.__toast) window.__toast('开始搬迁 ' + uids.length + ' 个文件到 ' + hit.name + '…', 'info');
            fetch('/api/storage/migrate', { method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ uids: uids, dstRoot: dst }) })
              .then(function (r) { return r.json(); })
              .then(function (d) {
                if (!d || !d.ok) {
                  window.__toast((d && d.message) || '搬迁启动失败', 'error');
                  setTimeout(function () { location.reload(); }, 600);
                  return;
                }
                var timer = setInterval(function () {
                  fetch('/api/storage/migrate/status', { cache: 'no-store' }).then(function (r) { return r.json(); })
                    .then(function (st) {
                      if (st.running) {
                        var pct = st.percent ? (' ' + st.percent + '%') : '';
                        Array.prototype.forEach.call(document.querySelectorAll('[data-mig-pill]'), function (el) {
                          el.innerHTML = '<span class="p-dot"></span>搬迁中' + pct;
                        });
                        return;
                      }
                      clearInterval(timer);
                      var ok = (st.results || []).filter(function (x) { return x.ok; }).length;
                      var bad = (st.results || []).filter(function (x) { return !x.ok; });
                      window.__toast('搬迁完成：成功 ' + ok + ' 个' + (bad.length ? '，失败 ' + bad.length + ' 个' + (bad[0].error ? '（' + bad[0].error + '）' : '') : ''), bad.length ? 'error' : 'success');
                      setTimeout(function () { location.reload(); }, 800);
                    }).catch(function () { clearInterval(timer); });
                }, 800);
              }).catch(function () { window.__toast('网络错误', 'error'); });
          };
          start();
        };
        var msg = '把选中的 ' + uids.length + ' 个文件搬到 ' + hit.name + '（' + dst + '）？';
        if (window.__uiConfirm) {
          window.__uiConfirm({
            title: '搬到另一块盘', okText: '开始搬迁',
            meta: [['文件数', uids.length + ' 个'], ['目标盘', hit.name + '（' + dst + '）']],
            warn: '搬迁期间这些文件暂不可删除/改名/归档，完成后源盘上的文件会被移除（失败自动回滚）'
          }).then(function (ok) { if (ok) go(); });
        } else if (window.confirm(msg)) { go(); }
      })
      .catch(function () { window.__toast('读取磁盘列表失败', 'error'); });
  };

  window.__bulkArchiveLocal = function () {
    var checked = document.querySelectorAll('.local-check:checked');
    if (!checked.length) {
      window.__toast('请先勾选要归档的文件', 'error');
      return;
    }
    var seen = {};
    var items = [];
    var unarchivable = 0;
    Array.prototype.forEach.call(checked, function (c) {
      var uid = c.getAttribute('data-unique-id');
      if (!uid || seen[uid]) return;
      seen[uid] = true;
      var fn = c.getAttribute('data-filename') || '';
      var sz = c.getAttribute('data-size') || '';
      var sc = c.getAttribute('data-source') || '';
      var ad = c.getAttribute('data-arch-dir') || '';
      var archEnabled = c.getAttribute('data-arch-enabled') !== '0';
      if (!archEnabled) unarchivable++;
      items.push({ uniqueId: uid, filename: fn, size: sz, source: sc, archDir: ad, archEnabled: archEnabled });
    });

    if (!items.length) {
      window.__toast('所选项目中没有有效的文件', 'error');
      return;
    }
    if (unarchivable > 0) {
      var proceed = window.__uiConfirm && window.__uiConfirm({
        title: '部分文件无法归档',
        body: '选中的文件中有 ' + unarchivable + ' 个尚未下载完成（无法归档），是否跳过未完成文件，继续对其余 ' + (items.length - unarchivable) + ' 个文件进行归档？',
        okText: '跳过并继续'
      }) || Promise.resolve(window.confirm('选中的文件中有 ' + unarchivable + ' 个尚未下载完成（无法归档），是否跳过未完成文件，继续对其余 ' + (items.length - unarchivable) + ' 个文件进行归档？'));
      proceed.then(function (ok) {
        if (!ok) return;
        items = items.filter(function (it) { return it.archEnabled; });
        if (!items.length) {
          window.__toast('没有已完成下载、可归档的文件', 'error');
          return;
        }
        window.__openArchive(items);
      });
      return;
    }
    window.__openArchive(items);
  };

  window.__deleteLocalOne = function (btn) {
    var uid = btn.getAttribute('data-unique-id');
    var filename = btn.getAttribute('data-filename') || '该文件';
    if (!uid) {
      window.__toast('缺少文件 ID，无法删除', 'error');
      return;
    }
    var confirmDel = window.__uiConfirm
      ? window.__uiConfirm({
          title: '删除本地原文件',
          danger: true,
          okText: '删除',
          meta: [['文件名', filename]],
          warn: '删除后立即释放磁盘空间，无法恢复'
        })
      : Promise.resolve(window.confirm('确定要彻底删除本地原文件吗？\n\n文件名: ' + filename + '\n\n删除后将永久释放磁盘空间，无法恢复。'));
    confirmDel.then(function (ok) {
      if (!ok) return;
    btn.disabled = true;
    postJSON('/library/local/delete', { uniqueId: uid })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        btn.disabled = false;
        if (d && d.ok) {
          window.__toast('本地文件删除成功', 'success', filename);
          removeLocalFileFromDom(uid);
          window.__localUpdateSelection();
          reloadLocalFiles();
        } else {
          window.__toast('删除本地文件失败', 'error', (d && d.message) || '后端返回错误');
        }
        return null;
      })
      .catch(function () {
        btn.disabled = false;
        window.__toast('删除本地文件失败', 'error', '网络错误');
      });
    });
  };

  /* ---- 本地落地文件改名：downloads/ 里的插件推送 / m3u8 成品 ---- */
  /* TG 下载的任务文件不走这里：后端 FileRecord 里存着 file_name，单方面改
     磁盘会让台账与后端错位，所以服务端也只认 local: 前缀的 uid。 */
  window.__renameLocalFile = function (btn) {
    var uid = btn.getAttribute('data-unique-id');
    var filename = btn.getAttribute('data-filename') || '';
    if (!uid) {
      window.__toast('缺少文件 ID，无法改名', 'error');
      return;
    }
    var ask = window.__uiPrompt
      ? window.__uiPrompt({
          title: '重命名本地文件',
          label: '新文件名',
          value: filename,
          okText: '改名',
          meta: [['当前文件', filename]],
          hint: '只改下载目录里的文件名；不带后缀时自动保留原后缀。'
        })
      : Promise.resolve(window.prompt('新文件名', filename));
    ask.then(function (newName) {
      if (newName == null) return;                 // 取消
      newName = String(newName || '').trim();
      if (!newName || newName === filename) return;
      btn.disabled = true;
      postJSON('/library/local/rename', { uniqueId: uid, newName: newName })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          btn.disabled = false;
          if (d && d.ok) {
            if (d.changed === false) {
              window.__toast('名字未变化', 'success', d.newName || newName);
              return null;
            }
            window.__toast('已改名', 'success', filename + ' → ' + (d.newName || newName));
            // uid 是「文件名哈希」，改名后旧 uid 立刻失效 —— 整段重拉最稳。
            reloadLocalFiles();
          } else {
            window.__toast('改名失败', 'error', (d && d.message) || '后端返回错误');
          }
          return null;
        })
        .catch(function () {
          btn.disabled = false;
          window.__toast('改名失败', 'error', '网络错误');
        });
    });
  };

  window.__bulkDeleteLocal = function () {
    var uids = getCheckedUniqueIds();
    if (!uids.length) {
      window.__toast('请先勾选要删除的文件', 'error');
      return;
    }
    if (uids.length > 100) {
      window.__toast('单次最多批量删除 100 个文件', 'error');
      return;
    }
    var confirmDel = window.__uiConfirm
      ? window.__uiConfirm({
          title: '批量删除本地原文件',
          danger: true,
          okText: '删除 ' + uids.length + ' 个',
          warn: '此操作将永久释放磁盘空间，无法恢复'
        })
      : Promise.resolve(window.confirm('确定要彻底删除选中的 ' + uids.length + ' 个本地原文件吗？\n\n此操作将永久释放磁盘空间，无法恢复。'));
    confirmDel.then(function (ok) {
      if (!ok) return;
    var btn = document.getElementById('btnBatchDelete');
    if (btn) btn.disabled = true;
    postJSONConfirmed('/library/local/delete', { uniqueIds: uids }, '批量删除本地原文件')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (btn) btn.disabled = false;
        if (d && d.ok) {
          window.__toast('本地文件批量删除成功', 'success', d.message || ('已删除 ' + (d.deleted || uids.length) + ' 个文件'));
          (d.deletedUids || uids).forEach(function (uid) {
            removeLocalFileFromDom(uid);
          });
          window.__localClearSelection();
          reloadLocalFiles();
        } else {
          window.__toast('批量删除失败', 'error', (d && d.message) || '后端返回错误');
        }
        return null;
      })
      .catch(function () {
        if (btn) btn.disabled = false;
        window.__toast('批量删除失败', 'error', '网络错误');
      });
    });
  };

  /* ---------------- 云端归档增强：云端删除、失效清理、文件取回与轮询 ---------------- */
  /* ---- 单卡抽帧补图：不进批量模式，只补这一张、原地刷新 ---- */
  window.__frameCloudFile = function (btn) {
    var path = btn.getAttribute('data-cloud-path');
    if (!path || btn.disabled) return;
    var card = btn.closest('[data-cloud-file]');
    btn.disabled = true;
    btn.classList.add('is-busy');
    var done = function (ok, msg) {
      btn.disabled = false;
      btn.classList.remove('is-busy');
      if (window.__toast) window.__toast(ok ? '补图完成' : '补图失败',
                                          ok ? 'success' : 'error', msg || '');
    };
    fetch('/library/cloud/frame-thumb/batch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json',
                 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
      body: JSON.stringify({ paths: [path], force: true })
    }).then(function (r) { return r.json(); }).then(function (data) {
      if (!data || !data.ok) throw new Error((data && data.message) || '提交失败');
      var poll = function () {
        fetch('/library/cloud/frame-thumb/batch/' + data.id,
              { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.message) || '进度查询失败');
            if (!d.finished) { setTimeout(poll, 1200); return; }
            if (!d.done) { done(false, '抽帧未成功，稍后再试'); return; }
            if (card) {
              var url = card.getAttribute('data-frame-url');
              var imgBox = card.querySelector('.t-img');
              if (url && imgBox) {
                var bust = url + (url.indexOf('?') >= 0 ? '&' : '?') + 'v=' + Date.now();
                ['t-bg', 't-fg'].forEach(function (cls) {
                  var img = imgBox.querySelector('img.' + cls);
                  if (!img) {
                    img = document.createElement('img');
                    img.className = cls;
                    img.loading = 'lazy'; img.decoding = 'async';
                    if (cls === 't-bg') img.setAttribute('aria-hidden', 'true');
                    imgBox.appendChild(img);
                  }
                  img.removeAttribute('data-fb-src');
                  img.removeAttribute('data-fb');
                  img.style.display = '';
                  img.src = bust;
                });
                var holder = imgBox.querySelectorAll('svg[data-fb-holder], .t-ext');
                holder.forEach(function (el) { el.remove(); });
                card.setAttribute('data-has-thumb', '1');
              }
            }
            done(true);
          }).catch(function (e) { done(false, String(e && e.message || e)); });
      };
      poll();
    }).catch(function (e) { done(false, String(e && e.message || e)); });
  };

  /* ---- 云端视频详情弹窗 + 多帧选封面 ----
     点卡片缩略图/文件名打开；弹窗 fixed，关掉回到原滚动位。
     操作全部复用卡片已有按钮（改名/复制/移动/删除/取回/OpenList），
     详情层不另写一套接口；封面候选走 /library/cloud/cover/*。 */
  var cloudDetail = null;   // {card, path, filename, batch, token, detail, scrollY}
  function cdEl(id) { return document.getElementById(id); }
  function cdFmtDuration(secs) {
    var n = Math.round(Number(secs) || 0);
    if (!n) return '未知（抽帧后显示）';
    var h = Math.floor(n / 3600), m = Math.floor((n % 3600) / 60), sec = n % 60;
    var pad = function (x) { return (x < 10 ? '0' : '') + x; };
    return h ? (h + ':' + pad(m) + ':' + pad(sec)) : (m + ':' + pad(sec));
  }
  function cdSetPreview(url, filename) {
    var box = cdEl('cdPreview');
    if (!box) return;
    while (box.firstChild) box.removeChild(box.firstChild);
    if (url) {
      var img = document.createElement('img');
      img.src = url; img.alt = filename || '';
      img.onerror = function () {
        while (box.firstChild) box.removeChild(box.firstChild);
        var d = document.createElement('div');
        d.className = 'cd-noimg';
        d.textContent = '暂无封面图，点下方「抽多帧选封面」补一张';
        box.appendChild(d);
      };
      box.appendChild(img);
    } else {
      var d = document.createElement('div');
      d.className = 'cd-noimg';
      d.textContent = '暂无封面图，点下方「抽多帧选封面」补一张';
      box.appendChild(d);
    }
  }
  function cdRenderMeta(d) {
    var box = cdEl('cdMeta');
    if (!box) return;
    while (box.firstChild) box.removeChild(box.firstChild);
    var rows = [
      ['文件名', d.filename],
      ['大小', d.size || '未知'],
      ['时长', cdFmtDuration(d.duration)],
      ['云端路径', d.cloud_path],
      ['归档时间', d.archived_time || '未知'],
      ['台账', d.source_label || (d.in_ledger ? '台账内' : '台账外')],
      ['缩略图来源', d.thumb_source || '无'],
      ['状态', d.status === 'missing' ? '云端失效' : '云端在存']
    ];
    rows.forEach(function (r) {
      var row = document.createElement('div');
      row.className = 'kv-row';
      var k = document.createElement('span'); k.textContent = r[0];
      var v = document.createElement('span'); v.textContent = r[1] || '';
      row.appendChild(k); row.appendChild(v);
      box.appendChild(row);
    });
    var cover = cdEl('cdCover');
    if (cover) cover.style.display = d.is_video && d.status !== 'missing' ? '' : 'none';
    var play = cdEl('cdPlayBtn');
    if (play) play.style.display = d.is_video && d.status !== 'missing' ? '' : 'none';
  }
  function cdRefreshCardImage(frameUrl) {
    if (!cloudDetail || !cloudDetail.card || !frameUrl) return;
    var imgBox = cloudDetail.card.querySelector('.t-img');
    if (!imgBox) return;
    var bust = frameUrl + (frameUrl.indexOf('?') >= 0 ? '&' : '?') + 'v=' + Date.now();
    ['t-bg', 't-fg'].forEach(function (cls) {
      var img = imgBox.querySelector('img.' + cls);
      if (!img) {
        img = document.createElement('img');
        img.className = cls; img.loading = 'lazy'; img.decoding = 'async';
        if (cls === 't-bg') img.setAttribute('aria-hidden', 'true');
        imgBox.appendChild(img);
      }
      img.removeAttribute('data-fb-src');
      img.removeAttribute('data-fb');
      img.style.display = '';
      img.src = bust;
    });
    imgBox.querySelectorAll('svg[data-fb-holder], .t-ext').forEach(function (el) { el.remove(); });
    cloudDetail.card.setAttribute('data-has-thumb', '1');
  }
  window.__openCloudDetail = function (el, evt) {
    var card = el && el.closest ? el.closest('[data-cloud-file]') : null;
    if (!card) return;
    /* 批量补图选择模式下点图是勾选，不弹详情 */
    var root = document.querySelector('.cloud-library');
    var selecting = false;
    if (root && window.Alpine && window.Alpine.$data) {
      try { selecting = !!window.Alpine.$data(root).frameSelectMode; } catch (e) {}
    }
    if (selecting) {
      if (evt && evt.target && evt.target.closest && evt.target.closest('.frame-check')) return;
      var check = card.querySelector('[data-frame-check]');
      if (check) { check.checked = !check.checked; check.dispatchEvent(new Event('change', { bubbles: true })); }
      return;
    }
    var modal = cdEl('cloudDetailModal');
    if (!modal) return;
    var path = card.getAttribute('data-cloud-path') || '';
    var filename = card.getAttribute('data-filename') || '';
    cloudDetail = { card: card, path: path, filename: filename,
                    batch: 0, token: '', detail: null,
                    scrollY: window.scrollY || 0 };
    cdStopCoverTimer();   // 清掉上一次打开残留的轮询
    var title = cdEl('cdTitle');
    if (title) { title.textContent = filename || '视频详情'; title.title = filename; }
    var fg = card.querySelector('img.t-fg');
    cdSetPreview(fg && fg.style.display !== 'none' ? fg.src : '', filename);
    var meta = cdEl('cdMeta');
    if (meta) meta.textContent = '加载详情中…';
    var grid = cdEl('cdCandidates');
    if (grid) while (grid.firstChild) grid.removeChild(grid.firstChild);
    var status = cdEl('cdCoverStatus');
    if (status) status.textContent = '';
    var coverBtn = cdEl('cdCoverBtn');
    if (coverBtn) { coverBtn.disabled = false; coverBtn.textContent = '抽多帧选封面'; }
    modal.classList.add('show');
    modal.style.display = 'grid';
    var lbReset = cdEl('cdLightbox');
    if (lbReset) lbReset.style.display = 'none';
    document.body.style.overflow = 'hidden';
    fetch('/library/cloud/detail?path=' + encodeURIComponent(path),
          { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!cloudDetail || cloudDetail.path !== path) return;
        if (!d || !d.ok) throw new Error((d && d.message) || '详情加载失败');
        cloudDetail.detail = d.detail;
        window.__cloudDetailCoverStatus();
        if (title) title.textContent = d.detail.filename || filename;
        cdSetPreview(d.detail.preview_url || (fg ? fg.src : ''), d.detail.filename);
        cdRenderMeta(d.detail);
      })
      .catch(function (e) {
        if (meta) meta.textContent = '详情加载失败：' + String(e && e.message || e);
      });
  };
  window.__closeCloudDetail = function () {
    if (window.__cdCoverTimer) { clearInterval(window.__cdCoverTimer); window.__cdCoverTimer = null; }
    if (window.__cdCloseLightbox) window.__cdCloseLightbox();
    var modal = cdEl('cloudDetailModal');
    if (modal) { modal.classList.remove('show'); modal.style.display = 'none'; }
    document.body.style.overflow = '';
    if (cloudDetail && cloudDetail.scrollY) window.scrollTo(0, cloudDetail.scrollY);
    cloudDetail = null;
  };
  if (!window.__cloudDetailEsc) {
    window.__cloudDetailEsc = true;
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        var modal = cdEl('cloudDetailModal');
        if (modal && modal.style.display !== 'none') window.__closeCloudDetail();
      }
    });
    /* 后台标签页定时器会被浏览器降到 1 分钟一次：切回页面立刻补查一次状态，
       不用等下一个节拍，也不用来回重开详情。 */
    document.addEventListener('visibilitychange', function () {
      if (document.hidden || !cloudDetail) return;
      var modal = cdEl('cloudDetailModal');
      if (modal && modal.style.display !== 'none') window.__cloudDetailCoverStatus();
    });
  }
  window.__cloudDetailAction = function (action) {
    if (!cloudDetail) return;
    var card = cloudDetail.card, path = cloudDetail.path;
    var filename = (cloudDetail.detail && cloudDetail.detail.filename) || cloudDetail.filename;
    if (action === 'copy-path') {
      var done = function () { if (window.__toast) window.__toast('云端路径已复制', 'success', path); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(path).then(done).catch(function () { window.prompt('请复制云端路径：', path); });
      } else { window.prompt('请复制云端路径：', path); }
      return;
    }
    /* 其余操作关详情后点卡片原按钮，复用既有确认/进度/就地更新逻辑 */
    var sel = { rename: '[data-cloud-rename-btn]', copy: '[data-cloud-copy-btn]',
                move: '[data-cloud-move-btn]', delete: '[data-cloud-delete-btn]',
                retrieve: '[data-retrieve-btn]', openlist: 'a[data-openlist-url]' }[action];
    window.__closeCloudDetail();
    if (action === 'play') {
      if (window.__playCloudVideo) window.__playCloudVideo(path, filename);
      return;
    }
    var btn = card && sel ? card.querySelector(sel) : null;
    if (btn && !btn.disabled) btn.click();
    else if (window.__toast) window.__toast('该操作当前不可用', 'warning');
  };
  function cdRenderCandidates(d) {
    var btn = cdEl('cdCoverBtn'), status = cdEl('cdCoverStatus'), grid = cdEl('cdCandidates');
    if (!cloudDetail) return;
    cloudDetail.token = d.token || cloudDetail.token;
    cloudDetail.batch = (d.batch || 0) + 1;
    if (d.duration && cloudDetail.detail && !cloudDetail.detail.duration) {
      cloudDetail.detail.duration = d.duration;
      cdRenderMeta(cloudDetail.detail);
    }
    if (btn) { btn.disabled = false; btn.textContent = '重新抽一批'; }
    if (status) {
      var remain = d.expires_at ? Math.max(0, Math.round((d.expires_at * 1000 - Date.now()) / 60000)) : 0;
      status.textContent = '候选已抽好，点一张放大看全图再确认（共 ' + d.items.length + ' 张）' +
        (remain ? '；' + remain + ' 分钟内没选自动删除' : '');
    }
    if (!grid) return;
    while (grid.firstChild) grid.removeChild(grid.firstChild);
    d.items.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'cd-cand';
      b.title = '放大预览（' + cdFmtDuration(it.seek) + ' 处）';
      var img = document.createElement('img');
      img.src = it.url; img.alt = '候选帧 ' + cdFmtDuration(it.seek);
      img.loading = 'eager'; img.decoding = 'async';
      b.appendChild(img);
      var seek = document.createElement('span');
      seek.className = 'cd-seek'; seek.textContent = cdFmtDuration(it.seek);
      b.appendChild(seek);
      if (it.blank) {
        var bl = document.createElement('span');
        bl.className = 'cd-blank'; bl.textContent = '疑似白/黑帧';
        b.appendChild(bl);
      }
      b.onclick = function () { window.__cdOpenLightbox(b, it); };
      grid.appendChild(b);
    });
  }
  function cdStopCoverTimer() {
    if (window.__cdCoverTimer) { clearInterval(window.__cdCoverTimer); window.__cdCoverTimer = null; }
  }
  function cdCoverState(d) {
    var btn = cdEl('cdCoverBtn'), status = cdEl('cdCoverStatus');
    if (!cloudDetail || !d) return;
    if (!d.ok) {
      // 接口拒绝/校验失败也要复位，否则按钮永远卡在「后台抽帧中…」
      cdStopCoverTimer();
      if (btn) { btn.disabled = false; btn.textContent = '抽多帧选封面'; }
      if (status) status.textContent = d.message || '抽帧状态查询失败，请稍后重试';
      return;
    }
    if (d.state === 'done' && d.items && d.items.length) {
      cdStopCoverTimer();   // 抽完即停：之前定时器不清理，弹窗开着会一直空轮询
      cdRenderCandidates(d);
      return;
    }
    if (d.state === 'running') {
      if (btn) { btn.disabled = true; btn.textContent = '后台抽帧中…'; }
      if (status) status.textContent = '后台抽帧中，完成后这里会自动显示候选；也可关弹窗或离开页面，回来打开详情就能选封面';
      if (!window.__cdCoverTimer) {
        window.__cdCoverTimer = setInterval(window.__cloudDetailCoverStatus, 3000);
      }
      return;
    }
    cdStopCoverTimer();
    if (btn) { btn.disabled = false; btn.textContent = (d.state === 'failed' || d.state === 'expired') ? '重新抽多帧选封面' : '抽多帧选封面'; }
    if (status && (d.state === 'failed' || d.state === 'expired')) status.textContent = d.error || '抽帧未成功，再点一次试试';
  }
  window.__cloudDetailCoverStatus = function () {
    if (!cloudDetail) return;
    var path = cloudDetail.path;
    fetch('/library/cloud/cover/status?path=' + encodeURIComponent(path),
          { headers: { 'Accept': 'application/json' }, cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) { if (cloudDetail && cloudDetail.path === path) cdCoverState(d); })
      .catch(function () { /* 合理忽略: 详情封面状态轮询，失败下个周期再取 */ });
  };
  window.__cloudDetailCover = function () {
    if (!cloudDetail) return;
    var btn = cdEl('cdCoverBtn'), status = cdEl('cdCoverStatus');
    var path = cloudDetail.path;
    var force = !!(btn && btn.textContent.indexOf('重新抽一批') >= 0);
    cdStopCoverTimer();
    if (btn) { btn.disabled = true; btn.textContent = '后台抽帧中…'; }
    if (status) status.textContent = '已启动后台抽帧，可关弹窗或离开页面，回来打开详情就能选封面';
    postJSON('/library/cloud/cover/candidates',
             { path: path, batch: cloudDetail.batch, force: force })
      .then(function (r) { return r.json(); })
      .then(function (d) { if (cloudDetail && cloudDetail.path === path) cdCoverState(d); })
      .catch(function () {
        if (btn) { btn.disabled = false; btn.textContent = '抽多帧选封面'; }
        if (status) status.textContent = '启动抽帧失败，网络错误';
      });
  };
  window.__cdOpenLightbox = function (btn, it) {
    var lb = cdEl('cdLightbox'), img = cdEl('cdLightImg'), seek = cdEl('cdLightSeek');
    if (!lb || !img) { window.__cloudDetailPickCover(btn, it.index); return; }
    window.__cdPendingPick = { btn: btn, index: it.index };
    img.src = it.url;
    if (seek) seek.textContent = cdFmtDuration(it.seek) + ' 处' + (it.blank ? '（疑似白/黑帧）' : '');
    lb.style.display = 'grid';
  };
  window.__cdCloseLightbox = function () {
    var lb = cdEl('cdLightbox');
    if (lb) lb.style.display = 'none';
    window.__cdPendingPick = null;
  };
  window.__cdConfirmPick = function () {
    var p = window.__cdPendingPick;
    window.__cdCloseLightbox();
    if (p) window.__cloudDetailPickCover(p.btn, p.index);
  };
  window.__cloudDetailPickCover = function (btn, index) {
    if (!cloudDetail || !cloudDetail.token) return;
    var path = cloudDetail.path, token = cloudDetail.token;
    var grid = cdEl('cdCandidates'), status = cdEl('cdCoverStatus');
    if (grid) grid.querySelectorAll('.cd-cand').forEach(function (el) { el.disabled = true; });
    postJSON('/library/cloud/cover/select', { path: path, token: token, index: index })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (grid) grid.querySelectorAll('.cd-cand').forEach(function (el) { el.disabled = false; });
        if (!d || !d.ok) {
          if (status) status.textContent = (d && d.message) || '设封面失败';
          return;
        }
        if (grid) grid.querySelectorAll('.cd-cand').forEach(function (el) { el.classList.remove('is-picked'); });
        if (btn) btn.classList.add('is-picked');
        // frame_url 已带 ?path= 查询串，缓存戳必须用 & 接：用 ? 接会把 ?v= 吃进 path 参数，
        // /library/cloud/frame-thumb 收到带 ?v= 的路径查不到台账 → 404 → 主预览回落「暂无封面图」
        var bust = d.frame_url + (d.frame_url.indexOf('?') >= 0 ? '&' : '?') + 'v=' + Date.now();
        cdSetPreview(bust, cloudDetail ? cloudDetail.filename : '');
        cdRefreshCardImage(d.frame_url);
        if (cloudDetail && cloudDetail.detail) {
          cloudDetail.detail.thumb_source = '抽帧封面';
          cloudDetail.detail.frame_cached = true;
          cdRenderMeta(cloudDetail.detail);
        }
        if (status) status.textContent = '已设为封面，刷新页面也是这张';
        if (window.__toast) window.__toast('已设为封面', 'success');
      })
      .catch(function () {
        if (grid) grid.querySelectorAll('.cd-cand').forEach(function (el) { el.disabled = false; });
        if (status) status.textContent = '设封面失败，网络错误';
      });
  };

  /* ---- 云端改名：OpenList 与本地记录同步 ---- */
  window.__renameCloudFile = function (btn) {
    var path = btn.getAttribute('data-cloud-path');
    var filename = btn.getAttribute('data-filename') || '';
    if (!path) {
      window.__toast('缺少云端路径，无法改名', 'error');
      return;
    }
    window.__uiPrompt({
      title: '重命名云端文件',
      label: '新文件名',
      value: filename,
      okText: '改名',
      meta: [['云端路径', path]],
      hint: '只改文件名，目录不变；不带后缀时自动保留原后缀。改名同步 OpenList 云端与本地记录。'
    }).then(function (newName) {
      if (newName == null) return;               // 取消
      newName = String(newName || '').trim();
      if (!newName || newName === filename) return;
      btn.disabled = true;
      postJSON('/library/cloud/rename', { remotePath: path, newName: newName })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          btn.disabled = false;
          if (d && d.ok) {
            var nn = d.newName || newName;
            var np = d.newPath || '';
            window.__toast('已改名', 'success', filename + ' → ' + nn);
            // 就地更新卡片文本，免整页刷新（浏览卡片同样适用：用户 m03284）
            var card = btn.closest('.cloud-card, .browse-card, tr');
            if (card) {
              // 卡片根节点自身的 dataset 不会被下面的 querySelectorAll 命中，
              // 但浏览卡片的 __browseOpenOpenList / 资产抽屉都从 dataset 取名与路径，
              // 不一起更新会出现「文字已改、点开还是旧路径」的错位。
              if (card.classList && card.classList.contains('browse-card')) {
                card.setAttribute('data-name', nn);
                if (np) card.setAttribute('data-cloud-path', np);
                var rootUrl = (window.__browseOpenListUrl && window.__browseOpenListUrl(np, '')) || '';
                if (rootUrl) card.setAttribute('data-openlist-url', rootUrl);
                var img = card.querySelector('.t-fg');
                if (img) img.setAttribute('alt', nn);
                // OpenList 胶囊的 title 里写着旧云端路径，改名后不改就是一句假提示
                var olSeg = card.querySelector('.pill-group .seg');
                if (olSeg && np) olSeg.setAttribute('title', '在 OpenList 中打开：' + np);
              }
              var nameEl = card.querySelector('.t-name');
              if (nameEl) { nameEl.textContent = nn; nameEl.title = nn; }
            }
            // 同卡片内其他按钮的 data-cloud-path / data-filename 一并更新，取回/删除照常工作
            if (card) {
              card.querySelectorAll('[data-cloud-path]').forEach(function (el) {
                if (np) el.setAttribute('data-cloud-path', np);
              });
              card.querySelectorAll('[data-filename]').forEach(function (el) {
                el.setAttribute('data-filename', nn);
              });
              // 浏览卡片里 OpenList 是 <button class="seg">，不是 <a>，所以这里
              // 用属性选择器兜住两种标签，统一重拼直达地址。
              card.querySelectorAll('a[data-openlist-url], button[data-openlist-url], .seg[data-openlist-url]').forEach(function (ol) {
                if (!np) return;
                ol.setAttribute('data-cloud-path', np);
                // 重拼 OpenList 直达地址：有公网域名用域名拼，否则退回服务端 base
                var newUrl = (window.__cloudOpenListUrl && window.__cloudOpenListUrl(np, '')) || '';
                if (newUrl) {
                  ol.setAttribute('href', newUrl);
                  ol.setAttribute('data-openlist-url', newUrl);
                }
              });
            }
          } else {
            window.__toast('改名失败', 'error', (d && d.message) || '后端返回错误');
          }
          return null;
        })
        .catch(function () {
          btn.disabled = false;
          window.__toast('改名失败', 'error', '网络错误');
        });
    });
  };

  /* ---- 云端跨盘复制与移动：OpenList 跨网盘 API ---- */
  window.__copyCloudFile = function (btn) {
    if (!btn) return;
    var path = btn.getAttribute('data-cloud-path') || '';
    var filename = btn.getAttribute('data-filename') || '';
    var remoteDir = btn.getAttribute('data-remote-dir') || '';
    var drive = btn.getAttribute('data-drive') || '';
    var jobId = btn.getAttribute('data-job-id') || '';
    var root = document.querySelector('.cloud-library');
    if (root && window.Alpine && window.Alpine.$data) {
      try {
        window.Alpine.$data(root).openTransferModal('copy', {
          filename: filename,
          cloudPath: path,
          srcDir: remoteDir,
          drive: drive,
          jobId: jobId
        });
        return;
      } catch (e) {}
    }
  };

  window.__moveCloudFile = function (btn) {
    if (!btn) return;
    var path = btn.getAttribute('data-cloud-path') || '';
    var filename = btn.getAttribute('data-filename') || '';
    var remoteDir = btn.getAttribute('data-remote-dir') || '';
    var drive = btn.getAttribute('data-drive') || '';
    var jobId = btn.getAttribute('data-job-id') || '';
    var root = document.querySelector('.cloud-library');
    if (root && window.Alpine && window.Alpine.$data) {
      try {
        window.Alpine.$data(root).openTransferModal('move', {
          filename: filename,
          cloudPath: path,
          srcDir: remoteDir,
          drive: drive,
          jobId: jobId
        });
        return;
      } catch (e) {}
    }
  };

  window.__deleteCloudFile = function (btn) {
    var path = btn.getAttribute('data-cloud-path');
    var jid = btn.getAttribute('data-job-id');
    var filename = btn.getAttribute('data-filename') || '该文件';
    if (!path && !jid) {
      window.__toast('缺少云端路径，无法删除', 'error');
      return;
    }
    var confirmDel = window.__uiConfirm
      ? window.__uiConfirm({
          title: '从云端删除文件',
          danger: true,
          okText: '删除',
          meta: [['文件名', filename], ['云端路径', path || '未知']],
          warn: '将删除云端文件并清理本地归档记录，不可恢复'
        })
      : Promise.resolve(window.confirm('确定要从云端删除文件吗？\n\n文件名: ' + filename + '\n云端路径: ' + (path || '未知') + '\n\n此操作将调用 OpenList 删除云端文件并清理本地归档记录，不可恢复。'));
    confirmDel.then(function (ok) {
      if (!ok) return;
    btn.disabled = true;
    postJSON('/library/cloud/delete', { remotePath: path, id: jid })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        btn.disabled = false;
        if (d && d.ok) {
          window.__toast('云端文件已删除', 'success', filename);
          var row = btn.closest('tr, .cloud-card, .browse-card');
          if (row) row.remove();
        } else {
          window.__toast('云端删除失败', 'error', (d && d.message) || '后端返回错误');
        }
        return null;
      })
      .catch(function () {
        btn.disabled = false;
        window.__toast('云端删除失败', 'error', '网络错误');
      });
    });
  };

  var clearingMissing = false;
  window.__clearMissingCloudFiles = function () {
    if (clearingMissing) return;
    var confirmClear = window.__uiConfirm
      ? window.__uiConfirm({
          title: '清理云端失效记录',
          danger: true,
          okText: '清理',
          body: '将清理所有在 OpenList 云端已找不到原文件的归档记录。'
        })
      : Promise.resolve(window.confirm('确定要清理所有云端已失效的记录吗？\n\n将清理所有在 OpenList 云端已找不到原文件的归档记录。'));
    confirmClear.then(function (ok) {
      if (!ok) return;
    clearingMissing = true;
    postJSON('/library/cloud/clear-missing', {})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        clearingMissing = false;
        if (d && d.ok) {
          window.__toast('清理完成', 'success', d.message || ('已清理 ' + (d.cleared || 0) + ' 条失效记录'));
          var missingRows = document.querySelectorAll('tr[data-status="missing"], .cloud-card[data-status="missing"]');
          Array.prototype.forEach.call(missingRows, function (r) { r.remove(); });
          var banner = document.getElementById('missingBanner');
          if (banner) banner.style.display = 'none';
        } else {
          window.__toast('清理失败', 'error', (d && d.message) || '后端返回错误');
        }
        return null;
      })
      .catch(function () {
        clearingMissing = false;
        window.__toast('清理失败', 'error', '网络错误');
      });
    });
  };

  /* ---- 云端取回与状态轮询 ---- */
  var retrieveTimer = null;

  function applyRetrieveButton(btn, job) {
    var textEl = btn.querySelector('.ret-text') || btn;
    var st = job.state;
    if (st === 'downloading') {
      btn.disabled = true;
      textEl.textContent = '取回中 ' + (job.progress || 0) + '%';
      btn.classList.remove('danger');
    } else if (st === 'queued') {
      btn.disabled = true;
      textEl.textContent = '排队中…';
      btn.classList.remove('danger');
    } else if (st === 'done') {
      btn.disabled = false;
      textEl.textContent = '重新取回';
      btn.classList.remove('primary', 'danger');
      btn.classList.add('ghost');
      btn.title = '已取回到本地：' + (job.targetPath || '');
    } else if (st === 'failed') {
      btn.disabled = false;
      textEl.textContent = '取回失败 · 重试';
      btn.classList.add('danger');
      btn.title = job.error || '取回失败，点击重试';
    }
  }

  function applyRetrievePill(pill, job) {
    var st = job.state;
    var cls = '';
    var text = '';
    if (st === 'downloading') {
      cls = 'pending';
      var pct = Math.round(Number(job.progress) || 0);
      text = '取回中 ' + pct + '%';
    } else if (st === 'queued') {
      cls = 'pending';
      text = '排队中';
    } else if (st === 'done') {
      cls = 'ok';
      text = '已取回本地';
    } else if (st === 'failed') {
      cls = 'failed';
      text = '取回失败';
    } else {
      pill.style.display = 'none';
      return;
    }
    pill.style.display = '';
    pill.className = 'pill ' + cls;
    while (pill.firstChild) pill.removeChild(pill.firstChild);
    var dot = document.createElement('span');
    dot.className = 'p-dot';
    pill.appendChild(dot);
    var label = document.createElement('span');
    label.textContent = text;
    pill.appendChild(label);
  }

  var retrieveTimer = null;
  var retrieveIdleCount = 0;
  function __retrievePollTick() {
    if (!__pollAllowed()) return;   // 后台标签页不轮询
    fetch('/library/cloud/retrieve/status', { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok) return null;
        var jobs = d.jobs || [];
        var byPath = {};
        var byId = {};
        var active = false;
        jobs.forEach(function (j) {
          if (!j) return;
          if (j.remotePath) byPath[j.remotePath.toLowerCase()] = j;
          if (j.id) byId[j.id] = j;
          if (j.state === 'queued' || j.state === 'downloading') active = true;
        });

        var btns = document.querySelectorAll('[data-retrieve-btn]');
        Array.prototype.forEach.call(btns, function (btn) {
          var p = (btn.getAttribute('data-cloud-path') || '').toLowerCase();
          var jid = btn.getAttribute('data-job-id') || '';
          var job = (p && byPath[p]) || (jid && byId[jid]);
          if (job) applyRetrieveButton(btn, job);
        });

        var pills = document.querySelectorAll('[data-ret-pill]');
        Array.prototype.forEach.call(pills, function (pill) {
          var p = (pill.getAttribute('data-cloud-path') || '').toLowerCase();
          var job = p && byPath[p];
          if (job) applyRetrievePill(pill, job);
        });

        if (active) {
          retrieveIdleCount = 0;
        } else {
          retrieveIdleCount++;
          if (retrieveIdleCount >= 3 && retrieveTimer) {
            clearInterval(retrieveTimer);
            retrieveTimer = null;
            retrieveIdleCount = 0;
          }
        }
        return null;
      })
      .catch(function () { /* 忽略瞬时网络错误 */ });
  }

  function __retrievePollStart() {
    retrieveIdleCount = 0;
    if (!retrieveTimer) {
      retrieveTimer = setInterval(__retrievePollTick, 2000);
    }
    __retrievePollTick();
  }
  window.__retrievePollStart = __retrievePollStart;

  window.__pageOnLeave(function () {
    if (retrieveTimer) { clearInterval(retrieveTimer); retrieveTimer = null; }
  });

  window.__retrieveCloudFile = function (btn) {
    var path = btn.getAttribute('data-cloud-path');
    var jid = btn.getAttribute('data-job-id');
    var filename = btn.getAttribute('data-filename') || '该文件';
    if (!path && !jid) {
      window.__toast('缺少云端文件路径，无法取回', 'error');
      return;
    }
    var confirmRet = window.__uiConfirm
      ? window.__uiConfirm({
          title: '从云端取回文件',
          okText: '取回',
          meta: [['文件名', filename], ['云端路径', path || '未知']],
          warn: '文件将下载到本地磁盘并占用空间'
        })
      : Promise.resolve(window.confirm('确定要将该文件从云端取回并下载到本地磁盘吗？\n\n文件名: ' + filename + '\n云端路径: ' + (path || '未知')));
    confirmRet.then(function (ok) {
      if (!ok) return;
    btn.disabled = true;
    var textEl = btn.querySelector('.ret-text') || btn;
    textEl.textContent = '提交中…';

    postJSON('/library/cloud/retrieve', { remotePath: path, id: jid })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          if (d.alreadyExists) {
            btn.disabled = false;
            textEl.textContent = '重新取回';
            window.__toast('本地已存在同名文件', 'info', d.message || filename);
          } else if (d.alreadyRunning) {
            btn.disabled = true;
            textEl.textContent = '排队中…';
            window.__toast('任务正在运行', 'info', d.message || filename);
            __retrievePollStart();
          } else {
            textEl.textContent = '排队中…';
            window.__toast('取回任务已提交', 'success', (d.job && d.job.filename) || filename);
            __retrievePollStart();
          }
        } else {
          btn.disabled = false;
          textEl.textContent = '取回';
          window.__toast('取回提交失败', 'error', (d && d.message) || '后端返回错误');
        }
        return null;
      })
      .catch(function () {
        btn.disabled = false;
        textEl.textContent = '取回';
        window.__toast('取回提交失败', 'error', '网络错误');
      });
    });
  };

  /* ---------------- Task actions (real backend calls) ---------------- */
  function withBtn(btn, work) {
    if (btn) btn.disabled = true;
    work().then(function () { if (btn) btn.disabled = false; }, function () { if (btn) btn.disabled = false; });
  }
  // 从触发元素取任务身份：优先 data-unique-id，其次 data-task-id（显示 id）反查 __TASK_META。
  // 元素由模板以 data-* 属性携带 id，杜绝在 onclick 内联 JS 里拼模板值（XSS 注入面）。
  function metaFromEl(el) {
    if (!el) return null;
    var uid = el.getAttribute && (el.getAttribute('data-unique-id') || el.getAttribute('data-task-id'));
    if (!uid) return null;
    var m = window.__TASK_META && window.__TASK_META[uid];
    if (m) return m;
    // 兼容以 display id 为键的旧数据
    return window.__TASK_META && window.__TASK_META['id:' + uid];
  }
  // 统一解析调用参数：__retryTask(el) 或旧式 __retryTask(id, btn)
  function resolveTaskArgs(a, b) {
    if (a && typeof a === 'object' && a.getAttribute) {   // 元素在前（推荐）
      return { el: a, id: null };
    }
    if (b && typeof b === 'object' && b.getAttribute) {   // 旧式 (id, btn)
      return { el: b, id: a };
    }
    return { el: null, id: a };
  }
  function refreshTasksTableInPlace() {
    var box = document.getElementById('tasksTable');
    if (box && window.htmx) {
      var params = new URLSearchParams();
      var form = document.querySelector('form[hx-get="/partials/tasks"]');
      if (form) {
        new FormData(form).forEach(function (v, k) {
          if (v !== '' && v != null) params.append(k, String(v));
        });
      }
      params.set('refresh', '1');
      window.htmx.ajax('GET', '/partials/tasks?' + params.toString(), { target: '#tasksTable', swap: 'outerHTML' });
    }
  }
  window.__retryTask = function (a, b) {
    var args = resolveTaskArgs(a, b);
    var meta = metaFromEl(args.el) || (args.id != null ? { uniqueId: String(args.id), telegramId: null } : null);
    var display = meta && (meta.displayId != null ? meta.displayId : args.id);
    if (!meta || !meta.uniqueId) {
      window.__toast('该记录缺少 uniqueId，无法操作', 'error');
      return;
    }
    withBtn(args.el, function () {
      // bridge 侧由 uniqueId 解析出 {chatId,messageId,fileId}，前端只传 uniqueId
      return postJSON('/task/retry', { uniqueId: String(meta.uniqueId) })
        .then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            window.__toast('已重新加入下载队列', 'success', '任务 #' + display + ' 重试已提交');
            refreshTasksTableInPlace();
          } else {
            window.__toast('重试失败', 'error', (d && d.message) || '后端返回错误');
          }
          return null;
        }).catch(function () {
          window.__toast('重试失败', 'error', '网络错误');
          return null;
        });
    });
  };
  function pauseResume(kind) {
    return function (a, b) {
      var args = resolveTaskArgs(a, b);
      var meta = metaFromEl(args.el) || (args.id != null ? { uniqueId: String(args.id) } : null);
      if (!meta || !meta.uniqueId) { window.__toast('该记录缺少 uniqueId，无法操作', 'error'); return; }
      withBtn(args.el, function () {
        return postJSON('/task/' + kind, { uniqueId: String(meta.uniqueId) })
          .then(function (r) { return r.json(); }).then(function (d) {
            if (d && d.ok) { window.__toast(d.message || '已生效', 'success'); setTimeout(refreshTasksTableInPlace, 600); }
            else window.__toast('操作失败', 'error', (d && d.message) || '后端返回错误');
            return null;
          }).catch(function () { window.__toast('操作失败', 'error', '网络错误'); return null; });
      });
    };
  }
  window.__pauseTask = pauseResume('pause');
  window.__resumeTask = pauseResume('resume');
  window.__cancelTask = function (a, b) {
    var args = resolveTaskArgs(a, b);
    var meta = metaFromEl(args.el) || (args.id != null ? { uniqueId: String(args.id), telegramId: null } : null);
    var display = meta && (meta.displayId != null ? meta.displayId : args.id);
    if (!meta || !meta.uniqueId) {
      window.__toast('该记录缺少 uniqueId，无法操作', 'error');
      return;
    }
    withBtn(args.el, function () {
      return postJSON('/task/cancel', { uniqueId: String(meta.uniqueId) })
        .then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            window.__toast('已取消任务 #' + display, 'success', d.message || '取消指令已生效');
            refreshTasksTableInPlace();
          } else {
            window.__toast('取消失败', 'error', (d && d.message) || '后端返回错误');
          }
          return null;
        }).catch(function () {
          window.__toast('取消失败', 'error', '网络错误');
          return null;
        });
    });
  };
  /* 批量重试/取消：遍历表格里勾选的行，按 data-task-id 反查 __TASK_META 逐个调接口 */
  function bulkAction(kind) {
    var checked = Array.prototype.slice.call(document.querySelectorAll('.task-check:checked'));
    if (!checked.length) {
      window.__toast('请先勾选要操作的任务', 'error');
      return;
    }
    var metas = checked.map(function (c) {
      var row = c.closest('tr');
      var uid = row ? row.getAttribute('data-task-id') : null;
      return uid ? metaFromEl(row) : null;
    }).filter(function (v) { return v && v.uniqueId; });
    if (!metas.length) {
      window.__toast('没有可操作的任务', 'error');
      return;
    }
    var done = 0, failed = 0, pending = metas.length;
    metas.forEach(function (meta) {
      postJSON(kind === 'retry' ? '/task/retry' : '/task/cancel',
        { uniqueId: String(meta.uniqueId), telegramId: meta.telegramId })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok) { done++; } else { failed++; }
          return null;
        })
        .catch(function () { failed++; })
        .then(function () {
          pending--;
          if (pending === 0) {
            window.__toast(
              kind === 'retry' ? '批量重试完成' : '批量取消完成',
              failed ? 'error' : 'success',
              '成功 ' + done + ' 条' + (failed ? '，失败 ' + failed + ' 条' : '')
            );
            if (done > 0) refreshTasksTableInPlace();
          }
          return null;
        });
    });
  }
  window.__bulkRetry = function () { bulkAction('retry'); };
  window.__bulkCancel = function () { bulkAction('cancel'); };
  window.__toggleTask = function (row) {
    // 接受 <tr> 元素（data-task-id）或历史字符串 'task-<id>' 两种调用
    var id = typeof row === 'string' ? row.replace(/^task-/, '') : (row && row.getAttribute ? row.getAttribute('data-task-id') : null);
    if (id === null || id === undefined) return;
    var e = document.getElementById('task-' + id);
    if (e) e.style.display = e.style.display === 'none' ? '' : 'none';
  };

  /* ---------------- Mark alerts read ---------------- */
  // 服务端已读游标：POST /alerts/read（CSRF），成功后本地即时隐藏徽标；
  // 下次页面渲染以服务端计数为准（0 时徽标不再渲染）。
  window.__markRead = function () {
    fetch('/alerts/read', {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrfToken() }
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          var b = document.querySelector('.icon-btn .dot-badge');
          if (b) b.style.display = 'none';
          toast('告警已全部标记为已读', 'info');
        } else {
          toast('标记已读失败', 'error');
        }
        return null;
      })
      .catch(function () { toast('标记已读失败', 'error', '网络错误'); });
  };

  /* ---------------- Logout ---------------- */
  window.__logout = function () {
    fetch('/auth/logout', {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrfToken() }
    })
      .then(function () { window.location.href = '/login'; })
      .catch(function () { window.location.href = '/login'; });
  };

  /* ---------------- Copy helper ---------------- */
  window.__copy = function (text, el) {
    function done() {
      window.__toast('已复制到剪贴板', 'info');
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallback(); });
    } else { fallback(); }
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text; document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); done(); } catch (e) {}
      ta.remove();
    }
  };
  // 从 data-full 属性取值复制：值不经内联 JS 字符串上下文，杜绝逃逸注入
  window.__copyEl = function (el) {
    var full = el && (el.getAttribute('data-full') || el.textContent);
    if (full) window.__copy(full, el);
  };
  // set title for clipped hashes on hover
  if (firstBoot) {
    document.addEventListener('mouseover', function (e) {
      var h = e.target.closest && e.target.closest('.hash');
      if (h) {
        var full = h.getAttribute('data-full');
        if (full) h.setAttribute('title', full);
      }
    });
  }

  /* ---------------- SSE (logs / tasks) auto-reconnect ---------------- */
  window.__openSSE = function (urlOrFn, onMessage) {
    if (typeof EventSource === 'undefined') return null;
    var es = null;
    var closedByUser = false;
    var retryDelay = 2000;
    var reconnectTimer = null;
    function getUrl() {
      return typeof urlOrFn === 'function' ? urlOrFn() : urlOrFn;
    }
    function connect() {
      if (closedByUser) return;
      if (es) {
        try { es.close(); } catch (_) {}
        es = null;
      }
      try {
        es = new EventSource(getUrl());
      } catch (e) { return; }
      es.onopen = function () {
        retryDelay = 2000;
        if (typeof wrapper.onopen === 'function') { try { wrapper.onopen(); } catch (_) {} }
      };
      es.onmessage = function (e) {
        retryDelay = 2000; // 正常收到消息即重置退避
        try { onMessage(JSON.parse(e.data)); } catch (_) { onMessage(e.data); }
      };
      es.onerror = function () {
        // EventSource 断开后浏览器可能自动重连；readyState===CLOSED 时自行退避重连
        if (closedByUser) return;
        if (es && es.readyState === 2) {
          reconnectTimer = setTimeout(connect, retryDelay);
          retryDelay = Math.min(retryDelay * 2, 30000);
        }
      };
    }
    connect();
    var wrapper = {
      onopen: null,
      isOpen: function () { return !!(es && es.readyState === 1); },
      close: function () {
        closedByUser = true;
        if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
        if (es) { try { es.close(); } catch (e) {} es = null; }
      }
    };
    // boost 切页离开当前页面时自动断流，避免长寿命文档里的 SSE 泄漏
    window.__pageOnLeave(wrapper.close);
    return wrapper;
  };

  /* ---------------- OpenList Card Component for Settings ---------------- */
window.openlistCard = function openlistCard() {
    return {
      /* 自动重登熔断状态：服务端连续 3 次登不上就停手，避免把 OpenList
         的登录接口打到限流、把账号锁死（线上真实事故）。停用后只能手动登录。 */
      st: { loading: true, loggedIn: false, username: '', baseUrl: 'http://127.0.0.1:5244', verified: false, loggedAt: 0, message: '',
            autoReloginStopped: false, reloginFails: 0, reloginMaxFails: 3, reloginWait: 0, reloginLastMsg: '' },
      form: { baseUrl: 'http://127.0.0.1:5244', username: '', password: '' },
      busy: false,
      /* 全局对外访问域名（服务端 _ARCHIVE_CONFIG.publicBaseUrl 为唯一真相）。
         不再散落在各页面 localStorage —— 那样每页各配一份，换浏览器就丢。 */
      publicBase: '',
      savingBase: false,
      /* 「启用网盘备份」开关（_ARCHIVE_CONFIG.uploadToCloud）——④ 接线选方案 (b)：
         OpenList 卡自己 GET /archive/config 取 uploadToCloud，save 前重新 GET 最新 cfg、
         只合并 uploadToCloud 再 POST。禁止拿挂载时的旧 cfg 整份回写（会覆盖归档卡刚保存的设置）。 */
      uploadToCloud: true,
      deploymentMode: 'vps',
      loadUploadFlag: function () {
        var self = this;
        fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok && d.config) {
              self.uploadToCloud = !!d.config.uploadToCloud;
              self.deploymentMode = d.config.deploymentMode || 'vps';
            }
          })
          .catch(function () { /* 合理忽略: 开关预填，失败保默认 */ });
      },
      toggleUploadToCloud: function (e) {
        var want = !!(e && e.target && e.target.checked);
        var self = this;
        var inp = e && e.target;
        fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d || !d.ok || !d.config) throw new Error('read');
            var cfg = d.config;
            cfg.uploadToCloud = want;
            return fetch('/archive/config', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
              body: JSON.stringify(cfg)
            }).then(function (r) { return r.json(); });
          })
          .then(function (res) {
            if (res && res.ok) {
              self.uploadToCloud = want;
              try { window.dispatchEvent(new CustomEvent('tgb:upload-to-cloud', { detail: { on: want } })); } catch (err) {}
              if (window.__toast) window.__toast('归档设置已保存', 'success', want ? '已开启上传到网盘，本地文件会同时备份到 OpenList' : 'NAS 本地优先：下载只保存到本地，不上传网盘');
            } else {
              if (inp) inp.checked = !want;
              if (window.__toast) window.__toast('保存失败', 'error', (res && res.message) || '后端返回错误');
            }
          })
          .catch(function () {
            if (inp) inp.checked = !want;
            if (window.__toast) window.__toast('保存失败', 'error', '网络错误');
          });
      },
      loadPublicBase: function () {
        var self = this;
        fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
      self.publicBase = (d && d.config && d.config.publicBaseUrl) || '';
    })
    .catch(function () { /* 合理忽略: 仅预填表单值，失败保持空值 */ });
      },
      savePublicBase: function () {
        if (this.savingBase) return;
        var self = this;
        this.savingBase = true;
        fetch('/openlist/public-base', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: JSON.stringify({ publicBaseUrl: this.publicBase || '' })
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            self.publicBase = d.publicBaseUrl || '';
            /* 同浏览器里各页面读的 localStorage 覆盖也同步，避免旧值继续生效 */
            try {
              if (d.publicBaseUrl) localStorage.setItem('openlist_public_base', d.publicBaseUrl);
              else localStorage.removeItem('openlist_public_base');
            } catch (e) {}
            if (window.__toast) window.__toast(d.message || '已保存', 'success');
          } else if (window.__toast) {
            window.__toast('保存失败', 'error', (d && d.message) || '后端返回错误');
          }
          self.savingBase = false;
        }).catch(function () {
          self.savingBase = false;
          if (window.__toast) window.__toast('保存失败', 'error', '网络错误');
        });
      },
      clearPublicBase: function () {
        this.publicBase = '';
        this.savePublicBase();
      },
      fmtTime: function (ts) {
        if (!ts) return '';
        var d = new Date(ts * 1000);
        var p = function (n) { return (n < 10 ? '0' : '') + n; };
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
      },
      load: function () {
        var self = this;
        fetch('/openlist/status', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.st.loading = false;
            if (!d || typeof d !== 'object' || d.ok === false) {
              self.st.message = (d && d.message) || '状态检查失败';
              return;
            }
            self.st.loggedIn = !!d.loggedIn;
            self.st.username = d.username || '';
            self.st.baseUrl = d.baseUrl || 'http://127.0.0.1:5244';
            self.st.verified = !!d.verified;
            self.st.loggedAt = d.loggedAt || 0;
            self.st.message = d.message || '';
            self.st.autoReloginStopped = !!d.autoReloginStopped;
            self.st.reloginFails = Number(d.reloginFails) || 0;
            self.st.reloginMaxFails = Number(d.reloginMaxFails) || 3;
            self.st.reloginWait = Number(d.reloginWait) || 0;
            self.st.reloginLastMsg = d.reloginLastMsg || '';
            self.form.baseUrl = self.st.baseUrl;
            if (self.st.loggedIn) self.form.username = self.st.username;
            self.loadPublicBase();
            self.loadUploadFlag();
          })
          .catch(function () { self.st.loading = false; self.st.message = '网络错误'; });
      },
      login: function () {
        if (this.busy) return;
        var self = this;
        if (!this.form.username || !this.form.password) {
          window.__toast('请填写 OpenList 用户名与密码', 'error'); return;
        }
        var targetUrl = (this.form.baseUrl || '').trim().replace(/\/+$/, '') || 'http://127.0.0.1:5244';
        this.busy = true;
        fetch('/openlist/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: JSON.stringify({ baseUrl: targetUrl, username: this.form.username, password: this.form.password })
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            window.__toast('OpenList 登录成功', 'success', '已经 OpenList API 验证');
            self.st.loggedIn = true;
            self.st.username = (d && d.username) || self.form.username;
            self.st.baseUrl = (d && d.baseUrl) || targetUrl;
            self.st.verified = true;
            self.st.loggedAt = Date.now() / 1000;
            self.st.message = '';
            /* 手动登录成功 ⇒ 服务端已清零熔断，这里同步掉本地告警 */
            self.st.autoReloginStopped = false;
            self.st.reloginFails = 0;
            self.st.reloginWait = 0;
            self.st.reloginLastMsg = '';
            self.form.password = '';
          } else {
            window.__toast('OpenList 登录失败', 'error', (d && d.message) || '后端返回错误');
          }
          self.busy = false;
        }).catch(function () {
          self.busy = false;
          window.__toast('OpenList 登录失败', 'error', '网络错误');
        });
      },
      resetAutoRelogin: function () {
        if (this.busy) return;
        var self = this;
        this.busy = true;
        fetch('/openlist/relogin-reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          var ok = !!(d && d.verified);
          window.__toast(ok ? '已恢复自动重登' : '已恢复，但登录仍失败', ok ? 'success' : 'error',
                         (d && d.message) || '');
          self.load();
        }).catch(function () {
          self.busy = false;
          window.__toast('恢复失败', 'error', '网络错误');
        });
      },
      logout: function () {
        if (this.busy) return;
        var self = this;
        this.busy = true;
        fetch('/openlist/logout', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) {
            window.__toast('已退出 OpenList', 'success');
            self.st = { loading: false, loggedIn: false, username: '', baseUrl: self.form.baseUrl || 'http://127.0.0.1:5244', verified: false, loggedAt: 0, message: '' };
            self.form.password = '';
          } else {
            window.__toast('退出失败', 'error', (d && d.message) || '后端返回错误');
          }
          self.busy = false;
        }).catch(function () {
          self.busy = false;
          window.__toast('退出失败', 'error', '网络错误');
        });
      }
    };
  };

  /* ---------------- 任务页「TG 节流」状态条 ----------------
     只在节流开启且当天有活动（用过额度或队列非空）时显示：平时把
     「独立于用户的系统节奏」永久挂在页头是噪音，用户只想在它真正
     影响自己时看到它。 */
  window.throttleStatusBar = function throttleStatusBar() {
    return {
      st: { used: 0, budget: 0, thumbUsed: 0, queuedCount: 0, suspendedCount: 0, enabled: true, profile: '' },
      label: '',
      init: function () {
        var self = this;
        fetch('/api/throttle/status', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (!d || !d.ok || !d.status) return;
            self.st = d.status;
            var names = { conservative: '保守档', robust: '稳健档', balanced: '平衡档', unlimited: '只加随机间隔' };
            self.label = names[d.status.profile] || d.status.profile || '';
            var active = d.status.enabled &&
              ((d.status.used || 0) > 0 || (d.status.queuedCount || 0) > 0);
            var bar = document.getElementById('throttleBar');
        if (bar && active) bar.style.display = '';
      })
      .catch(function () { /* 合理忽略: 节流状态轮询，失败等下个周期 */ });
      }
    };
  };

  /* ---------------- TG 请求节流设置卡片 ----------------
     与 archiveSettingsCard 同构（load/save + toast）。前端只负责收集表单，
     所有范围钳制（并发 1~20、间隔 0~3600、预算 ≥0、钟点 0~23）都在服务端做，
     避免「前端校验被绕过」与「两处阈值漂移」。 */
  window.throttleSettingsCard = function throttleSettingsCard() {
    return {
      cfg: {
        enabled: true, profile: 'balanced',
        // 覆盖范围标签与开关先给默认值：x-for 依赖它们，若等接口回来才渲染，
        // 接口慢/失败时设置页会缺一整组开关（用户以为功能没做出来）。
        scope: { browse: true, submit: true, api: true, watch: true, thumb: true },
        scopeLabels: {
          browse: '浏览页勾选下载',
          submit: '链接提交 / 一键直投',
          api: '接口直投（/api/tg/quick-download）',
          watch: '频道监听自动入队',
          thumb: '缩略图补图（GetMessage）'
        },
        profiles: {
          conservative: { label: '保守档', desc: '并发 1~2、间隔 30~120 秒、日预算 40 个', concurrencyMin: 1, concurrencyMax: 2, intervalMin: 30, intervalMax: 120, dailyBudget: 40 },
          robust: { label: '稳健档', desc: '并发 1~3、间隔 15~60 秒、日预算 80 个', concurrencyMin: 1, concurrencyMax: 3, intervalMin: 15, intervalMax: 60, dailyBudget: 80 },
          balanced: { label: '平衡档', desc: '并发 2~4、间隔 6~25 秒、日预算 200 个', concurrencyMin: 2, concurrencyMax: 4, intervalMin: 6, intervalMax: 25, dailyBudget: 200 },
          unlimited: { label: '只加随机间隔', desc: '不限制每日总量，只把零间隔改成随机间隔', concurrencyMin: 2, concurrencyMax: 4, intervalMin: 6, intervalMax: 25, dailyBudget: 0 }
        },
        concurrencyMin: 2, concurrencyMax: 4, intervalMin: 6, intervalMax: 25,
        dailyBudget: 200, resumeHour: 0
      },
      st: { used: 0, budget: 200, thumbUsed: 0, queuedCount: 0, suspendedCount: 0, exhausted: false },
      busy: false,
      profileLabel: function () {
        var p = this.cfg.profiles && this.cfg.profiles[this.cfg.profile];
        return p ? p.label : this.cfg.profile;
      },
      profileDesc: function () {
        var p = this.cfg.profiles && this.cfg.profiles[this.cfg.profile];
        return p ? p.desc : '';
      },
      /* 点档位即生效：设置页只保留「选一个档位」这一个决定，
         不必再去点保存（用户明确要求简约）。回填参数后立即提交。 */
      pickProfile: function (name) {
        if (!name || this.cfg.profile === name) return;
        this.cfg.profile = name;
        this.applyProfile();
        this.save();
      },
      budgetPct: function () {
        var total = Number(this.st.budget) || 0;
        if (total <= 0) return 0;
        return Math.max(0, Math.min(100, Math.round((Number(this.st.used) || 0) / total * 100)));
      },
      load: function () {
        var self = this;
        fetch('/api/throttle/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok && d.config) self.cfg = d.config; })
      .catch(function () { /* 合理忽略: 节流页初始加载，失败保留默认值 */ });
        fetch('/api/throttle/status', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok && d.status) self.st = d.status; })
      .catch(function () { /* 合理忽略: 节流状态初始加载，失败下个周期再取 */ });
      },
      applyProfile: function () {
        var p = this.cfg.profiles && this.cfg.profiles[this.cfg.profile];
        if (!p) return;
        this.cfg.concurrencyMin = p.concurrencyMin;
        this.cfg.concurrencyMax = p.concurrencyMax;
        this.cfg.intervalMin = p.intervalMin;
        this.cfg.intervalMax = p.intervalMax;
        this.cfg.dailyBudget = p.dailyBudget;
      },
      save: function () {
        var self = this;
        this.busy = true;
        fetch('/api/throttle/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: JSON.stringify({
            enabled: this.cfg.enabled,
            profile: this.cfg.profile,
            scope: this.cfg.scope,
            concurrencyMin: this.cfg.concurrencyMin,
            concurrencyMax: this.cfg.concurrencyMax,
            intervalMin: this.cfg.intervalMin,
            intervalMax: this.cfg.intervalMax,
            dailyBudget: this.cfg.dailyBudget,
            resumeHour: this.cfg.resumeHour
          })
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          if (d && d.ok) {
            if (d.config) self.cfg = d.config;
            if (d.status) self.st = d.status;
            window.__toast('节流设置已保存', 'success', d.message || '');
          } else {
            window.__toast('保存失败', 'error', (d && d.message) || '后端返回错误');
          }
        }).catch(function () {
          self.busy = false;
          window.__toast('保存失败', 'error', '网络错误');
        });
      },
      wake: function () {
        var self = this;
        this.busy = true;
        fetch('/api/throttle/wake', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          if (d && d.ok) {
            if (d.status) self.st = d.status;
            window.__toast('已手动放行', 'success', d.message || '');
          } else {
            window.__toast('放行失败', 'error', (d && d.message) || '');
          }
        }).catch(function () { self.busy = false; window.__toast('放行失败', 'error', '网络错误'); });
      },
      clearQueue: function () {
        var self = this;
        self.busy = true;
        fetch('/api/throttle/queue/clear', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          if (d && d.ok) {
            if (d.status) self.st = d.status;
            window.__toast('已清空节流队列', 'success', d.message || '');
          } else {
            window.__toast('清空失败', 'error', (d && d.message) || '');
          }
        }).catch(function () { self.busy = false; window.__toast('清空失败', 'error', '网络错误'); });
      }
    };
  };

  /* ---------------- Archive Settings Card Component ---------------- */
  window.archiveSettingsCard = function archiveSettingsCard() {
    return {
      cfg: {
        autoArchive: true,
        defaultDir: '',
        policy: 'overwrite',
        deleteLocal: false,
        uploadToCloud: true,
        uploadLimitMBps: 0,
        deploymentMode: 'vps',
        nasLocalFirstPrompt: false,
        cleanFilename: true,
        keywordDirs: [],
        diskWatermarkGB: 5.0,
        diskAutoClean: true,
        diskHighWatermarkPercent: 85.0,
        diskLowWatermarkPercent: 75.0,
        diskUsagePercent: 0,
        diskFreeGB: 0,
        stats: {}
      },
      busy: false,
      sweeping: false,
      confirmDeleteLocal: false,
      uploadLimitCustom: false,
      dirOpen: false,
      browsePath: '/',
      dirs: [],
      crumbList: [],
      loadingDirs: false,
      buildCrumbs: function (path) {
        var segs = (path || '/').split('/').filter(Boolean);
        var res = [{ label: '根目录 (全部网盘)', path: '/' }];
        var acc = '';
        segs.forEach(function (s) {
          acc += '/' + s;
          res.push({ label: s, path: acc });
        });
        return res;
      },
      load: function () {
        var self = this;
        if (!this._uploadSyncBound) {
          this._uploadSyncBound = true;
          window.addEventListener('tgb:upload-to-cloud', function (ev) {
            self.cfg.uploadToCloud = !!(ev && ev.detail && ev.detail.on);
          });
        }
        // 磁盘水位指标：后端 /api/disk/watermark/status 一直在正确返回占用率与
        // 可用空间，但前端从未调用它 —— cfg.diskUsagePercent 初值是写死的 0，
        // 于是页面恒显「占用 0% · 可用 0 GB」，连高水位告警也永不触发。
        // 这里补上真实的取值。
        // 两个请求谁先回不定：/archive/config 直接整体替换 cfg，会把先取到的
        // 磁盘指标冲回 0，所以把水位单独记一份，配置到位后再盖回去。
        var disk = null;
        fetch('/api/disk/watermark/status', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok) {
              disk = { usage: Number(d.usagePercent) || 0, free: Number(d.freeGB) || 0 };
              self.cfg.diskUsagePercent = disk.usage;
        self.cfg.diskFreeGB = disk.free;
      }
    })
    .catch(function () { /* 合理忽略: 磁盘用量刷新，失败保留上次数值 */ });
        fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok && d.config) {
              self.cfg = d.config;
              self.normalizeUploadLimit();
              if (disk) {
                self.cfg.diskUsagePercent = disk.usage;
                self.cfg.diskFreeGB = disk.free;
              }
              self.normalizeKeywordDirs();
              if (d.config.defaultDir) {
                window.__DEFAULT_ARCH_DIR = d.config.defaultDir;
              } else {
                try {
                  var last = localStorage.getItem('tg-archive-last-dir');
                  if (last) self.cfg.defaultDir = last;
                } catch (e) {}
              }
            }
          })
          .catch(function () { /* 合理忽略: 归档目录预填，失败时点归档按钮会再取 */ });
      },
      /* 关键词分流规则表（用户 m06028）：{id, keyword, dir, enabled}。
         id 只用于 Alpine x-for 的稳定 key，后端按 id 原样回存。 */
      normalizeKeywordDirs: function () {
        if (!Array.isArray(this.cfg.keywordDirs)) this.cfg.keywordDirs = [];
        this.cfg.keywordDirs.forEach(function (r, i) {
          if (!r || typeof r !== 'object') return;
          if (!r.id) r.id = 'kw' + Date.now().toString(36) + '-' + i;
          if (r.enabled === undefined) r.enabled = true;
        });
      },
      addKeywordDir: function () {
        this.normalizeKeywordDirs();
        this.cfg.keywordDirs.push({
          id: 'kw' + Date.now().toString(36) + '-' + this.cfg.keywordDirs.length,
          keyword: '', dir: '', enabled: true
        });
      },
      removeKeywordDir: function (idx) {
        this.normalizeKeywordDirs();
        this.cfg.keywordDirs.splice(idx, 1);
      },
      save: function () {
        if (this.busy) return;
        var self = this;
        this.busy = true;
        var body = Object.assign({}, this.cfg);
        delete body.uploadToCloud;  // 开关归 OpenList 卡管，这里不带它（防旧值覆盖）
        fetch('/archive/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: JSON.stringify(body)
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          if (d && d.ok) {
            self.cfg = d.config || self.cfg;
            self.normalizeKeywordDirs();
            self.normalizeUploadLimit();
            if (self.cfg.defaultDir) {
              window.__DEFAULT_ARCH_DIR = self.cfg.defaultDir;
              try { localStorage.setItem('tg-archive-last-dir', self.cfg.defaultDir); } catch (e) {}
            }
            if (self.cfg.deploymentMode === 'nas' && !self.cfg.uploadToCloud) {
              window.__toast('归档设置已保存', 'success', 'NAS 本地优先：下载只保存到本地，不上传网盘');
            } else {
              window.__toast('归档设置已保存', 'success', self.cfg.autoArchive ? ('已开启自动归档 → ' + (self.cfg.defaultDir || '未配置目录')) : '已关闭自动归档');
            }
          } else {
            window.__toast('保存失败', 'error', (d && d.message) || '后端返回错误');
          }
        }).catch(function () {
          self.busy = false;
          window.__toast('保存失败', 'error', '网络错误');
        });
      },
      triggerSweep: function () {
        if (this.sweeping) return;
        var self = this;
        this.sweeping = true;
        fetch('/archive/sweep', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.sweeping = false;
          if (d && d.ok) {
            var n = d.enqueued || 0;
            if (n > 0) {
              window.__toast('扫描完成', 'success', '已将 ' + n + ' 个已完成下载的文件加入归档队列');
              if (window.__archPollStart) window.__archPollStart();
            } else {
              window.__toast('扫描完成', 'info', d.message || '没有新的待归档任务（均已归档或未下载完成）');
            }
            self.load();
          } else {
            window.__toast('扫描失败', 'error', (d && d.message) || '无法完成扫描');
          }
        }).catch(function () {
          self.sweeping = false;
          window.__toast('扫描失败', 'error', '网络错误');
        });
      },
      /* 上传限速（④）：预设 不限/1/2/5/10 + 自定义；0 = 不限，值存 _ARCHIVE_CONFIG.uploadLimitMBps */
      normalizeUploadLimit: function () {
        var v = Number(this.cfg.uploadLimitMBps);
        if (!isFinite(v) || v < 0) v = 0;
        this.cfg.uploadLimitMBps = v;
        var presets = [0, 1, 2, 5, 10];
        this.uploadLimitCustom = !presets.some(function (x) { return Math.abs(x - v) < 1e-9; });
      },
      setUploadLimit: function (n) {
        this.uploadLimitCustom = false;
        this.cfg.uploadLimitMBps = Number(n) || 0;
      },
      setUploadLimitCustom: function () {
        this.uploadLimitCustom = true;
        var v = Number(this.cfg.uploadLimitMBps) || 0;
        if (v <= 0) this.cfg.uploadLimitMBps = 2;
      },
      uploadLimitHint: function () {
        var v = Number(this.cfg.uploadLimitMBps) || 0;
        if (!(v > 0)) return '不限速';
        return '约 ' + Math.round(v * 8) + ' Mbps';
      },
      /* 归档后删本地：NAS 下打开前先展开行内确认（不弹窗）；VPS 维持一键切换 */
      onDeleteLocalChange: function (e) {
        var want = !!(e && e.target && e.target.checked);
        if (this.cfg.deploymentMode === 'nas' && want) {
          if (e && e.target) e.target.checked = false;
          this.confirmDeleteLocal = true;
          return;
        }
        this.cfg.deleteLocal = want;
        this.confirmDeleteLocal = false;
      },
      confirmDeleteOn: function () {
        this.cfg.deleteLocal = true;
        this.confirmDeleteLocal = false;
      },
      cancelDeleteOn: function () {
        this.cfg.deleteLocal = false;
        this.confirmDeleteLocal = false;
      },
      /* NAS 本地优先一次性收敛提示条：「知道了」→ 服务端记下，之后不再出现 */
      dismissPrompt: function () {
        var self = this;
        fetch('/archive/nas-local-first/dismiss', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          if (d && d.ok) { self.cfg.nasLocalFirstPrompt = false; }
        }).catch(function () { /* 合理忽略: 提示条关闭失败，下次再点 */ });
      },
      toggleDir: function () {
        this.dirOpen = !this.dirOpen;
        if (this.dirOpen) {
          var target = (this.cfg.defaultDir || '').trim() || '/';
          this.loadDir(target);
        }
      },
      loadDir: function (path) {
        var self = this;
        this.browsePath = path || '/';
        this.crumbList = this.buildCrumbs(this.browsePath);
        this.loadingDirs = true;
        this.dirs = [];
        fetch('/openlist/dirs?path=' + encodeURIComponent(this.browsePath))
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.loadingDirs = false;
            if (d && d.ok && Array.isArray(d.dirs)) {
              self.dirs = d.dirs;
            }
          })
          .catch(function () {
            self.loadingDirs = false;
          });
      },
      goUpDir: function () {
        var segs = (this.browsePath || '/').split('/').filter(Boolean);
        segs.pop();
        var p = segs.length ? ('/' + segs.join('/')) : '/';
        this.loadDir(p);
      },
      pickCurrentDir: function () {
        this.cfg.defaultDir = this.browsePath || '/';
        this.dirOpen = false;
        try { localStorage.setItem('tg-archive-last-dir', this.cfg.defaultDir); } catch (e) {}
      }
    };
  };

  /* ---------------- Telegram 消息通知外发引擎设置卡片 ---------------- */
  window.notifySettingsCard = function notifySettingsCard() {
    return {
      cfg: {
        enabled: false,
        channel: 'both',
        botToken: '',
        hasBotToken: false,
        chatId: '',
        minFileSizeMB: 50,
        events: {
          downloadCompleted: true,
          archiveSuccess: true,
          archiveFailed: true,
          diskWatermarkAlert: true
        }
      },
      busy: false,
      testing: false,
      load: function () {
        var self = this;
        fetch('/api/notify/config', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok && d.config) {
        self.cfg = d.config;
      }
    })
    .catch(function () { /* 合理忽略: 通知设置初始加载，失败保持默认值 */ });
      },
      save: function () {
        var self = this;
        self.busy = true;
        fetch('/api/notify/config', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify(self.cfg)
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.busy = false;
            if (d && d.ok) {
              window.__toast('通知配置已保存', 'success', d.message || '配置已实时生效');
              self.load();
            } else {
              window.__toast('保存失败', 'error', (d && d.message) || '服务端异常');
            }
          })
          .catch(function (e) {
            self.busy = false;
            window.__toast('保存失败', 'error', '网络异常: ' + e);
          });
      },
      testSend: function () {
        var self = this;
        self.testing = true;
        fetch('/api/notify/test', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({
            botToken: self.cfg.botToken,
            chatId: self.cfg.chatId,
            channel: self.cfg.channel
          })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.testing = false;
            if (d && d.ok) {
              window.__toast('测试通知已外发', 'success', d.message || '请在 Telegram 客户端查看卡片消息');
            } else {
              window.__toast('测试外发失败', 'error', (d && d.message) || '无法完成推送');
            }
          })
          .catch(function (e) {
            self.testing = false;
            window.__toast('测试请求失败', 'error', '网络异常: ' + e);
          });
      }
    };
  };

/* ---------------- 浏览器插件接入：Token 管理 ---------------- */
  window.extPluginCard = function extPluginCard() {
    return {
      cfg: { token: '', masked: '', length: 0, path: '.ext_token' },
      apiBase: '',
      busy: false,
      load: function () {
        var self = this;
        var proto = location.protocol === 'https:' ? 'https:' : 'http:';
        self.apiBase = proto + '//' + location.host;
        fetch('/api/ext-token/info', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok) {
              self.cfg.token = d.token || '';
              self.cfg.masked = d.masked || '';
              self.cfg.length = d.length || 0;
      self.cfg.path = d.path || '.ext_token';
    }
  })
  .catch(function () { /* 合理忽略: 扩展令牌状态加载，失败保持空白 */ });
      },
      copyToken: function () {
        var t = this.cfg.token || '';
        if (!t) { window.__toast('Token 尚未加载', 'error'); return; }
        var done = function () { window.__toast('Token 已复制', 'success', '粘贴到插件设置即可'); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(t).then(done).catch(function () { window.__toast('复制失败，请手动选择', 'error'); });
        } else {
          window.__toast('当前环境不支持剪贴板', 'error');
        }
      },
      resetToken: function () {
        var self = this;
        if (!window.confirm('重置后旧 Token 立即失效，需要用新 Token 回插件重新填写。确定重置？')) return;
        self.busy = true;
        fetch('/api/ext-token/reset', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({})
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.busy = false;
            if (d && d.ok) {
              window.__toast('Token 已重置', 'success', '请到插件里更新 Token');
              self.load();
            } else {
              window.__toast('重置失败', 'error', (d && d.message) || '服务端异常');
            }
          })
          .catch(function (e) {
            self.busy = false;
            window.__toast('重置失败', 'error', '网络异常: ' + e);
          });
      }
    };
  };

/* ---------------- 任务队列：网页下载（插件 M3U8 任务） ---------------- */
  window.webDownloadPanel = function webDownloadPanel() {
    return {
      tasks: [],
      active: 0,
      loading: false,
      error: '',
      busy: '',
      _timer: null,
      init: function () {
        this.load();
      },
      load: function () {
        var self = this;
        self.loading = true;
        fetch('/api/m3u8/tasks?limit=50', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.loading = false;
            if (d && d.ok) {
              self.error = '';
              self.tasks = d.tasks || [];
              self.active = d.active || 0;
            } else {
              self.error = (d && d.message) || '读取网页下载任务失败';
              self.tasks = [];
              self.active = 0;
            }
            self.schedule();
          })
          .catch(function (e) {
            self.loading = false;
            self.error = '读取网页下载任务失败: ' + e;
            self.schedule();
          });
      },
      schedule: function () {
        var self = this;
        if (self._timer) { clearTimeout(self._timer); self._timer = null; }
        // 有排队/下载中任务时 4s 快轮询；空闲时不停表，10s 慢轮询兜底——
        // 插件刚推送的新任务不用手动刷新就能出现（以前空闲停表，必须点刷新）
        self._timer = setTimeout(function () { self.load(); }, self.active > 0 ? 4000 : 10000);
      },
      pct: function (t) {
        var total = Number(t.total_segments) || 0;
        var done = Number(t.done_segments) || 0;
        if (t.state === 'done') return 100;
        if (!total) return 0;
        return Math.max(0, Math.min(100, Math.round(done * 100 / total)));
      },
      stateLabel: function (s) {
        return ({ queued: '排队', running: '下载中', done: '已完成', failed: '失败', cancelled: '已取消' })[s] || (s || '未知');
      },
      stateClass: function (s) {
        return ({ queued: 'queued', running: 'download', done: 'archived', failed: 'failed', cancelled: 'paused' })[s] || 'pending';
      },
      /* phase 比 state 细一档：running 期间还要区分「下载中」和「合并中」。
         旧任务没有 phase 字段，用 state 兜底。 */
      phaseLabel: function (t) {
        var ph = (t && (t.phase || t.state)) || 'queued';
        return ({ queued: '排队', downloading: '下载中', merging: '合并中', done: '已完成', failed: '失败', cancelled: '已取消' })[ph] || ph;
      },
      phaseClass: function (t) {
        var ph = (t && (t.phase || t.state)) || 'queued';
        return ({ queued: 'queued', downloading: 'download', merging: 'verify', done: 'archived', failed: 'failed', cancelled: 'paused' })[ph] || 'pending';
      },
      isMerging: function (t) {
        return !!t && t.phase === 'merging';
      },
      phaseHint: function (t) {
        if (t && t.phase === 'merging') {
          return '分片已全部下载，正在拼接为 MP4' + (t.downloaded_bytes ? '（原始 ' + this.fmtSize(t.downloaded_bytes) + '）' : '') + '…大文件需要几十秒到几分钟，请勿重启服务';
        }
        var base = t.total_segments ? (t.done_segments + '/' + t.total_segments + ' 片') : '探测中';
        if (t.speed_bps) base += ' · ' + this.fmtSpeed(t.speed_bps);
        return base;
      },
      fmtSize: function (n) {
        n = Number(n) || 0;
        if (n <= 0) return '—';
        var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0, v = n;
        while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
        return (i === 0 ? v : v.toFixed(v >= 100 ? 0 : 1)) + ' ' + u[i];
      },
      fmtSpeed: function (bps) {
        var b = (Number(bps) || 0) / 8;
        if (b <= 0) return '0 B/s';
        var u = ['B/s', 'KB/s', 'MB/s', 'GB/s'], i = 0;
        while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
        return (i === 0 ? b : b.toFixed(1)) + ' ' + u[i];
      },
      formatDuration: function (secs) {
        var s = Math.round(Number(secs) || 0);
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
        var pad = function (x) { return (x < 10 ? '0' : '') + x; };
        return h ? (h + ':' + pad(m) + ':' + pad(sec)) : (m + ':' + pad(sec));
      },
      act: function (t, action) {
        var self = this;
        var label = ({ cancel: '取消', retry: '重试', delete: '删除' })[action] || action;
        if (action === 'delete' && !window.confirm('删除任务「' + (t.filename || t.id) + '」？会回收本地分片暂存目录，云端已归档的文件不受影响。')) return;
        self.busy = t.id;
        fetch('/api/m3u8/' + action, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({ task_id: t.id })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.busy = '';
            if (d && d.ok) {
              var extra = (action === 'delete' && d.freed) ? ('，释放 ' + self.fmtSize(d.freed)) : '';
              window.__toast('已' + label, 'success', (d.message || '') + extra);
              self.load();
            } else {
              window.__toast(label + '失败', 'error', (d && d.message) || '服务端异常');
            }
          })
          .catch(function (e) {
            self.busy = '';
            window.__toast(label + '失败', 'error', '网络异常: ' + e);
          });
      }
    };
  };

  /* ---------------- 云端在线播放与播放器联动 ---------------- */
  var curStreamUrl = '';
  var cloudVideoExternalIntent = '';  // 地址未回时点外部播放器记下的意图：fetch 回来直接调起外部、不内嵌播
  window.__playCloudVideo = function (cloudPath, filename) {
    var modal = document.getElementById('cloudVideoModal');
    var titleEl = document.getElementById('cloudVideoTitle');
    var loadingEl = document.getElementById('cloudVideoLoading');
    var video = document.getElementById('cloudVideoPlayer');
    var errEl = document.getElementById('cloudVideoErr');
    if (!modal) return;
    if (titleEl) titleEl.textContent = filename || '在线播放';
    if (loadingEl) loadingEl.style.display = 'block';
    if (video) { video.style.display = 'none'; video.pause(); video.src = ''; }
    if (errEl) errEl.style.display = 'none';
    modal.classList.add('show');
    modal.style.display = 'grid';
    document.body.style.overflow = 'hidden';
    curStreamUrl = '';
    cloudVideoExternalIntent = '';
    if (video) video.dataset.usingFallback = '';
    /* 代理流失败回退直链（每次打开弹窗只回退一次，直链也失败时不循环） */
    if (video && !video.dataset.fallbackHooked) {
      video.dataset.fallbackHooked = '1';
      video.addEventListener('error', function () {
        var direct = video.dataset.directUrl || '';
        var viaProxy = video.src && video.src.indexOf('/openlist/stream') !== -1;
        if (direct && viaProxy && video.dataset.usingFallback !== '1') {
          video.dataset.usingFallback = '1';
          if (window.__toast) window.__toast('代理流失败，已回退直链播放（本次流量不计入统计）', 'info');
      video.src = direct;
      video.play().catch(function () { /* 合理忽略: 自动播放被浏览器策略拦截，用户点播放即可 */ });
        }
      });
    }

    fetch('/openlist/stream-url?path=' + encodeURIComponent(cloudPath))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (loadingEl) loadingEl.style.display = 'none';
        if (d && d.ok && d.url) {
          curStreamUrl = d.url;
          if (cloudVideoExternalIntent) {
            /* 地址回来时外部意图已挂起：直接调起外部播放器，不给 <video> 设 src、不内嵌播 */
            var intentApp = cloudVideoExternalIntent;
            cloudVideoExternalIntent = '';
            window.__launchExternalPlayer(intentApp);
            return;
          }
          if (video) {
            /* 在线播放走 bridge 代理流（/openlist/stream）：流量经过 bridge 才能计入
               累计下载/上传 KPI（网盘→bridge=下载，bridge→浏览器=上传，对等记账）。
               直链 302 d.url 仍保留给「复制播放链接」与 PotPlayer/VLC 外部播放器。
               代理失败时由 video error 事件回退直链，播放可用性优先于统计。 */
            var proxyUrl = '/openlist/stream?path=' + encodeURIComponent(cloudPath);
            video.dataset.directUrl = d.url;
            video.dataset.proxyUrl = proxyUrl;
            video.src = proxyUrl;
    video.style.display = 'block';
    video.play().catch(function () { /* 合理忽略: 自动播放被浏览器策略拦截，用户点播放即可 */ });
          }
        } else {
          if (cloudVideoExternalIntent) {
            cloudVideoExternalIntent = '';
            if (window.__toast) window.__toast('调起失败，可复制链接手动打开', 'error');
          }
          if (errEl) {
            errEl.textContent = (d && d.message) || '获取视频流地址失败';
            errEl.style.display = 'block';
          }
        }
      })
      .catch(function () {
        if (loadingEl) loadingEl.style.display = 'none';
        if (cloudVideoExternalIntent) {
          cloudVideoExternalIntent = '';
          if (window.__toast) window.__toast('调起失败，可复制链接手动打开', 'error');
        }
        if (errEl) {
          errEl.textContent = '网络错误，无法加载视频流';
          errEl.style.display = 'block';
        }
      });
  };

  window.__closeCloudVideo = function () {
    var modal = document.getElementById('cloudVideoModal');
    var video = document.getElementById('cloudVideoPlayer');
    if (video) { video.pause(); video.removeAttribute('src'); video.load(); }
    if (modal) { modal.classList.remove('show'); modal.style.display = 'none'; }
    document.body.style.overflow = '';
    curStreamUrl = '';
    cloudVideoExternalIntent = '';
  };

  window.__copyStreamUrl = function () {
    if (!curStreamUrl) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(curStreamUrl).then(function () {
        window.__toast('播放直链已复制', 'success', '可直接在 PotPlayer / VLC / IINA 中打开串流');
      });
    } else {
      window.prompt('请复制播放链接：', curStreamUrl);
    }
  };

  function __externalPlayerLabel(app) {
    return app === 'potplayer' ? 'PotPlayer' : (app === 'vlc' ? 'VLC' : (app === 'iina' ? 'IINA' : ''));
  }
  function __externalPlayerUrl(app) {
    if (!curStreamUrl) return '';
    if (app === 'potplayer') return 'potplayer://' + curStreamUrl;
    if (app === 'vlc') return 'vlc://' + curStreamUrl;
    if (app === 'iina') return 'iina://weblink?url=' + encodeURIComponent(curStreamUrl);
    return '';
  }
  /* 真正调起：先唤起外部协议，再停网页内嵌流关弹窗（地址先存局部变量，close 会清 curStreamUrl）。
     唤起抛错/无地址 → 失败 toast 且不关弹窗，保留复制链接手动打开的路。 */
  window.__launchExternalPlayer = function (app) {
    var label = __externalPlayerLabel(app);
    var url = __externalPlayerUrl(app);
    if (!label || !url) {
      if (window.__toast) window.__toast('调起失败，可复制链接手动打开', 'error');
      return false;
    }
    try {
      window.location.href = url;
    } catch (e) {
      if (window.__toast) window.__toast('调起失败，可复制链接手动打开', 'error');
      return false;
    }
    /* 已唤起：停掉网页内嵌流并关弹窗，只剩外部播放器一份流量（owner 实测双拉问题） */
    window.__closeCloudVideo();
    if (window.__toast) window.__toast('已调起 ' + label + ' 播放', 'success');
    return true;
  };
  window.__openExternalPlayer = function (app) {
    if (!__externalPlayerLabel(app)) return;
    if (!curStreamUrl) {
      /* 直链还没拿回来：只记意图、不预取不内嵌播；fetch 回来后由回调直接调起外部 */
      cloudVideoExternalIntent = app;
      return;
    }
    window.__launchExternalPlayer(app);
  };

  /* ---------------- Telegram FloodWait 智能冷却与倒计时管理器 ---------------- */
  window.floodWaitManager = (function () {
    var timer = null;
    var currentRemaining = 0;
    var isCooling = false;

    function formatTime(sec) {
      if (sec <= 0) return '00:00';
      var m = Math.floor(sec / 60);
      var s = sec % 60;
      return (m < 10 ? '0' + m : m) + ':' + (s < 10 ? '0' + s : s);
    }

    function updateUI(status) {
      var bar = document.getElementById('floodWaitBar');
      var cdEl = document.getElementById('floodWaitCountdown');
      var msgEl = document.getElementById('floodWaitMsg');

      if (!status || !status.isCooling || status.remainingSeconds <= 0) {
        if (isCooling) {
          isCooling = false;
          if (bar) bar.style.display = 'none';
          if (window.__toast) window.__toast('Telegram 冷却已解除', 'success', '风控冷却期已过，任务已全自动恢复续跑');
          var tasksTable = document.getElementById('tasksTable');
          if (tasksTable && window.htmx) {
            window.htmx.ajax('GET', '/partials/tasks', '#tasksTable');
          }
        }
        return;
      }

      isCooling = true;
      currentRemaining = status.remainingSeconds;
      if (bar) bar.style.display = 'block';
      if (cdEl) cdEl.textContent = formatTime(currentRemaining);
      if (msgEl) {
        msgEl.textContent = status.message || ('触发 Telegram 风控冷却 (' + (status.reason || 'FLOOD_WAIT') + ')，系统已安全挂起请求');
      }

      if (!timer) {
        timer = setInterval(function () {
          if (currentRemaining > 0) {
            currentRemaining--;
            if (cdEl) cdEl.textContent = formatTime(currentRemaining);
          } else {
            clearInterval(timer);
            timer = null;
            checkStatus();
          }
        }, 1000);
      }
    }

    function checkStatus() {
      if (!window.__pollAllowed || !window.__pollAllowed()) return;  // 后台标签页不轮询
      fetch('/api/tg/floodwait/status')
        .then(function (r) { return r.json(); })
        .then(function (res) {
          if (res && res.ok && res.data) {
        updateUI(res.data);
      }
    })
    .catch(function () { /* 合理忽略: FloodWait 状态轮询，失败下个周期重试 */ });
    }

    if (typeof window !== 'undefined') {
      if (window.__floodWaitPollTimer) {
        clearInterval(window.__floodWaitPollTimer);
        window.__floodWaitPollTimer = null;
      }
      setTimeout(checkStatus, 1500);
      window.__floodWaitPollTimer = setInterval(checkStatus, 30000);
    }

    return {
      check: checkStatus,
      update: updateUI,
    };
  })();

  window.__resetFloodWait = function () {
    fetch('/api/tg/floodwait/reset', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
      body: '{}'
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          window.__toast('FloodWait 状态已重置', 'success', d.message || '挂起任务已恢复调度');
          var bar = document.getElementById('floodWaitBar');
          if (bar) bar.style.display = 'none';
          if (window.floodWaitManager) window.floodWaitManager.check();
        } else {
          window.__toast('重置失败', 'error', (d && d.message) || '无法重置');
        }
      })
      .catch(function (e) {
        window.__toast('重置请求失败', 'error', '网络异常: ' + e);
      });
  };

  window.floodWaitAccountCard = function floodWaitAccountCard() {
    return {
      st: {
        isCooling: false,
        remainingSeconds: 0,
        formattedRemaining: '00:00',
        reason: '',
        suspendedTasksCount: 0
      },
      busy: false,
      init: function () {
        var self = this;
        self.load();
        // 本地倒计时不涉及网络，隐藏时继续跑（用户切回来立刻看到正确剩余时间）；
        // 真正的数据拉取在 load() 里做后台门控。
        var t = setInterval(function () {
          if (self.st.isCooling && self.st.remainingSeconds > 0) {
            self.st.remainingSeconds--;
            var m = Math.floor(self.st.remainingSeconds / 60);
            var s = self.st.remainingSeconds % 60;
            self.st.formattedRemaining = (m < 10 ? '0' + m : m) + ':' + (s < 10 ? '0' + s : s);
          }
        }, 1000);
        if (window.__pageOnLeave) window.__pageOnLeave(function () { clearInterval(t); });
      },
      load: function () {
        var self = this;
        if (!window.__pollAllowed || !window.__pollAllowed()) return;  // 后台标签页不发请求
        fetch('/api/tg/floodwait/status')
          .then(function (r) { return r.json(); })
          .then(function (res) {
            if (res && res.ok && res.data) {
              self.st.isCooling = !!res.data.isCooling;
              self.st.remainingSeconds = res.data.remainingSeconds || 0;
              self.st.reason = res.data.reason || '';
              self.st.suspendedTasksCount = res.data.suspendedTasksCount || 0;
              var m = Math.floor(self.st.remainingSeconds / 60);
              var s = self.st.remainingSeconds % 60;
      self.st.formattedRemaining = (m < 10 ? '0' + m : m) + ':' + (s < 10 ? '0' + s : s);
    }
  })
  .catch(function () { /* 合理忽略: 节流倒计时轮询，失败下个周期重试 */ });
      },
      resetCooldown: function () {
        var self = this;
        self.busy = true;
        fetch('/api/tg/floodwait/reset', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : '' },
          body: '{}'
        }).then(function (r) { return r.json(); }).then(function (d) {
          self.busy = false;
          if (d && d.ok) {
            window.__toast('冷却状态已重置', 'success');
            self.load();
            if (window.floodWaitManager) window.floodWaitManager.check();
          } else {
            window.__toast('重置失败', 'error', (d && d.message) || '失败');
          }
        }).catch(function () {
          self.busy = false;
          window.__toast('重置失败', 'error', '网络异常');
        });
      }
    };
  };

  /* ---------------- System Doctor 系统健康自检组件 ---------------- */
  window.doctorCard = function doctorCard() {
    return {
      checking: false,
      report: null,
      init: function () {
        this.runCheck();
      },
      runCheck: function () {
        if (this.checking) return;
        var self = this;
        self.checking = true;
        fetch('/api/system/doctor')
          .then(function (r) { return r.json(); })
          .then(function (res) {
            self.checking = false;
            if (res && res.ok && res.data) {
              self.report = res.data;
              var st = res.data.overallStatus;
              if (st === 'healthy') {
                window.__toast('系统体检完成', 'success', '5 大依赖组件全部健康在线');
              } else if (st === 'warning') {
                window.__toast('系统体检完成', 'info', '系统整体在线，发现个别预警项');
              } else {
                window.__toast('发现关键故障', 'error', '检测到组件异常，请查看排查建议');
              }
            } else {
              window.__toast('体检执行失败', 'error', (res && res.message) || '服务端异常');
            }
          })
          .catch(function (e) {
            self.checking = false;
            window.__toast('体检网络超时', 'error', '无法连接 System Doctor 诊断服务: ' + e);
          });
      },
      overallPillClass: function () {
        if (!this.report) return 'pending';
        var st = this.report.overallStatus;
        if (st === 'healthy') return 'ok';
        if (st === 'warning') return 'warn';
        return 'failed';
      },
      overallLabel: function () {
        if (!this.report) return '体检中…';
        var st = this.report.overallStatus;
        if (st === 'healthy') return '全系统健康';
        if (st === 'warning') return '部分预警';
        return '组件故障';
      },
      /* 按需取单个组件（磁力引擎等新卡用，避免模板里写超长表达式链） */
      comp: function (key) {
        return (this.report && this.report.components && this.report.components[key]) || null;
      },
      compPillClass: function (key) {
        var c = this.comp(key);
        var s = c && c.status;
        if (s === 'healthy') return 'ok';
        if (s === 'warning') return 'warn';
        if (s === 'disabled') return 'pending';
        return 'failed';
      },
      compPillText: function (key) {
        var c = this.comp(key);
        var s = c && c.status;
        if (s === 'healthy') return '在线';
        if (s === 'warning') return '预警';
        if (s === 'disabled') return '未启用';
        return '异常';
      },
      copyReport: function () {
        if (!this.report) return;
        var r = this.report;
        var lines = [
          '# 🩺 System Doctor 全链路健康自检报告',
          '**体检时间**：' + new Date(r.timestamp * 1000).toLocaleString(),
          '**系统总体健康度**：' + r.overallStatus.toUpperCase() + ' (' + r.summaryMessage + ')',
          '**探测全链路总延时**：' + r.totalLatencyMs + ' ms',
          '',
          '## 组件诊断详情：',
        ];
        if (r.components) {
          for (var k in r.components) {
            var c = r.components[k];
            lines.push('- **' + c.name + '**：[' + c.status.toUpperCase() + '] ' + c.message + ' (耗时: ' + c.latencyMs + 'ms)');
            if (c.recommendation) {
              lines.push('  - *修复建议*：' + c.recommendation);
            }
          }
        }
        var text = lines.join('\n');
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(function () {
            window.__toast('报告已复制到剪贴板', 'success', '已脱敏敏感凭据与内部拓扑');
          });
        } else {
          window.prompt('请复制脱敏体检报告：', text);
        }
      }
    };
  };

  /* ---------------- 资产智能关联抽屉与查重拦截交互 ---------------- */
  window.__openBrowseAssetDrawer = function (cardOrBtn) {
    if (!cardOrBtn) return;
    var card = cardOrBtn.classList && cardOrBtn.classList.contains('browse-card') ? cardOrBtn : cardOrBtn.closest('.browse-card');
    if (!card) return;

    var backdrop = document.getElementById('browseAssetBackdrop');
    if (!backdrop) return;

    var name = card.dataset.name || '文件';
    var size = card.dataset.size || '—';
    /* 默认值不能是 '—'：它本身 truthy，'指纹 ID: ' + uid.slice(0,16) + '...'
       就会渲染成「—...」（用户 m05830 截图里那一行）。 */
    var uid = card.dataset.uid || '';
    var isArchived = (card.dataset.archived === '1');
    var isDownloaded = (card.dataset.downloaded === '1');
    var cloudPath = card.dataset.cloudPath || '—';
    var cloudDrive = card.dataset.cloudDrive || '默认网盘';
    var openlistUrl = card.dataset.openlistUrl || '';
    var archivedDate = card.dataset.archivedDate || '';
    var localPath = card.dataset.localPath || '';

    var iconEl = document.getElementById('assetDrawerIcon');
    var headEl = document.getElementById('assetDrawerHeading');
    var nameEl = document.getElementById('assetDrawerName');
    var metaEl = document.getElementById('assetDrawerMeta');
    var promptEl = document.getElementById('assetDrawerPrompt');
    var detailsEl = document.getElementById('assetDrawerDetails');
    var btnPrimary = document.getElementById('assetDrawerActionPrimary');
    var btnSecondary = document.getElementById('assetDrawerActionSecondary');

    if (nameEl) nameEl.textContent = name;
    if (metaEl) metaEl.textContent = '文件大小: ' + size + ' · 指纹 ID: ' + (uid ? uid.slice(0, 16) + '...' : '—');

    /* 链接卡（type=link）单独一版（用户 m05830）：链接消息没有 fileId，
       档案全在归档索引里，套用文件卡模板只会得到「文件 / —/ —」的空壳。 */
    if (card.classList.contains('browse-link-card') || card.dataset.lk === '1') {
      var lkState = card.dataset.archiveState || (card.dataset.downloaded === '1' ? 'downloaded' : 'archived');
      var lkArchName = card.dataset.archiveName || '';
      var lkTarget = openlistUrl;
      if (window.__browseOpenListUrl) {
        try { lkTarget = window.__browseOpenListUrl(cloudPath, openlistUrl) || openlistUrl; } catch (e) { lkTarget = openlistUrl; }
      }
      var lkRow = function (key, val, extra) {
        return '<div class="kv-row">' +
          '<span style="color:var(--text-3);white-space:nowrap;">' + key + '</span>' +
          '<span style="' + (extra || '') + 'word-break:break-all;text-align:right;">' + val + '</span></div>';
      };
      var lkMono = 'font-family:var(--font-mono);font-size:12px;';
      var lkDetails = '';
      if (lkArchName) lkDetails += lkRow('归档文件名', lkArchName, lkMono);
      if (lkState === 'downloaded') {
        if (iconEl) iconEl.textContent = '💾';
        if (headEl) headEl.textContent = '链接视频已下载';
        if (promptEl) {
          promptEl.className = 'quick-status-banner info';
          promptEl.innerHTML = '💾 <b>提示：</b>这条链接里的视频已经下载完成，重复点「解析」不会再次下载；确需重下请点「⚡ 强制重新下载」。';
        }
        lkDetails += lkRow('存储状态', '已下载（自动屏蔽重复下载）', 'color:var(--ok);font-weight:600;');
      } else {
        if (iconEl) iconEl.textContent = '☁️';
        if (headEl) headEl.textContent = '云端网盘已归档资产';
        if (promptEl) {
          promptEl.className = 'quick-status-banner warning';
          promptEl.innerHTML = '☁️ <b>提示：</b>这条链接里的视频已于 <b>' + (archivedDate || '近期') + '</b> 安全归档至网盘，无需重复占用 VPS 磁盘和带宽下载。';
        }
        lkDetails += lkRow('目标网盘', cloudDrive || '默认网盘', 'font-weight:600;');
        lkDetails += lkRow('网盘存储路径', cloudPath || '—', lkMono);
        lkDetails += lkRow('归档时间', archivedDate || '—');
      }
      lkDetails += lkRow('文件唯一标识', uid || '—', lkMono);
      if (detailsEl) detailsEl.innerHTML = lkDetails;
      if (btnPrimary) {
        btnPrimary.style.display = 'inline-flex';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = lkTarget ? '🔗 直达网盘查看' : '🔗 打开原链接';
        btnPrimary.onclick = function () {
          if (lkTarget) { window.open(lkTarget, '_blank', 'noopener'); return; }
          window.__closeBrowseAssetDrawer();
          if (window.__browseLinkOpen) window.__browseLinkOpen(card);
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browseLinkForceDownload) window.__browseLinkForceDownload(card);
        };
      }
      backdrop.classList.add('show');
      document.body.classList.add('modal-open');
      return;
    }

    if (isArchived) {
      if (iconEl) iconEl.textContent = '☁️';
      if (headEl) headEl.textContent = '云端网盘已归档资产';
      if (promptEl) {
        promptEl.className = 'quick-status-banner warning';
        promptEl.innerHTML = '☁️ <b>提示：</b>该文件已于 <b>' + (archivedDate || '近期') + '</b> 安全归档至网盘，无需重复占用 VPS 磁盘和带宽下载。';
      }
      if (detailsEl) {
        detailsEl.innerHTML = 
          '<div class="kv-row"><span style="color:var(--text-3);">目标网盘</span><span style="font-weight:600;">' + (cloudDrive || '默认网盘') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">网盘存储路径</span><span style="font-family:var(--font-mono);word-break:break-all;">' + cloudPath + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">归档时间</span><span>' + (archivedDate || '—') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">文件唯一标识</span><span style="font-family:var(--font-mono);font-size:12px;">' + (uid || '—') + '</span></div>';
      }
      if (btnPrimary) {
        btnPrimary.style.display = openlistUrl ? 'inline-flex' : 'none';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '🔗 直达网盘查看';
        btnPrimary.onclick = function () {
          window.open(openlistUrl, '_blank');
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browseForceDownloadOne) {
            window.__browseForceDownloadOne(card);
          }
        };
      }
    } else if (isDownloaded) {
      if (iconEl) iconEl.textContent = '💾';
      if (headEl) headEl.textContent = '本地中转在存资产';
      if (promptEl) {
        promptEl.className = 'quick-status-banner info';
        promptEl.innerHTML = '💾 <b>提示：</b>该文件已在本地中转磁盘下载完成（本地在存），可随时进行播放或归档转存。';
      }
      if (detailsEl) {
        detailsEl.innerHTML = 
          '<div class="kv-row"><span style="color:var(--text-3);">存储状态</span><span style="color:var(--ok);font-weight:600;">本地磁盘就绪</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">本地文件路径</span><span style="font-family:var(--font-mono);word-break:break-all;">' + (localPath || '中转目录') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">文件唯一标识</span><span style="font-family:var(--font-mono);font-size:12px;">' + (uid || '—') + '</span></div>';
      }
      if (btnPrimary) {
        btnPrimary.style.display = 'inline-flex';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '📂 查看本地资产';
        btnPrimary.onclick = function () {
          window.location.href = '/library/local';
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browseForceDownloadOne) {
            window.__browseForceDownloadOne(card);
          }
        };
      }
    }

    backdrop.classList.add('show');
    document.body.classList.add('modal-open');
  };

  window.__closeBrowseAssetDrawer = function () {
    var backdrop = document.getElementById('browseAssetBackdrop');
    if (backdrop) backdrop.classList.remove('show');
    document.body.classList.remove('modal-open');
  };

  window.__showDedupInterceptDrawer = function (dupData, files) {
    var backdrop = document.getElementById('browseAssetBackdrop');
    if (!backdrop) return;

    var asset = (dupData && dupData.asset) || {};
    var dupType = (dupData && dupData.duplicateType) || 'cloud';
    var iconEl = document.getElementById('assetDrawerIcon');
    var headEl = document.getElementById('assetDrawerHeading');
    var nameEl = document.getElementById('assetDrawerName');
    var metaEl = document.getElementById('assetDrawerMeta');
    var promptEl = document.getElementById('assetDrawerPrompt');
    var detailsEl = document.getElementById('assetDrawerDetails');
    var btnPrimary = document.getElementById('assetDrawerActionPrimary');
    var btnSecondary = document.getElementById('assetDrawerActionSecondary');

    if (nameEl) nameEl.textContent = asset.filename || '检测到重复文件';
    if (metaEl) metaEl.textContent = '文件大小: ' + (asset.sizeHuman || '—') + ' · 指纹 ID: ' + (asset.uniqueId ? asset.uniqueId.slice(0, 16) + '...' : '—');

    if (dupType === 'cloud') {
      if (iconEl) iconEl.textContent = '☁️';
      if (headEl) headEl.textContent = '下载查重拦截 · 云端已归档';
      if (promptEl) {
        promptEl.className = 'quick-status-banner warning';
        promptEl.innerHTML = '⚠️ <b>拦截原因：</b>' + ((dupData && dupData.message) || '文件已在网盘中归档存储，系统已自动拦截避免重复下载。');
      }
      if (detailsEl) {
        detailsEl.innerHTML = 
          '<div class="kv-row"><span style="color:var(--text-3);">网盘盘符</span><span style="font-weight:600;">' + (asset.drive || '默认网盘') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">网盘存储路径</span><span style="font-family:var(--font-mono);word-break:break-all;">' + (asset.cloudPath || '—') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">归档时间</span><span>' + (asset.archivedDate || '—') + '</span></div>';
      }
      if (btnPrimary) {
        btnPrimary.style.display = asset.openlistUrl ? 'inline-flex' : 'none';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '🔗 直达网盘查看';
        btnPrimary.onclick = function () {
          window.open(asset.openlistUrl, '_blank');
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browsePost) {
            window.__browsePost(files, '已强制提交下载任务', true);
          }
        };
      }
    } else if (dupType === 'history') {
      // 已下载台账命中：后端归档删本地后会把记录重置成 idle/null，服务端靠台账
      // 才认得出「这个指纹下过」（用户 m02614）。
      if (iconEl) iconEl.textContent = '🕘';
      if (headEl) headEl.textContent = '下载查重拦截 · 已下载过';
      if (promptEl) {
        promptEl.className = 'quick-status-banner info';
        promptEl.innerHTML = '🕘 <b>拦截原因：</b>' + ((dupData && dupData.message) || '该文件之前已经下载过，无需重复下载。');
      }
      if (detailsEl) {
        detailsEl.innerHTML =
          '<div class="kv-row"><span style="color:var(--text-3);">文件名</span><span style="word-break:break-all;">' + (asset.filename || '—') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">下载时间</span><span>' + (asset.archivedDate || '—') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">文件大小</span><span>' + (asset.sizeHuman || '—') + '</span></div>' +
          (asset.cloudPath ? '<div class="kv-row"><span style="color:var(--text-3);">网盘路径</span><span style="font-family:var(--font-mono);word-break:break-all;">' + asset.cloudPath + '</span></div>' : '');
      }
      if (btnPrimary) {
        var histUrl = asset.openlistUrl || '';
        btnPrimary.style.display = histUrl ? 'inline-flex' : 'none';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '🔗 直达网盘查看';
        btnPrimary.onclick = function () {
          if (histUrl) window.open(histUrl, '_blank');
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browsePost) {
            window.__browsePost(files, '已强制提交下载任务', true);
          }
        };
      }
    } else if (dupType === 'task') {
      // 已在下载队列：历史实现会顺着落到入队逻辑，连点两次就提交两遍。
      if (iconEl) iconEl.textContent = '⏳';
      if (headEl) headEl.textContent = '下载查重拦截 · 已在下载队列';
      if (promptEl) {
        promptEl.className = 'quick-status-banner warning';
        promptEl.innerHTML = '⏳ <b>拦截原因：</b>' + ((dupData && dupData.message) || '该文件已经在下载队列里了，等它下完即可。');
      }
      if (detailsEl) {
        detailsEl.innerHTML =
          '<div class="kv-row"><span style="color:var(--text-3);">文件名</span><span style="word-break:break-all;">' + (asset.filename || '—') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">队列状态</span><span style="color:var(--warn);font-weight:600;">' + (asset.status || '下载中') + '</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">进度</span><span>' + (asset.progress != null ? asset.progress + '%' : '—') + '</span></div>';
      }
      if (btnPrimary) {
        btnPrimary.style.display = 'inline-flex';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '📋 查看任务队列';
        btnPrimary.onclick = function () {
          window.location.href = '/tasks';
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'none';
        btnSecondary.onclick = null;
      }
    } else {
      if (iconEl) iconEl.textContent = '💾';
      if (headEl) headEl.textContent = '下载查重拦截 · 本地在存';
      if (promptEl) {
        promptEl.className = 'quick-status-banner info';
        promptEl.innerHTML = '💾 <b>拦截原因：</b>' + ((dupData && dupData.message) || '该文件已在本地中转区存在，无需重复下载。');
      }
      if (detailsEl) {
        detailsEl.innerHTML = 
          '<div class="kv-row"><span style="color:var(--text-3);">存储状态</span><span style="color:var(--ok);font-weight:600;">本地磁盘在存</span></div>' +
          '<div class="kv-row"><span style="color:var(--text-3);">本地路径</span><span style="font-family:var(--font-mono);word-break:break-all;">' + (asset.localPath || '中转目录') + '</span></div>';
      }
      if (btnPrimary) {
        btnPrimary.style.display = 'inline-flex';
        btnPrimary.className = 'btn';
        btnPrimary.textContent = '📂 查看本地资产';
        btnPrimary.onclick = function () {
          window.location.href = '/library/local';
        };
      }
      if (btnSecondary) {
        btnSecondary.style.display = 'inline-flex';
        btnSecondary.className = 'btn primary';
        btnSecondary.textContent = '⚡ 强制重新下载';
        btnSecondary.onclick = function () {
          window.__closeBrowseAssetDrawer();
          if (window.__browsePost) {
            window.__browsePost(files, '已强制提交下载任务', true);
          }
        };
      }
    }

    backdrop.classList.add('show');
    document.body.classList.add('modal-open');
  };

  /* ---------------- 全局聚合搜索与 Spotlight Command Palette (Ctrl+K) ---------------- */
  var spotlightTimer = null;
  var currentSearchResults = null;
  var currentSearchTab = 'all';
  var selectedResultIndex = -1;

  window.__openSpotlightSearch = function () {
    var backdrop = document.getElementById('spotlightModalBackdrop');
    var input = document.getElementById('spotlightInput');
    if (!backdrop || !input) return;
    backdrop.classList.add('show');
    document.body.classList.add('modal-open');
    input.value = '';
    window.__resetSpotlightResults();
    setTimeout(function () { input.focus(); }, 50);
  };

  window.__closeSpotlightSearch = function () {
    var backdrop = document.getElementById('spotlightModalBackdrop');
    if (backdrop) backdrop.classList.remove('show');
    document.body.classList.remove('modal-open');
  };

  window.__toggleSpotlightSearch = function () {
    if (window.__isSpotlightOpen()) {
      window.__closeSpotlightSearch();
    } else {
      window.__openSpotlightSearch();
    }
  };

  window.__isSpotlightOpen = function () {
    var backdrop = document.getElementById('spotlightModalBackdrop');
    return backdrop && backdrop.classList.contains('show');
  };

  window.__resetSpotlightResults = function () {
    var placeholder = document.getElementById('spotlightPlaceholder');
    var content = document.getElementById('spotlightContent');
    var countAll = document.getElementById('tabCountAll');
    var countTasks = document.getElementById('tabCountTasks');
    var countLocal = document.getElementById('tabCountLocal');
    var countCloud = document.getElementById('tabCountCloud');

    if (placeholder) placeholder.style.display = 'flex';
    if (content) { content.style.display = 'none'; content.innerHTML = ''; }
    if (countAll) countAll.textContent = '0';
    if (countTasks) countTasks.textContent = '0';
    if (countLocal) countLocal.textContent = '0';
    if (countCloud) countCloud.textContent = '0';
    currentSearchResults = null;
    currentSearchTab = 'all';
    selectedResultIndex = -1;
    document.querySelectorAll('.spotlight-tab').forEach(function (t) {
      t.classList.toggle('active', t.dataset.tab === 'all');
    });
  };

  window.__setSpotlightTab = function (tab) {
    currentSearchTab = tab;
    document.querySelectorAll('.spotlight-tab').forEach(function (t) {
      t.classList.toggle('active', t.dataset.tab === tab);
    });
    window.__renderSpotlightResults();
  };

  window.__onSpotlightInput = function (val) {
    if (spotlightTimer) clearTimeout(spotlightTimer);
    var q = (val || '').trim();
    if (!q) {
      window.__resetSpotlightResults();
      return;
    }

    var spinner = document.getElementById('spotlightSpinner');
    if (spinner) spinner.style.display = 'inline-block';

    spotlightTimer = setTimeout(function () {
      fetch('/api/search/aggregate?q=' + encodeURIComponent(q))
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (spinner) spinner.style.display = 'none';
          if (d && d.ok) {
            currentSearchResults = d;
            var cAll = document.getElementById('tabCountAll');
            var cTasks = document.getElementById('tabCountTasks');
            var cLocal = document.getElementById('tabCountLocal');
            var cCloud = document.getElementById('tabCountCloud');
            if (cAll) cAll.textContent = d.total || 0;
            if (cTasks) cTasks.textContent = (d.counts && d.counts.tasks) || 0;
            if (cLocal) cLocal.textContent = (d.counts && d.counts.local) || 0;
            if (cCloud) cCloud.textContent = (d.counts && d.counts.cloud) || 0;
            window.__renderSpotlightResults();
          }
        })
        .catch(function () {
          if (spinner) spinner.style.display = 'none';
        });
    }, 250);
  };

  window.__renderSpotlightResults = function () {
    var placeholder = document.getElementById('spotlightPlaceholder');
    var content = document.getElementById('spotlightContent');
    if (!content) return;

    if (!currentSearchResults || !currentSearchResults.total) {
      if (placeholder) {
        placeholder.style.display = 'flex';
        placeholder.innerHTML = '<div style="color:var(--text-3);padding:24px 0;">未找到匹配的文件资产</div>';
      }
      content.style.display = 'none';
      content.innerHTML = '';
      return;
    }

    if (placeholder) placeholder.style.display = 'none';
    content.style.display = 'block';

    var results = currentSearchResults.results || {};
    var tasks = results.tasks || [];
    var local = results.local || [];
    var cloud = results.cloud || [];

    var html = '';
    var itemIndex = 0;

    // 1. 任务队列栏目
    if ((currentSearchTab === 'all' || currentSearchTab === 'tasks') && tasks.length) {
      html += '<div class="spotlight-section">';
      html += '<div class="spotlight-section-head"><span>任务队列 (' + tasks.length + ')</span></div>';
      tasks.forEach(function (t) {
        var statusLabel = t.status === 'completed' ? '已完成' : (t.status === 'downloading' ? '下载中 ' + Number(t.progress || 0) + '%' : escHtml(t.status));
        var tUrl = escHtml(t.actionUrl);
        html += '<div class="spotlight-item" data-index="' + (itemIndex++) + '" data-url="' + tUrl + '">';
        html += '  <div class="spotlight-item-left">';
        html += '    <span class="spotlight-item-icon">⏳</span>';
        html += '    <div class="spotlight-item-text">';
        html += '      <div class="spotlight-item-title">' + escHtml(t.filename || '任务') + '</div>';
        html += '      <div class="spotlight-item-sub"><span>' + escHtml(t.source || '会话') + '</span><span>' + escHtml(t.sizeHuman || '—') + '</span><span class="badge accent">' + statusLabel + '</span></div>';
        html += '    </div>';
        html += '  </div>';
        html += '  <div class="spotlight-item-right">';
        html += '    <button type="button" class="btn xs ghost spotlight-open-btn" data-url="' + tUrl + '">查看任务</button>';
        html += '  </div>';
        html += '</div>';
      });
      html += '</div>';
    }

    // 2. 本地在存资产栏目
    if ((currentSearchTab === 'all' || currentSearchTab === 'local') && local.length) {
      html += '<div class="spotlight-section">';
      html += '<div class="spotlight-section-head"><span>本地在存资产 (' + local.length + ')</span></div>';
      local.forEach(function (l) {
        var lUrl = escHtml(l.actionUrl);
        html += '<div class="spotlight-item" data-index="' + (itemIndex++) + '" data-url="' + lUrl + '">';
        html += '  <div class="spotlight-item-left">';
        html += '    <span class="spotlight-item-icon">💾</span>';
        html += '    <div class="spotlight-item-text">';
        html += '      <div class="spotlight-item-title">' + escHtml(l.filename || '本地在存文件') + '</div>';
        html += '      <div class="spotlight-item-sub"><span>' + escHtml(l.sizeHuman || '—') + '</span><span style="font-family:var(--font-mono);">' + escHtml(l.localPath || '本地磁盘') + '</span></div>';
        html += '    </div>';
        html += '  </div>';
        html += '  <div class="spotlight-item-right">';
        html += '    <button type="button" class="btn xs ghost" onclick="event.stopPropagation(); location.href=\'/library/local\'">本地查看</button>';
        html += '  </div>';
        html += '</div>';
      });
      html += '</div>';
    }

    // 3. 云端网盘归档栏目
    if ((currentSearchTab === 'all' || currentSearchTab === 'cloud') && cloud.length) {
      html += '<div class="spotlight-section">';
      html += '<div class="spotlight-section-head"><span>云端网盘归档 (' + cloud.length + ')</span></div>';
      cloud.forEach(function (c) {
        var targetUrl = escHtml(c.openlistUrl || c.actionUrl);
        html += '<div class="spotlight-item" data-index="' + (itemIndex++) + '" data-url="' + targetUrl + '" data-openlist="1">';
        html += '  <div class="spotlight-item-left">';
        html += '    <span class="spotlight-item-icon">☁️</span>';
        html += '    <div class="spotlight-item-text">';
        html += '      <div class="spotlight-item-title">' + escHtml(c.filename || '云端归档文件') + '</div>';
        html += '      <div class="spotlight-item-sub"><span class="badge ok">' + escHtml(c.drive || '网盘') + '</span><span style="font-family:var(--font-mono);">' + escHtml(c.cloudPath || '—') + '</span></div>';
        html += '    </div>';
        html += '  </div>';
        html += '  <div class="spotlight-item-right">';
        if (c.openlistUrl) {
          html += '    <button type="button" class="btn xs spotlight-open-btn" data-url="' + targetUrl + '" data-openlist="1">直达网盘</button>';
        }
        html += '    <button type="button" class="btn xs ghost" onclick="event.stopPropagation(); location.href=\'/library/cloud\'">云端中心</button>';
        html += '  </div>';
        html += '</div>';
      });
      html += '</div>';
    }

    content.innerHTML = html;
    selectedResultIndex = -1;
  };

  /* 结果卡点击走事件委托读 data-url：URL 只经 HTML 属性转义进 DOM，
     不再拼进 onclick 的 JS 字符串上下文（实体解码后单引号逃逸的潜伏通道在此根除）。 */
  if (typeof document !== 'undefined') {
    document.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('button[data-url]') : null;
      var item = e.target && e.target.closest ? e.target.closest('.spotlight-item[data-url]') : null;
      var el = btn || item;
      if (!el) return;
      var url = el.getAttribute('data-url') || '';
      if (!url) return;
      if (el.getAttribute('data-openlist') === '1') {
        window.open(url, '_blank', 'noopener,noreferrer');
      } else {
        location.href = url;
      }
    });
  }

  window.__onSpotlightKeydown = function (e) {
    var items = document.querySelectorAll('.spotlight-item');
    if (!items.length) return;

    if (e.key === 'ArrowDown') {
      e.preventDefault();
      selectedResultIndex = (selectedResultIndex + 1) % items.length;
      updateActiveItem();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      selectedResultIndex = (selectedResultIndex - 1 + items.length) % items.length;
      updateActiveItem();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (selectedResultIndex >= 0 && selectedResultIndex < items.length) {
        items[selectedResultIndex].click();
      }
    }

    function updateActiveItem() {
      items.forEach(function (el, idx) {
        el.classList.toggle('active', idx === selectedResultIndex);
        if (idx === selectedResultIndex) {
          el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
      });
    }
  };

  // 全局快捷键监听（Ctrl+K / Cmd+K 与 Esc）
  if (typeof document !== 'undefined') {
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        window.__toggleSpotlightSearch();
      }
      if (e.key === 'Escape' && window.__isSpotlightOpen()) {
        window.__closeSpotlightSearch();
      }
    });
  }

  /* ---------------- 归档异常聚合视图与一键批量重试面板 ---------------- */
  window.archiveFailurePanel = function archiveFailurePanel() {
    return {
      total: 0,
      categories: {
        interrupted: 0,
        verify_pending: 0,
        token_expired: 0,
        storage_full: 0,
        conflict: 0,
        timeout: 0,
        unknown: 0,
        source_missing: 0,
        remote_changed: 0,
        remote_missing: 0
      },
      failedJobs: [],
      activeCategory: 'all',
      busy: false,
      // 可重试的失败数：永久性错误（本地文件已丢失等）不计入。
      // 用它驱动「一键重试」按钮的可用态，避免用户对着注定失败的任务反复点。
      get retryableCount() {
        return this.failedJobs.filter(function (j) { return j.retryable !== false; }).length;
      },
      load: function () {
        var self = this;
        fetch('/api/archive/failed', { headers: { 'Accept': 'application/json' } })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok && d.summary) {
              self.total = d.summary.total || 0;
              self.categories = d.summary.categories || self.categories;
      self.failedJobs = d.failedJobs || [];
      }
    })
    .catch(function () { /* 合理忽略: 归档摘要轮询，失败下个周期重试 */ });
      },
      get filteredJobs() {
        if (this.activeCategory === 'all') return this.failedJobs;
        var cat = this.activeCategory;
        return this.failedJobs.filter(function (j) { return j.category === cat; });
      },
      setCategory: function (cat) {
        this.activeCategory = cat;
      },
      retryAll: function () {
        var self = this;
        self.busy = true;
        fetch('/api/archive/retry-failed', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({ category: self.activeCategory, forceOverwrite: true })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            self.busy = false;
            if (d && d.ok) {
              var extra = (d.blockedCount ? ('（另有 ' + d.blockedCount + ' 个因不可重试被跳过）') : '');
              window.__toast('批量重试完成', 'success',
                (d.message || ('已重新调度 ' + d.retriedCount + ' 个归档任务')) + extra);
              self.load();
              if (window.__browseReload) window.__browseReload();
            } else {
              // NOT_RETRYABLE：后端明确告知为何不能重试（如本地文件已丢失），
              // 原样透传给用户，而不是含糊的「重试失败」。
              window.__toast(d && d.code === 'NOT_RETRYABLE' ? '无法重试' : '重试失败',
                             'error', (d && d.message) || '无法重新调度');
              self.load();
            }
          })
          .catch(function (e) {
            self.busy = false;
            window.__toast('重试请求失败', 'error', '网络异常: ' + e);
          });
      },
      retryOne: function (id) {
        var self = this;
        // 核验类失败只是「云端大小没查到」，重试时后端只重新核验、不重传，
        // 所以文案必须说清是「重新核验」，否则用户以为又要传一遍几个 GB。
        var job = null;
        for (var i = 0; i < this.failedJobs.length; i++) {
          if (this.failedJobs[i].id === id) { job = this.failedJobs[i]; break; }
        }
        var verifyOnly = !!(job && job.retryMode === 'verify');
        fetch('/api/archive/retry-failed', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({ jobIds: [id], forceOverwrite: true })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok) {
              window.__toast(verifyOnly ? '已重新核验' : '任务已重新排队', 'success',
                verifyOnly ? '已向云端核对文件大小，通过即自动转「已归档」' : '已重新调度该任务');
              self.load();
            } else {
              window.__toast(verifyOnly ? '核验失败' : '重试失败', 'error',
                (d && d.message) || '无法重新调度');
              self.load();
            }
          })
          .catch(function () {
            window.__toast(verifyOnly ? '核验没成功' : '重试没成功', 'error', '网络连接中断，检查后重试');
          });
      },
      /* 删除失败记录：从告警中心移除死记录（只删记录，不动文件本体）。
         即时生效 + toast 反馈，无确认框（用户交互偏好）。
         前端本地同步移除，让按钮点击立即消失而不是等 load() 回来。 */
      dismissOne: function (id) {
        var self = this;
        fetch('/api/archive/failed/dismiss', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({ jobId: id })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok) {
              self.failedJobs = self.failedJobs.filter(function (j) { return j.id !== id; });
              self.total = Math.max(0, self.total - (d.deletedCount || 0));
              window.__toast('已删除', 'success',
                (d.message || '已从告警中心移除该失败记录'));
            } else {
              window.__toast('删除失败', 'error', (d && d.message) || '无法删除该记录');
              self.load();
            }
          })
          .catch(function (e) {
            window.__toast('删除请求失败', 'error', '网络异常: ' + e);
          });
      },
      /* 一键清空全部失败记录（告警中心右上角，全删无遗漏）。 */
      dismissAll: function () {
        var self = this;
        var n = this.failedJobs.length;
        if (!n) return;
        fetch('/api/archive/failed/dismiss', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__csrfToken ? window.__csrfToken() : ''
          },
          body: JSON.stringify({ allFailed: true })
        })
          .then(function (r) { return r.json(); })
          .then(function (d) {
            if (d && d.ok) {
              self.failedJobs = [];
              self.total = 0;
              window.__toast('已清空', 'success',
                (d.message || ('已删除 ' + n + ' 条失败记录')));
            } else {
              window.__toast('清空失败', 'error', (d && d.message) || '无法删除失败记录');
            }
          })
          .catch(function (e) {
            window.__toast('清空请求失败', 'error', '网络异常: ' + e);
          });
      }
    };
  };

  /* ---------------- 本地磁盘占用「目录级明细」下钻 ----------------
     仪表盘 KPI 只有一个分区数字（27 GB），用户看不出它被什么占了。
     这里把占用按目录拆开，可以一层层点进去；数据来自
     GET /api/disk/breakdown?path=...（服务端 st_blocks 口径 + 120s 缓存）。
     目录行可点、文件行不可点 —— 点文件没有「下一层」，必须明确区分，
     否则用户点了没反应会以为坏了。 */
  var _diskState = { path: '', parent: '', loading: false };
  /* 两个下钻起点：mountRoot=分区根（水位熔断口径），appRoot=项目数据根
     （tg 归档自己的占用口径）。由 /api/disk/watermark/status 一次带回。 */
  var _diskRoots = { mountRoot: '', appRoot: '' };

  function _diskNorm(p) {
    return String(p || '').replace(/\\/g, '/').replace(/\/+$/, '') || '/';
  }

  /* 切换按钮的高亮态跟着「当前所在」走：在项目根子树里就亮「项目目录」，
     正好在分区根就亮「整个分区」，下钻到别处（如 /var/lib/docker）则都不亮，
     避免按钮撒谎。 */
  function _diskRenderScope(d) {
    var cur = _diskNorm(d && d.path);
    var app = _diskNorm(_diskRoots.appRoot);
    var mnt = _diskNorm(_diskRoots.mountRoot);
    var inProject = !!app && (cur === app || cur.indexOf(app + '/') === 0);
    var isPartition = !!mnt && cur === mnt;
    var pb = document.getElementById('diskScopeProject');
    var qb = document.getElementById('diskScopePartition');
    if (pb) pb.classList.toggle('active', inProject && !isPartition);
    if (qb) qb.classList.toggle('active', isPartition);
  }

  function _diskFmt(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    if (n < 1024 * 1024 * 1024) return (n / 1048576).toFixed(1) + ' MB';
    if (n < 1024 * 1024 * 1024 * 1024) return (n / 1073741824).toFixed(2) + ' GB';
    return (n / 1099511627776).toFixed(2) + ' TB';
  }

  function _diskRenderSummary(d) {
    var el = document.getElementById('diskSummary');
    if (!el) return;
    var parts = [];
    parts.push('<span>本层合计 <b style="color:var(--text-1);">' + _diskFmt(d.total) + '</b></span>');
    if (d.used) {
      parts.push('<span>分区已用 <b style="color:var(--text-1);">' + _diskFmt(d.used) + '</b> / ' + _diskFmt(d.fsTotal) + '</span>');
    }
    if (d.selfBytes > 0) {
      /* 「自身占用」不是错误：扫描被截断或存在不可读目录时，这部分字节
         确实存在但归不到具体子项，必须显式说出来而不是悄悄丢掉。 */
      parts.push('<span title="本层文件里不属于任何已列出子目录的部分">其它散落文件 <b style="color:var(--text-1);">' + _diskFmt(d.selfBytes) + '</b></span>');
    }
    parts.push('<span style="opacity:.65;">扫描于 ' + (d.scannedAt || '') + (d.cached ? '（缓存 ' + (d.ageSeconds || 0) + 's）' : '（' + (d.elapsedMs || 0) + 'ms）') + '</span>');
    el.innerHTML = parts.join('');
  }

  function _diskRenderRows(d) {
    var box = document.getElementById('diskRows');
    if (!box) return;
    var rows = d.entries || [];
    if (!rows.length) {
      box.innerHTML = '<div style="padding:var(--space-4);color:var(--text-3);font-size:13px;">这个目录下没有可统计的文件</div>';
      return;
    }
    var maxPct = 0;
    rows.forEach(function (r) { if ((r.pct || 0) > maxPct) maxPct = r.pct; });
    var html = '<table class="disk-table">';
    rows.forEach(function (r) {
      var barW = maxPct > 0 ? Math.max(1, Math.round((r.pct || 0) / maxPct * 100)) : 0;
      var clickable = !!r.dir;
      html += '<tr' + (clickable ? ' class="disk-row" style="cursor:pointer;" onclick="window.__diskEnter(this)" data-path="' + window.__escHtml(r.path || '') + '"' : ' style="cursor:default;"') + '>'
        + '<td class="disk-icon">' + (r.dir ? '📁' : '📄') + '</td>'
        + '<td class="disk-name">'
        +   '<span' + (clickable ? ' style="color:var(--brand);font-weight:600;"' : '') + '>' + window.__escHtml(r.name || '') + '</span>'
        +   (r.note ? '<div style="font-size:11px;color:var(--text-3);">' + window.__escHtml(r.note) + '</div>' : '')
        + '</td>'
        + '<td class="disk-bar">'
        +   '<div style="height:6px;border-radius:3px;background:var(--surface-2);overflow:hidden;">'
        +     '<div style="height:100%;width:' + barW + '%;background:' + (r.dir ? 'var(--brand)' : 'var(--text-3)') + ';"></div>'
        +   '</div>'
        + '</td>'
        + '<td class="disk-size"><b>' + _diskFmt(r.bytes) + '</b></td>'
        + '<td class="disk-pct">' + (r.pct || 0) + '%</td>'
        + '</tr>';
    });
    if (d.truncated > 0) {
      html += '<tr><td colspan="5" style="padding:8px 12px;color:var(--text-3);font-size:12px;">另有 ' + d.truncated + ' 项较小的条目未列出</td></tr>';
    }
    html += '</table>';
    box.innerHTML = html;
  }

  function _diskRenderWarn(d) {
    var el = document.getElementById('diskWarn');
    if (!el) return;
    var msgs = [];
    if (d.partial) {
      msgs.push('⚠️ 扫描超时被截断，下面的数字是<strong>下限</strong>而非全量。点「刷新」可重试。');
    }
    if (d.skipped > 0) {
      msgs.push('有 ' + d.skipped + ' 个条目因权限或跨设备被跳过，未计入合计。');
    }
    if (d.residualBytes > 64 * 1024 * 1024 && d.isMountRoot) {
      msgs.push('分区已用比本层合计多 ' + _diskFmt(d.residualBytes) + '，通常是文件系统保留块或已删除但仍被进程占用的文件（重启对应进程后释放）。');
    }
    if (!msgs.length) { el.style.display = 'none'; return; }
    el.innerHTML = msgs.join('<br>');
    el.style.display = '';
  }

  window.__diskLoad = function (path, refresh) {
    if (_diskState.loading) return;
    _diskState.loading = true;
    var box = document.getElementById('diskRows');
    if (box) box.innerHTML = '<div style="padding:var(--space-4);color:var(--text-3);font-size:13px;">正在扫描目录…</div>';
    var url = '/api/disk/breakdown?path=' + encodeURIComponent(path || '') + (refresh ? '&refresh=1' : '');
    fetch(url, { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        _diskState.loading = false;
        if (!d || !d.ok) {
          if (box) box.innerHTML = '<div style="padding:var(--space-4);color:var(--err);font-size:13px;">' + window.__escHtml((d && d.message) || '读取失败') + '</div>';
          return;
        }
        _diskState.path = d.path || '/';
        _diskState.parent = d.parent || '';
        var chip = document.getElementById('diskPathChip');
        if (chip) chip.textContent = _diskState.path;
        var up = document.getElementById('diskUpBtn');
        if (up) up.style.display = _diskState.parent ? '' : 'none';
        _diskRenderScope(d);
        _diskRenderSummary(d);
        _diskRenderWarn(d);
        _diskRenderRows(d);
      })
      .catch(function () {
        _diskState.loading = false;
        if (box) box.innerHTML = '<div style="padding:var(--space-4);color:var(--err);font-size:13px;">网络错误，无法读取目录占用</div>';
      });
  };

  window.__diskEnter = function (row) {
    var p = row && row.getAttribute ? row.getAttribute('data-path') : '';
    if (p) window.__diskLoad(p, false);
  };
  window.__diskUp = function () {
    if (_diskState.parent) window.__diskLoad(_diskState.parent, false);
  };
  window.__diskRefresh = function () {
    window.__diskLoad(_diskState.path || '', true);
  };
  window.__diskScope = function (which) {
    var p = which === 'partition'
      ? (_diskRoots.mountRoot || '/')
      : (_diskRoots.appRoot || _diskRoots.mountRoot || '/');
    window.__diskLoad(p, false);
  };

  window.__openDiskBreakdown = function (btn) {
    var start = (btn && btn.getAttribute && btn.getAttribute('data-disk-path')) || '';
    var b = document.getElementById('diskBreakdownBackdrop');
    if (!b) return;
    b.classList.add('show');
    document.body.style.overflow = 'hidden';
    /* 先问一次水位状态，把两个起点（分区根 + 项目数据根）都拿回来。
       默认落在「项目目录」：日常最关心的是 tg 归档自己占了多少；
       水位熔断按整个分区算，排查空间告急再一键切到「整个分区」。
       入口若显式带了 data-disk-path 则尊重之。 */
    fetch('/api/disk/watermark/status', { headers: { 'Accept': 'application/json' } })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.ok) {
          _diskRoots.mountRoot = d.mountRoot || '/';
          _diskRoots.appRoot = d.appRoot || '';
        }
      })
      .catch(function () { /* 拿不到就用缓存的起点，最差退回分区根 */ })
      .then(function () {
        window.__diskLoad(start || _diskRoots.appRoot || _diskRoots.mountRoot || '/', false);
      });
  };

  window.__closeDiskBreakdown = function () {
    var b = document.getElementById('diskBreakdownBackdrop');
    if (b) b.classList.remove('show');
    document.body.style.overflow = '';
  };

  /* ---------------- 页面加载兜底与 htmx 事件联动 ---------------- */
  if (typeof document !== 'undefined') {
    if (!window.__DEFAULT_ARCH_DIR && document.querySelector('[data-arch-btn], #archiveModal')) {
      fetch('/archive/config', { headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && d.ok && d.config && d.config.defaultDir) {
            window.__DEFAULT_ARCH_DIR = d.config.defaultDir;
          }
        })
        .catch(function () { /* 合理忽略: 仅预取归档默认目录，失败时打开弹窗会重取 */ });
    }
    if (document.querySelector('[data-arch-btn], [data-arch-pill]')) {
      __archPollStart();
    }
    if (document.querySelector('[data-retrieve-btn], [data-ret-pill]')) {
      __retrievePollStart();
    }
    if (document.querySelector('.local-check') && window.__localUpdateSelection) {
      window.__localUpdateSelection();
    }
    if (firstBoot) {
      document.addEventListener('htmx:afterSwap', function (evt) {
        if (evt.detail && evt.detail.target && evt.detail.target.id === 'localFiles') {
          if (window.__localClearSelection) window.__localClearSelection();
        }
      });

      /* ---------------- 顶部切页/请求即时进度条 & 导航预热 ---------------- */
      var navBarTimer = null;
      function startNavProgress() {
        var bar = document.getElementById('topNavProgress');
        if (!bar) return;
        if (navBarTimer) { clearTimeout(navBarTimer); navBarTimer = null; }
        bar.classList.remove('done');
        bar.classList.add('active');
      }
      function finishNavProgress() {
        var bar = document.getElementById('topNavProgress');
        if (!bar) return;
        bar.classList.remove('active');
        bar.classList.add('done');
        navBarTimer = setTimeout(function () {
          bar.classList.remove('done');
        }, 320);
      }

      document.addEventListener('htmx:beforeRequest', function () {
        startNavProgress();
      });
      document.addEventListener('htmx:afterRequest', function () {
        finishNavProgress();
      });
      document.addEventListener('htmx:responseError', function () {
        finishNavProgress();
      });

      /* 侧栏导航预热：悬停必须停留 150ms 才发请求，且最多 2 个在飞。
         原实现 mouseover 即刻整页 GET —— 鼠标从侧栏扫过就能连发十几次渲染
         （云端归档一页就是 4 MB HTML、单 worker 串行处理），真正的点击被堵在
         这些预热请求后面，表现就是「切导航极其卡顿、等很久」。
         现在缓存已做陈旧返回（见后端 tasks_all），冷启动也就一次，预热只需兜底。 */
      var prefetchedUrls = {};
      var prefetchTimer = null;
      var prefetchInflight = 0;
      function prefetchNav(a) {
        if (!a) return;
        if (prefetchInflight >= 2) return;
        var href = a.getAttribute('href');
        if (!href || href.charAt(0) !== '/' || href === window.location.pathname) return;
        var now = Date.now();
        if (prefetchedUrls[href] && now - prefetchedUrls[href] < 10000) return;
        prefetchedUrls[href] = now;
        prefetchInflight++;
        try {
          fetch(href, { method: 'GET', credentials: 'same-origin', priority: 'low' })
            .catch(function () { /* 合理忽略: 链接预取失败，最多多等一次正常导航 */ })
            .then(function () { prefetchInflight--; });
        } catch (e) {
          prefetchInflight--;
        }
      }
      document.addEventListener('mouseover', function (e) {
        var a = e.target && e.target.closest ? e.target.closest('.sidebar .nav-item') : null;
        if (!a) return;
        clearTimeout(prefetchTimer);
        prefetchTimer = setTimeout(function () { prefetchNav(a); }, 150);
      }, { passive: true });
      document.addEventListener('mouseout', function () {
        clearTimeout(prefetchTimer);
      }, { passive: true });
      document.addEventListener('touchstart', function (e) {
        var a = e.target && e.target.closest ? e.target.closest('.sidebar .nav-item') : null;
        if (a) prefetchNav(a);
      }, { passive: true });
      document.addEventListener('click', function (e) {
        var a = e.target && e.target.closest ? e.target.closest('.sidebar .nav-item') : null;
        if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        var href = a.getAttribute('href');
        if (!href || href.charAt(0) !== '/') return;
        document.querySelectorAll('.sidebar .nav-item.active').forEach(function (el) {
          el.classList.remove('active');
        });
        a.classList.add('active');
        document.body.classList.remove('drawer-open');
        startNavProgress();
      });
      window.addEventListener('pageshow', function () {
        finishNavProgress();
      });
    }
  }
})();
