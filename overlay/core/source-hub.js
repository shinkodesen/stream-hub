/* Stream Hub source: connects to /ws/overlay.
 *
 * Emits:
 *   'status'  {state: 'connecting'|'connected'|'disconnected'|'error', detail}
 *   'hello'   the snapshot sent on every (re)connect. It never contains events,
 *             so nothing replays as an alert after a refresh or reconnect.
 *   'event'   a HubEvent (also 'event:<kind>'), each id at most once
 *   'live'    per-platform live state with start times
 *   'badges'  badge images: { twitch: { "subscriber/12": {url, url2x, title} } }
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const SEEN_LIMIT = 2000;

  function hubUrl() {
    const override = SBO.config.str('hub', '');
    if (override) return `ws://${override}/ws/overlay`;
    const { protocol, host } = window.location;
    if (protocol === 'http:' || protocol === 'https:') {
      return `${protocol === 'https:' ? 'wss' : 'ws'}://${host}/ws/overlay`;
    }
    return null; // file:/// pages can't use the hub (it refuses origin "null")
  }

  class HubSource extends SBO.Emitter {
    constructor() {
      super();
      this.name = 'Stream Hub';
      this.url = hubUrl();
      this.status = { state: 'connecting', detail: '' };
      this.hello = null;
      this.live = null;
      this.badges = { twitch: {} };
      this._seen = new Set();
      this._retry = 1000;
      this._socket = null;
      this._started = false;
    }

    start() {
      if (this._started) return;
      this._started = true;
      if (!this.url) {
        this._setStatus(
          'error',
          'Open this page from Stream Hub (http://localhost:3000/overlay/…), or add ?source=streamerbot',
        );
        return;
      }
      this._connect();
    }

    _setStatus(state, detail) {
      this.status = { state, detail: detail || '' };
      this.emit('status', this.status);
    }

    _connect() {
      this._setStatus('connecting', this.url);
      let socket;
      try {
        socket = new WebSocket(this.url);
      } catch (err) {
        this._setStatus('error', String(err));
        this._scheduleReconnect();
        return;
      }
      this._socket = socket;
      socket.onopen = () => {
        this._retry = 1000;
        this._setStatus('connected', this.url);
      };
      socket.onmessage = (msg) => {
        let message;
        try {
          message = JSON.parse(msg.data);
        } catch {
          return;
        }
        this._handle(message);
      };
      socket.onclose = (ev) => {
        this._socket = null;
        // 4401: the hub refused this page (wrong address or missing LAN token).
        const detail = ev.code === 4401 ? 'refused by Stream Hub (LAN token or address)' : `closed (${ev.code})`;
        this._setStatus('disconnected', detail);
        this._scheduleReconnect();
      };
    }

    _scheduleReconnect() {
      const delay = this._retry;
      this._retry = Math.min(this._retry * 2, 30000);
      setTimeout(() => this._connect(), delay);
    }

    _handle(message) {
      const { type, data } = message;
      if (type === 'hello') {
        this.hello = data;
        this.live = data.live;
        if (data.badges) this.badges = data.badges;
        this.emit('hello', data);
        this.emit('live', data.live);
        this.emit('badges', this.badges);
      } else if (type === 'event') {
        if (!data || this._seen.has(data.id)) return;
        this._seen.add(data.id);
        if (this._seen.size > SEEN_LIMIT) this._seen.delete(this._seen.values().next().value);
        this.emit('event', data);
        this.emit(`event:${data.kind}`, data);
      } else if (type === 'live') {
        this.live = data;
        this.emit('live', data);
      } else if (type === 'badges') {
        this.badges = Object.assign({}, this.badges, data);
        this.emit('badges', this.badges);
      } else {
        this.emit(type, data);
      }
    }
  }

  SBO.HubSource = HubSource;
})();
