// Only controls that stay on the current page opt in to this feedback.
const presses = new WeakMap();

document.addEventListener('click', event => {
  const control = event.target.closest('.qj-home [data-press-feedback]');
  if (!control || control.matches(':disabled, [aria-disabled="true"]') || !control.animate) return;

  presses.get(control)?.cancel();
  const mode = control.dataset.pressFeedback === 'mode';
  const style = getComputedStyle(control);
  const hold = parseFloat(style.getPropertyValue('--qj-feedback-hold'));
  const fade = parseFloat(style.getPropertyValue('--qj-feedback-fade'));
  const inverted = {
    backgroundColor: mode ? 'var(--qj-brand-soft)' : 'var(--qj-brand-deep)',
    borderColor: 'var(--qj-brand-deep)',
    color: mode ? 'var(--qj-brand-deep)' : 'var(--qj-on-brand)'
  };

  // Hold the confirmation color, then return to the current CSS state.
  // Switch the label color as the background crosses its middle tones.
  control.setAttribute('data-pressing', '');
  const press = control.animate([
    inverted,
    {offset: mode ? .56 : .36, color: inverted.color},
    {offset: mode ? .64 : .44, color: mode ? 'var(--qj-on-brand)' : 'var(--qj-ink)'},
    {}
  ], {
    delay: hold, duration: fade, easing: 'ease-in-out', fill: 'backwards'
  });
  presses.set(control, press);

  // Escape and selecting a table can also switch views during a press.
  let selection;
  if (mode) {
    const selected = control.matches('[role="tab"]') ? 'aria-selected' : 'aria-pressed';
    selection = new MutationObserver(() => {
      if (control.getAttribute(selected) !== 'true') press.cancel();
    });
    selection.observe(control, {attributes: true, attributeFilter: [selected]});
  }
  const finish = () => {
    selection?.disconnect();
    if (presses.get(control) !== press) return;
    control.removeAttribute('data-pressing');
    presses.delete(control);
  };
  press.finished.then(finish, finish);
}, {capture: true});
