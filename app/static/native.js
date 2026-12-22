// Leonida Studio: makes every page behave like part of a desktop app, not a web page.
(function () {
  const embedded = window.top !== window;
  const root = document.documentElement;
  if (embedded) root.classList.add('embed');
  root.classList.add('app');

  // pages shown inside the app shell lose their own header (the shell has the tabs)
  const css = document.createElement('style');
  css.textContent = `
    html.embed.has-header body{grid-template-rows:0 minmax(0,1fr)!important}
    html.embed.has-header body>header{visibility:hidden!important;height:0!important;min-height:0!important;padding:0!important;border:0!important;overflow:hidden!important}
    html.app{-webkit-user-select:none;user-select:none}
    html.app input,html.app textarea,html.app [contenteditable],html.app .selectable{-webkit-user-select:text;user-select:text}
    html.app img,html.app a{-webkit-user-drag:none}
    html.app a{cursor:pointer}
    html.app :focus-visible{outline:2px solid #ff3d8b;outline-offset:2px}
  `;
  document.head.appendChild(css);
  const mark = () => { if (document.querySelector('body>header')) root.classList.add('has-header'); };
  if (document.body) mark();
  document.addEventListener('DOMContentLoaded', mark);

  // no browser context menu, except where you type
  document.addEventListener('contextmenu', e => {
    if (!e.target.closest('input,textarea,[contenteditable]')) e.preventDefault();
  });
  // no page zoom (Ctrl + wheel, Ctrl +/-/0) and no browser shortcuts that make no sense in an app
  window.addEventListener('wheel', e => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });
  window.addEventListener('keydown', e => {
    const k = e.key.toLowerCase();
    if (e.ctrlKey && ['+', '-', '=', '0', 'p', 's', 'u', 'g', 'j', 'h', 'n', 't'].includes(k) && !e.defaultPrevented) {
      if (k === 's' && window.leonidaSaveShortcut) { e.preventDefault(); window.leonidaSaveShortcut(); return; }
      e.preventDefault();
    }
    if (k === 'f3' || k === 'f7' || (k === 'f' && e.ctrlKey && !window.leonidaFind)) e.preventDefault();
  }, true);
  document.addEventListener('dragstart', e => { if (e.target.closest && e.target.closest('a,img:not([draggable=true])')) e.preventDefault(); });

  // links between the app's pages switch the shell's tab instead of loading a page
  const ROUTES = [['/editor', 'editor'], ['/wardrobe', 'wardrobe'], ['/3d', 'studio'], ['/settings', 'settings']];
  window.leonidaGo = function (href) {
    const u = new URL(href, location.href);
    const r = ROUTES.find(([p]) => u.pathname === p);
    if (embedded && r && window.top.leonidaOpen) { window.top.leonidaOpen(r[1], u.pathname + u.search); return true; }
    location.href = u.pathname + u.search;
    return true;
  };
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a || a.target === '_blank' || e.defaultPrevented) return;
    const href = a.getAttribute('href');
    if (!href || href.startsWith('#') || href.startsWith('javascript:')) return;
    const u = new URL(href, location.href);
    if (u.origin !== location.origin) { e.preventDefault(); fetch('/api/open_url', { method: 'POST', body: JSON.stringify({ url: u.href }) }); return; }
    if (ROUTES.some(([p]) => u.pathname === p) && embedded) { e.preventDefault(); window.leonidaGo(href); }
  });
})();
