/* Settings from the page address (?key=value).
 *
 * Every widget option can be set in the address. In the all-in-one page,
 * options for one widget use a prefix: ?chat.max=15 sets `max` for chat only.
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const params = new URLSearchParams(window.location.search);

  // Style options every widget accepts (see SBO.applyStyle).
  const STYLE_DEFAULTS = { font: '', size: '', color: '', align: '', shadow: '', bg: '' };

  function has(name) {
    return params.has(name);
  }

  function str(name, fallback) {
    return params.has(name) ? params.get(name) : fallback;
  }

  function num(name, fallback) {
    if (!params.has(name)) return fallback;
    const value = Number(params.get(name));
    return Number.isFinite(value) ? value : fallback;
  }

  function bool(name, fallback) {
    if (!params.has(name)) return fallback;
    const value = String(params.get(name)).toLowerCase();
    return !['0', 'false', 'no', 'off'].includes(value);
  }

  function list(name, fallback) {
    if (!params.has(name)) return fallback;
    return params
      .get(name)
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
  }

  /** Convert a raw address value to the type of its default. */
  function convert(raw, fallback) {
    if (typeof fallback === 'number') {
      const value = Number(raw);
      return Number.isFinite(value) ? value : fallback;
    }
    if (typeof fallback === 'boolean') return !['0', 'false', 'no', 'off'].includes(String(raw).toLowerCase());
    if (Array.isArray(fallback)) return String(raw).split(',').map((s) => s.trim()).filter(Boolean);
    return raw;
  }

  /**
   * Merge a widget's options: defaults < base (e.g. from a layout) < address.
   * With a prefix, only `prefix.name` parameters apply (all-in-one page);
   * without one, plain `name` parameters apply (standalone pages).
   */
  function options(defaults, base, prefix) {
    const all = Object.assign({}, STYLE_DEFAULTS, defaults);
    const result = Object.assign({}, all, base || {});
    for (const [name, fallback] of Object.entries(all)) {
      const key = prefix ? `${prefix}.${name}` : name;
      if (params.has(key)) result[name] = convert(params.get(key), fallback);
    }
    return result;
  }

  SBO.config = { params, has, str, num, bool, list, options };
})();
