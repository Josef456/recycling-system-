(() => {
  const sidebar = document.querySelector('.sidebar');
  document.querySelectorAll('[data-sidebar-toggle]').forEach((button) => {
    button.addEventListener('click', () => sidebar?.classList.toggle('open'));
  });

  document.querySelectorAll('.flash').forEach((flash) => {
    flash.addEventListener('click', () => flash.remove());
  });

  document.querySelectorAll('input, select').forEach((control) => {
    control.addEventListener('invalid', () => {
      control.closest('label')?.classList.add('field-error');
    });
  });

  document.querySelectorAll('[data-table-search]').forEach((input) => {
    input.addEventListener('input', () => {
      const table = document.querySelector(input.dataset.tableSearch);
      const term = input.value.trim().toLowerCase();
      table?.querySelectorAll('tbody tr').forEach((row) => {
        row.style.display = row.textContent.toLowerCase().includes(term) ? '' : 'none';
      });
    });
  });

  document.querySelectorAll('.password-toggle').forEach((button) => {
    button.addEventListener('click', () => {
      const input = button.parentElement.querySelector('input');
      input.type = input.type === 'password' ? 'text' : 'password';
      button.setAttribute('aria-label', input.type === 'password' ? 'Show password' : 'Hide password');
      button.textContent = input.type === 'password' ? 'Show' : 'Hide';
    });
  });

  document.querySelectorAll('form').forEach((form) => {
    form.addEventListener('submit', (event) => {
      if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
        event.preventDefault();
        return;
      }
      const submit = form.querySelector('button[type="submit"], button.primary');
      if (submit && !submit.disabled) {
        submit.disabled = true;
        submit.classList.add('is-loading');
      }
    });
  });
})();
