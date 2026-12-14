/* Default all-in-one layout (1920×1080, positions in % of the canvas).
 * Copy this file to make your own (for example layouts/chatting.js with
 * SBO.layouts.chatting = {...}) and choose it with ?layout=chatting.
 * Widgets that aren't built yet are skipped. */
SBO.layouts.default = {
  name: 'Default',
  items: [
    { widget: 'goals', x: 1.5, y: 2, w: 30, h: 6 },
    { widget: 'timer', id: 'uptime', x: 84, y: 2, w: 14.5, h: 5, options: { mode: 'uptime', align: 'right' } },
    { widget: 'chat', x: 74, y: 15, w: 24.5, h: 60 },
    { widget: 'shoutout', x: 1.5, y: 64, w: 32, h: 22 },
    { widget: 'ticker', x: 0, y: 95, w: 100, h: 5 },
    { widget: 'alerts', x: 0, y: 0, w: 100, h: 100 },
  ],
};
