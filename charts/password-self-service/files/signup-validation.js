// Native input events cross Lit shadow roots; no polling or username lookup.
(() => {
  document.addEventListener('input', (event) => {
    const field = event.composedPath().find(node => node instanceof HTMLInputElement && node.name === 'username');
    if (!field) return;
    const value = field.value;
    const message = !value ? 'Enter a username.' : !/^[a-z]/.test(value)
      ? 'Start with a lowercase letter (a-z).'
      : /[^a-z0-9_-]/.test(value) ? 'Use only lowercase letters, digits, underscores, or hyphens.' : '';
    field.setCustomValidity(message);
    let tip = field.parentElement.querySelector('#signup-username-error');
    if (!message) {
      tip?.remove();
      field.removeAttribute('aria-invalid');
      field.removeAttribute('aria-errormessage');
      field.style.removeProperty('outline');
      return;
    }
    if (!tip) {
      tip = document.createElement('span');
      tip.id = 'signup-username-error';
      tip.setAttribute('role', 'alert');
      tip.style.cssText = 'position:absolute;z-index:5;transform:translateY(-100%);background:#801828;color:white;padding:4px 8px;border-radius:4px;font-size:12px;line-height:1.3;pointer-events:none';
      field.before(tip);
    }
    tip.textContent = message;
    field.style.setProperty('outline', '2px solid #c52b40', 'important');
    field.setAttribute('aria-invalid', 'true');
    field.setAttribute('aria-errormessage', tip.id);
  }, true);
})();
