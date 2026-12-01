/* The live portal imports this file. The local interactive study loads it as a deferred script. */
(() => {
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let userPaused = false;
  let nextSpineId = 0;

  function svgElement(tag, attributes = {}) {
    const element = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, value] of Object.entries(attributes)) {
      element.setAttribute(name, value);
    }
    return element;
  }

  function drawWave(card) {
    const drawing = svgElement('svg', {
      class: 'qj-current', viewBox: '0 0 220 145', preserveAspectRatio: 'xMaxYMid slice',
      'aria-hidden': 'true', focusable: 'false'
    });
    const neutral = 'M99 -46 C120 -7 114 20 82 40 S35 72 43 102 C49 129 31 151 -18 181';
    const wide = 'M74 -46 C105 -10 142 0 104 34 S12 71 31 108 C44 141 8 160 -40 181';
    const narrow = 'M124 -46 C135 -4 86 40 60 46 S58 73 55 96 C54 117 54 142 4 181';
    const spineId = 'qj-wave-spine-' + nextSpineId++;
    const definitions = svgElement('defs');
    const spine = svgElement('path', {id: spineId, d: neutral});
    spine.append(svgElement('animate', {
      attributeName: 'd', values: [wide, narrow, wide].join(';'), dur: '7.6s', begin: '-1.9s',
      calcMode: 'spline', keyTimes: '0;0.5;1', keySplines: '.45 0 .55 1;.45 0 .55 1',
      repeatCount: 'indefinite'
    }));
    definitions.append(spine);

    // Solid contours and dotted lanes follow the same moving curve.
    const lines = svgElement('g', {class: 'qj-lines'});
    const specks = svgElement('g', {class: 'qj-specks'});
    for (let lane = 0; lane < 7; lane++) {
      lines.append(svgElement('use', {
        href: '#' + spineId, x: 4 + lane * 9, opacity: 0.17 + lane * 0.035
      }));
    }
    for (let lane = 0; lane < 11; lane++) {
      const strength = Math.sin(Math.PI * (lane + 1) / 12);
      specks.append(svgElement('use', {
        href: '#' + spineId, class: 'qj-drift', x: 65 + lane * 8.4,
        'stroke-width': (0.9 + 2.05 * strength).toFixed(2), opacity: (0.21 + 0.42 * strength).toFixed(2)
      }));
    }
    drawing.append(definitions, lines, specks);
    card.prepend(drawing);
  }

  function bindFeedback(card) {
    let restoreTimer;
    card.addEventListener('click', event => {
      if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const hold = getComputedStyle(card).getPropertyValue('--qj-feedback-hold').trim();
      const holdMs = parseFloat(hold) * (hold.endsWith('ms') ? 1 : 1000);
      window.clearTimeout(restoreTimer);
      card.setAttribute('data-feedback', '');
      restoreTimer = window.setTimeout(() => card.removeAttribute('data-feedback'), holdMs);
    });
  }

  function syncMotion(root = document) {
    const still = userPaused || reducedMotion.matches;
    for (const drawing of root.querySelectorAll('[data-qj-motion] > .qj-current')) {
      drawing.parentElement.toggleAttribute('data-paused', still);
      if (still) drawing.pauseAnimations();
      else drawing.unpauseAnimations();
      if (reducedMotion.matches) drawing.setCurrentTime(0);
    }
    for (const button of root.querySelectorAll('[data-qj-pause]')) {
      button.disabled = reducedMotion.matches;
      const label = button.querySelector('.qj-hover-label') || button;
      label.textContent = reducedMotion.matches ? '波纹已静止' : userPaused ? '继续波纹' : '暂停波纹';
    }
  }

  function mount(root = document) {
    for (const card of root.querySelectorAll('[data-qj-motion]')) {
      if (card.querySelector(':scope > .qj-current')) continue;
      drawWave(card);
      bindFeedback(card);
    }
    syncMotion(root);
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-qj-pause]');
    if (!button || button.disabled) return;
    userPaused = !userPaused;
    syncMotion();
  });
  reducedMotion.addEventListener('change', () => syncMotion());
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      for (const card of document.querySelectorAll('[data-qj-motion][data-feedback]')) card.removeAttribute('data-feedback');
    }
  });
  window.LingzhiQueryEntry = {mount};
  mount();
})();
