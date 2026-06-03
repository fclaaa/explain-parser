// ─── 状态 ───
let lastResult = null;
let lastEngine = '';
let activeTab = 'analysis';

// ─── ANSI 转 HTML ───
const ANSI_COLORS = {
  '31': '#f85149', '91': '#f85149',
  '33': '#d29922', '93': '#d29922',
  '32': '#3fb950', '92': '#3fb950',
  '36': '#58a6ff', '96': '#58a6ff',
  '35': '#bc8cff', '95': '#bc8cff',
  '0': '#e6edf3', '1': '',  '2': '#8b949e',
};

function ansiToHtml(text) {
  let html = text;
  // 加粗
  html = html.replace(/\x1b\[1m(.*?)\x1b\[0m/g, '<strong>$1</strong>');
  html = html.replace(/\x1b\[1m(.*?)\x1b\[22m/g, '<strong>$1</strong>');
  // 颜色
  html = html.replace(/\x1b\[(3[0-9]|9[0-9]|1)m/g, (m, c) => {
    const color = ANSI_COLORS[c];
    return color ? `<span style="color:${color}">` : '';
  });
  html = html.replace(/\x1b\[0m/g, '</span>');
  html = html.replace(/\x1b\[22m/g, '</span>');
  html = html.replace(/\x1b\[2m([^\x1b]*)\x1b\[0m/g, '<span style="color:#8b949e">$1</span>');
  html = html.replace(/\x1b\[\d+m/g, '');
  return html;
}

// ─── 行数更新 ───
function updateLineCount() {
  const text = document.getElementById('input-area').value;
  const lines = text ? text.split('\n').length : 0;
  document.getElementById('line-count').textContent = lines + ' 行';
}

// ─── 快捷键 ───
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') parse();
});

// ─── 解析 ───
async function parse() {
  const text = document.getElementById('input-area').value.trim();
  if (!text) return;

  setStatus('working', '解析中...');
  document.getElementById('parse-btn').disabled = true;

  try {
    const result = await window.electronAPI.parseExplain(text);
    if (!result.success) {
      showError(result.error);
      return;
    }
    lastResult = result.data;
    lastEngine = result.data.engine || 'Unknown';
    document.getElementById('engine-info').textContent = '引擎: ' + lastEngine;
    renderAnalysis(result.data);
    setStatus('ok', '解析完成');
  } catch (e) {
    showError(e.message);
  } finally {
    document.getElementById('parse-btn').disabled = false;
  }
}

// ─── 渲染分析结果 ───
function renderAnalysis(data) {
  const analysisEl = document.getElementById('analysis-content');
  const rawEl = document.getElementById('raw-content');

  if (data.color_output) {
    // 如果有 ANSI 彩色输出，直接渲染
    analysisEl.innerHTML = ansiToHtml(data.color_output);
  } else if (data.issues) {
    // 结构化渲染
    let html = '';
    html += `<div style="margin-bottom:16px;">`;
    html += `<strong style="font-size:14px;color:var(--accent);">📊 ${data.engine} 执行计划分析</strong>`;
    html += `</div>`;

    // 概览
    const issues = data.issues || [];
    const highCount = issues.filter(i => i.level === 'high').length;
    const warnCount = issues.filter(i => i.level === 'warn').length;
    html += `<div style="display:flex;gap:16px;margin-bottom:16px;">`;
    if (data.summary) {
      if (data.summary.total_stages !== undefined) html += `<span><span style="color:var(--text-dim);">Stage:</span> ${data.summary.total_stages}</span>`;
      if (data.summary.fragments !== undefined) html += `<span><span style="color:var(--text-dim);">Fragment:</span> ${data.summary.fragments}</span>`;
      if (data.summary.total_rows) html += `<span><span style="color:var(--text-dim);">扫描行数:</span> ${data.summary.total_rows.toLocaleString()}</span>`;
      if (data.tables) html += `<span><span style="color:var(--text-dim);">表:</span> ${data.tables.length}</span>`;
    }
    html += `<span><span style="color:var(--text-dim);">问题:</span> <span style="color:${highCount ? 'var(--red)' : 'var(--green)'};">⚠️${highCount}</span> <span style="color:${warnCount ? 'var(--yellow)' : 'var(--text-dim)'};">注意${warnCount}</span></span>`;
    html += `</div>`;

    // 问题列表
    if (issues.length > 0) {
      html += `<div style="margin-bottom:16px;">`;
      html += `<strong style="font-size:13px;color:var(--yellow);">🔍 发现 ${issues.length} 个问题</strong>`;
      html += `<div style="margin-top:8px;">`;
      for (const iss of issues) {
        const tag = iss.level === 'high'
          ? `<span style="background:var(--red);color:#fff;padding:1px 8px;border-radius:3px;font-size:11px;">高危</span>`
          : `<span style="background:var(--yellow);color:#000;padding:1px 8px;border-radius:3px;font-size:11px;">注意</span>`;
        html += `<div style="padding:4px 8px;margin:2px 0;background:var(--bg-card);border-radius:4px;font-size:12px;">${tag} ${iss.msg}</div>`;
      }
      html += `</div></div>`;
    }

    // 表格/列表输出
    if (data.tables && data.tables.length > 0) {
      html += `<strong style="font-size:13px;color:var(--accent);">📋 执行计划明细</strong>`;
      html += `<div style="overflow-x:auto;margin-top:8px;">`;
      html += `<table style="width:100%;border-collapse:collapse;font-size:12px;">`;
      html += `<tr style="background:var(--bg-card);color:var(--text-dim);border-bottom:1px solid var(--border);">`;
      const keys = ['id', 'table', 'type', 'rows', 'key', 'Extra'];
      const labels = {'id':'#','table':'表名','type':'类型','rows':'行数','key':'索引','Extra':'Extra'};
      html += keys.map(k => `<th style="padding:6px 8px;text-align:left;">${labels[k]||k}</th>`).join('');
      html += '</tr>';
      for (const t of data.tables) {
        const typeColor = t.type === 'ALL' ? 'var(--red)' : t.type === 'index' ? 'var(--yellow)' : 'var(--green)';
        html += '<tr style="border-bottom:1px solid var(--border);">';
        html += `<td style="padding:6px 8px;color:var(--text-dim);">${t.id||''}</td>`;
        html += `<td style="padding:6px 8px;font-weight:600;">${t.table||''}</td>`;
        html += `<td style="padding:6px 8px;color:${typeColor};">${t.type||''}</td>`;
        html += `<td style="padding:6px 8px;color:${t.rows > 100000 ? 'var(--red)' : 'var(--text)'};">${(t.rows||0).toLocaleString()}</td>`;
        html += `<td style="padding:6px 8px;color:${t.key ? 'var(--green)' : 'var(--text-dim)'};">${t.key || '—'}</td>`;
        html += `<td style="padding:6px 8px;font-size:11px;color:var(--text-dim);">${(t.Extra||'').slice(0,30)}</td>`;
        html += '</tr>';
      }
      html += '</table></div>';
    }

    // 优化建议
    const suggestions = data.suggestions || (data.issues || [])
      .filter(i => ['全表扫描', 'filesort', 'temporary', '加索引', '加分区'].some(k => i.msg.includes(k)));
    if (suggestions.length > 0) {
      html += `<div style="margin-top:16px;">`;
      html += `<strong style="font-size:13px;color:var(--green);">💡 优化建议</strong>`;
      html += `<div style="margin-top:8px;">`;
      for (const s of suggestions) {
        html += `<div style="padding:4px 8px;margin:2px 0;background:var(--bg-card);border-radius:4px;font-size:12px;color:var(--text-dim);">→ ${s.msg || s}</div>`;
      }
      html += `</div></div>`;
    }

    analysisEl.innerHTML = html;
  } else {
    analysisEl.innerHTML = `<div style="color:var(--text-dim);">解析完成，但结果格式异常。</div>`;
  }

  // 原始 JSON
  rawEl.textContent = JSON.stringify(data, null, 2);

  // 显示 analysis tab
  switchTab('analysis');
  document.getElementById('empty-hint').style.display = 'none';
  analysisEl.style.display = 'block';
}

// ─── Tab 切换 ───
function switchTab(name) {
  activeTab = name;
  document.querySelectorAll('.tab').forEach(t => {
    t.classList.toggle('active', t.dataset.tab === name);
  });
  document.getElementById('analysis-content').style.display = name === 'analysis' ? 'block' : 'none';
  document.getElementById('raw-content').style.display = name === 'raw' ? 'block' : 'none';
}

// ─── 错误 ───
function showError(msg) {
  setStatus('error', '解析失败');
  const analysisEl = document.getElementById('analysis-content');
  analysisEl.innerHTML = `<div style="color:var(--red);">❌ ${msg}</div>`;
  analysisEl.style.display = 'block';
  document.getElementById('empty-hint').style.display = 'none';
}

// ─── 状态 ───
function setStatus(type, text) {
  const dot = document.getElementById('status-dot');
  dot.className = 'dot ' + type;
  document.getElementById('status-text').textContent = text;
}

// ─── 打开文件 ───
async function openFile() {
  const content = await window.electronAPI.openFile();
  if (content !== null) {
    document.getElementById('input-area').value = content;
    updateLineCount();
  }
}

// ─── 保存结果 ───
async function saveResult() {
  const rawEl = document.getElementById('raw-content');
  const content = rawEl.textContent;
  if (!content || content === '{}') return;
  await window.electronAPI.saveResult(content);
}
