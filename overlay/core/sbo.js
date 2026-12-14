/* Stream overlay core: the global SBO object, widget registry, events and helpers.
 *
 * Plain script (no modules), so the same files work when served by Stream Hub
 * and when opened as file:/// for the Streamer.bot fallback.
 *
 * A widget registers itself:
 *   SBO.register('chat', {
 *     defaults: { max: 20, fade: 0 },          // option names and types
 *     mount(el, options, source) { ...; return { destroy() {} }; },
 *   });
 */
(function () {
  'use strict';

  const SBO = (window.SBO = window.SBO || {});
  SBO.widgets = SBO.widgets || {};
  SBO.layouts = SBO.layouts || {};

  SBO.register = function (name, def) {
    SBO.widgets[name] = def;
  };

  /** Tiny event emitter. on() returns a function that removes the listener. */
  SBO.Emitter = class {
    constructor() {
      this._listeners = {};
    }
    on(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
      return () => {
        this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
      };
    }
    emit(type, data) {
      for (const fn of (this._listeners[type] || []).slice()) {
        try {
          fn(data);
        } catch (err) {
          console.error(`[overlay] listener for "${type}" failed`, err);
        }
      }
    }
  };

  /** Build an element. Text is always set with textContent, never as HTML. */
  SBO.el = function (tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value == null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'style' && typeof value === 'object') Object.assign(node.style, value);
      else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : String(value));
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  };

  /** Short human summary of a HubEvent, for logs and tickers. */
  SBO.describe = function (event) {
    const p = event.payload || {};
    const who = (event.user && event.user.display_name) || 'someone';
    switch (event.kind) {
      case 'chat': return `${who}: ${p.text || ''}`;
      case 'chat_notice': return `${who} ${p.text || p.notice || ''}`.trim();
      case 'follow': return `${who} followed`;
      case 'subscribe': return `${who} subscribed${p.tier ? ` (tier ${String(p.tier).charAt(0)})` : ''}`;
      case 'resub': return `${who} resubscribed for ${p.months || '?'} months`;
      case 'gift_subs': return `${who} gifted ${p.count || '?'} subs`;
      case 'cheer': return `${who} cheered ${p.bits || '?'} bits`;
      case 'raid': return `${who} raided with ${p.viewers || '?'} viewers`;
      case 'redemption': return `${who} redeemed ${p.reward || 'a reward'}`;
      case 'member': return `${who} became a member${p.level ? ` (${p.level})` : ''}`;
      case 'member_milestone': return `${who} has been a member for ${p.months || '?'} months`;
      case 'gift_members': return `${who} gifted ${p.count || '?'} memberships`;
      case 'superchat': return `${who} sent a ${p.display ? `${p.display} ` : ''}Super Chat`;
      case 'supersticker': return `${who} sent a ${p.display ? `${p.display} ` : ''}Super Sticker`;
      default: return `${who}: ${event.kind}`;
    }
  };

  /** Mount one widget filling the page (the standalone pages use this). */
  SBO.mountPage = function (name, root) {
    root = root || document.getElementById('root') || document.body;
    const def = SBO.widgets[name];
    if (!def) {
      console.error(`[overlay] widget "${name}" isn't loaded`);
      return null;
    }
    const options = SBO.config.options(def.defaults || {});
    SBO.applyStyle(root, options);
    const source = SBO.source();
    const instance = def.mount(root, options, source) || {};
    if (SBO.config.bool('debug', false)) SBO.debugBadge(source);
    source.start();
    return instance;
  };

  /** Common style options every widget accepts: font, size, color, align, shadow, bg. */
  SBO.applyStyle = function (el, options) {
    const map = {
      font: '--sbo-font',
      size: '--sbo-size',
      color: '--sbo-color',
      align: '--sbo-align',
      shadow: '--sbo-shadow',
      bg: '--sbo-bg',
    };
    for (const [opt, cssVar] of Object.entries(map)) {
      let value = options[opt];
      if (value == null || value === '') continue;
      if (opt === 'size' && /^\d+(\.\d+)?$/.test(String(value))) value = `${value}px`;
      if ((opt === 'color' || opt === 'bg') && /^[0-9a-f]{3,8}$/i.test(String(value))) value = `#${value}`;
      el.style.setProperty(cssVar, String(value));
    }
  };

  /** Small connection-state badge in a corner, shown with ?debug=1. */
  SBO.debugBadge = function (source) {
    const badge = SBO.el('div', { class: 'sbo-debug-badge' });
    document.body.append(badge);
    const render = (status) => {
      badge.textContent = `${source.name}: ${status.state}${status.detail ? ` – ${status.detail}` : ''}`;
      badge.dataset.state = status.state;
    };
    render(source.status);
    source.on('status', render);
  };
})();
