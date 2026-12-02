(() => {
  const input = document.getElementById('account-search');
  const table = document.getElementById('accounts-table');
  if (!input || !table) return;

  const rows = Array.from(table.querySelectorAll('tr[data-search]'));
  const noAccounts = document.getElementById('account-no-accounts');
  const noResults = document.getElementById('account-no-results');
  const status = document.getElementById('account-search-status');
  const filterAccounts = () => {
    const term = input.value.trim().toLowerCase();
    let matches = 0;
    rows.forEach(row => {
      const visible = row.dataset.search.includes(term);
      row.hidden = !visible;
      if (visible) matches += 1;
    });
    if (noAccounts) noAccounts.hidden = Boolean(term);
    if (noResults) noResults.hidden = !term || matches > 0;
    if (status) {
      status.textContent = term
        ? `${matches} matching account${matches === 1 ? '' : 's'}`
        : `${rows.length} account${rows.length === 1 ? '' : 's'}`;
    }
  };

  input.addEventListener('input', filterAccounts);
  filterAccounts();
})();
