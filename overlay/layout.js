/* All-in-one page: places widgets from a layout and mounts them on one shared connection.
 *
 *   ?layout=name            use layouts/<name>.js (default: "default")
 *   ?hide=ticker,goals      leave these widgets out
 *   ?only=chat,alerts       show only these widgets
 *   ?chat.max=15            options for one widget (prefix = widget name, or the item's `id`)
 *   ?debug=1                outline every box, label widgets that aren't built yet,
 *                           and show the connection badge
 *
 * A layout item: { widget, id?, x, y, w, h, z?, options? }
 * x, y, w, h are percentages of the canvas, so a layout fits any resolution.
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const { config, el } = SBO;

  // Alerts above everything, then the shoutout card, then the rest.
  const LAYER = { alerts: 100, shoutout: 90 };

  function loadLayout(name) {
    return new Promise((resolve, reject) => {
      if (SBO.layouts[name]) return resolve(SBO.layouts[name]);
      if (!/^[a-z0-9_-]+$/i.test(name)) return reject(new Error(`bad layout name "${name}"`));
      const script = document.createElement('script');
      script.src = `layouts/${name}.js`;
      script.onload = () =>
        SBO.layouts[name] ? resolve(SBO.layouts[name]) : reject(new Error(`layouts/${name}.js didn't define it`));
      script.onerror = () => reject(new Error(`no layout file layouts/${name}.js`));
      document.head.append(script);
    });
  }

  function render(layout, root) {
    const debug = config.bool('debug', false);
    const hide = config.list('hide', []);
    const only = config.list('only', []);
    const source = SBO.source();
    const mounted = [];

    for (const item of layout.items || []) {
      const key = item.id || item.widget;
      if (hide.includes(item.widget) || hide.includes(key)) continue;
      if (only.length && !only.includes(item.widget) && !only.includes(key)) continue;

      const box = el('div', {
        class: 'sbo-box',
        'data-widget': item.widget,
        style: {
          position: 'absolute',
          left: `${item.x}%`,
          top: `${item.y}%`,
          width: `${item.w}%`,
          height: `${item.h}%`,
          zIndex: String(item.z != null ? item.z : LAYER[item.widget] || 10),
        },
      });
      root.append(box);

      if (debug) box.classList.add('sbo-outline');
      const def = SBO.widgets[item.widget];
      if (!def) {
        if (debug) box.append(el('div', { class: 'sbo-missing', text: `${key} (not built yet)` }));
        continue;
      }
      const options = config.options(def.defaults || {}, item.options, key);
      SBO.applyStyle(box, options);
      try {
        mounted.push(def.mount(box, options, source) || {});
      } catch (err) {
        // One broken widget must not take the others down.
        console.error(`[overlay] ${key} failed to mount`, err);
      }
    }

    if (debug) SBO.debugBadge(source);
    source.start();
    return mounted;
  }

  SBO.renderLayout = function (root) {
    const name = config.str('layout', 'default');
    loadLayout(name)
      .then((layout) => render(layout, root))
      .catch((err) => {
        console.error('[overlay]', err);
        if (config.bool('debug', false)) root.append(el('div', { class: 'sbo-missing', text: String(err.message) }));
      });
  };
})();
