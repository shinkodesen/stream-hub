/* Chat widget: Twitch and YouTube chat in one feed.
 *
 * Options (address, or a layout's `options`; prefix with `chat.` on the all-in-one page):
 *   max=20            messages kept on screen
 *   fade=0            seconds before a message fades out (0: never)
 *   hideCommands=1    hide messages starting with "!"
 *   bots=show         show | dim | hide messages from the hub's bot accounts
 *   ignore=a,b        more names to hide (login or display name)
 *   platforms=        only these platforms (twitch, youtube, youtube-vertical); empty: all
 *   layout=inline     inline (name: message) | stacked (name above message)
 *   rows=boxed        boxed (dark panel per message) | plain (text with shadow only)
 *   badges=1, icons=1 badges and platform icons
 *   notices=1         Twitch chat notices (watch streaks, announcements)
 *   superchats=1      Super Chats and Super Stickers as highlighted cards
 *
 * Everything is built with textContent, never innerHTML, so chat can't inject markup.
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const { el } = SBO;

  // Small platform marks drawn here (no external images).
  const ICONS = {
    twitch:
      '<svg viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M2 1 1 4v10h4v2h2l2-2h3l3-3V1H2zm12 9-2 2H9l-2 2v-2H4V2h10v8zm-3-6h-1.5v4H11V4zM8 4H6.5v4H8V4z"/></svg>',
    youtube:
      '<svg viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M15.3 4.2a2 2 0 0 0-1.4-1.4C12.7 2.5 8 2.5 8 2.5s-4.7 0-5.9.3A2 2 0 0 0 .7 4.2 21 21 0 0 0 .4 8a21 21 0 0 0 .3 3.8 2 2 0 0 0 1.4 1.4c1.2.3 5.9.3 5.9.3s4.7 0 5.9-.3a2 2 0 0 0 1.4-1.4c.2-1.2.3-2.5.3-3.8s-.1-2.6-.3-3.8zM6.5 10.4V5.6L10.6 8l-4.1 2.4z"/></svg>',
  };
  ICONS['youtube-vertical'] = ICONS.youtube;

  // Badges without an image (YouTube, or Twitch before images load): a small label.
  const BADGE_LABELS = {
    broadcaster: ['★', 'Broadcaster'],
    owner: ['★', 'Owner'],
    moderator: ['M', 'Moderator'],
    vip: ['V', 'VIP'],
    subscriber: ['S', 'Subscriber'],
    member: ['M', 'Member'],
    verified: ['✓', 'Verified'],
  };
  const LABELLED = new Set(['broadcaster', 'owner', 'moderator', 'vip', 'subscriber', 'member', 'verified']);

  // Names without a color (YouTube) get a stable one from this palette.
  const PALETTE = ['#ff7b72', '#79c0ff', '#7ee787', '#ffa657', '#d2a8ff', '#f2cc60', '#56d4dd', '#ff9bce'];

  function nameColor(user) {
    if (user.color) return user.color;
    let hash = 0;
    for (const ch of user.id || user.display_name || '') hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
    return PALETTE[hash % PALETTE.length];
  }

  function icon(platform) {
    const span = el('span', { class: 'chat-icon', 'data-platform': platform, title: platform });
    // The SVG strings are constants above, never chat content.
    span.innerHTML = ICONS[platform] || '';
    return span;
  }

  SBO.register('chat', {
    defaults: {
      max: 20,
      fade: 0,
      hideCommands: true,
      bots: 'show',
      ignore: [],
      platforms: [],
      layout: 'inline',
      rows: 'boxed',
      badges: true,
      icons: true,
      notices: true,
      superchats: true,
    },

    mount(root, options, source) {
      const list = el('div', {
        class: `chat chat-${options.layout === 'stacked' ? 'stacked' : 'inline'} chat-rows-${
          options.rows === 'plain' ? 'plain' : 'boxed'}`,
      });
      root.append(list);

      const ignored = new Set(options.ignore.map((n) => n.toLowerCase().replace(/^@/, '')));
      const platforms = new Set(options.platforms);
      const rows = new Map(); // hub event id -> element
      const timers = new Set();

      function wanted(ev) {
        if (platforms.size && !platforms.has(ev.platform)) return false;
        const u = ev.user;
        if (u) {
          if (ignored.has((u.login || '').toLowerCase()) || ignored.has((u.display_name || '').toLowerCase().replace(/^@/, ''))) {
            return false;
          }
          if (u.is_bot && options.bots === 'hide') return false;
        }
        if (ev.kind === 'chat' && options.hideCommands && /^\s*!/.test(ev.payload.text || '')) return false;
        return true;
      }

      function badgeNodes(user, platform) {
        if (!options.badges) return [];
        const images = (platform === 'twitch' && source.badges && source.badges.twitch) || {};
        const ids = user.badge_ids && user.badge_ids.length ? user.badge_ids : user.badges || [];
        const out = [];
        ids.forEach((id, i) => {
          const set = (user.badges && user.badges[i]) || String(id).split('/')[0];
          const image = images[id];
          if (image) {
            out.push(el('img', { class: 'chat-badge', src: image.url, srcset: `${image.url} 1x, ${image.url2x} 2x`,
              alt: image.title, title: image.title }));
          } else if (LABELLED.has(set)) {
            const [mark, title] = BADGE_LABELS[set];
            out.push(el('span', { class: `chat-badge chat-badge-label badge-${set}`, title, text: mark }));
          }
        });
        return out;
      }

      function messageNodes(payload) {
        const fragments = payload.fragments && payload.fragments.length ? payload.fragments
          : [{ type: 'text', text: payload.text || '' }];
        return fragments.map((f) => {
          if (f.type === 'emote' && f.url) return el('img', { class: 'chat-emote', src: f.url, alt: f.text, title: f.text });
          if (f.type === 'mention') return el('span', { class: 'chat-mention', text: f.text });
          if (f.type === 'cheermote') return el('span', { class: 'chat-cheer', text: f.text });
          return document.createTextNode(f.text || '');
        });
      }

      function head(ev) {
        const u = ev.user || { display_name: 'Someone', id: '' };
        return el('span', { class: 'chat-head' },
          options.icons ? icon(ev.platform) : null,
          badgeNodes(u, ev.platform),
          el('span', { class: 'chat-name', style: { color: nameColor(u) }, text: u.display_name }));
      }

      function chatRow(ev) {
        const p = ev.payload || {};
        const classes = ['chat-msg'];
        if (ev.user && ev.user.is_bot && options.bots === 'dim') classes.push('is-bot');
        if (p.highlighted) classes.push('is-highlighted');
        if (p.bits) classes.push('has-bits');
        return el('div', { class: classes.join(' ') },
          p.reply_to ? el('div', { class: 'chat-reply', text: `↪ ${p.reply_to.user || ''}: ${p.reply_to.text || ''}` }) : null,
          head(ev),
          el('span', { class: 'chat-sep', text: ': ' }),
          el('span', { class: 'chat-text' }, messageNodes(p)));
      }

      function superRow(ev) {
        const p = ev.payload || {};
        const what = ev.kind === 'superchat' ? 'Super Chat' : 'Super Sticker';
        return el('div', { class: `chat-msg chat-card kind-${ev.kind}`, 'data-tier': p.tier || '' },
          el('div', { class: 'chat-card-head' }, head(ev),
            el('span', { class: 'chat-amount', text: `${p.display || ''} ${what}`.trim() })),
          p.message ? el('div', { class: 'chat-text', text: p.message }) : null,
          p.sticker ? el('div', { class: 'chat-text chat-sticker', text: p.sticker }) : null);
      }

      function noticeRow(ev) {
        const p = ev.payload || {};
        return el('div', { class: 'chat-msg chat-notice' },
          head(ev),
          el('span', { class: 'chat-text' }, ` ${p.summary || ''}`),
          p.message ? el('div', { class: 'chat-text chat-notice-message' }, messageNodes({
            text: p.message, fragments: p.fragments })) : null);
      }

      function add(ev) {
        let row;
        if (ev.kind === 'chat') row = chatRow(ev);
        else if ((ev.kind === 'superchat' || ev.kind === 'supersticker') && options.superchats) row = superRow(ev);
        else if (ev.kind === 'chat_notice' && options.notices) row = noticeRow(ev);
        if (!row || !wanted(ev)) return;

        row.dataset.platform = ev.platform;
        row.dataset.user = (ev.user && ev.user.id) || '';
        rows.set(ev.id, row);
        list.append(row);

        while (rows.size > options.max) {
          const [oldest] = rows.keys();
          drop(oldest, false);
        }
        if (options.fade > 0) {
          const timer = setTimeout(() => {
            timers.delete(timer);
            drop(ev.id, true);
          }, options.fade * 1000);
          timers.add(timer);
        }
      }

      function drop(id, animate) {
        const row = rows.get(id);
        if (!row) return;
        rows.delete(id);
        if (!animate) {
          row.remove();
          return;
        }
        row.classList.add('is-leaving');
        setTimeout(() => row.remove(), 400);
      }

      function remove(ev) {
        const p = ev.payload || {};
        if (ev.kind === 'chat_delete') {
          drop(p.message_id, true);
          return;
        }
        // chat_clear: one user's messages (timeout or ban), or the whole chat, on that platform.
        for (const [id, row] of [...rows]) {
          if (row.dataset.platform !== ev.platform) continue;
          if (p.user_id && row.dataset.user !== String(p.user_id)) continue;
          drop(id, true);
        }
      }

      const offs = [
        source.on('event', (ev) => {
          if (ev.kind === 'chat_delete' || ev.kind === 'chat_clear') remove(ev);
          else add(ev);
        }),
      ];

      return {
        destroy() {
          offs.forEach((off) => off());
          timers.forEach(clearTimeout);
          list.remove();
        },
      };
    },
  });
})();
