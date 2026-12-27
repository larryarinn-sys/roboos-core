/**
 * WindowFrame — Dockable / Maximizable OS App Window Container
 */

export function createWindowFrame({
  id,
  title,
  badge = '',
  gridColumn = '',
  gridRow = '',
  onFocus = null,
}) {
  const el = document.createElement('section');
  el.className = 'os-window';
  el.dataset.windowId = id;
  if (gridColumn) el.style.gridColumn = gridColumn;
  if (gridRow) el.style.gridRow = gridRow;

  const header = document.createElement('div');
  header.className = 'os-window-header';

  const left = document.createElement('div');
  left.className = 'flex items-center gap-2 min-w-0';

  const dot = document.createElement('span');
  dot.className = 'w-2 h-2 rounded-full bg-cyan-400/80 shrink-0';

  const titleEl = document.createElement('span');
  titleEl.className = 'text-[11.5px] font-semibold tracking-wide text-slate-100 truncate';
  titleEl.textContent = title;

  const badgeEl = document.createElement('span');
  badgeEl.className =
    'px-1.5 py-0.5 rounded text-[10px] font-mono bg-white/[0.06] text-slate-300 border border-white/[0.08] truncate';
  badgeEl.textContent = badge;
  badgeEl.style.display = badge ? 'inline-block' : 'none';

  left.append(dot, titleEl, badgeEl);

  const controls = document.createElement('div');
  controls.className = 'flex items-center gap-1 shrink-0';

  const minBtn = document.createElement('button');
  minBtn.type = 'button';
  minBtn.title = 'Collapse / Expand';
  minBtn.className =
    'px-1.5 py-0.5 rounded text-[10px] font-mono text-slate-400 hover:text-white hover:bg-white/[0.08] transition-colors';
  minBtn.textContent = '_';

  const maxBtn = document.createElement('button');
  maxBtn.type = 'button';
  maxBtn.title = 'Maximize / Dock';
  maxBtn.className =
    'px-1.5 py-0.5 rounded text-[10px] font-mono text-slate-400 hover:text-white hover:bg-white/[0.08] transition-colors';
  maxBtn.textContent = '[]';

  controls.append(minBtn, maxBtn);
  header.append(left, controls);

  const body = document.createElement('div');
  body.className = 'os-window-body';

  el.append(header, body);

  let minimized = false;
  let maximized = false;

  minBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    minimized = !minimized;
    body.style.display = minimized ? 'none' : 'flex';
    el.style.flex = minimized ? '0 0 auto' : '';
    minBtn.textContent = minimized ? '+' : '_';
  });

  maxBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    maximized = !maximized;
    el.classList.toggle('os-window-maximized', maximized);
    if (maximized && minimized) {
      minimized = false;
      body.style.display = 'flex';
      minBtn.textContent = '_';
    }
    maxBtn.textContent = maximized ? '><' : '[]';
  });

  el.addEventListener('mousedown', () => {
    if (onFocus) onFocus(id);
  });

  return {
    el,
    body,
    setBadge(text, className = null) {
      badgeEl.textContent = text || '';
      badgeEl.style.display = text ? 'inline-block' : 'none';
      if (className) {
        badgeEl.className = className;
      }
    },
    setVisible(visible) {
      el.style.display = visible ? 'flex' : 'none';
    },
    setFocused(focused) {
      el.classList.toggle('os-window-focused', Boolean(focused));
    },
  };
}
