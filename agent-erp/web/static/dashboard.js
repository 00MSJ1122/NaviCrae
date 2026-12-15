'use strict';

window.DashboardInventoryAlerts = (() => {
  const ROW_HEIGHT = 32;
  let cleanup = () => {};

  function destroy() {
    cleanup();
    cleanup = () => {};
  }

  function mount(card, rows, escape) {
    destroy();
    const tableArea = card.querySelector('.dashboard-alert-table');
    const table = tableArea.querySelector('table');
    const body = table.tBodies[0];
    const summary = card.querySelector('[data-alert-summary]');
    const position = card.querySelector('[data-alert-position]');
    const buttons = [...card.querySelectorAll('[data-alert-page]')];
    let page = 1;
    let pageSize = 1;

    function render() {
      const pages = Math.max(1, Math.ceil(rows.length / pageSize));
      page = Math.max(1, Math.min(page, pages));
      const start = (page - 1) * pageSize;
      body.innerHTML = rows.slice(start, start + pageSize).map(row => {
        const cell = value => '<td title="' + escape(value) + '">' + escape(value) + '</td>';
        return '<tr><td><button class="link" data-page="inventory" title="' + escape(row.sku) + '">' + escape(row.sku) + '</button></td>' +
          cell(row.warehouse_name ?? '未知，待补齐') + cell(row.store_name ?? '未知，待补齐') +
          cell(row.available ?? '未知，待补齐') + '<td><span class="state danger">低库存</span></td></tr>';
      }).join('') || '<tr class="dashboard-alert-empty"><td colspan="5">暂无库存预警</td></tr>';
      summary.textContent = '共 ' + rows.length.toLocaleString('zh-CN') + ' 条 · 每页 ' + pageSize + ' 条';
      position.textContent = page.toLocaleString('zh-CN') + ' / ' + pages.toLocaleString('zh-CN') + ' 页';
      position.setAttribute('aria-label', '库存预警第 ' + page + ' 页，共 ' + pages + ' 页');
      for (const button of buttons) {
        button.disabled = ['first', 'previous'].includes(button.dataset.alertPage) ? page === 1 : page === pages;
      }
    }

    function resize() {
      const available = tableArea.clientHeight - table.tHead.getBoundingClientRect().height;
      const size = Math.max(1, Math.min(8, Math.floor(available / ROW_HEIGHT)));
      if (size !== pageSize) {
        const firstRow = (page - 1) * pageSize;
        pageSize = size;
        page = Math.floor(firstRow / size) + 1;
      }
      render();
    }

    function click(event) {
      const button = event.target.closest('[data-alert-page]');
      if (!button || button.disabled) return;
      const pages = Math.max(1, Math.ceil(rows.length / pageSize));
      const target = button.dataset.alertPage;
      page = target === 'first' ? 1 : target === 'last' ? pages : page + (target === 'next' ? 1 : -1);
      render();
    }

    const observer = new ResizeObserver(resize);
    card.addEventListener('click', click);
    cleanup = () => {
      observer.disconnect();
      card.removeEventListener('click', click);
    };
    resize();
    observer.observe(tableArea);
  }

  return { mount, destroy };
})();
