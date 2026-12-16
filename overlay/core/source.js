/* Picks where events come from. One shared source per page, so the all-in-one
 * page uses a single connection for all its widgets.
 *
 *   (default)            Stream Hub's /ws/overlay
 *   ?mock=1              fake events, no connection
 *   ?source=streamerbot  Streamer.bot fallback (Phase 6, not built yet)
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  let shared = null;

  class UnavailableSource extends SBO.Emitter {
    constructor(name, detail) {
      super();
      this.name = name;
      this.status = { state: 'error', detail };
      this.hello = null;
      this.live = null;
      this.badges = { twitch: {} };
    }
    start() {
      this.emit('status', this.status);
    }
  }

  SBO.source = function () {
    if (shared) return shared;
    if (SBO.config.bool('mock', false)) {
      shared = new SBO.MockSource();
    } else if (SBO.config.str('source', 'hub') === 'streamerbot') {
      shared = new UnavailableSource('Streamer.bot', 'the Streamer.bot fallback isn’t built yet');
    } else {
      shared = new SBO.HubSource();
    }
    return shared;
  };
})();
