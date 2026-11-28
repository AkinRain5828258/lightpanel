'use strict';

/* =========================================================
   基础工具
   ========================================================= */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[ch]));
}

function fmtBytes(n) {
  n = Number(n) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + units[i];
}

function fmtSpeed(n) { return fmtBytes(n) + '/s'; }

function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const p = (v) => String(v).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtDuration(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const day = Math.floor(sec / 86400);
  const hour = Math.floor((sec % 86400) / 3600);
  const minute = Math.floor((sec % 3600) / 60);
  if (day > 0) return `${day} 天 ${hour} 小时`;
  if (hour > 0) return `${hour} 小时 ${minute} 分`;
  return `${minute} 分 ${sec % 60} 秒`;
}

function toast(message, type = 'ok') {
  const box = $('#toasts');
  const el = document.createElement('div');
  el.className = 'toast ' + type;
  el.textContent = message;
  box.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; }, 3600);
  setTimeout(() => el.remove(), 4000);
}

async function api(path, options = {}) {
  const opts = { method: options.method || 'GET', credentials: 'same-origin', headers: {} };
  opts.headers['X-Requested-With'] = 'LightPanel';
  if (options.body) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(options.body);
  }
  if (options.form) opts.body = options.form;
  const res = await fetch(path, opts);
  if (res.status === 401) {
    location.href = '/login';
    throw new Error('登录已失效');
  }
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch (_e) { data = { detail: text }; }
  if (!res.ok) {
    let detail = data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join('；');
    throw new Error(detail || `请求失败（${res.status}）`);
  }
  return data;
}

/* =========================================================
   弹窗
   ========================================================= */
const modalMask = $('#modal-mask');
const modalBox = $('#modal');
const modalTitle = $('#modal-title');
const modalBody = $('#modal-body');
const modalFoot = $('#modal-foot');
let modalOnClose = null;

function closeModal() {
  const callback = modalOnClose;
  modalOnClose = null;
  modalMask.classList.remove('open');
  modalBox.classList.remove('wide', 'narrow');
  modalBody.innerHTML = '';
  modalFoot.innerHTML = '';
  if (callback) callback();
}

function openModal({ title, body = '', footer = [], wide = false, narrow = false, onClose = null }) {
  modalTitle.textContent = title;
  modalBox.classList.toggle('wide', wide);
  modalBox.classList.toggle('narrow', narrow);
  if (typeof body === 'string') modalBody.innerHTML = body;
  else { modalBody.innerHTML = ''; modalBody.appendChild(body); }
  modalFoot.innerHTML = '';
  const buttons = footer.length ? footer : [{ label: '关闭', cls: 'btn' }];
  buttons.forEach((spec) => {
    const btn = document.createElement('button');
    btn.className = spec.cls || 'btn';
    btn.textContent = spec.label;
    btn.addEventListener('click', async () => {
      if (!spec.onClick) { closeModal(); return; }
      btn.disabled = true;
      try {
        const keep = await spec.onClick();
        if (keep !== false) closeModal();
      } catch (err) {
        toast(err.message || '操作失败', 'err');
      } finally {
        btn.disabled = false;
      }
    });
    modalFoot.appendChild(btn);
  });
  modalOnClose = onClose;
  modalMask.classList.add('open');
  const first = modalBody.querySelector('input, select, textarea');
  if (first) setTimeout(() => first.focus(), 60);
}

modalMask.addEventListener('click', (ev) => { if (ev.target === modalMask) closeModal(); });
$('#modal-close').addEventListener('click', closeModal);
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && modalMask.classList.contains('open')) closeModal(); });

function confirmModal(title, message, okLabel = '确定') {
  return new Promise((resolve) => {
    let settled = false;
    const done = (value) => { if (settled) return; settled = true; resolve(value); };
    openModal({
      title,
      narrow: true,
      body: `<div style="line-height:1.7;white-space:pre-line">${esc(message)}</div>`,
      onClose: () => done(false),
      footer: [
        { label: '取消', cls: 'btn', onClick: () => { done(false); return true; } },
        { label: okLabel, cls: 'btn danger', onClick: () => { done(true); return true; } }
      ]
    });
  });
}

function promptModal(title, label, value = '', placeholder = '') {
  return new Promise((resolve) => {
    let settled = false;
    const done = (val) => { if (settled) return; settled = true; resolve(val); };
    openModal({
      title,
      narrow: true,
      body: `<div class="form-row"><label>${esc(label)}</label>
        <input class="input" id="pm-input" value="${esc(value)}" placeholder="${esc(placeholder)}"></div>`,
      onClose: () => done(null),
      footer: [
        { label: '取消', cls: 'btn', onClick: () => { done(null); return true; } },
        { label: '确定', cls: 'btn primary', onClick: () => { done($('#pm-input').value.trim()); return true; } }
      ]
    });
  });
}

/* =========================================================
   自绘折线图
   ========================================================= */
function makeChart(canvas, colors, options = {}) {
  const state = { data: [], max: options.max || 100, auto: !!options.auto, colors };
  function draw() {
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = '#e9eef2';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = Math.round(h * i / 4) + 0.5;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
    }
    const series = state.data;
    if (!series.length || !series[0].length) return;
    let top = state.max;
    if (state.auto) {
      const peak = Math.max(...series.map((arr) => Math.max(...arr, 0)));
      const choices = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576];
      top = choices.find((c) => c >= peak * 1.25) || 1048576;
      if (state.minTop && top < state.minTop) top = state.minTop;
    }
    const stepX = w / Math.max(series[0].length - 1, 1);
    series.forEach((arr, idx) => {
      const color = state.colors[idx % state.colors.length];
      ctx.beginPath();
      arr.forEach((value, i) => {
        const x = i * stepX;
        const y = h - Math.min(value / top, 1) * (h - 2) - 1;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.lineJoin = 'round';
      ctx.stroke();
      if (idx === 0 && options.fill !== false) {
        ctx.beginPath();
        arr.forEach((value, i) => {
          const x = i * stepX;
          const y = h - Math.min(value / top, 1) * (h - 2) - 1;
          if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.lineTo(w, h); ctx.lineTo(0, h); ctx.closePath();
        const grad = ctx.createLinearGradient(0, 0, 0, h);
        grad.addColorStop(0, color + '33');
        grad.addColorStop(1, color + '05');
        ctx.fillStyle = grad;
        ctx.fill();
      }
    });
  }
  window.addEventListener('resize', draw);
  return {
    update(data) { state.data = data; draw(); },
    setMax(max) { if (!state.auto) state.max = max; draw(); },
    draw
  };
}

const chartCpu = makeChart($('#chart-cpu'), ['#0f766e']);
const chartNet = makeChart($('#chart-net'), ['#0f766e', '#3b82c4'], { auto: true, minTop: 65536 });

/* =========================================================
   仪表盘
   ========================================================= */
let dashTimer = null;
let softLoadedAt = 0;

function barClass(percent) {
  if (percent >= 90) return 'danger';
  if (percent >= 70) return 'warn';
  return '';
}

function renderDashboard(data) {
  const st = data.status;
  const info = data.static;

  const cpu = Number(st.cpu || 0);
  $('#stat-cpu').innerHTML = `${cpu.toFixed(1)}<small>%</small>`;
  $('#bar-cpu').style.width = Math.min(cpu, 100) + '%';
  $('#bar-cpu').className = barClass(cpu);
  $('#cpu-cores').textContent = `${st.core_count || info.core_count} 核`;
  const load = st.load || [0, 0, 0];
  $('#stat-load').textContent = `负载 ${load.map((v) => Number(v).toFixed(2)).join(' / ')}`;

  const mem = st.mem || { percent: 0, total: 0, used: 0 };
  $('#stat-mem').innerHTML = `${mem.percent.toFixed(1)}<small>%</small>`;
  $('#bar-mem').style.width = Math.min(mem.percent, 100) + '%';
  $('#bar-mem').className = barClass(mem.percent);
  $('#mem-total-label').textContent = fmtBytes(mem.total);
  $('#mem-sub').textContent = `${fmtBytes(mem.used)} 已用 / ${fmtBytes(mem.available)} 可用`;

  const disks = st.disks || [];
  const rootDisk = disks.find((d) => d.mount === '/') || disks[0] || { percent: 0, mount: '/', used: 0, total: 0 };
  $('#stat-disk').innerHTML = `${Number(rootDisk.percent || 0).toFixed(0)}<small>%</small>`;
  $('#bar-disk').style.width = Math.min(rootDisk.percent || 0, 100) + '%';
  $('#bar-disk').className = barClass(rootDisk.percent || 0);
  $('#disk-sub').textContent = `${fmtBytes(rootDisk.used)} / ${fmtBytes(rootDisk.total)}`;
  $('#disk-mount-label').textContent = rootDisk.mount;

  const up = st.net.up || 0;
  const down = st.net.down || 0;
  $('#stat-net').textContent = '↑ ' + fmtSpeed(up);
  $('#net-sub').textContent = '↓ ' + fmtSpeed(down) + ` · 累计 ↑${fmtBytes(st.net.total_up)} ↓${fmtBytes(st.net.total_down)}`;
  $('#bar-net').style.width = Math.min((up + down) / (20 * 1024 * 1024) * 100, 100) + '%';

  chartCpu.update([data.history.cpu || []]);
  chartNet.update([data.history.net_up || [], data.history.net_down || []]);

  $('#net-total').textContent = `累计上传 ${fmtBytes(st.net.total_up)}，下载 ${fmtBytes(st.net.total_down)}`;
  $('#io-read').textContent = fmtSpeed(st.disk_io.read);
  $('#io-write').textContent = fmtSpeed(st.disk_io.write);
  $('#io-procs').textContent = `${st.procs} 个`;
  $('#io-uptime').textContent = fmtDuration(st.uptime);

  $('#sys-host').textContent = info.hostname || '—';
  $('#sys-os').textContent = info.os || '—';
  $('#sys-kernel').textContent = info.kernel || '—';
  $('#sys-arch').textContent = info.arch || '—';
  $('#sys-cpu').textContent = info.cpu_model || '—';
  $('#sys-mem').textContent = fmtBytes(info.mem_total);
  $('#sys-py').textContent = info.python || '—';
  $('#sys-boot').textContent = fmtTime(st.boot_time);

  $('#top-uptime').textContent = '已运行 ' + fmtDuration(st.uptime);
  $('#top-meta').textContent = `${info.hostname} · ${info.os} · 内核 ${info.kernel}`;

  $('#disk-count').textContent = `${disks.length} 个分区`;
  $('#disk-list').innerHTML = disks.length ? disks.map((d) => `
    <div style="margin-bottom:13px">
      <div class="rule-row" style="border:0;padding:0 0 6px">
        <span class="k mono">${esc(d.mount)} <span style="opacity:.6">${esc(d.fs)}</span></span>
        <span class="v small">${fmtBytes(d.used)} / ${fmtBytes(d.total)} · ${Number(d.percent).toFixed(0)}%</span>
      </div>
      <div class="progress"><i style="width:${Math.min(d.percent, 100)}%"></i></div>
    </div>`).join('') : '<div class="empty">没有可读取的分区</div>';
}

async function loadDashboard() {
  try {
    const data = await api('/api/system/status');
    renderDashboard(data);
    if (Date.now() - softLoadedAt > 120000) {
      softLoadedAt = Date.now();
      loadSoftware();
    }
  } catch (err) {
    /* 静默失败，避免轮询刷屏 */
  }
}

async function loadSoftware() {
  try {
    const data = await api('/api/system/software');
    const html = Object.entries(data).map(([name, item]) => `
      <div class="rule-row">
        <span class="k">${esc(name)}</span>
        <span class="v">${item.installed
          ? `<span class="tag ok">已安装</span> <span class="small mono">${esc(item.version)}</span>`
          : '<span class="tag muted">未安装</span>'}</span>
      </div>`).join('');
    $('#soft-list').innerHTML = html;
    $('#soft-list').classList.remove('muted');
    const copy = $('#soft-list-2');
    if (copy) { copy.innerHTML = html; copy.classList.remove('muted'); }
  } catch (_err) { /* ignore */ }
}

function startDashboardPolling() {
  stopDashboardPolling();
  loadDashboard();
  dashTimer = setInterval(loadDashboard, 2000);
}

function stopDashboardPolling() {
  if (dashTimer) { clearInterval(dashTimer); dashTimer = null; }
}

/* =========================================================
   文件管理
   ========================================================= */
const FS = { path: '', root: '/', parent: null, entries: [], selected: new Set() };

async function loadFiles(path) {
  const tbody = $('#f-tbody');
  tbody.innerHTML = '<tr><td colspan="7" class="empty"><span class="loading"></span> 读取中…</td></tr>';
  try {
    const url = '/api/files/list' + (path ? '?path=' + encodeURIComponent(path) : '');
    const data = await api(url);
    FS.path = data.path;
    FS.root = data.root || '/';
    FS.parent = data.parent;
    FS.entries = data.entries || [];
    FS.selected.clear();
    $('#f-all').checked = false;
    renderFiles();
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty">${esc(err.message)}</td></tr>`;
  }
}

function renderFiles() {
  const path = FS.path;
  const root = FS.root;
  let acc = root === '/' ? '' : root;
  const crumbs = [`<a href="#" data-path="${esc(root)}">${esc(root)}</a>`];
  const rel = path === root ? [] : path.slice(root.length).split('/').filter(Boolean);
  rel.forEach((p) => {
    acc += '/' + p;
    crumbs.push('<span class="sep">/</span>');
    crumbs.push(`<a href="#" data-path="${esc(acc)}">${esc(p)}</a>`);
  });
  $('#f-crumbs').innerHTML = crumbs.join('');
  $('#f-path').value = path;

  if (!FS.entries.length) {
    $('#f-tbody').innerHTML = '<tr><td colspan="7" class="empty">空目录</td></tr>';
  } else {
    $('#f-tbody').innerHTML = FS.entries.map((item, idx) => {
      const icon = item.is_link ? 'link' : (item.is_dir ? 'dir' : 'file');
      const label = item.is_link ? '↗' : (item.is_dir ? '▸' : '•');
      const size = item.is_dir ? '—' : fmtBytes(item.size);
      return `<tr class="file-row" data-idx="${idx}">
        <td><input type="checkbox" class="sel-box" data-sel="${idx}"></td>
        <td><div class="file-name"><span class="fi ${icon}">${label}</span><span>${esc(item.name)}</span></div></td>
        <td class="mono small">${size}</td>
        <td class="small muted nowrap">${item.mtime ? fmtTime(item.mtime) : '—'}</td>
        <td class="mono small">${esc(item.mode || '')}</td>
        <td class="mono small">${esc(item.owner || '')}</td>
        <td class="actions">
          ${item.is_dir ? `<button class="btn sm" data-act="open" data-idx="${idx}">进入</button>` : ''}
          ${item.is_dir ? '' : `<button class="btn sm" data-act="edit" data-idx="${idx}">编辑</button>`}
          <button class="btn sm" data-act="rename" data-idx="${idx}">重命名</button>
          <button class="btn sm" data-act="chmod" data-idx="${idx}">权限</button>
          ${item.is_dir ? '' : `<button class="btn sm" data-act="download" data-idx="${idx}">下载</button>`}
          ${item.is_link ? '' : ''}
          <button class="btn sm" data-act="extract" data-idx="${idx}" ${/\.(zip|tar|tgz|tar\.gz|tar\.bz2|tar\.xz)$/i.test(item.name) ? '' : 'style="display:none"'}>解压</button>
          <button class="btn sm danger" data-act="delete" data-idx="${idx}">删除</button>
        </td>
      </tr>`;
    }).join('');
  }
  $('#f-summary').textContent = `共 ${FS.entries.length} 项 · 当前目录：${FS.path}`;
  $('#f-up').disabled = !FS.parent;
}

$('#f-crumbs').addEventListener('click', (ev) => {
  const link = ev.target.closest('a[data-path]');
  if (!link) return;
  ev.preventDefault();
  loadFiles(link.dataset.path);
});

$('#f-tbody').addEventListener('click', async (ev) => {
  const checkbox = ev.target.closest('input[data-sel]');
  if (checkbox) {
    const idx = Number(checkbox.dataset.sel);
    if (checkbox.checked) FS.selected.add(idx); else FS.selected.delete(idx);
    return;
  }
  const btn = ev.target.closest('button[data-act]');
  const row = ev.target.closest('tr[data-idx]');
  const idx = btn ? Number(btn.dataset.idx) : (row ? Number(row.dataset.idx) : -1);
  if (idx < 0) return;
  const item = FS.entries[idx];
  if (!item) return;
  const full = (FS.path === '/' ? '' : FS.path) + '/' + item.name;
  const act = btn ? btn.dataset.act : (item.is_dir ? 'open' : 'edit');
  try {
    if (act === 'open') { await loadFiles(full); return; }
    if (act === 'edit') { await editFile(full); return; }
    if (act === 'download') { location.href = '/api/files/download?path=' + encodeURIComponent(full); return; }
    if (act === 'rename') { await renameItem(full, item.name); return; }
    if (act === 'chmod') { await chmodItem(full, item.mode); return; }
    if (act === 'extract') { await extractItem(full); return; }
    if (act === 'delete') {
      const ok = await confirmModal('删除确认', `确定删除 ${item.name} 吗？目录会被递归删除，操作不可恢复。`, '删除');
      if (!ok) return;
      await api('/api/files/delete', { method: 'POST', body: { paths: [full] } });
      toast('已删除 ' + item.name);
      loadFiles(FS.path);
    }
  } catch (err) { toast(err.message, 'err'); }
});

$('#f-all').addEventListener('change', (ev) => {
  const checked = ev.target.checked;
  FS.selected.clear();
  $$('#f-tbody input[data-sel]').forEach((box) => {
    box.checked = checked;
    if (checked) FS.selected.add(Number(box.dataset.sel));
  });
});

$('#f-up').addEventListener('click', () => { if (FS.parent) loadFiles(FS.parent); });
$('#f-refresh').addEventListener('click', () => loadFiles(FS.path));
$('#f-path').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter') loadFiles($('#f-path').value.trim() || '/');
});

$('#f-mkdir').addEventListener('click', async () => {
  const name = await promptModal('新建目录', `在 ${FS.path} 下创建目录`, '', '目录名');
  if (!name) return;
  try {
    await api('/api/files/mkdir', { method: 'POST', body: { path: FS.path, name } });
    toast('目录已创建');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
});

$('#f-touch').addEventListener('click', async () => {
  const name = await promptModal('新建文件', `在 ${FS.path} 下创建文件`, '', 'example.txt');
  if (!name) return;
  try {
    await api('/api/files/touch', { method: 'POST', body: { path: FS.path, name } });
    toast('文件已创建');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
});

async function uploadFiles(files) {
  if (!files || !files.length) return;
  const form = new FormData();
  form.append('path', FS.path);
  files.forEach((f) => form.append('files', f));
  toast(`开始上传 ${files.length} 个文件…`);
  try {
    const data = await api('/api/files/upload', { method: 'POST', form });
    toast(`上传完成：${data.files.join('、') || '无'}`);
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
}

$('#f-upload').addEventListener('click', () => $('#f-file-input').click());
$('#f-file-input').addEventListener('change', async (ev) => {
  const files = Array.from(ev.target.files || []);
  ev.target.value = '';
  await uploadFiles(files);
});

// 拖拽上传：把文件拖到「文件」页任意位置即可上传到当前目录
(function initDropZone() {
  const zone = $('#view-files');
  const mask = $('#f-drop-mask');
  if (!zone || !mask) return;
  const hasFiles = (ev) => ev.dataTransfer && Array.from(ev.dataTransfer.types || []).includes('Files');
  let depth = 0;
  zone.addEventListener('dragenter', (ev) => {
    if (!hasFiles(ev)) return;
    ev.preventDefault();
    depth += 1;
    const pathEl = $('#f-drop-path');
    if (pathEl) pathEl.textContent = FS.path;
    mask.classList.add('on');
  });
  zone.addEventListener('dragover', (ev) => {
    if (!hasFiles(ev)) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'copy';
  });
  zone.addEventListener('dragleave', () => {
    depth = Math.max(0, depth - 1);
    if (!depth) mask.classList.remove('on');
  });
  zone.addEventListener('drop', async (ev) => {
    if (!hasFiles(ev)) return;
    ev.preventDefault();
    depth = 0;
    mask.classList.remove('on');
    const files = Array.from(ev.dataTransfer.files || []);
    if (!files.length) {
      toast('没有可上传的文件：文件夹请先打包成 tar.gz 或 zip 再拖入', 'err');
      return;
    }
    const limit = 2 * 1024 * 1024 * 1024;
    const oversize = files.filter((f) => f.size > limit);
    if (oversize.length) {
      toast(`单文件超过 2GB，已跳过：${oversize.map((f) => f.name).join('、')}`, 'err');
    }
    await uploadFiles(files.filter((f) => f.size <= limit));
  });
  // 拖到页外时不要让浏览器直接打开文件
  window.addEventListener('dragover', (ev) => { if (hasFiles(ev)) ev.preventDefault(); });
  window.addEventListener('drop', (ev) => { if (hasFiles(ev)) ev.preventDefault(); });
})();

$('#f-compress').addEventListener('click', async () => {
  if (!FS.selected.size) { toast('请先勾选要压缩的条目', 'err'); return; }
  const names = Array.from(FS.selected).map((i) => FS.entries[i] && FS.entries[i].name).filter(Boolean);
  const dir = FS.path === '/' ? '' : FS.path;
  const defaultTarget = `${dir}/archive-${Date.now()}.tar.gz`;
  const wrap = document.createElement('div');
  wrap.innerHTML = `
    <div class="form-row"><label>压缩包保存路径</label>
      <input class="input mono" id="cz-target" value="${esc(defaultTarget)}"></div>
    <div class="form-row"><label>格式</label>
      <select class="input" id="cz-fmt"><option value="tar.gz">tar.gz（推荐）</option><option value="zip">zip</option></select></div>
    <div class="form-note">将打包以下 ${names.length} 项：${esc(names.join('、'))}</div>`;
  openModal({
    title: '压缩文件',
    narrow: true,
    body: wrap,
    footer: [
      { label: '取消', cls: 'btn' },
      {
        label: '开始压缩', cls: 'btn primary', onClick: async () => {
          const target = $('#cz-target').value.trim();
          if (!target) throw new Error('请填写目标路径');
          const paths = names.map((n) => dir + '/' + n);
          await api('/api/files/compress', { method: 'POST', body: { paths, target, fmt: $('#cz-fmt').value } });
          toast('压缩完成');
          loadFiles(FS.path);
        }
      }
    ]
  });
});

$('#f-delete').addEventListener('click', async () => {
  if (!FS.selected.size) { toast('请先勾选要删除的条目', 'err'); return; }
  const names = Array.from(FS.selected).map((i) => FS.entries[i] && FS.entries[i].name).filter(Boolean);
  const ok = await confirmModal('批量删除', `确定删除以下 ${names.length} 项？\n${names.join('\n')}`, '删除');
  if (!ok) return;
  const paths = names.map((n) => (FS.path === '/' ? '' : FS.path) + '/' + n);
  try {
    await api('/api/files/delete', { method: 'POST', body: { paths } });
    toast('删除完成');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
});

async function editFile(path) {
  const data = await api('/api/files/read?path=' + encodeURIComponent(path));
  const wrap = document.createElement('div');
  wrap.innerHTML = `
    <div class="form-note" style="margin:0 0 8px">${esc(path)} · ${fmtBytes(data.size)} · ${esc(data.encoding)} · 权限 ${esc(data.mode)}</div>
    <textarea class="input" id="file-editor" style="height:56vh">${esc(data.content)}</textarea>`;
  openModal({
    title: '编辑文件',
    wide: true,
    body: wrap,
    footer: [
      { label: '取消', cls: 'btn' },
      {
        label: '保存', cls: 'btn primary', onClick: async () => {
          await api('/api/files/write', { method: 'POST', body: { path, content: $('#file-editor').value } });
          toast('已保存');
        }
      }
    ]
  });
}

async function renameItem(full, name) {
  const target = await promptModal('重命名', '输入新的完整路径或文件名', full, '/path/to/new-name');
  if (!target || target === full) return;
  try {
    await api('/api/files/rename', { method: 'POST', body: { path: full, new_path: target } });
    toast('重命名成功');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
}

async function chmodItem(full, mode) {
  const value = await promptModal('修改权限', '输入八进制权限，如 755、644、0755', mode || '755', '755');
  if (!value) return;
  try {
    await api('/api/files/chmod', { method: 'POST', body: { path: full, mode: value } });
    toast('权限已修改');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
}

async function extractItem(full) {
  const name = full.split('/').pop();
  const target = full.slice(0, full.length - name.length - 1) || '/';
  const ok = await confirmModal('解压文件', `将 ${name} 解压到 ${target}？同名文件会被覆盖。`, '解压');
  if (!ok) return;
  try {
    await api('/api/files/extract', { method: 'POST', body: { path: full, target } });
    toast('解压完成');
    loadFiles(FS.path);
  } catch (err) { toast(err.message, 'err'); }
}

/* =========================================================
   网站管理
   ========================================================= */
const SITE = { list: [], php: [] };

function siteFieldVisibility() {
  const kind = $('#site-kind') ? $('#site-kind').value : 'static';
  const phpRow = $('#site-php-row');
  const proxyRow = $('#site-proxy-row');
  if (phpRow) phpRow.style.display = kind === 'php' ? '' : 'none';
  if (proxyRow) proxyRow.style.display = kind === 'proxy' ? '' : 'none';
}

async function loadSites() {
  const tbody = $('#site-tbody');
  tbody.innerHTML = '<tr><td colspan="6" class="empty"><span class="loading"></span> 读取中…</td></tr>';
  try {
    const data = await api('/api/sites');
    SITE.list = data.sites;
    SITE.php = data.php || [];
    $('#site-tbody').innerHTML = data.sites.length ? data.sites.map((site) => `
      <tr data-id="${site.id}">
        <td><span class="mono">${esc(site.domain)}</span></td>
        <td><span class="tag info">${esc(site.kind)}</span></td>
        <td class="mono small" style="word-break:break-all">${esc(site.kind === 'proxy' ? site.proxy_pass : site.root)}</td>
        <td>${site.enabled
          ? `<span class="tag ok">运行中</span>`
          : `<span class="tag muted">已停用</span>`}
          ${site.conf_exists ? '' : '<span class="tag warn">配置缺失</span>'}</td>
        <td>${site.ssl ? '<span class="tag ok">已启用</span>' : '<span class="tag muted">未启用</span>'}</td>
        <td class="actions">
          <button class="btn sm" data-act="edit" data-id="${site.id}">编辑</button>
          <button class="btn sm" data-act="config" data-id="${site.id}">配置</button>
          <button class="btn sm" data-act="toggle" data-id="${site.id}">${site.enabled ? '停用' : '启用'}</button>
          <button class="btn sm" data-act="ssl" data-id="${site.id}">SSL</button>
          <a class="btn sm" href="${site.ssl ? 'https' : 'http'}://${esc(site.domain)}" target="_blank" rel="noopener">访问</a>
          <button class="btn sm danger" data-act="delete" data-id="${site.id}">删除</button>
        </td>
      </tr>`).join('') : '<tr><td colspan="6" class="empty">还没有站点，点击右上角「新建站点」开始</td></tr>';
    renderNginxInfoFromList(data.nginx);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty">${esc(err.message)}</td></tr>`;
  }
  refreshNginxStatus();
}

async function refreshNginxStatus() {
  try {
    const data = await api('/api/sites/nginx/status');
    $('#ng-state').innerHTML = data.installed
      ? (data.active ? '<span class="tag ok">运行中</span>' : `<span class="tag warn">${esc(data.state)}</span>`)
      : '<span class="tag err">未安装</span>';
    $('#ng-version').textContent = data.version || '—';
    $('#ng-bin').textContent = data.binary || '—';
    $('#ng-dir').textContent = data.conf_dir || '—';
  } catch (_err) { /* ignore */ }
}

function renderNginxInfoFromList(info) {
  if (!info) return;
  $('#ng-dir').textContent = info.conf_dir || '未找到 conf.d';
  if (!info.available) $('#ng-state').innerHTML = '<span class="tag err">未安装</span>';
}

function siteFormHtml(site) {
  site = site || { domain: '', root: '', kind: 'static', php_sock: '', proxy_pass: '', index_file: 'index.html index.htm', extra: '' };
  const phpOptions = (SITE.php && SITE.php.length ? SITE.php : [{ label: 'PHP-FPM 默认', value: 'unix:/run/php/php-fpm.sock' }])
    .map((p) => `<option value="${esc(p.value)}" ${p.value === site.php_sock ? 'selected' : ''}>${esc(p.label)}</option>`).join('');
  return `
    <div class="form-grid">
      <div class="form-row"><label>域名</label><input class="input" id="site-domain" value="${esc(site.domain)}" placeholder="example.com"></div>
      <div class="form-row"><label>类型</label>
        <select class="input" id="site-kind">
          <option value="static" ${site.kind === 'static' ? 'selected' : ''}>静态站点</option>
          <option value="php" ${site.kind === 'php' ? 'selected' : ''}>PHP 站点</option>
          <option value="proxy" ${site.kind === 'proxy' ? 'selected' : ''}>反向代理</option>
        </select>
      </div>
    </div>
    <div class="form-row"><label>站点根目录</label><input class="input" id="site-root" value="${esc(site.root)}" placeholder="/www/wwwroot/example.com"></div>
    <div class="form-row" id="site-php-row"><label>PHP-FPM</label><select class="input" id="site-php">${phpOptions}</select></div>
    <div class="form-row" id="site-proxy-row"><label>上游地址</label><input class="input" id="site-proxy" value="${esc(site.proxy_pass)}" placeholder="http://127.0.0.1:8080"></div>
    <div class="form-row"><label>默认首页</label><input class="input" id="site-index" value="${esc(site.index_file)}" placeholder="index.html index.htm"></div>
    <div class="form-row"><label>自定义规则（可选，会插入 server 块内）</label>
      <textarea class="input" id="site-extra" style="height:110px" placeholder="例如：&#10;rewrite ^/post/(\\d+)$ /index.php?p=$1 last;">${esc(site.extra)}</textarea>
    </div>
    <div class="form-note">保存时会先执行 <span class="mono">nginx -t</span>，校验失败会自动回滚，不会中断线上站点。</div>`;
}

function collectSiteForm() {
  return {
    domain: $('#site-domain').value.trim(),
    root: $('#site-root').value.trim(),
    kind: $('#site-kind').value,
    php_sock: $('#site-php') ? $('#site-php').value : '',
    proxy_pass: $('#site-proxy') ? $('#site-proxy').value.trim() : '',
    index_file: $('#site-index').value.trim() || 'index.html index.htm',
    extra: $('#site-extra').value
  };
}

$('#site-new').addEventListener('click', () => {
  openModal({
    title: '新建站点',
    body: siteFormHtml(null),
    footer: [
      { label: '取消', cls: 'btn' },
      {
        label: '创建', cls: 'btn primary', onClick: async () => {
          const payload = collectSiteForm();
          await api('/api/sites', { method: 'POST', body: payload });
          toast('站点已创建');
          loadSites();
        }
      }
    ]
  });
  $('#site-kind').addEventListener('change', siteFieldVisibility);
  siteFieldVisibility();
});

$('#site-tbody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act]');
  if (!btn) return;
  const id = Number(btn.dataset.id);
  const site = SITE.list.find((s) => s.id === id);
  if (!site) return;
  const act = btn.dataset.act;
  try {
    if (act === 'edit') {
      openModal({
        title: '编辑站点 · ' + site.domain,
        body: siteFormHtml(site),
        footer: [
          { label: '取消', cls: 'btn' },
          {
            label: '保存', cls: 'btn primary', onClick: async () => {
              await api('/api/sites/' + id, { method: 'PUT', body: collectSiteForm() });
              toast('已保存并重载 Nginx');
              loadSites();
            }
          }
        ]
      });
      $('#site-kind').addEventListener('change', siteFieldVisibility);
      siteFieldVisibility();
      return;
    }
    if (act === 'config') {
      const data = await api(`/api/sites/${id}/config`);
      openModal({
        title: '配置文件 · ' + data.path,
        wide: true,
        body: `<textarea class="input" id="site-config" style="height:58vh">${esc(data.content)}</textarea>
               <div class="form-note">手动修改需自行保证语法正确，保存时同样会执行 nginx -t 校验。</div>`,
        footer: [
          { label: '取消', cls: 'btn' },
          {
            label: '保存', cls: 'btn primary', onClick: async () => {
              await api(`/api/sites/${id}/config`, { method: 'POST', body: { content: $('#site-config').value } });
              toast('配置已保存并重载');
              loadSites();
            }
          }
        ]
      });
      return;
    }
    if (act === 'toggle') {
      await api(`/api/sites/${id}/toggle`, { method: 'POST' });
      toast(site.enabled ? '站点已停用' : '站点已启用');
      loadSites();
      return;
    }
    if (act === 'ssl') {
      openModal({
        title: '申请 Let\'s Encrypt 证书 · ' + site.domain,
        narrow: true,
        body: `<div class="form-row"><label>邮箱（用于证书到期提醒）</label>
                 <input class="input" id="ssl-email" placeholder="you@example.com"></div>
               <div class="form-note">需要已安装 certbot（含 nginx 插件），且域名已解析到本机、80 端口可访问。</div>`,
        footer: [
          { label: '取消', cls: 'btn' },
          {
            label: '开始签发', cls: 'btn primary', onClick: async () => {
              const email = $('#ssl-email').value.trim();
              if (!email) throw new Error('请填写邮箱');
              const data = await api(`/api/sites/${id}/ssl`, { method: 'POST', body: { email } });
              toast('证书签发成功，已自动跳转 HTTPS');
              loadSites();
              return data;
            }
          }
        ]
      });
      return;
    }
    if (act === 'delete') {
      const wrap = document.createElement('div');
      wrap.innerHTML = `<div style="line-height:1.7">确定删除站点 <b>${esc(site.domain)}</b>？配置文件会被移除。</div>
        <label class="switch" style="margin-top:12px"><input type="checkbox" id="del-files"><span class="track"></span>同时删除站点目录 ${esc(site.root)}</label>`;
      openModal({
        title: '删除站点',
        narrow: true,
        body: wrap,
        footer: [
          { label: '取消', cls: 'btn' },
          {
            label: '删除', cls: 'btn danger', onClick: async () => {
              const removeFiles = $('#del-files').checked ? 'true' : 'false';
              await api(`/api/sites/${id}?remove_files=${removeFiles}`, { method: 'DELETE' });
              toast('站点已删除');
              loadSites();
            }
          }
        ]
      });
    }
  } catch (err) { toast(err.message, 'err'); }
});

$('#nginx-test').addEventListener('click', async () => {
  try {
    const data = await api('/api/sites/nginx/test', { method: 'POST' });
    const box = $('#nginx-msg');
    box.style.display = 'block';
    box.textContent = data.message;
    toast(data.ok ? '配置语法正确' : '配置存在问题', data.ok ? 'ok' : 'err');
  } catch (err) { toast(err.message, 'err'); }
});

$('#nginx-reload').addEventListener('click', async () => {
  try {
    await api('/api/sites/nginx/reload', { method: 'POST' });
    toast('Nginx 已平滑重载');
  } catch (err) { toast(err.message, 'err'); }
});

/* =========================================================
   系统服务
   ========================================================= */
const SVC = { list: [], keyword: '', runningOnly: false };

async function loadServices() {
  const tbody = $('#svc-tbody');
  tbody.innerHTML = '<tr><td colspan="5" class="empty"><span class="loading"></span> 读取中…</td></tr>';
  try {
    const data = await api('/api/services');
    if (!data.available) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty">${esc(data.message || 'systemd 不可用')}</td></tr>`;
      return;
    }
    SVC.list = data.services;
    renderServices();
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty">${esc(err.message)}</td></tr>`;
  }
}

function serviceTag(svc) {
  if (svc.active === 'active') return '<span class="tag ok">运行中</span>';
  if (svc.active === 'failed') return '<span class="tag err">失败</span>';
  if (svc.active === 'activating') return '<span class="tag warn">启动中</span>';
  return '<span class="tag muted">已停止</span>';
}

function renderServices() {
  const kw = SVC.keyword.toLowerCase();
  const items = SVC.list.filter((svc) => {
    if (SVC.runningOnly && svc.active !== 'active') return false;
    if (!kw) return true;
    return svc.unit.toLowerCase().includes(kw) || (svc.description || '').toLowerCase().includes(kw);
  });
  $('#svc-tbody').innerHTML = items.length ? items.map((svc) => `
    <tr data-unit="${esc(svc.unit)}">
      <td class="mono">${esc(svc.unit)}</td>
      <td class="small muted" style="max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(svc.description)}">${esc(svc.description || '—')}</td>
      <td>${serviceTag(svc)}</td>
      <td class="small">${svc.enabled === 'enabled' ? '<span class="tag info">是</span>' : `<span class="tag muted">${esc(svc.enabled || '否')}</span>`}</td>
      <td class="actions">
        ${svc.active === 'active'
          ? `<button class="btn sm" data-act="restart">重启</button><button class="btn sm" data-act="stop">停止</button>`
          : `<button class="btn sm primary" data-act="start">启动</button>`}
        <button class="btn sm" data-act="reload">重载</button>
        <button class="btn sm" data-act="logs">日志</button>
      </td>
    </tr>`).join('') : '<tr><td colspan="5" class="empty">没有匹配的服务</td></tr>';
}

$('#svc-search').addEventListener('input', (ev) => { SVC.keyword = ev.target.value.trim(); renderServices(); });
$('#svc-running-only').addEventListener('change', (ev) => { SVC.runningOnly = ev.target.checked; renderServices(); });
$('#svc-refresh').addEventListener('click', loadServices);

$('#svc-tbody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act]');
  if (!btn) return;
  const row = ev.target.closest('tr[data-unit]');
  const unit = row.dataset.unit;
  const act = btn.dataset.act;
  try {
    if (act === 'logs') {
      const data = await api(`/api/services/${encodeURIComponent(unit)}/logs?lines=300`);
      openModal({
        title: '服务日志 · ' + unit,
        wide: true,
        body: `<div class="code-block" style="max-height:60vh;font-size:11.5px">${esc(data.logs)}</div>`,
        footer: [{ label: '关闭', cls: 'btn' }]
      });
      return;
    }
    btn.disabled = true;
    await api(`/api/services/${encodeURIComponent(unit)}/${act}`, { method: 'POST' });
    toast(`${unit} 已执行 ${act}`);
    loadServices();
  } catch (err) { toast(err.message, 'err'); } finally { btn.disabled = false; }
});

/* =========================================================
   进程管理
   ========================================================= */
let procTimer = null;

async function loadProcesses() {
  const tbody = $('#proc-tbody');
  const sort = $('#proc-sort').value;
  try {
    const data = await api('/api/processes?sort=' + sort);
    tbody.innerHTML = data.processes.length ? data.processes.map((p) => `
      <tr data-pid="${p.pid}">
        <td class="mono">${p.pid}</td>
        <td class="small">${esc(p.name)}</td>
        <td class="mono small muted" style="max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(p.cmdline)}">${esc(p.cmdline || '—')}</td>
        <td class="small">${esc(p.user)}</td>
        <td class="small">${p.cpu.toFixed(1)}%</td>
        <td class="small">${p.mem.toFixed(1)}%</td>
        <td class="actions"><button class="btn sm danger" data-act="kill">结束</button></td>
      </tr>`).join('') : '<tr><td colspan="7" class="empty">没有进程数据</td></tr>';
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty">${esc(err.message)}</td></tr>`;
  }
}

$('#proc-refresh').addEventListener('click', loadProcesses);
$('#proc-sort').addEventListener('change', loadProcesses);
$('#proc-auto').addEventListener('click', (ev) => {
  if (procTimer) {
    clearInterval(procTimer); procTimer = null;
    ev.target.textContent = '自动刷新：关';
    ev.target.classList.remove('primary');
  } else {
    procTimer = setInterval(() => { if ($('#view-processes').classList.contains('active')) loadProcesses(); }, 5000);
    ev.target.textContent = '自动刷新：开';
    ev.target.classList.add('primary');
    loadProcesses();
  }
});

$('#proc-tbody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act="kill"]');
  if (!btn) return;
  const pid = Number(ev.target.closest('tr[data-pid]').dataset.pid);
  const ok = await confirmModal('结束进程', `确定结束 PID ${pid}？如果进程受 systemd 监管，可能会被自动拉起。`, '结束进程');
  if (!ok) return;
  try {
    await api('/api/processes/kill', { method: 'POST', body: { pid } });
    toast('已发送结束信号');
    loadProcesses();
  } catch (err) { toast(err.message, 'err'); }
});

/* =========================================================
   计划任务
   ========================================================= */
const CRON = { list: [], presets: {} };

async function loadCron() {
  const tbody = $('#cron-tbody');
  tbody.innerHTML = '<tr><td colspan="5" class="empty"><span class="loading"></span> 读取中…</td></tr>';
  try {
    const data = await api('/api/cron');
    CRON.list = data.tasks;
    CRON.presets = data.presets || {};
    $('#cron-daemon').textContent = data.daemon === 'unknown'
      ? '未检测到 cron 服务'
      : `cron 服务：${data.daemon}`;
    $('#cron-tbody').innerHTML = data.tasks.length ? data.tasks.map((task) => `
      <tr data-id="${esc(task.id)}">
        <td class="small">${esc(task.name)}</td>
        <td class="mono small">${esc(task.schedule)}</td>
        <td class="mono small" style="max-width:460px;word-break:break-all">${esc(task.command)}</td>
        <td class="small">${esc(task.user)}</td>
        <td class="actions">
          <button class="btn sm" data-act="run">立即执行</button>
          <button class="btn sm" data-act="edit">编辑</button>
          <button class="btn sm danger" data-act="delete">删除</button>
        </td>
      </tr>`).join('') : '<tr><td colspan="5" class="empty">还没有计划任务</td></tr>';
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty">${esc(err.message)}</td></tr>`;
  }
}

function cronFormHtml(task) {
  task = task || { name: '', schedule: '0 3 * * *', command: '' };
  const presetOptions = Object.entries(CRON.presets).map(([value, label]) =>
    `<option value="${esc(value)}" ${value === task.schedule ? 'selected' : ''}>${esc(label)}（${esc(value)}）</option>`).join('');
  const isCustom = !Object.keys(CRON.presets).includes(task.schedule);
  return `
    <div class="form-row"><label>任务名称</label><input class="input" id="cron-name" value="${esc(task.name)}" placeholder="例如：每日备份数据库"></div>
    <div class="form-row"><label>常用周期</label>
      <select class="input" id="cron-preset">
        <option value="">自定义表达式</option>${presetOptions}
      </select>
    </div>
    <div class="form-row"><label>时间表达式（分 时 日 月 周，或 @reboot）</label>
      <input class="input mono" id="cron-schedule" value="${esc(task.schedule)}" placeholder="0 3 * * *">
    </div>
    <div class="form-row"><label>执行命令</label>
      <textarea class="input" id="cron-command" style="height:120px" placeholder="/usr/bin/bash /root/backup.sh">${esc(task.command)}</textarea>
    </div>
    <div class="form-note">以 root 身份执行，请确保命令路径使用绝对路径。</div>
    <input type="hidden" id="cron-custom" value="${isCustom ? '1' : '0'}">`;
}

function bindCronForm() {
  const preset = $('#cron-preset');
  if (!preset) return;
  preset.addEventListener('change', () => {
    if (preset.value) $('#cron-schedule').value = preset.value;
  });
}

$('#cron-new').addEventListener('click', () => {
  openModal({
    title: '新建计划任务',
    body: cronFormHtml(null),
    footer: [
      { label: '取消', cls: 'btn' },
      {
        label: '创建', cls: 'btn primary', onClick: async () => {
          await api('/api/cron', {
            method: 'POST',
            body: {
              name: $('#cron-name').value.trim(),
              schedule: $('#cron-schedule').value.trim(),
              command: $('#cron-command').value.trim()
            }
          });
          toast('任务已创建');
          loadCron();
        }
      }
    ]
  });
  bindCronForm();
});

$('#cron-refresh').addEventListener('click', loadCron);

$('#cron-tbody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act]');
  if (!btn) return;
  const id = ev.target.closest('tr[data-id]').dataset.id;
  const task = CRON.list.find((t) => t.id === id);
  if (!task) return;
  const act = btn.dataset.act;
  try {
    if (act === 'edit') {
      openModal({
        title: '编辑任务 · ' + task.name,
        body: cronFormHtml(task),
        footer: [
          { label: '取消', cls: 'btn' },
          {
            label: '保存', cls: 'btn primary', onClick: async () => {
              await api('/api/cron/' + id, {
                method: 'PUT',
                body: {
                  name: $('#cron-name').value.trim(),
                  schedule: $('#cron-schedule').value.trim(),
                  command: $('#cron-command').value.trim()
                }
              });
              toast('任务已更新');
              loadCron();
            }
          }
        ]
      });
      bindCronForm();
      return;
    }
    if (act === 'delete') {
      const ok = await confirmModal('删除任务', `确定删除「${task.name}」？`, '删除');
      if (!ok) return;
      await api('/api/cron/' + id, { method: 'DELETE' });
      toast('任务已删除');
      loadCron();
      return;
    }
    if (act === 'run') {
      btn.disabled = true;
      const data = await api(`/api/cron/${id}/run`, { method: 'POST' });
      openModal({
        title: '执行结果 · ' + task.name,
        wide: true,
        body: `<div class="form-note">退出码 ${data.code} · ${data.ok ? '执行成功' : '执行返回非 0'}</div>
               <div class="code-block" style="max-height:55vh">${esc(data.output || '（无输出）')}</div>`,
        footer: [{ label: '关闭', cls: 'btn' }]
      });
      btn.disabled = false;
    }
  } catch (err) { toast(err.message, 'err'); }
});

/* =========================================================
   防火墙
   ========================================================= */
const FW = { data: null };

async function loadFirewall() {
  try {
    const data = await api('/api/firewall');
    FW.data = data;
    $('#fw-backend').textContent = data.backend === 'none' ? '未检测到防火墙工具' : `内核：${data.backend}`;
    $('#fw-message').textContent = data.available
      ? (data.enabled ? '防火墙已启用。' : '防火墙当前未启用，规则添加后需启用才会生效。')
      : (data.message || '');
    $('#fw-toggle').checked = !!data.enabled;
    $('#fw-toggle').disabled = !data.available;
    if (data.backend === 'ufw') {
      const rules = data.rules || [];
      $('#fw-tbody').innerHTML = rules.length ? rules.map((r) => `
        <tr data-num="${r.num}">
          <td class="mono">${r.num}</td>
          <td class="mono small">${esc(r.to)}</td>
          <td class="small">${esc(r.action)}</td>
          <td class="mono small">${esc(r.from)}</td>
          <td class="actions"><button class="btn sm danger" data-act="del">删除</button></td>
        </tr>`).join('') : '<tr><td colspan="5" class="empty">暂无规则</td></tr>';
    } else if (data.backend === 'firewalld') {
      const det = data.details || { ports: [], services: [] };
      const rows = [
        ...(det.ports || []).map((p) => ({ port: p, label: p, kind: 'port' })),
        ...(det.services || []).map((s) => ({ port: '', label: s + '（服务）', kind: 'service' }))
      ];
      $('#fw-tbody').innerHTML = rows.length ? rows.map((r) => `
        <tr data-port="${esc(r.port)}" data-kind="${r.kind}">
          <td class="mono">—</td>
          <td class="mono small">${esc(r.label)}</td>
          <td class="small">允许</td>
          <td class="mono small">—</td>
          <td class="actions">${r.kind === 'port' ? '<button class="btn sm danger" data-act="del">删除</button>' : ''}</td>
        </tr>`).join('') : '<tr><td colspan="5" class="empty">暂无放行规则</td></tr>';
    } else {
      $('#fw-tbody').innerHTML = '<tr><td colspan="5" class="empty">系统未安装 ufw 或 firewalld</td></tr>';
    }
  } catch (err) {
    $('#fw-message').textContent = err.message;
  }
}

$('#fw-add').addEventListener('click', async () => {
  const backend = FW.data && FW.data.backend;
  let port = $('#fw-port').value.trim();
  if (backend === 'firewalld' && port && !port.includes('/')) port += '/' + $('#fw-proto').value;
  try {
    await api('/api/firewall/rule', {
      method: 'POST',
      body: {
        action: $('#fw-action').value,
        port,
        proto: $('#fw-proto').value,
        source: $('#fw-source').value.trim()
      }
    });
    toast('规则已添加');
    $('#fw-port').value = '';
    $('#fw-source').value = '';
    loadFirewall();
  } catch (err) { toast(err.message, 'err'); }
});

$('#fw-tbody').addEventListener('click', async (ev) => {
  const btn = ev.target.closest('button[data-act="del"]');
  if (!btn) return;
  const row = ev.target.closest('tr');
  const num = Number(row.dataset.num || 0);
  const port = row.dataset.port || '';
  const ok = await confirmModal('删除规则', '确定删除这条防火墙规则？', '删除');
  if (!ok) return;
  try {
    await api('/api/firewall/delete', { method: 'POST', body: { num, port } });
    toast('规则已删除');
    loadFirewall();
  } catch (err) { toast(err.message, 'err'); }
});

$('#fw-toggle').addEventListener('change', async (ev) => {
  const enable = ev.target.checked;
  try {
    await api('/api/firewall/toggle', { method: 'POST', body: { enable } });
    toast(enable ? '防火墙已启用' : '防火墙已停用');
    loadFirewall();
  } catch (err) {
    ev.target.checked = !enable;
    toast(err.message, 'err');
  }
});

/* =========================================================
   终端（xterm.js）
   ========================================================= */
const TERM = { term: null, fit: null, socket: null, started: false, ro: null };

function termStatus(text) { $('#term-status').textContent = text; }

function initTerminal() {
  const host = $('#term-host');
  if (typeof Terminal === 'undefined') {
    host.innerHTML = '<div class="term-fallback">当前浏览器未能加载终端组件（static/vendor/xterm.js）。</div>';
    return;
  }
  if (!TERM.term) {
    TERM.term = new Terminal({
      cursorBlink: true,
      fontSize: 13,
      fontFamily: 'ui-monospace, SFMono-Regular, Consolas, "Courier New", monospace',
      scrollback: 4000,
      theme: {
        background: '#10171f',
        foreground: '#d9e6ef',
        cursor: '#2bb3a3',
        selectionBackground: 'rgba(43,179,163,.28)',
        black: '#22303d', red: '#e06c5a', green: '#2bb3a3', yellow: '#e9b949',
        blue: '#5b93d6', magenta: '#b07cd6', cyan: '#4fc1c9', white: '#d9e6ef'
      }
    });
    TERM.fit = new FitAddon.FitAddon();
    TERM.term.loadAddon(TERM.fit);
    TERM.term.open(host);
    TERM.term.onData((data) => {
      if (TERM.socket && TERM.socket.readyState === WebSocket.OPEN) {
        TERM.socket.send(JSON.stringify({ type: 'input', data }));
      }
    });
    TERM.term.onResize(({ cols, rows }) => {
      if (TERM.socket && TERM.socket.readyState === WebSocket.OPEN) {
        TERM.socket.send(JSON.stringify({ type: 'resize', cols, rows }));
      }
    });
    if (window.ResizeObserver) {
      TERM.ro = new ResizeObserver(() => { try { TERM.fit.fit(); } catch (_e) { /* noop */ } });
      TERM.ro.observe(host);
    }
  }
  setTimeout(() => { try { TERM.fit.fit(); } catch (_e) { /* noop */ } }, 80);
  connectTerminal();
}

function connectTerminal() {
  if (TERM.socket) { try { TERM.socket.close(); } catch (_e) { /* noop */ } }
  const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
  termStatus('连接中…');
  const socket = new WebSocket(proto + location.host + '/api/terminal/ws');
  socket.binaryType = 'arraybuffer';
  TERM.socket = socket;
  socket.onopen = () => {
    termStatus('已连接');
    try { TERM.fit.fit(); } catch (_e) { /* noop */ }
    if (TERM.term) TERM.term.focus();
    socket.send(JSON.stringify({ type: 'resize', cols: TERM.term ? TERM.term.cols : 100, rows: TERM.term ? TERM.term.rows : 30 }));
  };
  socket.onmessage = (ev) => {
    if (!TERM.term) return;
    if (typeof ev.data === 'string') {
      let payload = null;
      try { payload = JSON.parse(ev.data); } catch (_e) { payload = null; }
      if (payload && payload.type === 'error') {
        TERM.term.write('\r\n\x1b[31m' + String(payload.data || '终端异常') + '\x1b[0m\r\n');
      } else {
        TERM.term.write(ev.data);
      }
    } else {
      TERM.term.write(new Uint8Array(ev.data));
    }
  };
  socket.onclose = () => {
    termStatus('连接已断开');
    if (TERM.term) TERM.term.write('\r\n\x1b[33m[连接已断开，点击「重新连接」可恢复]\x1b[0m\r\n');
  };
  socket.onerror = () => { termStatus('连接出错'); };
}

$('#term-reconnect').addEventListener('click', () => {
  if (TERM.term) TERM.term.reset();
  connectTerminal();
});
$('#term-clear').addEventListener('click', () => { if (TERM.term) TERM.term.clear(); });

/* =========================================================
   设置
   ========================================================= */
async function loadSettings() {
  try {
    const me = await api('/api/auth/me');
    $('#set-user').textContent = me.username;
    $('#set-version').textContent = me.version;
    const panel = await api('/api/system/panel');
    $('#set-root').textContent = panel.file_root;
    $('#set-data').textContent = panel.data_dir;
    $('#set-ttl').textContent = fmtDuration(panel.session_ttl);
  } catch (_err) { /* ignore */ }
  loadSoftware();
}

$('#soft-refresh').addEventListener('click', loadSoftware);

$('#pw-save').addEventListener('click', async () => {
  const oldPw = $('#pw-old').value;
  const newPw = $('#pw-new').value;
  const newPw2 = $('#pw-new2').value;
  if (!oldPw || !newPw) { toast('请填写完整', 'err'); return; }
  if (newPw !== newPw2) { toast('两次输入的新密码不一致', 'err'); return; }
  if (newPw.length < 8) { toast('新密码至少 8 位', 'err'); return; }
  try {
    await api('/api/auth/password', { method: 'POST', body: { old_password: oldPw, new_password: newPw } });
    toast('密码已修改，其他设备会话已失效');
    $('#pw-old').value = $('#pw-new').value = $('#pw-new2').value = '';
  } catch (err) { toast(err.message, 'err'); }
});

/* =========================================================
   插件
   ========================================================= */
const PLUGINS = { list: [] };

function pluginStatusTag(p) {
  if (p.error) return '<span class="tag err">加载失败</span>';
  if (!p.enabled) return '<span class="tag muted">已禁用</span>';
  if (p.loaded) return '<span class="tag ok">运行中</span>';
  return '<span class="tag warn">待重启生效</span>';
}

function renderPlugins() {
  const box = $('#pl-list');
  if (!PLUGINS.list.length) {
    box.innerHTML = '<div class="card empty">还没有安装插件。点右上角「安装插件」上传 zip，或先下载示例插件看看结构。</div>';
    return;
  }
  box.innerHTML = PLUGINS.list.map((p) => {
    const tags = [pluginStatusTag(p)];
    if (p.page) tags.push('<a class="tag info" href="/api/p/' + esc(p.id) + esc(p.page) + '" target="_blank" rel="noreferrer">打开插件页</a>');
    else if (p.has_routes) tags.push('<span class="tag info">/api/p/' + esc(p.id) + '</span>');
    const err = p.error ? '<div class="plugin-error">' + esc(p.error) + '</div>' : '';
    const toggleLabel = p.enabled ? '禁用' : '启用';
    return '<div class="card plugin-card" data-id="' + esc(p.id) + '">'
      + '<div class="plugin-head"><div><h4>' + esc(p.name) + '</h4>'
      + '<div class="plugin-sub">' + esc(p.id) + ' · v' + esc(p.version || '—')
      + (p.author ? ' · ' + esc(p.author) : '') + '</div></div></div>'
      + '<div class="plugin-tags">' + tags.join('') + '</div>'
      + err
      + '<div class="plugin-desc">' + esc(p.description || '（没有填写说明）') + '</div>'
      + '<div class="plugin-actions">'
      + '<button class="btn sm" data-act="toggle">' + toggleLabel + '</button>'
      + '<button class="btn sm" data-act="log">日志</button>'
      + '<button class="btn sm" data-act="health">健康检查</button>'
      + '<button class="btn sm danger" data-act="delete">卸载</button>'
      + '</div></div>';
  }).join('');
}

async function loadPlugins() {
  try {
    const data = await api('/api/plugins');
    PLUGINS.list = data.plugins || [];
    $('#pl-root').textContent = '插件目录：' + data.plugin_root + '　｜　数据目录：' + data.data_root;
    renderPlugins();
    mountPluginNav();
  } catch (err) {
    $('#pl-list').innerHTML = '<div class="card empty">' + esc(err.message) + '</div>';
  }
}

async function waitForRestart() {
  toast('面板正在重启，稍候会自动刷新…');
  await new Promise((resolve) => setTimeout(resolve, 1400));
  const start = Date.now();
  while (Date.now() - start < 45000) {
    try {
      const res = await fetch('/healthz', { cache: 'no-store' });
      if (res.ok) { location.reload(); return; }
    } catch (_err) { /* 重启中连接会被拒绝 */ }
    await new Promise((resolve) => setTimeout(resolve, 900));
  }
  toast('重启等待超时，请手动刷新或检查面板状态', 'err');
}

async function togglePlugin(id, enabled) {
  try {
    await api('/api/plugins/' + encodeURIComponent(id) + '/toggle', { method: 'POST', body: { enabled } });
    toast(enabled ? '已启用，面板即将重启' : '已禁用，面板即将重启');
    waitForRestart();
  } catch (err) { toast(err.message, 'err'); }
}

function showPluginLog(id, plugin) {
  const load = async () => {
    try {
      const data = await api('/api/plugins/' + encodeURIComponent(id) + '/log?lines=300');
      $('#pl-log-body').textContent = data.exists
        ? (data.log || '（日志为空）')
        : '还没有日志文件：' + data.path;
      $('#pl-log-path').textContent = data.path;
    } catch (err) {
      $('#pl-log-body').textContent = err.message;
    }
  };
  openModal({
    title: '插件日志 · ' + ((plugin && plugin.name) || id),
    wide: true,
    body: '<div class="small muted" style="margin-bottom:8px" id="pl-log-path">—</div>'
      + '<div class="code-block" id="pl-log-body" style="max-height:52vh">读取中…</div>',
    footer: [
      { label: '刷新', cls: 'btn', onClick: () => { load(); return false; } },
      { label: '关闭', cls: 'btn primary' }
    ]
  });
  load();
}

async function showPluginHealth(id) {
  try {
    const data = await api('/api/plugins/' + encodeURIComponent(id) + '/health');
    const body = data.supported === false
      ? '<div class="small muted">' + esc(data.message || '该插件没有实现健康检查') + '</div>'
      : '<div class="code-block">' + esc(JSON.stringify(data.result, null, 2)) + '</div>';
    openModal({ title: '健康检查 · ' + id, body, narrow: false, wide: false });
  } catch (err) { toast(err.message, 'err'); }
}

async function deletePlugin(id, plugin) {
  const name = (plugin && plugin.name) || id;
  const ok = await confirmModal('卸载插件', '确定卸载「' + name + '」？\n插件代码目录会被删除，它在 data/plugins/' + id + ' 里的数据会保留。\n卸载后面板需要重启。', '卸载');
  if (!ok) return;
  try {
    await api('/api/plugins/' + encodeURIComponent(id), { method: 'DELETE' });
    toast('已卸载，面板即将重启');
    waitForRestart();
  } catch (err) { toast(err.message, 'err'); }
}

async function uploadPlugin(file, overwrite) {
  const form = new FormData();
  form.append('file', file);
  form.append('overwrite', overwrite ? 'true' : 'false');
  try {
    const res = await api('/api/plugins/install', { method: 'POST', form });
    const name = (res.plugin && res.plugin.name) || file.name;
    toast('插件「' + name + '」安装完成，面板即将重启');
    waitForRestart();
  } catch (err) {
    if (!overwrite && /已存在/.test(err.message)) {
      const ok = await confirmModal('覆盖插件', '已存在同名插件，是否覆盖安装？\n旧版本会备份到 plugins/.trash 目录。', '覆盖安装');
      if (ok) uploadPlugin(file, true);
      return;
    }
    toast(err.message, 'err');
  }
}

$('#pl-refresh').addEventListener('click', loadPlugins);
$('#pl-install').addEventListener('click', () => $('#pl-file').click());
$('#pl-file').addEventListener('change', (ev) => {
  const file = ev.target.files && ev.target.files[0];
  ev.target.value = '';
  if (file) uploadPlugin(file, false);
});
$('#pl-sample').addEventListener('click', () => { location.href = '/api/plugins/sample'; });
$('#pl-restart').addEventListener('click', async () => {
  const ok = await confirmModal('重启面板', '确定重启面板？重启期间约 3-5 秒无法访问。', '重启');
  if (!ok) return;
  try {
    await api('/api/plugins/restart', { method: 'POST' });
    waitForRestart();
  } catch (err) { toast(err.message, 'err'); }
});
$('#pl-list').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-act]');
  if (!btn) return;
  const card = btn.closest('.plugin-card');
  if (!card) return;
  const id = card.dataset.id;
  const plugin = PLUGINS.list.find((p) => p.id === id);
  const act = btn.dataset.act;
  if (act === 'toggle') togglePlugin(id, !(plugin && plugin.enabled));
  else if (act === 'log') showPluginLog(id, plugin);
  else if (act === 'health') showPluginHealth(id);
  else if (act === 'delete') deletePlugin(id, plugin);
});

/* =========================================================
   路由与启动
   ========================================================= */
const VIEW_TITLES = {
  dashboard: '仪表盘', files: '文件管理', sites: '网站管理', services: '系统服务',
  processes: '进程管理', cron: '计划任务', firewall: '防火墙', terminal: '终端',
  plugins: '插件', settings: '设置'
};

const VIEW_LOADERS = {
  files: () => loadFiles(FS.path || ''),
  sites: loadSites,
  services: loadServices,
  processes: loadProcesses,
  cron: loadCron,
  firewall: loadFirewall,
  plugins: loadPlugins,
  settings: loadSettings
};

let currentView = 'dashboard';

function switchView(name) {
  if (!VIEW_TITLES[name]) return;
  currentView = name;
  $$('#nav button').forEach((btn) => btn.classList.toggle('active', btn.dataset.view === name));
  $$('.view').forEach((view) => view.classList.toggle('active', view.id === 'view-' + name));
  $('#page-title').textContent = VIEW_TITLES[name];
  if (name === 'dashboard') {
    startDashboardPolling();
  } else {
    stopDashboardPolling();
  }
  if (name === 'terminal') {
    if (!TERM.started) { TERM.started = true; initTerminal(); }
    else { setTimeout(() => { try { TERM.fit.fit(); } catch (_e) { /* noop */ } }, 100); }
  }
  const loader = VIEW_LOADERS[name];
  if (loader) Promise.resolve().then(loader).catch((err) => toast(err.message, 'err'));
}

$('#nav').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-view]');
  if (btn) switchView(btn.dataset.view);
});

$('#btn-logout').addEventListener('click', async () => {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch (_err) { /* ignore */ }
  location.href = '/login';
});

function tickClock() {
  const now = new Date();
  const p = (v) => String(v).padStart(2, '0');
  $('#top-clock').textContent = `${p(now.getHours())}:${p(now.getMinutes())}:${p(now.getSeconds())}`;
}

async function boot() {
  tickClock();
  setInterval(tickClock, 1000);
  try {
    const me = await api('/api/auth/me');
    $('#side-user').textContent = me.username;
  } catch (_err) { return; }
  switchView('dashboard');
}

boot();

/* =========================================================
   插件页面入口：清单里声明了 page 的插件，侧栏直接给一个入口
   ========================================================= */
function pluginNavIcon() {
  return '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
    + '<path d="M12 3l7 3v6c0 5-3 8-7 9-4-1-7-4-7-9V6z"/><path d="M9 12l2 2 4-4"/></svg>';
}

async function mountPluginNav() {
  try {
    const data = await api('/api/plugins');
    const nav = $('#nav');
    const after = nav && nav.querySelector('[data-view="plugins"]');
    if (!nav || !after) return;
    nav.querySelectorAll('[data-plugin-nav]').forEach((el) => el.remove());
    let anchor = after;
    (data.plugins || []).forEach((p) => {
      if (!p || !p.id) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('data-plugin-nav', p.id);
      btn.style.paddingLeft = '28px';
      btn.title = '打开「' + p.name + '」';
      btn.innerHTML = '<span class="ico">' + pluginNavIcon() + '</span>' + esc(p.name);
      if (!p.enabled || p.error) btn.style.opacity = '.55';
      btn.addEventListener('click', () => {
        if (p.page) {
          location.href = '/api/p/' + encodeURIComponent(p.id) + p.page;
          return;
        }
        location.href = '/static/plugin-ui.html?id=' + encodeURIComponent(p.id);
      });
      anchor.insertAdjacentElement('afterend', btn);
      anchor = btn;
    });
  } catch (_err) { /* 接口不可用时不影响面板本身 */ }
}

mountPluginNav();
