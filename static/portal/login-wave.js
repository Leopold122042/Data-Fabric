/* Project rows of particles onto a moving surface, from the horizon to the foreground. */
export function mountLoginWave(canvas, toggle) {
  const ctx = canvas?.getContext('2d');
  if (!ctx) return;

  const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const brand = getComputedStyle(canvas).getPropertyValue('--qj-brand').trim() || '#5145b8';
  const rows = [];
  let width = 0, height = 0, amplitude = 0;
  let time = 0, lastPaint = null, frame = 0;
  let paused = false, needsSize = true;

  function measure() {
    const bounds = canvas.getBoundingClientRect();
    width = Math.round(bounds.width);
    height = Math.round(bounds.height);
    const ratio = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(5_000_000 / Math.max(1, width * height)));
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    rows.length = 0;
    if (!width || !height) return;

    const wide = Math.min(1, Math.max(0, (width / height - .57) / .85));
    const horizon = .20 + wide * .22;
    const rowCount = Math.round(Math.min(49, Math.max(34, height / 22)));
    const pitch = Math.max(12, width / 96);
    const wavelength = Math.max(320, Math.min(1470, width * .91));
    amplitude = Math.min(158, height * (.105 + .065 * wide));

    for (let row = 0; row < rowCount; row++) {
      const depth = row / (rowCount - 1);
      const distance = depth * (.45 + .55 * depth);
      const step = pitch * (.54 + .94 * distance);
      const center = width * (.50 + .055 * (1 - distance));
      const points = [];
      for (let col = -Math.ceil(center / step) - 1; col <= Math.ceil((width - center) / step) + 1; col++) {
        const x = center + step * col;
        const u = (x - width * .5) / wavelength;
        points.push({x, swell: u * 6.7 + depth * 4.5, crossing: u * 10.3 - depth * 5.2, ripple: u * 15.7 + depth * 3.8});
      }
      rows.push({
        points, depth,
        y: height * (horizon + (.83 - horizon) * distance),
        radius: .80 + distance * 1.04,
        opacity: .26 + depth * .47,
      });
    }
  }

  function draw() {
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = brand;
    for (const row of rows) {
      ctx.globalAlpha = row.opacity;
      ctx.beginPath();
      for (const point of row.points) {
        const swell = Math.sin(point.swell - time * .34);
        const crossing = Math.sin(point.crossing + time * .24);
        const ripple = Math.sin(point.ripple + time * .19);
        const y = row.y - amplitude * (.78 * swell + .34 * crossing + .12 * ripple);
        const x = point.x + amplitude * .10 * crossing * row.depth;
        const radius = row.radius * (1 + .14 * swell);
        ctx.moveTo(x + radius, y);
        ctx.arc(x, y, radius, 0, Math.PI * 2);
      }
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  function schedule() {
    if (!frame && !document.hidden) frame = requestAnimationFrame(paint);
  }

  function paint(now) {
    frame = 0;
    if (document.hidden) return;
    const moving = !paused && !motion.matches;
    // Limit painting to 30 fps and keep the phase when returning from an inactive tab.
    if (needsSize || lastPaint === null || now - lastPaint >= 1000 / 30 - 1) {
      if (needsSize) { measure(); needsSize = false; }
      if (moving && lastPaint !== null) time += Math.min(now - lastPaint, 100) / 1000;
      lastPaint = now;
      draw();
      if (toggle) toggle.hidden = motion.matches || !rows.length;
    }
    if (moving && rows.length) schedule();
  }

  function stop() {
    cancelAnimationFrame(frame);
    frame = 0;
    lastPaint = null;
  }

  function refresh() {
    stop();
    needsSize = true;
    schedule();
  }

  toggle?.addEventListener('click', () => {
    paused = !paused;
    toggle.setAttribute('aria-pressed', String(paused));
    toggle.title = paused ? '继续背景波浪' : '暂停背景波浪';
    stop();
    schedule();
  });
  motion.addEventListener('change', refresh);
  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', refresh);
  window.addEventListener('resize', refresh);
  new ResizeObserver(refresh).observe(canvas);
  schedule();
}
