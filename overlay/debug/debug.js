/* Debug widget: connection state, live state and a log of every event received.
 * Useful in a browser to check the pipeline, or as a temporary OBS source. */
(function () {
  'use strict';

  const SBO = window.SBO;
  const { el } = SBO;

  function time(iso) {
    const d = iso ? new Date(iso) : new Date();
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  function uptime(since) {
    const secs = Math.max(0, Math.floor((Date.now() - new Date(since).getTime()) / 1000));
    const h = Math.floor(secs / 3600);
    const m = Math.floor((secs % 3600) / 60);
    const s = secs % 60;
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  SBO.register('debug', {
    defaults: { max: 200, raw: false },

    mount(root, options, source) {
      const status = el('div', { class: 'dbg-status' });
      const live = el('div', { class: 'dbg-live' });
      const count = el('span', { class: 'dbg-count', text: '0 events' });
      const log = el('ol', { class: 'dbg-log', reversed: true });
      const panel = el(
        'div',
        { class: 'dbg' },
        el('div', { class: 'dbg-head' }, el('strong', { text: 'Overlay debug' }), count),
        status,
        live,
        log,
      );
      root.append(panel);

      let received = 0;
      let liveState = null;

      function renderStatus(s) {
        status.textContent = `${source.name}: ${s.state}${s.detail ? ` – ${s.detail}` : ''}`;
        status.dataset.state = s.state;
      }

      function renderLive() {
        live.replaceChildren();
        if (!liveState) return;
        for (const [platform, info] of Object.entries(liveState.platforms || {})) {
          live.append(
            el('span', { class: `dbg-platform ${info.live ? 'is-live' : ''}`, 'data-platform': platform },
              `${platform}: ${info.live ? `live ${uptime(info.since)}` : 'offline'}`),
          );
        }
      }

      function add(event) {
        received += 1;
        count.textContent = `${received} event${received === 1 ? '' : 's'}`;
        const row = el(
          'li',
          { class: 'dbg-row', 'data-platform': event.platform },
          el('span', { class: 'dbg-time', text: time(event.ts) }),
          el('span', { class: 'dbg-kind', text: event.kind }),
          el('span', { class: 'dbg-text', text: SBO.describe(event) }),
        );
        if (options.raw) row.append(el('pre', { class: 'dbg-raw', text: JSON.stringify(event, null, 2) }));
        log.prepend(row);
        while (log.children.length > options.max) log.lastChild.remove();
      }

      renderStatus(source.status);
      const offs = [
        source.on('status', renderStatus),
        source.on('live', (data) => {
          liveState = data;
          renderLive();
        }),
        source.on('event', add),
      ];
      const timer = setInterval(renderLive, 1000);

      return {
        destroy() {
          offs.forEach((off) => off());
          clearInterval(timer);
          panel.remove();
        },
      };
    },
  });
})();
