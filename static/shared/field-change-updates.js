const eventName = 'field-changes';
const channelName = 'medfabric-field-changes';
const pollInterval = 60_000;

function openChannel() {
  try { return new BroadcastChannel(channelName); }
  catch { return null; }
}

export function notifyFieldChanges() {
  const channel = openChannel();
  if (!channel) return;
  channel.postMessage(eventName);
  channel.close();
}

export function watchFieldChanges(refresh, {signal, delay = () => pollInterval}) {
  if (signal.aborted) return;
  let timer, stream, lastVersion;
  let running = false;
  let queued = false;

  function schedule(wait = Math.min(pollInterval, delay())) {
    clearTimeout(timer);
    if (!signal.aborted) timer = setTimeout(update, Math.max(1, wait));
  }

  async function update() {
    if (signal.aborted) return;
    running = true;
    try { await refresh(); }
    catch { /* The next signal or poll can retry a transient error. */ }
    finally {
      running = false;
      const wait = queued ? 100 : undefined;
      queued = false;
      schedule(wait);
    }
  }

  function invalidate() {
    if (signal.aborted) return;
    if (running) queued = true;
    else schedule(100);
  }

  const channel = openChannel();
  channel?.addEventListener('message', event => {
    if (event.data === eventName) invalidate();
  });
  if (typeof EventSource === 'function') {
    stream = new EventSource('/api/portal/field-changes/stream');
    stream.addEventListener(eventName, event => {
      if (event.data === lastVersion) return;
      lastVersion = event.data;
      invalidate();
    });
  }
  signal.addEventListener('abort', () => {
    clearTimeout(timer);
    channel?.close();
    stream?.close();
  }, {once: true});
  schedule();
}
