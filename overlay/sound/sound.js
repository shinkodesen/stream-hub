/* Sound widget: plays the sounds deck buttons send (Stream Hub's `sound` message).
 *
 * Add it to OBS as its own Browser Source (http://localhost:3000/overlay/sound/)
 * with "Control audio via OBS" ticked, so the sounds show in the OBS mixer and
 * you can set their level per scene. It shows nothing on screen.
 *
 * Options: ?volume=0.8 scales every sound; ?overlap=0 stops the playing sound
 * before the next one starts (default: sounds can overlap, up to 4 at once).
 */
(function () {
  'use strict';

  const SBO = window.SBO;
  const MAX_PLAYING = 4;

  SBO.register('sound', {
    defaults: { volume: 1, overlap: true },

    mount(root, options, source) {
      const playing = new Set();
      const seen = new Set();

      const stop = (audio) => {
        audio.pause();
        playing.delete(audio);
      };

      const off = source.on('sound', (data) => {
        if (!data || !data.url || seen.has(data.id)) return;
        seen.add(data.id);
        if (seen.size > 200) seen.delete(seen.values().next().value);
        if (!options.overlap) playing.forEach(stop);
        while (playing.size >= MAX_PLAYING) stop(playing.values().next().value);

        const audio = new Audio(data.url);
        const volume = Number(data.volume ?? 1) * Number(options.volume ?? 1);
        audio.volume = Math.min(1, Math.max(0, volume));
        playing.add(audio);
        audio.addEventListener('ended', () => playing.delete(audio));
        audio.addEventListener('error', () => {
          playing.delete(audio);
          console.warn('[sound] couldn’t play', data.file);
        });
        audio.play().catch((err) => {
          playing.delete(audio);
          console.warn('[sound] blocked or failed:', data.file, err);
        });
      });

      return {
        destroy() {
          off();
          playing.forEach(stop);
        },
      };
    },
  });
})();
