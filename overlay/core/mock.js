/* Mock source (?mock=1): fake events with no connection at all.
 *
 * - Sends a random event every `mockEvery` seconds (default 4; 0 turns it off).
 * - Also plays events sent by the test panel's "Mock pages" buttons
 *   (BroadcastChannel "sbo-mock", same browser and same address only).
 * Events have the same shape as Stream Hub's HubEvent.
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const CHANNEL = 'sbo-mock';

  const NAMES = ['TrainSpotter', 'choo_choo_carl', 'NightOwl88', 'pixel_pal', 'GreatNorthern', 'loco_fan'];
  const COLORS = ['#ff6b6b', '#4dabf7', '#51cf66', '#fcc419', '#cc5de8', '#ff922b'];
  const LINES = ['that was clean', 'HONK HONK', 'gg', 'first time here, love the horns', 'lets gooo', 'lmao'];
  const EMOTE_URL = 'https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/1.0';

  const pick = (items) => items[Math.floor(Math.random() * items.length)];
  const rand = (min, max) => Math.floor(Math.random() * (max - min + 1)) + min;
  let counter = 0;

  function user(platform) {
    const name = pick(NAMES);
    const twitch = platform === 'twitch';
    const badges = Math.random() < 0.4 ? [pick(twitch ? ['subscriber', 'moderator', 'vip'] : ['member', 'moderator'])] : [];
    return {
      id: `mock-${name}`,
      login: name.toLowerCase(),
      display_name: name,
      platform,
      badges,
      badge_ids: twitch ? badges.map((b) => `${b}/${b === 'subscriber' ? '12' : '1'}`) : [],
      color: twitch ? pick(COLORS) : null,
      is_bot: false,
    };
  }

  // Recent mock chat, so mock removals have something to remove.
  const recentChat = [];

  function event(kind, payload, platform, who) {
    platform = platform || 'twitch';
    counter += 1;
    const ev = {
      id: `mock-${Date.now()}-${counter}`,
      session_id: null,
      ts: new Date().toISOString(),
      platform,
      kind,
      user: who === undefined ? user(platform) : who,
      payload: Object.assign({ fake: true }, payload),
    };
    if (kind === 'chat') {
      recentChat.push(ev);
      if (recentChat.length > 50) recentChat.shift();
    }
    return ev;
  }

  const lastChat = () => recentChat[recentChat.length - 1] || null;

  const KINDS = {
    chat: ['Chat message', () => event('chat', { text: pick(LINES) })],
    emote_chat: ['Chat with emotes', () => event('chat', {
      text: 'nice Kappa',
      fragments: [
        { type: 'text', text: 'nice ' },
        { type: 'emote', text: 'Kappa', id: '25', url: EMOTE_URL.replace('{id}', '25') },
      ],
    })],
    youtube_chat: ['YouTube chat', () => event('chat', { text: pick(LINES) }, 'youtube')],
    long_chat: ['Long chat message', () => event('chat', {
      text: 'HOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOOONK that horn was so loud my cat left the room and has not come back yet',
    })],
    highlighted_chat: ['Highlighted message', () => event('chat', { text: 'channel points well spent', highlighted: true })],
    chat_delete: ['Delete last chat message', () => {
      const last = lastChat();
      return event('chat_delete', { message_id: last ? last.id : 'none' }, last ? last.platform : 'twitch',
        last ? last.user : null);
    }],
    chat_timeout: ['Time out last chatter', () => {
      const last = lastChat();
      return last ? event('chat_clear', { user_id: last.user.id }, last.platform, last.user) : null;
    }],
    chat_clear: ['Clear Twitch chat', () => event('chat_clear', {}, 'twitch', null)],
    follow: ['Follow', () => event('follow', {})],
    subscribe: ['Subscribe', () => event('subscribe', { tier: '1000', gifted: false })],
    resub: ['Resub', () => event('resub', { tier: '1000', months: rand(2, 40), message: 'still here!' })],
    gift_subs: ['Gift subs', () => event('gift_subs', { count: pick([1, 5, 10, 50]), tier: '1000' })],
    cheer: ['Cheer', () => event('cheer', { bits: pick([100, 500, 1000]), message: 'Cheer100 honk' })],
    raid: ['Raid', () => event('raid', { viewers: rand(5, 200) })],
    redemption: ['Redemption', () => event('redemption', { reward: 'Pull the horn', cost: 500 })],
    member: ['YouTube member', () => event('member', { level: 'Member' }, 'youtube')],
    member_milestone: ['Member milestone', () => event('member_milestone', { months: rand(2, 24), message: 'love it' }, 'youtube')],
    gift_members: ['Gifted memberships', () => event('gift_members', { count: pick([1, 5, 10]) }, 'youtube')],
    superchat: ['Super Chat', () => {
      const amount = pick([2, 5, 20, 100]);
      return event('superchat', { amount, currency: 'USD', display: `$${amount}.00`, message: 'HONK', tier: 2 }, 'youtube');
    }],
    supersticker: ['Super Sticker', () => event('supersticker', { amount: 5, currency: 'USD', display: '$5.00', sticker: 'train' }, 'youtube')],
  };

  function make(kind) {
    const entry = KINDS[kind];
    return entry ? entry[1]() : null;
  }

  class MockSource extends SBO.Emitter {
    constructor() {
      super();
      this.name = 'Mock';
      this.status = { state: 'connecting', detail: '' };
      this.hello = null;
      this.live = null;
      this.badges = { twitch: {} }; // no images in mock mode: badges show as small labels
      this._started = false;
    }

    start() {
      if (this._started) return;
      this._started = true;
      const since = new Date(Date.now() - 42 * 60 * 1000).toISOString();
      this.live = {
        platforms: {
          twitch: { live: true, since },
          youtube: { live: true, since },
          'youtube-vertical': { live: false, since: null },
        },
        session_started_at: since,
      };
      this.hello = { version: 'mock', protocol: 1, live: this.live };
      this.status = { state: 'connected', detail: 'mock events' };
      this.emit('status', this.status);
      this.emit('hello', this.hello);
      this.emit('live', this.live);

      // Random events: mostly chat, never removals (those come from the test panel).
      const auto = Object.keys(KINDS).filter((k) => !k.startsWith('chat_'));
      const chatty = ['chat', 'chat', 'chat', 'emote_chat', 'youtube_chat', 'youtube_chat'];
      const every = SBO.config.num('mockEvery', 4);
      if (every > 0) {
        setInterval(() => this.play(make(Math.random() < 0.7 ? pick(chatty) : pick(auto))), every * 1000);
      }

      if ('BroadcastChannel' in window) {
        const channel = new BroadcastChannel(CHANNEL);
        channel.onmessage = (msg) => {
          if (msg.data && msg.data.kind) this.play(make(msg.data.kind));
        };
      }
    }

    play(ev) {
      if (!ev) return;
      this.emit('event', ev);
      this.emit(`event:${ev.kind}`, ev);
    }
  }

  SBO.mock = { KINDS, make, CHANNEL };
  SBO.MockSource = MockSource;
})();
