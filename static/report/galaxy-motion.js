import {bindAtlasDrag} from './atlas-drag.js?v=0.1.57';
import {pinAt} from './galaxy-map.js?v=4';

export const clusterKey = index => 'er:' + index;

// One clock moves the stars, their spokes and both ends of every relation.
// Only a drag changes the layout. Idle motion never rebuilds the graph.
export function mountGalaxyMotion(atlas, stars, signal, reducedMotion, redraw) {
  let graph, frame, lastTime, elapsed = 0, grabbing = false, visible = true, paused = false;
  const options = {signal};
  function stop() {
    cancelAnimationFrame(frame);
    frame = lastTime = null;
  }
  function layers(map) {
    return {map, spokes: atlas.querySelectorAll('.kg-spokes'),
      links: atlas.querySelectorAll('.kg-link-registered, .kg-link-candidate')};
  }
  function paint({map, spokes, links}) {
    const strength = Math.min(1, elapsed / .85);
    map.groups.forEach((group, i) => {
      const index = group.table.index;
      const t = elapsed * (.55 + .055 * (index % 5)) + index * 2.4;
      const x = Math.sin(t) * 5 * strength, y = Math.cos(t * 1.25) * 6 * strength;
      group.drift = {x, y};
      stars.moveCluster(clusterKey(index), x, y);
      spokes[i].setAttribute('transform', `translate(${x} ${y})`);
    });
    map.curves.forEach((path, i) => links[i].setAttribute('d', path()));
  }
  function tick(now) {
    frame = null;
    if (!graph || signal.aborted) return;
    if (lastTime == null || now - lastTime >= 30) {
      elapsed += lastTime == null ? 0 : Math.min(65, now - lastTime) / 1000;
      lastTime = now;
      paint(graph);
    }
    frame = requestAnimationFrame(tick);
  }
  function sync() {
    if (signal.aborted || !graph || graph.highlighting || grabbing || paused || reducedMotion.matches ||
        document.hidden || !visible || atlas.querySelector('.kg-star:is(:hover,:focus-visible)')) {
      stop();
    } else if (frame == null) frame = requestAnimationFrame(tick);
  }
  for (const event of ['pointerover', 'pointerout', 'focusin', 'focusout']) {
    atlas.addEventListener(event, () => queueMicrotask(sync), options);
  }
  const observer = typeof IntersectionObserver === 'function' && new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    sync();
  });
  if (observer) observer.observe(atlas);
  document.addEventListener('visibilitychange', sync, options);
  reducedMotion.addEventListener('change', sync, options);
  signal.addEventListener('abort', () => { stop(); if (observer) observer.disconnect(); }, {once: true});

  const cancel = bindAtlasDrag(atlas, '[data-er-field], [data-table-index]', signal, button => {
    if (!graph) return;
    const {map, pins, preview} = graph;
    const {tableIndex, erTable, erField} = button.dataset;
    const group = map.groups.find(g => g.table.index === Number(tableIndex ?? erTable));
    if (!group) return;
    const field = group.fields[Number(erField)];
    const id = group.table.id, before = pins.get(id);
    const {x, y} = field || group;
    let pending;
    return {
      start() {
        grabbing = true;
        stop();
      },
      move(dx, dy) {
        pins.set(id, pinAt(group, field, x + dx, y + dy, map, before));
        if (!pending) pending = requestAnimationFrame(() => {
          pending = null;
          const next = preview();
          if (elapsed) paint(layers(next));
        });
      },
      finish(moved, commit, repaint) {
        if (!moved) return;
        cancelAnimationFrame(pending);
        grabbing = false;
        if (!commit) {
          if (before) pins.set(id, before);
          else pins.delete(id);
        }
        if (repaint) redraw();
      }
    };
  });
  return {
    clear() {
      cancel(false);
      stop();
      graph = null;
    },
    prepare(map, pins, highlighting, preview) {
      graph = {...layers(map), pins, highlighting, preview};
      if (highlighting || reducedMotion.matches) elapsed = 0;
      if (elapsed) paint(graph);
      sync();
    },
    setPaused(value) { paused = value; sync(); }
  };
}
