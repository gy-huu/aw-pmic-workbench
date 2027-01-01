/* Review renderer shared by the workbench and its read-only standalone materials. */
(() => {
  'use strict';
  const mounts = new WeakMap();
  const array = (x) => (Array.isArray(x) ? x : []);
  const text = (x) => (['string', 'number', 'boolean'].includes(typeof x) ? String(x) : '');
  const when = (v) => {
    if (!text(v)) return '';
    const at = new Date(v);
    return !Number.isFinite(+at) ? text(v) : at.toLocaleString('zh-CN', { hour12: false });
  };
  const states = new Map([
    ['reference', '只读参考'],
    ['delivery', '岗位交付'],
    ['proposed', '待审阅'],
    ['returned', '已退回'],
    ['approved', '已接收材料'],
  ]);
  const modes = new Map([
    ['schematic', '原理图'],
    ['layout', '版图'],
    ['topology', '连接表'],
    ['pinmap', '网名连线'],
  ]);
  function make(tag, cls, label) {
    const el = document.createElement(tag);
    if (cls) el.className = 'cr-' + cls;
    if (label != null) el.textContent = text(label);
    return el;
  }
  function btn(caption, name) {
    const el = make('button', 'btn', caption);
    el.type = 'button';
    el.dataset.review = name;
    return el;
  }
  // Local reading controls are available even when review actions are disabled.
  function expandButton(target, caption = '展开全文') {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'cr-expand';
    button.textContent = caption;
    button.setAttribute('aria-expanded', 'false');
    button.onclick = () => {
      const expanded = target.classList.toggle('cr-expanded');
      button.setAttribute('aria-expanded', String(expanded));
      button.textContent = expanded ? '收起' : caption;
    };
    return button;
  }
  function watchClamps(scope, selector) {
    const nodes = scope.querySelectorAll(selector);
    if (!nodes.length) return;
    // Measure after layout, including when a hidden dialog or older entry becomes visible.
    const observer = new ResizeObserver((entries) => {
      const sizes = entries.map(({ target }) => [target, target.scrollHeight > target.clientHeight + 1]);
      for (const [node, clipped] of sizes) {
        if (node.classList.contains('cr-expanded')) continue;
        const next = node.nextElementSibling;
        if (next?.classList.contains('cr-expand')) {
          if (!clipped) next.remove();
        } else if (clipped) node.after(expandButton(node));
      }
    });
    for (const node of nodes) {
      node.classList.add('cr-clamp');
      observer.observe(node);
    }
    return () => observer.disconnect();
  }
  function characterCount(field) {
    const count = make('span', 'count');
    const update = () => { count.textContent = '当前 ' + field.value.length + ' / 上限 ' + field.maxLength; };
    field.addEventListener('input', update);
    update();
    return count;
  }
  function area(title, cls) {
    const el = make('section', 'card');
    el.classList.add('cr-' + cls);
    el.append(make('h3', 'sectionName', title));
    return el;
  }
  function pair(dl, label, value) {
    if (value !== 0 && !text(value)) return;
    dl.append(make('dt', 'key', label), make('dd', 'value', value));
  }
  function mark(message, tone) {
    const el = make('span', 'badge', message);
    el.dataset.tone = tone;
    return el;
  }
  const rawValue = (v) => (v == null ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v));
  const number = (v) => (Number.isFinite(v) ? String(+v.toPrecision(8)) : '—');

  const sourceTitle = '本机原始文件位置 · 供本地复核检验（仅保存在本机，不随团队同步外发）';
  const sourceFields = [
    ['libCellView', '库 / 单元 / 视图', 240, '如 pmic_lib / buck_core / schematic, layout'],
    ['designPath', '原理图/版图原始路径', 512, '如 /ic/proj/pmic/cds/buck_core 或 D:\\EDA\\pmic\\buck_core'],
    ['wavePath', '原始波形 / PSF 路径', 512, '如 /ic/proj/pmic/sim/psf/tran.tran.tran 或 D:\\sim\\load_step.csv'],
    ['simCondition', '仿真工况 / 工艺角', 240, '如 Spectre tran · TT 27°C VIN=5V ILOAD=0.1A→2A'],
    ['verifyHint', '本地复核检验提示', 500, '如 重点本地复核负载阶跃恢复时间与版图功率管过孔密度'],
  ];
  const sourceText = (v) => typeof v === 'string' ? v.trim() : '';
  // Local annotations are outside the drawing seal. A detail can omit the
  // list's digest, so also snapshot the flat fields (including any filenames).
  function materialSnapshot({ id, rev, sha, geometryHash, localSource, localSourceDigest }) {
    return { id, rev, sha, geometryHash, localSource: { ...localSource }, localSourceDigest };
  }
  function sameLocalSource(snapshot, item, summary = false) {
    if (snapshot.localSourceDigest !== undefined && item.localSourceDigest !== undefined &&
        snapshot.localSourceDigest !== item.localSourceDigest) return false;
    if (summary && item.localSource === undefined) return true;
    const before = snapshot.localSource, after = item.localSource || {};
    return Object.keys(before).length === Object.keys(after).length &&
      Object.keys(before).every((key) => before[key] === after[key]);
  }
  function sameRevision(snapshot, record) {
    return snapshot.id === record.id && snapshot.rev === record.rev && snapshot.sha === record.sha &&
      snapshot.geometryHash === record.geometryHash;
  }
  function sameMaterial(snapshot, record) {
    return sameRevision(snapshot, record) && sameLocalSource(snapshot, record);
  }
  function sourceValue(raw, caption, limit) {
    const value = sourceText(raw);
    // Check control characters before trimming or assigning to a single-line input.
    if (value.length > limit || (typeof raw === 'string' && /\p{Cc}/u.test(raw)))
      throw Error(caption + '不能包含控制字符，长度上限为 ' + limit + ' 字。');
    return value;
  }
  function sourceInputs(source) {
    const group = make('fieldset', 'localFields');
    group.append(make('legend', '', sourceTitle));
    for (const [key, caption, limit, hint] of sourceFields) {
      const label = make('label'), input = make('input');
      Object.assign(input, { name: key, type: 'text', maxLength: limit, placeholder: hint,
        value: sourceText(source?.[key]), autocomplete: 'off', spellcheck: false });
      label.append(make('span', '', caption), input);
      group.append(label);
    }
    return group;
  }
  function collectSource(form, files) {
    const data = {};
    for (const [key, caption, limit] of [...sourceFields, ['geometryFile', '图纸文件名', 240], ['waveFile', '波形文件名', 240]]) {
      const input = form.elements[key];
      const value = sourceValue(input?.type === 'text' ? input.value : files?.[key], caption, limit);
      if (value) data[key] = value;
    }
    return data;
  }
  function downloadTools() {
    if (document.body?.dataset?.edition !== 'pmic') return document.createDocumentFragment();
    const bar = make('nav', 'tools');
    bar.append(make('strong', '', '模板与 Virtuoso / Spectre 导出工具'));
    for (const [label, name] of [
      ['原理图/版图 JSON 模板', 'template_geometry.json'],
      ['仿真波形 CSV 模板', 'template_waveform.csv'],
      ['Virtuoso SKILL 导出脚本', 'virtuoso_export.il'],
      ['Virtuoso Python 转换脚本', 'virtuoso_to_aw.py'],
      ['Spectre 波形转 CSV 脚本', 'spectre_to_aw_csv.py'],
    ]) {
      const link = make('a', '', label);
      link.href = '/eda-tools/' + name;
      link.download = name;
      bar.append(link);
    }
    return bar;
  }
  const attachments = new WeakMap();
  function bindAttachments(form, record, readLocal, sandboxSource = null) {
    const { geometryFile, waveFile } = form.elements;
    const snapshot = materialSnapshot(record), initial = snapshot.localSource;
    const revising = record.id && record.state !== 'approved';
    function attachmentSource() {
      if (form.elements.adoptSketchGeometry?.checked) return sandboxSource;
      const keep = !form.elements.removeDrawings?.checked && (!record.geometry || form.elements.keepDrawings?.checked);
      return keep ? initial : null;
    }
    const drawingKeys = new Set(['designPath', 'libCellView']);
    const waveKeys = new Set(['wavePath', 'simCondition']);
    let defaults = attachmentSource(), geometrySource, companionCSV;
    const fields = sourceInputs(defaults), status = make('p', 'importStatus');
    status.setAttribute('role', 'status');
    geometryFile.closest('.inputline').after(downloadTools(), status, fields);
    for (const [key] of sourceFields) {
      const input = form.elements[key];
      input.dataset.sourceOrigin = 'initial';
      input.addEventListener('input', () => { input.dataset.sourceOrigin = 'manual'; });
    }
    // A JSON replaces the package, while a CSV replaces only its waveform.
    // Keep JSON annotations cached so removing the CSV restores the right source.
    function refreshInitialSource() {
      const drawing = geometryFile.files[0], csv = waveFile.files[0];
      let filled = 0, manualWave = false;
      for (const [key] of sourceFields) {
        const input = form.elements[key];
        const wave = waveKeys.has(key);
        if (input.dataset.sourceOrigin === 'manual') {
          if (wave) manualWave = true;
          continue;
        }
        const replaced = (drawing && (drawingKeys.has(key) || wave)) || (csv && wave);
        // A CSV chosen first always owns its slot. A later matching companion
        // can keep an existing annotation but must never introduce one.
        const paired = csv && companionCSV === csv.name && input.dataset.sourceOrigin === 'auto-geometry';
        if (geometrySource?.[key] != null && (!wave || !csv || paired)) {
          input.value = geometrySource[key];
          input.dataset.sourceOrigin = 'auto-geometry';
          filled++;
        } else {
          input.value = replaced ? '' : sourceText(defaults?.[key]);
          input.dataset.sourceOrigin = 'initial';
        }
      }
      if (status.dataset.tone === 'danger') return;
      status.textContent = manualWave && (csv || drawing)
        ? '已保留波形标注的手动修改，请核对波形路径和仿真工况。'
        : filled ? '已从图纸填入 ' + filled + ' 项本机信息，请核对。' : '';
    }
    // Preloaded checks refer to the proposed sketch or the current record,
    // even before the engineer opts in to that attachment's local paths.
    let originalChecksFor = form.elements.adoptSketchGeometry ? 'adoptSketchGeometry' : 'keepDrawings';
    // In a blank Core 1.3 form, checks can be entered before the initial files.
    // A fork may start with a new independent CSV alongside its own reading.
    const newCore = document.body.dataset.edition !== 'pmic' && !record.id &&
      !sandboxSource && !form.elements.adoptSketchGeometry;
    const firstUploads = new Set();
    if (newCore && !record.geometry) firstUploads.add(geometryFile).add(waveFile);
    else if (newCore && record.basisSha) firstUploads.add(waveFile);
    const checkSelector = '[data-row="checks"] select[name="status"]';
    let reverified;
    function resetChecks() {
      firstUploads.clear();
      originalChecksFor = null;
      if (form.elements.attested) form.elements.attested.checked = false;
      // Preserve notes, but never carry a verdict or its confirmation to different evidence.
      reverified = revising ? new Set() : null;
      for (const check of form.querySelectorAll(checkSelector)) {
        check.value = 'unverified';
        check.dispatchEvent(new Event('input', { bubbles: true }));
      }
    }
    // Checkbox exclusivity is resolved in the proposal form's preceding input event.
    form.addEventListener('change', ({ target }) => {
      if (reverified && target.matches(checkSelector)) {
        if (target.value === 'passed') reverified.add(target);
        else reverified.delete(target);
        return;
      }
      if (['adoptSketchGeometry', 'keepDrawings', 'removeDrawings'].includes(target.name)) {
        defaults = attachmentSource();
        refreshInitialSource();
        if (target.checked && target.name === originalChecksFor) return;
      } else if (target === geometryFile || target === waveFile) {
        if (firstUploads.delete(target) && target.files.length) return;
      } else return;
      resetChecks();
    });
    let pending, selected;
    async function load(file) {
      const raw = await readLocal(geometryFile, 'json');
      let parsed;
      try {
        parsed = JSON.parse(raw.replace(/^\uFEFF/, ''));
      } catch {
        throw Error('图纸 JSON 无法解析，请核对文件。');
      }
      if (parsed?.schema !== 'aw.design.geometry.v1') throw Error('图纸需要 aw.design.geometry.v1 格式。');
      // Keep the drawing seal independent of local annotations and their list digest.
      const { sourceMeta, localSource, localSourceDigest, ...geometry } = parsed;
      const fromFile = (key) => localSource?.[key] ?? sourceMeta?.[key];
      if (geometryFile.files[0] !== file) return;
      const metadata = {};
      for (const [key, caption, limit] of sourceFields) {
        const value = fromFile(key);
        if (form.elements[key].dataset.sourceOrigin !== 'manual' && value != null)
          metadata[key] = sourceValue(value, caption, limit);
      }
      geometrySource = metadata;
      // A drawing-only JSON may explicitly name its companion CSV. Never
      // transfer annotations from an embedded wave, even on a filename match.
      const filename = metadata.wavePath?.split(/[\\/]/).at(-1);
      if (!geometry.wave && /\.csv$/i.test(filename) && (!fromFile('waveFile') || fromFile('waveFile') === filename))
        companionCSV = filename;
      refreshInitialSource();
      return { geometry, waveFile: geometry.wave && fromFile('waveFile') };
    }
    function filePicker(input, action, caption, changed) {
      const label = input.closest('label') || input, row = make('div'), clear = btn('清除选择', action);
      clear.classList.add('mini');
      clear.setAttribute('aria-label', '清除选择 · ' + caption);
      clear.hidden = true;
      label.before(row);
      row.append(label, clear);
      input.onchange = () => {
        clear.hidden = !input.files.length;
        delete form.dataset.waveId;
        changed?.();
      };
      clear.onclick = () => {
        input.value = '';
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        input.focus();
      };
    }
    filePicker(geometryFile, 'clearGeometryFile', '图纸 JSON', () => {
      geometrySource = companionCSV = undefined;
      const error = form.querySelector('#panelError');
      if (error && error.textContent === status.textContent) error.textContent = '';
      const file = geometryFile.files[0];
      selected = file;
      delete status.dataset.tone;
      refreshInitialSource();
      pending = file && load(file).catch((error) => {
        if (file === geometryFile.files[0]) {
          status.textContent = error.message;
          status.dataset.tone = 'danger';
        }
        return { error };
      });
    });
    filePicker(waveFile, 'clearWaveFile', '波形 CSV', () => {
      refreshInitialSource();
      form.querySelector('#waveReceipt')?.replaceChildren();
    });
    attachments.set(form, async () => {
      // A fast submit must wait for the same file that supplied the preview.
      if (selected !== geometryFile.files[0]) geometryFile.onchange();
      const csv = waveFile.files[0], previous = attachmentSource();
      const loading = pending, upload = await loading;
      if (!sameMaterial(snapshot, record)) {
        resetChecks();
        throw Error('材料版本或本机标注已变化，请重新打开并核对。');
      }
      if (loading !== pending || csv !== waveFile.files[0] || previous !== attachmentSource())
        throw Error('图纸或波形选择已变化，请核对后重试。');
      if (upload?.error) throw upload.error;
      // A same-attachment revision must inherit any annotations updated in another window.
      if (revising && previous === initial && !upload && !waveFile.files.length &&
          sourceFields.every(([key]) => form.elements[key].dataset.sourceOrigin === 'initial')) return {};
      const localSource = collectSource(form, {
        geometryFile: geometryFile.files[0]?.name || previous?.geometryFile,
        waveFile: waveFile.files[0]?.name || (upload ? upload.waveFile : previous?.waveFile),
      });
      const passed = [...form.querySelectorAll(checkSelector)].filter((check) => check.value === 'passed');
      const checksReverified = reverified && passed.length && passed.every((check) => reverified.has(check));
      return { geometry: upload?.geometry, localSource, ...(revising ? { expectedLocalSource: initial } : {}),
        ...(checksReverified ? { checksReverified: true } : {}) };
    });
  }
  const readAttachments = (form) => attachments.get(form)();

  function copyPath(path, label) {
    const button = btn('复制路径', 'copyPath');
    button.dataset.action = 'copyPath';
    button.title = '复制' + label;
    button.onclick = async () => {
      try {
        await navigator.clipboard.writeText(path.textContent);
        button.textContent = '已复制';
      } catch {
        // Clipboard permission may be unavailable in an offline document.
        const range = document.createRange();
        range.selectNodeContents(path);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = '已选中，请手动复制';
      }
      setTimeout(() => { button.textContent = '复制路径'; }, 2500);
    };
    return button;
  }
  const hasSource = (record) => record?.origin !== 'peer' && Object.values(record?.localSource || {}).some(sourceText);
  const canMark = (record, update) => record && record.origin !== 'peer' && record.id !== 'TEST' && typeof update === 'function';
  function sourceDetails(record, waveOnly = false) {
    const source = record.origin === 'peer' ? {} : record.localSource || {};
    const dl = make('dl', 'localRows');
    const summary = [hasSource(record) ? '🔒 仅本机' : '附件指纹', !waveOnly && sourceText(source.libCellView), sourceText(source.simCondition)]
      .filter(Boolean).join(' · ');
    let compact = summary.length <= 88;
    function row(label, key, digest) {
      const value = sourceText(source[key]);
      if (!value && !digest) return;
      if (value.length > 48) compact = false;
      const dd = make('dd');
      if (value) {
        const path = key.endsWith('Path'), content = make(path ? 'code' : 'span', '', value);
        dd.append(content);
        if (path) dd.append(copyPath(content, label));
      }
      if (digest) dd.append(make('code', 'fingerprint', 'SHA-256 ' + text(digest).slice(0, 12)));
      dl.append(make('dt', '', label), dd);
    }
    if (!waveOnly) {
      row('原始图纸', 'designPath');
      row('图纸 JSON', 'geometryFile', record.geometry && record.geometryHash);
    }
    row('波形 / PSF', 'wavePath');
    row('波形 CSV', 'waveFile', record.geometry?.wave?.digest);
    if (!waveOnly) row('复核提示', 'verifyHint');
    if (!dl.childElementCount)
      return hasSource(record) ? make('p', 'localSummary', summary) : make('p', 'muted', '尚未标注原始位置。');
    const details = make('details', 'localDetails'), bar = make('summary', 'localSummary', summary);
    bar.title = summary + ' · 展开或收起原始位置';
    // Keep short paths directly copyable. Long paths and notes start folded.
    details.open = compact;
    details.append(bar, dl);
    return details;
  }
  function localPanel(record, title, update, onSaved) {
    const section = make('section', 'localSource'), info = make('div'), status = make('p', 'localStatus');
    const heading = make('div', 'localHead'), edit = btn('✎ 标注/修改原始文件位置', 'editLocalSource');
    status.setAttribute('role', 'status');
    heading.append(make('h3', '', title));
    section.append(heading, info, status);
    let dirty = false, discard;
    function render() {
      info.replaceChildren(sourceDetails(record));
    }
    render();
    if (canMark(record, update)) {
      heading.append(edit);
      edit.onclick = () => {
        const snapshot = materialSnapshot(record), original = snapshot.localSource;
        const form = make('form', 'localEditor'), actions = make('div', 'localActions');
        const cancel = btn('取消', 'cancelLocalSource'), save = btn('保存本机标注', 'saveLocalSource');
        edit.hidden = true;
        status.textContent = '';
        save.type = 'submit';
        actions.append(cancel, save);
        form.append(sourceInputs(original), actions);
        status.before(form);
        form.elements.libCellView.focus();
        form.oninput = () => { dirty = true; };
        function close() {
          dirty = false;
          discard = null;
          form.remove();
          edit.hidden = false;
          edit.focus({ preventScroll: true });
        }
        cancel.onclick = discard = () => { close(); status.textContent = ''; };
        form.onsubmit = async (event) => {
          event.preventDefault();
          if (form.inert) return;
          form.inert = true;
          status.textContent = '';
          try {
            if (!sameMaterial(snapshot, record))
              throw Error('材料或标注已变化，请取消后重新核对。');
            const source = collectSource(form, original);
            const result = await update(record, source);
            if (result === false || result?.ok === false) throw Error(result?.error || '标注保存失败。');
            if (!sameMaterial(snapshot, record)) throw Error('材料已变化，请重新打开并核对保存结果。');
            record.localSource = result?.localSource || source;
            if (result?.localSourceDigest === undefined) delete record.localSourceDigest;
            else record.localSourceDigest = result.localSourceDigest;
            render();
            close();
            status.dataset.tone = result?.warning ? 'danger' : 'success';
            status.setAttribute('role', result?.warning ? 'alert' : 'status');
            status.textContent = result?.warning || '已保存本机标注。';
            onSaved?.(record);
          } catch (error) {
            status.dataset.tone = 'danger';
            status.textContent = error.message || '无法保存，请核对本机标注。';
          } finally {
            form.inert = false;
          }
        };
      };
    }
    return { section, render, hasDraft: () => dirty, discard: () => discard?.() };
  }
  const mayDiscardSource = (panel) => !panel?.hasDraft() || confirm('放弃尚未保存的本机原始文件位置标注？');

  const waveSymbols = new Map([['s', 't'], ['Hz', 'f'], ['°C', 'T'], ['V', 'V'], ['A', 'I']]);
  // Scaled time labels (ms, µs, ns, ps) still use t in the comparison view.
  const waveSymbol = (xUnit) => waveSymbols.get(xUnit) || 't';
  const axisReading = (value, xUnit) => waveSymbol(xUnit) + ' = ' + value + ' ' + xUnit;
  function waveData(wave) {
    const t = array(wave?.t);
    const valid =
      t.length > 1 &&
      t.every((v, i) => Number.isFinite(v) && (!i || v >= t[i - 1])) &&
      t.at(-1) > t[0] &&
      Number.isFinite(t.at(-1) - t[0]);
    const all = array(wave?.series);
    const channels = all.filter(
      (s) => s && Array.isArray(s.values) && s.values.length === t.length && s.values.every(Number.isFinite),
    );
    const xUnit = waveSymbols.has(wave?.unit) ? wave.unit : 's';
    return { t, channels: valid ? channels : [], all, xUnit };
  }

  // Match the CSV importer in column order. The loop summary belongs to this
  // pair even while a different trace is selected for its own bandwidth.
  function loopSource(series) {
    let gain, phase;
    for (const s of series) {
      if (!s) continue;
      if (/^db$/i.test(s.unit) || /db/i.test(s.name)) gain ??= s;
      else if (/^(?:deg|rad|°|phase)$/i.test(s.unit) || /phase|相位/i.test(s.name)) phase ??= s;
    }
    return '环路(' + [text(gain?.name) || '增益通道未知', text(phase?.name)].filter(Boolean).join('/') + ')';
  }
  function waveMetrics(channel, ac, loop) {
    const unit = text(channel.unit);
    const quantity = unit.match(/^(?:[fpnumµμkKMGTP]|meg)?([VA])$/)?.[1];
    const ripple = quantity === 'V' ? 'ΔVpp' : quantity === 'A' ? 'ΔIpp' : '峰峰值';
    const metrics = (rows) => rows.filter(([, value]) => Number.isFinite(value)).map(([label, value, suffix]) =>
      mark(label + ' ' + reading(number(value), suffix), 'blue'));
    const trace = metrics([
      ['稳态均值', channel.steadyMean, unit],
      ['稳态纹波 ' + ripple, channel.steadyRipplePp, unit],
      ['建立时间', channel.settlingTime, 's'],
      [(loop ? text(channel.name) + ' ' : '') + '-3dB 带宽', channel.bandwidth3dBHz, 'Hz'],
    ]);
    const summary = metrics([
      ['DC 增益', ac?.dcGainDb, 'dB'],
      ['UGB', ac?.ugbHz, 'Hz'],
      ['PM', ac?.phaseMarginDeg, '°'],
      ['GM', ac?.gainMarginDb, 'dB'],
    ]);
    if (loop && summary.length) trace.push(make('strong', '', loop));
    return trace.concat(summary);
  }

  function watchPlot(graph, draw) {
    const observer = new ResizeObserver(draw);
    const media = graph.closest('body.cr-offline') && matchMedia('(prefers-color-scheme: light)');
    function detach() {
      observer.disconnect();
      window.removeEventListener('aw-themechange', draw);
      media?.removeEventListener('change', draw);
    }
    try {
      observer.observe(graph);
      window.addEventListener('aw-themechange', draw);
      media?.addEventListener('change', draw);
      return detach;
    } catch (error) {
      detach();
      throw error;
    }
  }

  // Both views use the original horizontal coordinates, including non-uniform samples.
  function plot(graph, ctx, from, to, low, high, xUnit, factor = 1) {
    const w = graph.clientWidth, h = graph.clientHeight;
    if (!w || !h) return;
    const style = getComputedStyle(graph);
    const ink = (key) => style.getPropertyValue('--cr-' + key).trim();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (graph.width !== Math.ceil(w * dpr) || graph.height !== Math.ceil(h * dpr)) {
      graph.width = Math.ceil(w * dpr);
      graph.height = Math.ceil(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = ink('canvas');
    ctx.fillRect(0, 0, w, h);
    const spread = high - low || 1;
    const top = 13, bottom = h - 32, xStart = w < 430 ? 58 : 82, xEnd = w - 19;
    const px = (time) => xStart + (xEnd - xStart) * ((time - from) / (to - from));
    const py = (v) => bottom - (bottom - top) * (high === low ? 0.5 : 0.065 + 0.87 * ((v - low) / spread));
    const timeAt = (x) => x <= xStart ? from : x >= xEnd ? to : from + (x - xStart) / (xEnd - xStart) * (to - from);
    ctx.font = '11px Consolas, monospace';
    ctx.lineWidth = 1;
    ctx.setLineDash([]);
    const line = (a, b, c, d, color) => {
      ctx.strokeStyle = color;
      ctx.beginPath();
      ctx.moveTo(a, b);
      ctx.lineTo(c, d);
      ctx.stroke();
    };
    const labels = w > 600 ? 5 : w > 400 ? 3 : 2;
    const grid = ink('grid');
    ctx.fillStyle = ink('dim');
    for (let i = 0; i <= labels; i++) {
      const x = xStart + ((xEnd - xStart) * i) / labels;
      line(x, top, x, bottom, grid);
      ctx.textAlign = i === 0 ? 'left' : i === labels ? 'right' : 'center';
      ctx.fillText(String(+(timeAt(x) / factor).toPrecision(5)), x, h - 12);
    }
    ctx.textAlign = 'right';
    ctx.fillText(waveSymbol(xUnit) + ' (' + xUnit + ')', xStart - 6, h - 12, xStart - 10);
    const steps = high === low ? 0 : 4;
    for (let i = 0; i <= steps; i++) {
      const v = low + ((high - low) * i) / (steps || 1);
      line(xStart, py(v), xEnd, py(v), grid);
      ctx.fillText(String(+v.toPrecision(5)), xStart - 6, py(v) + 4, xStart - 10);
    }
    function trace(t, values, color, dashed = false, first = 0, last = t.length - 1) {
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.setLineDash(dashed ? [7, 4] : []);
      for (let i = first; i <= last; i++) {
        if (i === first) ctx.moveTo(px(t[i]), py(values[i]));
        else ctx.lineTo(px(t[i]), py(values[i]));
      }
      ctx.stroke();
      ctx.setLineDash([]);
    }
    function cursor(time) {
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 4]);
      line(px(time), top, px(time), bottom, ink('cursor'));
      ctx.setLineDash([]);
    }
    function point(time, value, color, square = false, radius = 4.5) {
      const x = px(time), y = py(value);
      ctx.fillStyle = color;
      ctx.strokeStyle = ink('canvas');
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      if (square) ctx.rect(x - 4, y - 4, 8, 8);
      else ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
    return { timeAt, trace, cursor, point, ink };
  }
  function wavePanel(parent, wave, locate, demand = false, anchor = null, source) {
    const section = area('波形与原始极值', 'wave');
    section.append(source);
    parent.append(section);
    const { t, channels, all, xUnit } = waveData(wave);
    const pmic = document.body.dataset.edition === 'pmic';
    const loop = pmic && wave.acSummary ? loopSource(all) : '';
    const timeAxis = xUnit === 's';
    if (!channels.length) {
      section.append(make('p', 'alert', (timeAxis ? '时间' : '横轴') + '或采样序列不完整，未绘制波形。请核对原始 CSV。'));
      return null;
    }
    const controls = make('div', 'line'),
      sel = make('select', 'select');
    sel.setAttribute('aria-label', '波形通道');
    const title = (s) => [text(s.name) || '未命名通道', text(s.unit)].filter(Boolean).join(' · ');
    channels.forEach((s, i) => sel.add(new Option(title(s), String(i))));
    const minus = btn('−', 'waveOut'),
      plus = btn('＋', 'waveIn'),
      reset = btn(timeAxis ? '全时段' : '全范围', 'waveFit'),
      jump = btn('定位峰值', 'jumpPeak');
    jump.classList.add('cr-jump-peak');
    minus.title = timeAxis ? '缩小时间轴' : '缩小横轴';
    plus.title = timeAxis ? '放大时间轴' : '放大横轴';
    controls.append(sel, minus, plus, reset, jump);
    const count = Number.isSafeInteger(wave.count) && wave.count >= t.length ? wave.count : null;
    const hint =
      (count ? '原始 ' + count + ' 点，' : '') +
      '视图 ' +
      t.length +
      ' 点' + (timeAxis ? ' · 时间单位 s。' : ' · 横轴单位 ' + xUnit + '。') +
      (count && count > t.length ? '曲线为选取的样本，极值采用源数据。' : '') +
      (channels.length < all.length ? ' 部分通道数据不完整，未显示。' : '');
    section.append(controls, make('p', 'muted', hint));
    const board = make('div', 'plot'),
      graph = make('canvas', 'trace'),
      slider = make('input', 'range'),
      read = make('output', 'sample');
    graph.setAttribute('aria-label', '选定通道波形。点击读取最近的采样点。');
    slider.type = 'range';
    slider.min = '0';
    slider.max = String(t.length - 1);
    slider.step = '1';
    slider.setAttribute('aria-label', '波形采样位置');
    const point = btn('标记此采样点', 'sample');
    if (!locate) point.hidden = true;
    const foot = make('div', 'line');
    foot.append(read, point);
    const values = make('div', 'extremes'), metrics = make('p', 'line'), multi = make('div', 'multi-readout');
    metrics.classList.add('cr-wave-metrics');
    board.append(graph, slider, foot, multi);
    section.append(values, metrics, board);
    if (wave.digest) section.append(make('p', 'hash', 'CSV SHA-256　' + text(wave.digest)));
    const ctx = graph.getContext('2d');
    if (!ctx) throw Error('无法创建波形画布，请检查浏览器的 Canvas 2D 支持。');
    let channel, shared,
      initialized = false,
      index = 0,
      first = 0,
      last = t.length - 1,
      axes;
    const unit = () => (text(channel.unit) ? ' ' + text(channel.unit) : '');
    const sampleText = () => title(channel) + '　' + axisReading(t[index], xUnit) + '　' + channel.values[index] + unit();
    function update() {
      slider.value = String(index);
      slider.setAttribute('aria-valuetext', sampleText());
      read.textContent = axisReading(number(t[index]), xUnit) + '　' + number(channel.values[index]) + unit();
      read.title = sampleText();
      multi.textContent = shared.map((s) =>
        [text(s.name) || '未命名通道', number(s.values[index]), text(s.unit)].filter(Boolean).join(' ')
      ).join(' · ');
      minus.disabled = reset.disabled = first === 0 && last === t.length - 1;
      plus.disabled = last - first <= 1;
      let low = Infinity,
        high = -Infinity;
      for (let i = first; i <= last; i++) {
        low = Math.min(low, channel.values[i]);
        high = Math.max(high, channel.values[i]);
      }
      axes = plot(graph, ctx, t[first], t[last], low, high, xUnit);
      if (!axes) return;
      axes.trace(t, channel.values, axes.ink('trace'), false, first, last);
      axes.cursor(t[index]);
      axes.point(t[index], channel.values[index], axes.ink('cursor'));
    }
    function shift(requested) {
      const length = Math.min(t.length - 1, Math.max(1, requested));
      first = Math.max(0, Math.min(t.length - 1 - length, index - Math.floor(length / 2)));
      last = first + length;
      if (t[first] === t[last]) {
        first = 0;
        last = t.length - 1;
      }
      update();
    }
    function position(i) {
      index = i;
      if (i < first || i > last) shift(last - first);
      else update();
    }
    function choose() {
      channel = channels[Number(sel.value)];
      shared = pmic ? channels.slice(0, 8) : channels.slice(0, 6);
      if (!shared.includes(channel)) shared[shared.length - 1] = channel;
      values.replaceChildren();
      metrics.replaceChildren(...waveMetrics(channel, wave.acSummary, loop));
      metrics.hidden = !metrics.childElementCount;
      let peak = -1;
      for (const [title, kind, key] of [
        ['最小值', 'min', 'atMin'],
        ['最大值', 'max', 'atMax'],
        ['末值', 'final', null],
      ]) {
        const value = channel[kind],
          time = key ? channel[key] : t.at(-1);
        const i =
          Number.isFinite(value) && Number.isFinite(time)
            ? t.findIndex((v, n) => v === time && channel.values[n] === value)
            : -1;
        const b = btn('', kind);
        const label = Number.isFinite(value) ? number(value) + unit() : '未提供';
        const at = Number.isFinite(time) ? axisReading(time, xUnit) : timeAxis ? '时刻未提供' : '横坐标未提供';
        b.append(make('small', 'muted', title), make('strong', 'readout', label), make('small', 'at', at));
        b.disabled = i < 0;
        b.title = [
          title,
          Number.isFinite(value) ? String(value) + unit() : '未提供',
          at,
          i < 0 ? '当前视图无此原始采样点' : '定位该样本',
        ].join('　');
        b.onclick = () => {
          position(i);
          if (demand) locate('波形 · ' + title + ' · ' + sampleText(), {
            mode: 'wave', signal: text(channel.name), extreme: kind, time, value, unit: text(channel.unit),
          });
        };
        values.append(b);
        if (kind === 'max') peak = i;
      }
      jump.disabled = peak < 0;
      jump.title = peak < 0 ? '当前视图无此原始采样点' : '定位当前通道的最大值';
      jump.onclick = () => position(peak);
      if (!initialized) {
        index = peak < 0 ? 0 : peak;
        initialized = true;
      }
      update();
    }
    sel.onchange = choose;
    slider.oninput = () => position(Number(slider.value));
    minus.onclick = () => shift((last - first) * 2);
    plus.onclick = () => shift(Math.ceil((last - first) / 2));
    reset.onclick = () => shift(t.length - 1);
    graph.onclick = (e) => {
      if (!axes) return;
      const v = axes.timeAt(e.clientX - graph.getBoundingClientRect().left);
      let a = first,
        b = last;
      while (a < b) {
        const m = Math.floor((a + b) / 2);
        if (t[m] < v) a = m + 1;
        else b = m;
      }
      position(a > first && v - t[a - 1] <= t[a] - v ? a - 1 : a);
    };
    if (locate) point.onclick = () => locate('波形 · ' + sampleText(), {
      mode: 'wave', signal: text(channel.name), time: t[index], value: channel.values[index], unit: text(channel.unit),
    });
    choose();
    if (anchor?.mode === 'wave') {
      const chosen = channels.findIndex((s) => s.name === anchor.signal);
      if (chosen >= 0 && t.includes(anchor.time)) {
        sel.value = String(chosen);
        choose();
        position(t.indexOf(anchor.time));
        section.scrollIntoView({ block: 'center' });
      }
    }
    return watchPlot(graph, update);
  }

  function ci(tag, cls, label) {
    const node = make(tag, '', label);
    node.className = 'ci-' + cls;
    if (tag === 'button') node.type = 'button';
    return node;
  }
  const version = (record) => record?.major ? 'V' + text(record.major) : '';
  const baseSha = (d) => d.state === 'sandbox' ? d.baseHash || d.basisSha || d.comparison?.baseSha : d.baseHash;
  const reading = (value, unit) => rawValue(value) + (unit && value != null ? ' ' + text(unit) : '');
  const delta = (from, to, unit) => {
    const change = to - from;
    return Number.isFinite(change) ? 'Δ ' + (change > 0 ? '+' : '') + reading(number(change), unit) : 'Δ —';
  };

  // Interpolate only between samples of the same trace. Different sample grids do not
  // justify pairing by index, and a shorter recording has no value outside its window.
  function valueAt({ t, values }, time) {
    if (time < t[0] || time > t.at(-1)) return;
    let a = 0, b = t.length - 1;
    while (a < b) {
      const mid = (a + b) >> 1;
      if (t[mid] < time) a = mid + 1;
      else b = mid;
    }
    if (time === t[a]) return values[a];
    const u = (time - t[a - 1]) / (t[a] - t[a - 1]);
    return values[a - 1] * (1 - u) + values[a] * u;
  }

  function comparisonWaves(records) {
    return records.map(({ record, side }) => {
      const { t, channels, xUnit } = waveData(record.geometry?.wave);
      const signals = new Map();
      for (const channel of channels) {
        if (!channel.name) continue;
        // Neither the selector nor the plot may silently pick one of two namesakes.
        signals.set(channel.name, signals.has(channel.name) ? null : { ...channel, unit: text(channel.unit), xUnit });
      }
      const label = record.state === 'sandbox' ? '沙盒 r' + text(record.rev) : version(record);
      return { t, signals, side, label: label || (side === 'base' ? '基线' : '本版') };
    });
  }
  function differentUnits(base, current) {
    if (base.unit !== current.unit) return [base.unit || '未标', current.unit || '未标'];
    if (base.xUnit !== current.xUnit) return [base.xUnit, current.xUnit];
  }
  function compareWave(parent, data, signal, sandbox = false) {
    const current = data.at(-1).signals, base = data[0].signals;
    const name = signal || [...current.keys()].find((s) => current.get(s) && base.get(s)) ||
      current.keys().next().value || base.keys().next().value;
    const traces = [];
    for (const { t, signals, side, label } of data) {
      const channel = signals.get(name);
      if (!channel) continue;
      const { values, unit, xUnit } = channel;
      const min = Number.isFinite(channel.min) ? channel.min : values.reduce((a, b) => Math.min(a, b));
      const atMin = Number.isFinite(channel.atMin) ? channel.atMin : t[values.indexOf(min)];
      const max = Number.isFinite(channel.max) ? channel.max : values.reduce((a, b) => Math.max(a, b));
      const atMax = Number.isFinite(channel.atMax) ? channel.atMax : t[values.indexOf(max)];
      const final = Number.isFinite(channel.final) ? channel.final : values.at(-1);
      traces.push({ t, values, xUnit, unit, min, atMin, max, atMax, final, side, label });
    }
    if (!traces.length) {
      parent.append(ci('p', 'fallback', '没有可唯一匹配的有效波形，请核对信号名和原始数据。'));
      return;
    }
    const { unit, xUnit } = traces.at(-1);
    if (traces.length === 2 && differentUnits(...traces)) {
      traces.shift();
      parent.append(ci('p', 'notice', '两版单位不一致，仅显示本版，未换算差值。'));
    } else if (data.length === 2 && traces.length === 1) {
      parent.append(ci('p', 'notice', '缺少可配对的同名波形，仅显示' +
        (traces[0].side === 'base' ? '基线' : '本版') + '。'));
    }
    const from = Math.min(...traces.map((s) => s.t[0])), to = Math.max(...traces.map((s) => s.t.at(-1)));
    const extent = Math.max(Math.abs(from), Math.abs(to));
    const [factor, label] = xUnit === 's'
      ? [[1, 's'], [1e-3, 'ms'], [1e-6, 'µs'], [1e-9, 'ns'], [1e-12, 'ps']].find(([k]) => extent >= k) || [1, 's']
      : [1, xUnit];
    const coordinate = (value) => axisReading(number(value / factor), label);
    const outside = xUnit === 's' ? '超出时间窗' : '超出横轴范围';
    const box = ci('figure', 'plot'), legend = ci('figcaption', 'legend');
    const canvas = ci('canvas', 'wave'), readout = ci('output', 'cursor');
    const hint = '移动指针、轻触波形或用方向键读数 · 样点之间按直线插值' + (xUnit === 's' ? '' : ' · 横轴单位 ' + xUnit);
    canvas.tabIndex = 0;
    canvas.setAttribute('aria-label', name + ' 波形，基线虚线，本版实线。用左右方向键移动游标。');
    legend.append(ci('strong', 'signal', name + (unit ? ' (' + unit + ')' : '')));
    for (const trace of traces)
      legend.append(ci('span', trace.side, (trace.side === 'base' ? '基线 ' : '本版 ') + trace.label));
    readout.textContent = hint;
    box.append(legend, canvas, readout);
    parent.append(box);
    function metric(key, title, at) {
      const row = ci('div', 'stat');
      row.append(ci('span', 'metric', title));
      for (const trace of traces) {
        const time = at ? trace[at] : trace.t.at(-1);
        const cell = ci('span', trace.side, trace.label + '  ' + reading(number(trace[key]), unit));
        if (Number.isFinite(time)) cell.append(ci('small', 'time', coordinate(time)));
        row.append(cell);
      }
      if (traces.length === 2) row.append(ci('b', 'delta', delta(traces[0][key], traces[1][key], unit)));
      return row;
    }
    // The sandbox also compares minima. Only peaks and final values have plot markers.
    if (sandbox && traces.length === 2) parent.append(metric('min', '最小值', 'atMin'));
    const stats = ci('div', 'stats');
    stats.append(metric('max', '● 峰值', 'atMax'), metric('final', '■ 末值'));
    parent.append(stats);
    let low = Infinity, high = -Infinity;
    for (const trace of traces) {
      low = Math.min(low, trace.max, trace.final);
      high = Math.max(high, trace.max, trace.final);
      for (const value of trace.values) {
        low = Math.min(low, value);
        high = Math.max(high, value);
      }
    }
    let ctx, axes, time;
    function draw() {
      axes = plot(canvas, ctx, from, to, low, high, label, factor);
      if (!axes) return;
      if (time != null) axes.cursor(time);
      const values = [];
      // Draw dashes last so both colors remain visible even on coincident segments.
      for (const trace of [...traces].reverse()) {
        const base = trace.side === 'base';
        axes.trace(trace.t, trace.values, axes.ink(base ? 'blue' : 'trace'), base);
      }
      for (const trace of traces) {
        const color = axes.ink(trace.side === 'base' ? 'blue' : 'trace');
        if (trace.atMax >= trace.t[0] && trace.atMax <= trace.t.at(-1)) {
          const overlap = trace.atMax === trace.t.at(-1) && trace.max === trace.final;
          axes.point(trace.atMax, trace.max, color, false, overlap ? 7 : 4.5);
        }
        axes.point(trace.t.at(-1), trace.final, color, true);
        if (time == null) continue;
        const value = valueAt(trace, time);
        if (Number.isFinite(value)) axes.point(time, value, color);
        values.push(value);
      }
      if (time == null) {
        readout.textContent = hint;
        return;
      }
      readout.replaceChildren(ci('span', 'time', coordinate(time)));
      traces.forEach((trace, i) => readout.append(ci('span', trace.side,
        trace.label + '  ' + (Number.isFinite(values[i]) ? reading(number(values[i]), unit) : outside))));
      if (values.length === 2) readout.append(ci('b', 'delta', delta(values[0], values[1], unit)));
      if (traces.some((s, i) => Number.isFinite(values[i]) && !s.t.includes(time)))
        readout.append(ci('small', 'hint', '线性插值'));
    }
    const events = new AbortController();
    const on = (type, handler) => canvas.addEventListener(type, handler, { signal: events.signal });
    function probe(e) {
      if (!axes) return;
      const rect = canvas.getBoundingClientRect();
      time = axes.timeAt((e.clientX - rect.left) * canvas.clientWidth / rect.width);
      draw();
    }
    try {
      ctx = canvas.getContext('2d');
      if (!ctx || !Number.isFinite(to - from) || !Number.isFinite(high - low)) throw Error();
      draw();
      on('pointerdown', probe);
      on('pointermove', probe);
      on('pointerleave', (e) => {
        if (e.pointerType === 'mouse') {
          time = null;
          draw();
        }
      });
      on('keydown', (e) => {
        if (e.key === 'Home') time = from;
        else if (e.key === 'End') time = to;
        else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          const step = (to - from) / 100;
          time = Math.min(to, Math.max(from, (time ?? from) + (e.key === 'ArrowRight' ? step : -step)));
        } else return;
        e.preventDefault();
        draw();
      });
      const stop = watchPlot(canvas, draw);
      return () => { events.abort(); stop(); };
    } catch {
      events.abort();
      canvas.remove();
      readout.replaceWith(ci('p', 'fallback', '无法绘制波形，以下为材料中的峰值和末值。'));
    }
  }

  // core_delta labels local fields as "object · parameter", or "owner/child · field".
  // Resolve only names present in the supplied materials, never by geometric proximity.
  function targetResolver(records) {
    const pmic = document.body.dataset.edition === 'pmic';
    const objects = new Map(), channels = new Set();
    for (const { record } of records) {
      const g = record.geometry;
      for (const channel of array(g?.wave?.series)) if (channel?.name) channels.add(text(channel.name));
      for (const mode of ['schematic', 'layout']) {
        if (!g?.[mode]) continue;
        if (!objects.has(mode)) objects.set(mode, new Map());
        const ids = objects.get(mode);
        function remember(o, owner) {
          const id = text(o?.id) || text(o?.name);
          if (!id) return;
          const fullId = owner && !id.startsWith(owner + '/') ? owner + '/' + id : id;
          ids.set(fullId, fullId);
          // Older records can refer to a bare child id. Prefer an explicit
          // top-level match, otherwise use the first child with that id.
          const bare = owner ? fullId.slice(owner.length + 1) : id;
          if (bare && !ids.has(bare)) ids.set(bare, fullId);
          if (o.name && !ids.has(text(o.name))) ids.set(text(o.name), fullId);
        }
        for (const shape of array(g[mode].shapes)) remember(shape, text(shape?.owner));
        for (const item of array(g[mode].instances)) {
          remember(item);
          for (const shape of array(item?.shapes)) remember(shape, text(item?.id) || text(item?.name));
        }
      }
    }
    return (row) => {
      const name = text(row.name ?? row.label);
      const group = [row.group, row.mode, row.view, row.kind].map(text).join(' ');
      if (row.kind === 'check' || /核验记录/.test(group)) return { group: '核验记录' };
      const key = name.split(' · ')[0].replace(/^(?:name|id)\((?:str|int)\) /, '');
      let mode = /版图|layout/i.test(group) ? 'layout' : /原理图|schematic/i.test(group) ? 'schematic' : '';
      const signal = text(row.signal) || (channels.has(key) ? key :
        pmic ? '' : [...channels].find((s) => name.startsWith(s + ' ')));
      if (row.signal || /波形|wave/i.test(group) || (signal && !mode && row.objectId == null))
        return { mode: 'wave', signal: signal || (name.includes(' · ') ? key : '') };
      const parts = key.split('/');
      const candidates = row.objectId != null ? [text(row.objectId)] :
        [key, parts[0], key.split(/[\s.:：]/)[0]];
      for (const id of candidates) {
        if (!id) continue;
        for (const code of mode ? [mode] : objects.keys()) {
          const match = objects.get(code)?.get(id);
          if (match) return { mode: code, objectId: match };
        }
      }
      if (!mode) mode = objects.keys().next().value;
      return { mode, objectId: text(row.objectId) };
    };
  }

  function compareDrawing(parent, records, { mode, objectId }, row) {
    const available = records.filter(({ record }) => record.geometry?.[mode]);
    if (!available.length || !window.DesignView?.mount) {
      parent.append(ci('p', 'fallback', '没有可显示的' + (modes.get(mode) || '图纸') + '，请核对上方的变更记录。'));
      return;
    }
    if (available.length < records.length)
      parent.append(ci('p', 'notice', '仅' + (available[0].side === 'base' ? '基线' : '本版') + '提供了此视图。'));
    const pair = ci('div', 'pair'), tools = ci('div', 'tools');
    const units = available.map(({ record: { geometry: g } }) => text(g[mode].unit || g.unit));
    const synced = available.length === 2 && units[0] === units[1];
    tools.append(ci('span', 'hint', modes.get(mode) + ' · ' +
      (synced ? '同步缩放 · ' : available.length === 2 ? '单位不同，独立缩放 · ' : '') +
      '拖动平移'));
    pair.classList.toggle('ci-single', available.length === 1);
    parent.append(tools, pair);
    const panes = available.map(({ side, record }) => {
      const frame = ci('figure', 'frame'), caption = ci('figcaption', 'caption'), pane = ci('div', 'pane');
      pane.dataset.side = side;
      const value = row ? reading(side === 'base' ? row.before : row.after ?? row.value, row.unit) : 'r' + text(record.rev);
      const hint = ci('span', 'hint', value.length <= 24 ? value : modes.get(mode));
      hint.title = value;
      caption.append(ci('b', side, (side === 'base' ? '基线 ' : '本版 ') + version(record)), hint);
      frame.append(caption, pane);
      pair.append(frame);
      return { pane, geometry: record.geometry };
    });
    const viewers = [];
    const detach = () => viewers.splice(0).forEach((v) => v.destroy());
    try {
      for (const { pane, geometry } of panes) {
        if (geometry.schema !== 'aw.design.geometry.v1') throw Error();
        viewers.push(window.DesignView.mount(pane, geometry, {
          mode, compact: true, focusId: objectId || undefined, syncWith: synced ? viewers[0] : undefined,
        }));
      }
      if (objectId && pair.querySelector('.dv-root[data-selected-id]')) {
        const locate = ci('button', 'locate', '定位改动');
        locate.onclick = () => viewers.forEach((v) => v.select(objectId));
        tools.append(locate);
      }
      return detach;
    } catch {
      detach();
      tools.remove();
      pair.replaceWith(ci('p', 'fallback', '无法绘制' + modes.get(mode) + '，请核对上方的变更记录或打开完整审阅。'));
    }
  }

  // A sandbox can reference a drawing without a computed list of changed fields.
  function sandboxComparison(parent, current, loadBase) {
    const section = area('本机稿与基线对照', 'sandboxCompare');
    const status = make('p', 'muted', '正在读取基线…');
    section.append(status);
    parent.append(section);
    let release, disposed = false;
    async function show() {
      const base = await loadBase();
      if (disposed) return;
      if (!base || base.sha !== baseSha(current) || base.projectId !== current.projectId) {
        status.textContent = '未找到指纹匹配的基线附件，仅显示本机稿。';
        return;
      }
      const records = [{ side: 'base', record: base }, { side: 'current', record: current }];
      const waves = comparisonWaves(records);
      const signals = new Set([...waves[1].signals.keys(), ...waves[0].signals.keys()]);
      const views = [];
      for (const signal of signals) {
        const [before, after] = waves.map((wave) => wave.signals.get(signal));
        if (!before && !after) continue;
        const mismatch = before && after && differentUnits(before, after);
        const status = !before ? '仅本版' : !after ? '仅基线' : mismatch
          ? '单位不同 · ' + mismatch.join('/') : '可叠加 · ' + (after.unit || '未标单位');
        views.push({ mode: 'wave', signal, status, comparable: !!(before && after && !mismatch) });
      }
      views.sort((a, b) => Number(b.comparable) - Number(a.comparable));
      for (const mode of ['schematic', 'layout'])
        if (current.geometry[mode] && base.geometry?.[mode]) views.push({ mode });
      if (!views.length) {
        status.textContent = '两版没有同名波形或相同类型的图纸可对照。';
        return;
      }
      const select = make('select', 'select'), detail = ci('div', 'root');
      select.setAttribute('aria-label', '选择基线对照内容');
      const groups = new Map();
      views.forEach(({ mode, signal, status, comparable }, i) => {
        if (!signal) {
          select.add(new Option(modes.get(mode) + '并排对照', String(i)));
          return;
        }
        // Group headings keep compatibility visible in native dropdowns while
        // retaining the short, selectable channel labels in the closed control.
        if (!groups.has(status)) {
          const group = make('optgroup');
          group.label = status;
          groups.set(status, group);
          select.append(group);
        }
        const label = (comparable ? '波形叠加 · ' : '波形 · ') + signal;
        const option = new Option(label + ' · ' + status, String(i));
        option.label = label;
        groups.get(status).append(option);
      });
      const compatibility = make('span', 'compatibility');
      status.textContent = ['基线', base.subject, version(base), 'r' + base.rev, states.get(base.state), base.sha.slice(0, 12)]
        .filter(Boolean).join(' · ');
      section.append(select, compatibility, detail);
      select.onchange = () => {
        release?.();
        detail.replaceChildren();
        const view = views[Number(select.value)];
        compatibility.textContent = view.status || '';
        release = view.mode === 'wave' ? compareWave(detail, waves, view.signal, true) : compareDrawing(detail, records, view);
      };
      select.onchange();
    }
    show().catch(() => {
      if (!disposed) status.textContent = '暂时无法读取基线附件，仅显示本机稿。';
    });
    return () => { disposed = true; release?.(); };
  }

  function inspect(host, { current, base, focus: initial, onClose, onBack, onFull, updateLocalSource, onSourceChange,
    backLabel = '← 返回知识', fullLabel = '打开完整审阅 ↗' } = {}) {
    if (!host || !current || typeof current !== 'object') throw Error('缺少对照材料。');
    mounts.get(host)?.destroy();
    const comparison = current.comparison?.baseSha === baseSha(current) ? current.comparison : null;
    const rows = array(comparison ? comparison.rows : current.changes);
    const wrongBase = base?.sha && baseSha(current) && base.sha !== baseSha(current);
    if (wrongBase) base = null;
    const records = [{ side: 'current', record: current }];
    if (base) records.unshift({ side: 'base', record: base });
    const sources = make('div', 'localCompare'), panels = [];
    if (records.some(({ record }) => hasSource(record) || canMark(record, updateLocalSource))) {
      for (const { side, record } of records) {
        const title = side === 'base' ? '基线原始位置' : '本版原始位置';
        const panel = localPanel(record, title, updateLocalSource, onSourceChange);
        panels.push(panel);
        sources.append(panel.section);
      }
    }
    const resolve = targetResolver(records);
    const targets = rows.map((row) => resolve(row || {}));
    const root = ci('section', 'root'), head = ci('header', 'head'), intro = ci('div', 'intro');
    const versionLine = [version(base) || version({ major: comparison?.baseMajor }), version(current)]
      .filter(Boolean).join(' → ');
    intro.append(ci('h2', 'title', current.subject || current.title || '图纸对照'),
      ci('span', 'version', versionLine), ci('code', 'sha', text(current.sha).slice(0, 12)),
      ci('span', 'state', states.get(current.state) || text(current.state) || '状态待核'));
    if (typeof onBack === 'function') head.append(ci('button', 'back', backLabel));
    const close = ci('button', 'close', '×');
    close.setAttribute('aria-label', '关闭对照');
    close.title = '关闭对照（Esc）';
    close.dataset.do = 'closeDrawer';
    head.append(intro, close);
    const nav = ci('div', 'nav'), list = ci('div', 'list'), count = ci('span', 'count');
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', '改动列表');
    const prev = ci('button', 'prev', '‹'), next = ci('button', 'next', '›');
    prev.setAttribute('aria-label', '上一项改动');
    next.setAttribute('aria-label', '下一项改动');
    const buttons = rows.map((item, i) => {
      const name = text(item?.name ?? item?.label) || '改动 ' + (i + 1);
      const b = ci('button', 'row', name);
      b.title = [targets[i].group || item?.group, name].filter(Boolean).join(' · ');
      b.dataset.index = i;
      b.dataset.mode = targets[i].mode || 'text';
      list.append(b);
      return b;
    });
    nav.append(list, prev, count, next);
    nav.hidden = !rows.length;
    const detail = ci('div', 'detail'), foot = ci('footer', 'foot');
    const full = ci('button', 'full', fullLabel);
    if (typeof onFull !== 'function') {
      full.dataset.do = 'reviewOpen';
      full.dataset.key = text(current.id);
    }
    foot.append(ci('span', 'hint', [current.sourceJob, current.title || '图纸对照'].filter(Boolean).join(' · ')), full);
    root.append(head, nav, detail, foot);
    host.replaceChildren(root);
    let index = -1, release, stopClamps, closeRecord, disposed = false;
    // The shell handles reviewOpen (or supplies onFull). An independent host can
    // still open a read-only record without adding navigation or review actions.
    function showRecord() {
      if (closeRecord) return;
      const panel = ci('dialog', 'record');
      panel.setAttribute('aria-label', '完整审阅');
      host.append(panel);
      let record;
      closeRecord = () => {
        record?.destroy();
        panel.close();
        panel.remove();
        closeRecord = null;
        if (!disposed) full.focus({ preventScroll: true });
      };
      panel.oncancel = (e) => { e.preventDefault(); closeRecord(); };
      try {
        record = render(panel, current, { close: closeRecord, loadBase: () => base }, false);
        panel.showModal();
      } catch {
        closeRecord();
        detail.append(ci('p', 'fallback', '完整审阅暂不可用，请核对上方的变更记录。'));
      }
    }
    function destroy() {
      if (disposed) return;
      disposed = true;
      closeRecord?.();
      stopClamps?.();
      release?.();
      release = null;
      root.removeEventListener('click', click);
      root.replaceChildren();
      root.remove();
      mounts.delete(host);
    }
    function focus(f) {
      if (disposed) return;
      stopClamps?.();
      stopClamps = null;
      release?.();
      release = null;
      const name = text(f?.name), id = text(f?.objectId), signal = text(f?.signal);
      if (Number.isInteger(f?.index) && rows[f.index]) index = f.index;
      else if (name) index = rows.findIndex((r) => text(r?.name ?? r?.label) === name);
      else if (id) {
        const selected = resolve(f);
        index = targets.findIndex((target) => target.objectId === selected.objectId && target.mode === selected.mode);
      } else if (signal) index = targets.findIndex((target) => target.signal === signal);
      else index = rows.length ? 0 : -1;
      const row = rows[index] || { name: name || id || signal, objectId: id || undefined, mode: f?.mode, signal };
      const target = targets[index] || resolve(row);
      buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(i === index)));
      const active = buttons[index];
      if (active) list.scrollLeft = active.offsetLeft - (list.clientWidth - active.offsetWidth) / 2;
      count.textContent = (index + 1) + ' / ' + rows.length;
      prev.disabled = next.disabled = rows.length < 2;
      detail.replaceChildren();
      detail.scrollTop = 0;
      if (sources.childElementCount) detail.append(sources);
      if (index < 0 && !row.name) {
        detail.append(ci('p', 'notice', '暂无可展示的改动，完整审阅中可查看材料与核验记录。'));
        return;
      }
      const title = ci('div', 'subject');
      title.append(ci('h3', 'name', row.name ?? row.label), ci('span', 'group', target.group || row.group || modes.get(target.mode) ||
        (target.mode === 'wave' ? '波形' : '申报变更')));
      const badges = ci('div', 'values');
      const before = reading(row.before, row.unit), after = reading(row.after ?? row.value, row.unit);
      const length = Math.max(before.length, after.length);
      badges.dataset.valTier = length <= 10 ? 'sm' : length <= 18 ? 'md' : length <= 32 ? 'lg' : 'xl';
      badges.classList.toggle('ci-long', [row.before, row.after ?? row.value].some((v) => rawValue(v).length > 16));
      function badge(side, value) {
        const box = ci('div', 'badge'), label = ci('span', side, value);
        if (value.length > 72) label.classList.add('cr-clamp');
        box.append(label);
        return box;
      }
      badges.append(badge('before', before), ci('span', 'arrow', '→'), badge('after', after));
      detail.append(title, badges);
      if (!base) detail.append(ci('p', 'notice', wrongBase
        ? '基线指纹不匹配，仅显示本版附件。' : '未载入基线附件，仅显示本版。'));
      try {
        if (target.mode === 'wave') release = compareWave(detail, comparisonWaves(records), target.signal);
        else if (target.mode) release = compareDrawing(detail, records, target, row);
      } catch {
        detail.append(ci('p', 'fallback', '视图不可用，请核对变更记录。'));
      }
      const note = row.why || row.detail || row.note;
      if (note) {
        const box = ci('div', 'explanation');
        box.append(ci('p', 'note', note));
        detail.append(box);
      }
      stopClamps = watchClamps(detail, '.ci-note, .cr-clamp');
    }
    function click(e) {
      const b = e.target.closest('button');
      if (!b || disposed) return;
      if (b === close) {
        e.stopPropagation();
        if (typeof onClose === 'function') onClose();
        else if (mayDiscardSource(api)) destroy();
      } else if (b.classList.contains('ci-back')) onBack();
      else if (b === full && typeof onFull === 'function') onFull();
      else if (b === full && !document.getElementById('reviewPage')) showRecord();
      else if (b.classList.contains('ci-row')) focus({ index: Number(b.dataset.index) });
      else if (b === prev || b === next) focus({ index: (index + (b === prev ? -1 : 1) + rows.length) % rows.length });
    }
    const api = Object.freeze({ focus, destroy, hasDraft: () => panels.some((p) => p.hasDraft()),
      refreshSource: () => panels.at(-1)?.render() });
    try {
      root.addEventListener('click', click);
      focus(initial);
      mounts.set(host, api);
      return api;
    } catch (error) {
      destroy();
      throw error;
    }
  }

  function auditStatus(item) {
    if (item.status === 'listed') return '仅列目录 · ' + item.count + ' 项';
    if (item.op === 'search' && item.status === 'ok') return '已返回命中摘要';
    if (item.op === 'list' && item.status === 'empty') return '无候选文件';
    return { ok: '已读', partial: '节选', empty: '无匹配', denied: '已拦截', limit: '达到上限' }[item.status] || '待核';
  }
  function render(container, d, actions, offline) {
    if (!container || !d || typeof d !== 'object') throw Error('缺少审阅材料。');
    mounts.get(container)?.destroy();
    const root = make('article', 'root'),
      cleanups = [];
    function destroy() {
      if (!cleanups.length) return;
      cleanups.splice(0).forEach((fn) => fn());
      root.remove();
      mounts.delete(container);
    }
    container.replaceChildren(root);
    try {
      const api = Object.freeze({ destroy, ...buildReview(root, d, actions, offline, cleanups) });
      mounts.set(container, api);
      return api;
    } catch (error) {
      destroy();
      throw error;
    }
  }
  function buildReview(root, d, actions, offline, cleanups) {
    const pmicEdition = document.body.dataset.edition === 'pmic';
    const pmic = pmicEdition && !offline;
    const inShell = pmic && !!actions?.editorModals;
    let disposed = false,
      busy = false,
      finished = false,
      outdated = false,
      focus = '';
    cleanups.push(() => { disposed = true; });
    const handler = (key) => !offline && typeof actions?.[key] === 'function';
    const sha = text(d.sha),
      rev = text(d.rev);
    const peer = d.origin === 'peer';
    const sandbox = d.state === 'sandbox', sketch = d.state === 'sketch';
    const readOnly = Boolean(sketch || peer || actions?.readOnly);
    const canPromote = !readOnly && sandbox && handler('promoteBaseline');
    const demand = !sketch && !sandbox && readOnly && handler('ask');
    const isCandidate = !readOnly && d.state === 'proposed';
    const canDecide = isCandidate && handler('decide');
    const canNote = demand || canDecide || (!sandbox && !readOnly && handler('continueWith'));
    const stale = actions?.current === false || d.sourceCurrent === false;
    const checks = array(d.checks).filter(Boolean);
    const failed = d.verification === 'failed' || checks.some((c) => c.status === 'failed');
    const needsEngineeringCheck = pmic && sandbox && !checks.some((c) => {
      const name = text(c.name).trim();
      return c.status === 'passed' && name && !name.startsWith('[算式复算]');
    });
    const unknown =
      d.verification === 'unverified' ||
      needsEngineeringCheck ||
      !checks.length ||
      checks.some((c) => c.status !== 'passed' && c.status !== 'failed');
    const valid = !!rev && Number.isSafeInteger(d.rev) && d.rev > 0 && /^[0-9a-f]{64}$/i.test(sha);
    const originalId = d.id;
    const reviewed = materialSnapshot(d);
    const unchanged = () => !outdated && sameMaterial(reviewed, d);
    // A change to the sealed material invalidates this open copy.
    // The listing can omit sourceCurrent, which is supplied by the detail API.
    function refreshMaterial(list) {
      if (disposed || outdated || finished || sketch || originalId === 'TEST') return;
      const latest = array(sandbox ? list.sandboxes : list.items).find((item) => item.id === originalId);
      if (latest && sameRevision(reviewed, d) && latest.rev === d.rev && latest.sha === sha && latest.state === d.state &&
          (!pmic || latest.geometryHash === undefined || latest.geometryHash === reviewed.geometryHash) &&
          latest.isCurrent === d.isCurrent &&
          (latest.sourceCurrent === undefined || latest.sourceCurrent === d.sourceCurrent)) {
        if (sameLocalSource(reviewed, d) && sameLocalSource(reviewed, latest, true)) {
          // Detail responses may lack the digest. Pin it on the first matching listing.
          reviewed.localSourceDigest ??= latest.localSourceDigest;
          return;
        }
        if (pmic) {
          // Local annotations are mutable independently of the reviewed revision.
          // Refresh the summaries, keeping notes and any open editor's original snapshot.
          d.localSource = { ...latest.localSource };
          d.localSourceDigest = latest.localSourceDigest;
          if (sourcePanel) sourcePanel.render();
          else if (hasSource(d)) mountSourcePanel();
          inspector?.refreshSource();
          refreshSource();
          return;
        }
      }
      outdated = true;
      consent.checked = ack.checked = shared.checked = false;
      const warning = make('p', 'alert', '材料已更新或来源已变化。请先复制未提交的意见，再返回打开最新版。');
      warning.setAttribute('role', 'alert');
      if (panel.parentNode) panel.querySelector('h3').after(warning);
      else rail.prepend(warning);
      refresh();
    }
    const status = make('p', 'status');
    status.hidden = true;
    status.setAttribute('role', 'status');
    function notify(msg, error = false) {
      status.hidden = !msg;
      status.textContent = msg;
      status.dataset.tone = error ? 'danger' : 'success';
      if (msg) status.scrollIntoView({ block: 'nearest' });
    }
    const buttons = [];
    let promoteBtn = null;
    async function perform(fn, { completion = false, preserveSource = false, leaveMessage } = {}) {
      if (disposed || busy) return;
      if (leaveMessage && hasReviewDraft()) {
        const message = !preserveSource && sourcePanel?.hasDraft()
          ? '当前审阅页有未保存的本机文件位置和意见草稿，确认放弃并继续？' : leaveMessage;
        if (!confirm(message)) return;
      } else if (!preserveSource && !mayDiscardSource(sourcePanel)) return;
      busy = true;
      notify('');
      refresh();
      try {
        const result = await fn();
        if (disposed || result?.cancelled || (result === false && !completion)) return;
        if (result === false || result?.ok === false)
          throw Error(result?.error || '操作未完成，请核对当前材料。');
        if (!preserveSource) sourcePanel?.discard();
        if (completion) {
          finished = true;
          notify(result?.warning || (demand ? '协同需求已提交。' : '本版审阅已提交，请以最新材料记录为准。'));
        }
      } catch (err) {
        if (!disposed) notify(err?.message || '操作未完成，请核对当前版本。', true);
      } finally {
        busy = false;
        if (!disposed) refresh();
      }
    }
    const top = make('header', 'header'),
      intro = make('div', 'identity'),
      label = make('div', 'line');
    const domainKey = sketch && d.fromDomain ? d.fromDomain : d.domain;
    const domain = actions?.domainLabel || { circuit: '电路', layout: '版图', verification: '验证', architecture: '架构' }[domainKey];
    label.append(mark(offline ? '离线材料' : '工程审阅', 'blue'));
    if (sandbox) {
      label.append(mark('本机联合推演沙盒（未外发）', 'warn'));
      if (domain) label.append(mark(domain, 'blue'));
    } else if (sketch) {
      label.append(mark('来自 ' + domain + '·' + d.ownerName +
        (pmic ? ' 的随单沙盒推演稿（待合入正式版）' : ' 的随单推演示意（仅供参考，非正式版）'), 'blue'));
    } else {
      label.append(mark(states.get(d.state) || '状态待核',
        d.state === 'approved' ? 'success' : d.state === 'returned' ? 'danger' : 'neutral'));
    }
    label.append(make('span', 'version', '材料 r' + (rev || '—') + ' · ' + (sha ? sha.slice(0, 12) : '指纹未提供')));
    if (!sandbox && !sketch) {
      if (d.major) label.append(mark((d.state === 'approved' ? '关键版 V' : '候选 V') + d.major, 'blue'));
      if (d.isCurrent === true) label.append(mark('当前接收版', 'success'));
      if (d.isCurrent === false && d.state === 'approved') label.append(mark('历史版本', 'warn'));
      if (peer) label.append(mark('来自 ' + domain + '·' + d.ownerName + ' 的交接版 V' + d.major + '（只读审阅）', 'success'));
      else if (readOnly) label.append(mark('非本机当前职责域（只读审阅）', 'warn'));
    }
    const heading = make('h1', 'title', d.title || '未命名材料');
    intro.append(
      label,
      heading,
      make('p', 'subject', [d.subject, when(d.updatedAt || d.at)].filter(Boolean).join('　·　')),
    );
    const tools = make('div', 'line');
    const commands = sketch ? [] : sandbox
      ? [['coSync', pmic ? '发送沙盒示意稿与协同需求' : '定稿并同步给负责人'], ['revise', '修改沙盒推演']]
      : [['download', '下载离线网页'], ['revise', '修订材料'], ['restore', '以此版本提议恢复']];
    if (pmic && sandbox && !readOnly) commands.push(['promoteProposal', '以此沙盒稿起草工程候选版']);
    if (inShell) {
      const wide = btn('⛶ 专注宽屏', 'wide');
      wide.setAttribute('aria-pressed', 'false');
      wide.onclick = () => {
        const active = document.body.classList.toggle('pmic-review-wide');
        wide.setAttribute('aria-pressed', String(active));
        wide.textContent = active ? '⛶ 恢复侧栏' : '⛶ 专注宽屏';
        viewer?.preserveResize?.();
      };
      tools.append(wide);
    }
    let promotionNotice;
    if (canPromote) {
      const allChecksPassed = !needsEngineeringCheck && Array.isArray(d.checks) &&
        d.checks.length >= 1 && d.checks.every((c) => c.status === 'passed');
      promotionNotice = allChecksPassed
        ? '沙盒稿仅保存在本机。当前独立验证记录已全部通过，可一键晋升为模块基线。'
        : needsEngineeringCheck && !failed && checks.some((c) => text(c.name).trimStart().startsWith('[算式复算]'))
          ? '算式复算仅检查算术一致性。请补充仿真或实测记录，或在晋升前确认待补验范围。'
          : '沙盒稿仅保存在本机。当前尚无验证记录或含待补验项，晋升基线前须确认未验证范围，也可先起草工程候选版。';
      const promote = btn(allChecksPassed ? '⚡ 一键晋升为模块基线' : '⚡ 确认并晋升为模块基线（含待补验）', 'promoteBaseline');
      promoteBtn = promote;
      promote.onclick = () => {
        if (!promote.disabled && unchanged()) perform(actions.promoteBaseline, { completion: true });
      };
      tools.append(promote);
      buttons.push(promote);
    }
    commands.push(['close', '返回']);
    for (const [name, caption] of commands) {
      if (!handler(name) || (readOnly && ['revise', 'restore', 'coSync'].includes(name))) continue;
      const b = btn(caption, name);
      // Standalone hosts may navigate away to edit instead of opening a modal over this review.
      // PMIC closeReview delegates all unsaved inputs to the shell's confirmDraftExit.
      const leavesReview = (!inShell && name === 'close') || (!actions.editorModals && ['revise', 'restore'].includes(name));
      b.onclick = () => perform(() => (name === 'revise' ? actions.revise(d) : actions[name]()), {
        preserveSource: !leavesReview,
        leaveMessage: leavesReview && '意见尚未提交。离开审阅可能丢失输入，继续？',
      });
      tools.append(b);
      buttons.push(b);
    }
    top.append(intro, tools);
    const notice = make('div', 'boundary');
    notice.append(
      make('span', 'boundaryLabel', pmicEdition ? '版本与库边界' : '仅审阅材料'),
      make(
        'span',
        '',
        canPromote ? promotionNotice
          : sandbox ? '仅保存在本机，不影响正式留版。同步时会随需求附上所选推演稿的示意副本。'
          : sketch ? (pmicEdition ? '随需求附带的沙盒推演稿，核对参数与波形后可采纳为候选版。' : '随单示意仅供参考，请由负责人独立核实后再提交候选。')
          : offline ? (pmicEdition ? '离线快照反映导出当时的图纸、波形与评审记录。' : '离线副本只反映导出时的版本与意见，不具备工程签核效力。')
          : pmicEdition ? '本工作台以只读快照留存本版图纸与验证数据，不回写外部 Cadence/OA 设计库。' : '接收仅适用于此版受控材料，不会修改工程库，也不构成工程签核。',
      ),
    );
    if (d.basis) {
      const title = '输入参考 · ' + d.basis.subject + ' V' + d.basis.major + ' r' + d.basis.rev;
      notice.append(
        mark(title, 'warn'),
        make('span', '', '此处图纸和波形沿用本轮输入，AI 尚未生成修改后的原生设计。'),
      );
    }
    if (d.note?.startsWith('【沿用附件】'))
      notice.append(mark('沿用附件 · 请核对本轮是否需要重新导出图纸或波形', 'warn'));
    if (d.basisUnavailable) notice.append(mark('原输入版本已变，未代入其他图纸', 'danger'));
    if (stale) notice.append(mark('来源或版本已变化，请重新核验', 'danger'));
    root.append(top, notice);
    const content = make('div', 'workspace'),
      left = make('div', 'main'),
      rail = make('aside', 'rail');
    content.append(left, rail);
    root.append(content);
    const facts = area('材料与来源', 'source'),
      dl = make('dl', 'facts');
    if (d.basis) {
      pair(dl, '参考编号', d.basis.id);
      pair(dl, '参考材料 SHA-256', d.basis.sha);
    }
    pair(dl, '材料版本', rev ? 'r' + rev : '未提供');
    pair(dl, '编号', d.id);
    pair(dl, '材料 SHA-256', sha);
    pair(dl, '项目', d.projectId);
    pair(dl, sandbox ? '派生基线 SHA-256' : '依据接收版', baseSha(d));
    if (d.currentHash && d.currentHash !== sha) pair(dl, '当前接收版', d.currentHash);
    if (d.sourceJob)
      pair(
        dl,
        '来源状态',
        d.sourceCurrent === false ? '来源已失效' : d.sourceCurrent === true ? '核对时版本相符' : '尚未核验',
      );
    pair(dl, '来源工作卡', d.sourceJob);
    pair(dl, '来源版本', d.sourceRev ? 'V' + d.sourceRev : '');
    pair(dl, '来源 SHA-256', d.sourceHash);
    pair(dl, '几何 SHA-256', d.geometryHash);
    pair(dl, '原理图摘要', d.geometry?.digests?.schematic);
    pair(dl, '版图摘要', d.geometry?.digests?.layout);
    pair(dl, '提交时间', when(d.at));
    pair(dl, '最后更新', when(d.updatedAt));
    facts.append(dl);
    const stats = area('检查概况', 'stats');
    const tally = make('div', 'tally');
    for (const [key, name, tone] of [
      ['passed', '通过', 'success'],
      ['failed', '未通过', 'danger'],
      ['unverified', '未核', 'warn'],
    ]) {
      const total = checks.filter((c) =>
        key === 'unverified' ? !['passed', 'failed'].includes(c.status) : c.status === key,
      ).length;
      const cell = make('span', 'stat');
      cell.dataset.tone = tone;
      cell.append(make('b', '', total), make('small', '', name));
      tally.append(cell);
    }
    stats.append(
      tally,
      make(
        'p',
        'muted',
        !checks.length
          ? '未提供检查记录。'
          : failed
            ? '存在未通过项，需先退回修订。'
            : unknown
              ? '仍有未核验项，请逐项确认范围。'
              : '记录显示检查通过，结论限于所列条件。',
      ),
    );
    rail.append(stats, status);
    if (!sandbox && !sketch && handler('forkSandbox')) {
      const card = area('本机独立验证', 'fork');
      const fork = btn('派生本机独立验证 / 微调稿', 'forkSandbox');
      fork.onclick = () => {
        if (fork.disabled || !unchanged()) return;
        perform(actions.forkSandbox, { preserveSource: true });
      };
      card.append(make('p', 'muted', readOnly
        ? '可在本机微调参数、验证后仿结果，确认效果后再回传负责人审批。'
        : '保留本版图纸与参数作为基线，独立验证和微调不会改动原稿。'), fork);
      buttons.push(fork);
      rail.append(card);
    }
    const note = make('textarea', 'note'),
      focusLabel = make('p', 'focus'),
      annotate = btn(demand ? '针对该定位提协同需求' : '针对该对象提意见', 'annotate');
    const consent = make('input', 'consent'),
      ack = make('input', 'ack'),
      shared = make('input', 'share');
    const approve = btn('接收本版材料', 'approve'),
      back = btn('退回修订', 'return'),
      next = btn('交给 AI 继续', 'continue');
    const backAndNext = canDecide && handler('returnAndContinue')
      ? btn('↩ 退回并起草 AI 复验', 'returnAndContinue') : null;
    const marker = make('div', 'target');
    const quick = make('div', 'quick'),
      pickLabel = make('span', 'focus'),
      quickBtn = btn(demand ? '针对该定位提协同需求' : '针对该对象提意见', 'quickNote');
    quick.append(pickLabel, quickBtn);
    const panel = area(demand ? '向 ' + domain + ' 提协同需求' : canDecide ? '本版审阅意见' : '优化建议', 'decision');
    const anchors = [], anchorList = make('div', 'anchors');
    let currentAnchor = null, demandDirty = () => false, refreshVerification = null, demandForm;
    const hasReviewDraft = () => !finished && Boolean(note.value.trim() || demandDirty() ||
      consent.checked || ack.checked || shared.checked);
    const hasSourceDraft = () => Boolean(sourcePanel?.hasDraft() || inspector?.hasDraft());
    const hasDraft = () => hasSourceDraft() || hasReviewDraft();
    function locate(label, details = {}) {
      focus = label;
      currentAnchor = label ? { ...details, label } : null;
      focusLabel.textContent = focus || '选择图中对象、引脚或参数后可添加定位。';
      annotate.disabled = quickBtn.disabled = !focus || busy || finished;
      marker.hidden = !focus;
      quick.hidden = !focus;
      pickLabel.textContent = focus;
    }
    function drawAnchors() {
      anchorList.replaceChildren();
      for (const a of anchors) {
        const row = make('div', 'anchorRow'), remove = btn('移除', 'removeAnchor');
        remove.onclick = () => {
          if (disposed || busy || finished) return;
          anchors.splice(anchors.indexOf(a), 1);
          drawAnchors();
        };
        const label = make('span', '', a.label);
        label.title = a.label;
        row.append(label, remove);
        anchorList.append(row);
      }
    }
    function append(label, details = {}) {
      if (disposed || busy || finished) return;
      if (demand) {
        // A truncated object id could resolve to a different instance.
        if (details.objectId?.length > 400) return notify('图元标识超过 400 字，请改用测距定位或在需求中说明位置。', true);
        const anchor = Object.fromEntries(Object.entries({ ...details, label })
          .filter(([, v]) => v != null && v !== '')
          .map(([k, v]) => [k, typeof v === 'string' ? v.slice(0, 400) : v]));
        if (anchors.some((a) => JSON.stringify(a) === JSON.stringify(anchor))) return;
        if (anchors.length >= 16) return notify('每单最多 16 项定位。', true);
        anchors.push(anchor);
        drawAnchors();
        anchorList.scrollTop = anchorList.scrollHeight;
        anchorList.scrollIntoView({ block: 'nearest' });
        return;
      }
      const lead = '〔' + label + '〕 ';
      const line = (note.value && !note.value.endsWith('\n') ? '\n' : '') + lead;
      if (note.value.length + line.length > note.maxLength) {
        notify('定位文字超出意见长度，请先缩短内容。', true);
        return;
      }
      note.value += line;
      note.dispatchEvent(new Event('input'));
      note.focus();
      note.setSelectionRange(note.value.length, note.value.length);
      note.scrollIntoView({ block: 'nearest' });
    }
    function checkLine(input, caption) {
      const label = make('label', 'check');
      input.type = 'checkbox';
      label.append(input, make('span', '', caption));
      input.onchange = refresh;
      return label;
    }
    function reviewReady() {
      return note.value.replace(/〔[^〕]*〕/gu, '').trim().length > 0;
    }
    function refresh() {
      const locked = busy || finished;
      for (const b of buttons)
        b.disabled = busy || ((finished || outdated) && !['close', 'download'].includes(b.dataset.review));
      if (promoteBtn) promoteBtn.disabled = busy || finished || outdated || failed || stale || d.sourceCurrent === false || actions?.current === false;
      refreshVerification?.();
      if (sourcePanel) sourcePanel.section.inert = busy;
      note.disabled = consent.disabled = ack.disabled = shared.disabled = locked;
      annotate.disabled = quickBtn.disabled = !focus || locked;
      if (demandForm) {
        demandForm.inert = locked;
        for (const b of anchorList.querySelectorAll('button')) b.disabled = locked;
      }
      if (editsLocked !== locked) {
        for (const b of editButtons) b.disabled = locked;
        editsLocked = locked;
      }
      const ready = reviewReady() && !locked;
      back.disabled = !(ready && consent.checked && valid && unchanged() && d.state === 'proposed');
      if (backAndNext) backAndNext.disabled = back.disabled;
      approve.disabled =
        back.disabled ||
        failed ||
        stale ||
        d.sourceCurrent === false ||
        actions?.current === false ||
        (unknown && !ack.checked);
      next.disabled = !ready || stale || !unchanged() || d.sourceCurrent === false || actions?.current === false;
    }
    function decide(decision) {
      const button = decision === 'approve' ? approve : back;
      refresh();
      if (button.disabled || !canDecide || finished) return;
      const packet = { decision, note: note.value.trim(), confirmed: true, ackUnknown: ack.checked };
      if (decision === 'approve' && actions.canShare && shared.checked) packet.shared = true;
      perform(() => actions.decide(packet), { completion: true });
    }
    if (!sandbox && !sketch && handler('verify') && actions.verification) {
      const ticket = actions.verification;
      const box = area('交接回验 · ' + ticket.code, 'verification');
      const verify = btn('确认回验闭环', 'verify');
      refreshVerification = () => {
        const current = unchanged() && actions.verificationCurrent?.() !== false;
        verify.disabled = busy || finished || !current;
        verify.textContent = current ? '确认回验闭环' : '交接已变化，请返回并核对最新交接';
      };
      verify.onclick = () => perform(actions.verify, {
        leaveMessage: '当前审阅页有未提交的意见草稿，确认离开并返回团队页？',
      });
      box.append(make('strong', '', ticket.title), make('p', 'prose', ticket.deliveryNote),
        make('p', 'prose', '回验条件　' + (ticket.acceptance || ticket.body)), verify);
      rail.prepend(box);
    }
    if (actions?.anchor) rail.prepend(mark('原需求定位 · ' + actions.anchor.label, 'blue'));
    if (demand) {
      marker.append(focusLabel, annotate);
      locate('');
      annotate.onclick = quickBtn.onclick = () => currentAnchor && append(focus, currentAnchor);
      const form = make('form', 'demandForm');
      demandForm = form;
      const line = (label, name, max, rows, required) => {
        const field = make('label', 'demandField', label);
        const input = make(rows ? 'textarea' : 'input', 'note');
        input.name = name;
        input.maxLength = max;
        if (rows) input.rows = rows;
        input.required = required;
        field.append(input);
        if (name === 'title') {
          input.setAttribute('aria-label', label);
          field.append(characterCount(input));
        }
        form.append(field);
      };
      const from = make('select', 'select'), priority = make('select', 'select');
      from.name = 'fromDomain';
      from.setAttribute('aria-label', '发起职责域');
      for (const item of actions.fromDomains) from.add(new Option(item.label, item.id));
      priority.name = 'priority';
      priority.setAttribute('aria-label', '优先级');
      priority.add(new Option('常规协同', 'normal'));
      priority.add(new Option('关键阻塞', 'urgent'));
      form.append(from, priority, marker, anchorList);
      line('标题', 'title', 160, 0, true);
      line('需求与原因', 'body', 6000, 4, true);
      line('回验条件', 'acceptance', 2000, 3, false);
      const submit = btn('发出协同需求', 'sendDemand');
      submit.type = 'submit';
      form.append(submit);
      buttons.push(submit);
      demandDirty = () => anchors.length > 0 || from.selectedIndex > 0 || priority.selectedIndex > 0 ||
        [...form.querySelectorAll('.cr-note')].some((field) => field.value.trim());
      const attempts = new Map();
      form.onsubmit = (e) => {
        e.preventDefault();
        if (disposed || busy || finished || outdated) return;
        const fields = { ...Object.fromEntries(new FormData(form)), anchors: [...anchors] };
        const signature = JSON.stringify(fields);
        if (!attempts.has(signature)) attempts.set(signature, crypto.randomUUID());
        perform(() => actions.ask(fields, attempts.get(signature)), { completion: true });
      };
      panel.append(form);
      rail.append(panel);
    } else if (sketch) {
      const info = area('随单示意 · 只读', 'decision');
      info.append(make('p', 'prose', '此为同事本机跨模块推演的参考示意稿，不会覆盖你的正式图纸。可在协同需求单中一键采纳为本域候选或转入本机 AI。'));
      rail.prepend(info);
    } else if (readOnly) {
      const info = area('只读审阅', 'decision');
      info.append(make('p', 'prose', '当前席位不负责该职责域（或图纸尚未交接），材料仅供只读查阅。'));
      rail.append(info);
    } else if (canNote) {
      marker.append(focusLabel, annotate);
      locate('');
      annotate.onclick = quickBtn.onclick = () => append(focus);
      note.maxLength = 4000;
      note.rows = 5;
      note.placeholder = '写明定位、发现、建议修改与复验条件。';
      note.setAttribute('aria-label', '本版意见');
      note.required = true;
      note.oninput = () => {
        consent.checked = false;
        ack.checked = false;
        refresh();
      };
      panel.append(marker, note, characterCount(note));
      if (canDecide) {
        panel.append(checkLine(consent, '我已核对材料 r' + rev + ' 和指纹 ' + sha.slice(0, 12) + '。'));
        if (unknown) panel.append(checkLine(ack, '我已知悉未核验范围，仍须另行验证。'));
        if (actions.canShare) panel.append(checkLine(shared, '批准留版时同时交接给团队'));
        if (failed || stale || !valid)
          panel.append(
            make(
              'p',
              'alert',
              !valid
                ? '材料标识不完整，禁止提交。'
                : failed
                  ? '仍有检查未通过，仅可退回修订。'
                  : '来源失效，本版不能接收。',
            ),
          );
        const row = make('div', 'decisionButtons');
        approve.onclick = () => decide('approve');
        back.onclick = () => decide('return');
        row.append(back, approve);
        if (backAndNext) {
          backAndNext.onclick = () => {
            refresh();
            if (!backAndNext.disabled && canDecide && !finished)
              perform(() => actions.returnAndContinue(note.value.trim()), { completion: true });
          };
          row.append(backAndNext);
        }
        panel.append(row);
      }
      if (handler('continueWith')) {
        const prior = array(d.feedback).at(-1);
        if (
          d.state === 'returned' &&
          prior?.decision === 'return' &&
          prior.rev === d.rev &&
          prior.sha === d.sha
        ) {
          const carry = btn('带入本次退回意见', 'useFeedback');
          carry.onclick = () => {
            if (busy || finished) return;
            if (note.value.trim() && !confirm('使用上一条退回意见替换尚未提交的文字？')) return;
            note.value = prior.note;
            note.dispatchEvent(new Event('input'));
            note.focus();
          };
          panel.append(carry);
        }
        next.onclick = () => {
          refresh();
          // startFlow confirms replacement of the task and local source together, carrying the note.
          if (!next.disabled) perform(() => actions.continueWith(note.value.trim(), d), { preserveSource: true });
        };
        panel.append(next);
      }
      rail.append(panel);
    }
    if (pmic && !sandbox && !sketch && (handler('extractCard') || handler('reviseArch'))) {
      const followup = area('审阅后续', 'followup');
      for (const [key, label] of [['extractCard', '✨ 提炼为模块经验卡'], ['reviseArch', '📐 发起架构修订']]) {
        if (!handler(key)) continue;
        const b = btn(label, key);
        b.onclick = () => perform(() => actions[key](note.value.trim()), { preserveSource: true });
        buttons.push(b);
        followup.append(b);
      }
      rail.append(followup);
    }
    const waveSource = make('div', 'waveSource');
    const localNotice = mark('离线网页包含本机原始文件位置，转发前请核对。', 'warn');
    function refreshSource() {
      const source = d.localSource;
      if (!sameLocalSource(reviewed, d)) {
        reviewed.localSource = { ...source };
        reviewed.localSourceDigest = d.localSourceDigest;
        consent.checked = ack.checked = shared.checked = false;
        refresh();
      }
      localNotice.hidden = !hasSource(d);
      if (hasSource(d) && (source.wavePath || source.waveFile || source.simCondition))
        waveSource.replaceChildren(sourceDetails(d, true));
      else waveSource.replaceChildren();
    }
    const updateSource = handler('updateLocalSource') ? async (record, localSource) => {
      if (disposed || busy || !unchanged()) throw Error('材料已变化或正在保存，请核对后重试。');
      busy = true;
      refresh();
      try {
        return await actions.updateLocalSource(record, localSource);
      } finally {
        busy = false;
        if (!disposed) refresh();
      }
    } : null;
    let sourcePanel = null;
    function mountSourcePanel() {
      sourcePanel = localPanel(d, '本机原始文件位置', updateSource, refreshSource);
      sourcePanel.section.classList.add('cr-card');
      facts.before(sourcePanel.section);
      if (offline || handler('download')) notice.append(localNotice);
    }
    rail.append(facts);
    if (hasSource(d) || canMark(d, updateSource)) {
      mountSourcePanel();
      refreshSource();
    }
    function selected(obj, meta = {}) {
      if (!canNote) return;
      if (!obj && !meta.net) {
        locate('');
        return;
      }
      const parts = [modes.get(meta.mode) || '图纸'];
      const objectId = text(meta.objectId) || text(obj?.id) || text(obj?.name);
      if (meta.objectId || obj?.id != null) parts.push('ID ' + objectId);
      if (obj?.name) parts.push(text(obj.name));
      if (meta.kind === 'instance' && obj?.master) parts.push('主单元 ' + text(obj.master));
      if (meta.pin) parts.push('引脚 ' + text(meta.pin));
      if (meta.net) parts.push('网络 ' + text(meta.net));
      if (meta.parameter) parts.push('参数 ' + text(meta.parameter));
      if (obj?.layer != null) parts.push('层 ' + text(obj.layer));
      if (obj?.purpose != null) parts.push('用途 ' + text(obj.purpose));
      locate(parts.map((s) => s.replace(/[\n\r〔〕]/g, ' ').slice(0, 160)).join(' · '), {
        mode: meta.mode, objectId, net: text(meta.net),
        pin: text(meta.pin), parameter: text(meta.parameter), layer: text(obj?.layer),
      });
    }
    const geometry = d.geometry;
    let viewer;
    const hasView = geometry && (geometry.schematic || geometry.layout);
    if (hasView) {
      const mount = make('div', 'drawing');
      left.append(mount);
      if (geometry.schema !== 'aw.design.geometry.v1' || !window.DesignView?.mount) {
        mount.append(make('p', 'alert', '几何查看器或格式不可用，请核对原始资料。'));
      } else {
        viewer = window.DesignView.mount(mount, geometry, {
          onSelect: selected,
          onMeasure: demand ? (m) => {
            if (m) locate((modes.get(m.mode) || '图纸') + ' · 测距 (' +
              number(m.x) + ', ' + number(m.y) + ') → (' + number(m.x2) + ', ' + number(m.y2) + ') ' + m.unit, m);
            else if (currentAnchor?.x2 != null) locate('');
          } : undefined,
          anchor: actions?.anchor,
          mode:
            actions?.anchor && modes.has(actions.anchor.mode) ? actions.anchor.mode : d.state === 'reference' &&
            array(geometry.schematic?.instances).some((i) => array(i?.pins).some((p) => p.x == null))
              ? 'pinmap'
              : undefined,
        });
        cleanups.push(() => viewer.destroy());
        if (canNote) left.append(quick);
      }
    }
    if (sandbox && baseSha(d) && geometry && handler('loadBase'))
      cleanups.push(sandboxComparison(left, d, actions.loadBase));
    if (geometry?.wave) {
      const detach = wavePanel(left, geometry.wave, canNote ? append : null, demand, actions?.anchor, waveSource);
      if (detach) cleanups.push(detach);
    }
    const summary = area(d.state === 'delivery' ? '岗位交付原文' : '材料摘要', 'summary');
    summary.append(make('p', 'prose', d.summary || '未提供摘要。'));
    left.append(summary);
    if (array(d.sysReadAudit).length) {
      const audit = area('本轮 AI 实际查阅的本地文件清单', 'audit');
      const list = make('div', 'diffBox'), table = make('table', 'table'),
        head = make('thead'), row = make('tr'), body = make('tbody');
      for (const key of ['工作卡 / 操作', '授权根 / 相对路径', '行范围', '文件字节', 'SHA-256 前 12 位', '结果'])
        row.append(make('th', '', key));
      head.append(row);
      for (const item of d.sysReadAudit) {
        const tr = make('tr');
        for (const value of [
          item.job + ' · ' + item.op, [item.root, item.path].filter(Boolean).join('/') || '—',
          item.startLine ? item.startLine + '–' + item.endLine : '—', item.path ? item.bytes : '—',
          item.sha256 || '—', auditStatus(item),
        ]) tr.append(make('td', '', value));
        body.append(tr);
      }
      table.append(head, body);
      list.append(table);
      audit.append(make('p', 'muted', '目录浏览按授权根汇总。搜索仅列返回摘要的文件及首末命中行，精读逐片段记录。未附本机绝对路径与文件原文。'), list);
      left.append(audit);
    }

    let closeDrawer, inspector;
    cleanups.push(() => closeDrawer?.());
    async function openDrawer(trigger, index) {
      if (disposed || busy || !mayDiscardSource(sourcePanel) || closeDrawer?.() === false) return;
      sourcePanel?.discard();
      const drawer = inShell ? ci('section', 'inline') : ci('dialog', 'drawer');
      drawer.setAttribute('aria-label', '图纸对照');
      function close() {
        if (closeDrawer !== close) return;
        if (!disposed && !mayDiscardSource(inspector)) return false;
        closeDrawer = null;
        inspector?.destroy();
        inspector = null;
        if (!inShell) drawer.close();
        drawer.remove();
        if (!disposed && trigger.isConnected) {
          trigger.focus({ preventScroll: true });
          if (inShell) trigger.scrollIntoView({ block: 'center' });
        }
      }
      closeDrawer = close;
      drawer.oncancel = (e) => {
        e.preventDefault();
        close();
      };
      drawer.onclick = (e) => {
        if (e.target === drawer) close();
      };
      root.append(drawer);
      if (inShell) {
        drawer.tabIndex = -1;
        drawer.onkeydown = (ev) => {
          if (ev.key !== 'Escape') return;
          ev.preventDefault();
          ev.stopPropagation();
          close();
        };
        drawer.scrollIntoView({ block: 'start' });
      } else drawer.showModal();
      let base;
      if (handler('loadBase')) {
        const cancel = ci('button', 'close', '关闭对照');
        cancel.onclick = close;
        drawer.append(ci('p', 'notice', '正在读取基线…'), cancel);
        cancel.focus({ preventScroll: true });
        try {
          base = await actions.loadBase();
        } catch {
          // The snapshot and its change records remain useful without a baseline attachment.
        }
        if (disposed || closeDrawer !== close) return;
      }
      inspector = inspect(drawer, {
        current: d, base, focus: { index }, onClose: close, onFull: close, updateLocalSource: updateSource,
        fullLabel: inShell ? '← 返回审阅详情' : undefined,
        onSourceChange(record) {
          if (record === d) {
            sourcePanel?.render();
            refreshSource();
          }
        },
      });
      drawer.querySelector('.ci-close').focus({ preventScroll: true });
    }
    const diff = d.comparison;
    if (d.comparisonWarning) left.append(make('p', 'alert', d.comparisonWarning));
    if (diff && diff.baseSha === baseSha(d) && (!sandbox || Array.isArray(diff.rows))) {
      const baseline = sandbox ? '派生基线' : '关键版 V' + diff.baseMajor;
      const section = area('与' + baseline + ' 自动对照 · ' + (diff.changed ?? array(diff.rows).length) + ' 项变化', 'diff');
      section.append(make('p', 'muted', '仅按两次交付的记录比对。未提供的图层、仿真和原生设计仍需核实。'));
      for (const msg of array(diff.warnings)) section.append(make('p', 'alert', msg));
      const rows = array(diff.rows);
      if (rows.length) {
        const table = make('table', 'table'),
          thead = make('thead'),
          head = make('tr'),
          tbody = make('tbody');
        for (const l of ['比较范围', '对象 / 参数', '之前', '本版', '单位', '对照']) head.append(make('th', '', l));
        thead.append(head);
        for (const [index, item] of rows.entries()) {
          const tr = make('tr');
          if (actions?.anchor?.mode === 'changes' && item.name === actions.anchor.parameter)
            tr.classList.add('cr-position');
          for (const k of ['group', 'name', 'before', 'after', 'unit']) {
            const td = make('td');
            if (k === 'name' && canNote) {
              const b = btn(rawValue(item[k]), 'diffItem');
              b.title = '将这项差异定位到审阅意见';
              b.onclick = () =>
                append(
                  (
                    'V' +
                    diff.baseMajor +
                    ' · ' +
                    item.group +
                    ' · ' +
                    item.name +
                    ' · ' +
                    item.before +
                    ' → ' +
                    item.after +
                    ' ' +
                    item.unit
                  )
                    .replace(/[〔〕\n\r]/g, ' ')
                    .slice(0, 440), { mode: 'changes', parameter: text(item.name), unit: text(item.unit) },
                );
              td.append(b);
            } else td.textContent = rawValue(item[k]);
            tr.append(td);
          }
          const action = ci('th', 'action'), open = ci('button', 'open', '查看');
          action.scope = 'row';
          open.dataset.index = index;
          if (!inShell) open.setAttribute('aria-haspopup', 'dialog');
          open.setAttribute('aria-label', '查看对照 · ' + text(item.name));
          open.onclick = () => openDrawer(open, index);
          action.append(open);
          tr.append(action);
          tbody.append(tr);
        }
        table.append(thead, tbody);
        const box = make('div', 'diffBox');
        box.append(table);
        section.append(box);
      }
      if (diff.omitted)
        section.append(make('p', 'alert', '还有 ' + diff.omitted + ' 项未展开，请回到原始材料复核。'));
      section.append(make('p', 'hash', '基线 SHA-256　' + diff.baseSha));
      left.append(section);
    }
    const changes = [...array(d.changes)];
    if (Array.isArray(d.parameters)) changes.push(...d.parameters);
    else if (d.parameters && typeof d.parameters === 'object')
      for (const [name, after] of Object.entries(d.parameters)) changes.push({ name, after });
    if (changes.length) {
      const section = area('参数与变更 · ' + changes.length, 'changes');
      const table = make('table', 'table'),
        thead = make('thead'),
        labels = make('tr'),
        body = make('tbody');
      for (const col of ['对象 / 参数', '原值', '本版', '单位', '依据与说明']) labels.append(make('th', '', col));
      thead.append(labels);
      for (const item of changes) {
        if (!item) continue;
        const row = make('tr');
        if (actions?.anchor?.mode === 'parameters' && rawValue(item.name ?? item.label) === actions.anchor.parameter)
          row.classList.add('cr-position');
        for (const v of [
          item.name ?? item.label,
          item.before,
          item.after ?? item.value,
          item.unit,
        ]) {
          const cell = make('td', '', rawValue(v));
          if (canNote && row.childElementCount === 0) {
            const b = btn(rawValue(v), 'changeItem');
            b.title = '将参数和前后值定位到意见';
            b.onclick = () =>
              append(
                [rawValue(v), rawValue(item.before) + ' → ' + rawValue(item.after ?? item.value), item.unit]
                  .join(' ')
                  .replace(/[〔〕\r\n]/g, ' ')
                  .slice(0, 480), { mode: 'parameters', parameter: rawValue(v), unit: text(item.unit) },
              );
            cell.replaceChildren(b);
          }
          row.append(cell);
        }
        const explanation = make('td');
        explanation.append(make('div', 'clamp', rawValue(item.why ?? item.detail)));
        row.append(explanation);
        body.append(row);
      }
      table.append(thead, body);
      section.append(table);
      left.append(section);
    }
    const checklist = area('逐项核验 · ' + checks.length, 'checks');
    if (!checks.length) checklist.append(make('p', 'muted', '没有随材料提交的检查结果。'));
    for (const item of checks) {
      const row = make('div', 'checkRow'),
        body = make('div');
      const passed = item.status === 'passed',
        fail = item.status === 'failed';
      body.append(
        make('strong', '', item.name || item.label || '未命名检查'),
        make('p', 'prose', item.detail || item.message || '未附说明'),
      );
      row.append(
        mark(passed ? '通过' : fail ? '未通过' : '未核验', passed ? 'success' : fail ? 'danger' : 'warn'),
        body,
      );
      checklist.append(row);
    }
    left.append(checklist);
    const history = area('人工意见与版本记录', 'history');
    const feedback = array(d.feedback).filter(Boolean);
    const earlier = feedback.length - 3;
    if (earlier > 0) history.append(expandButton(history, '展开其余 ' + earlier + ' 条历史反馈'));
    for (const [index, item] of feedback.entries()) {
      const row = make('div', 'feedback'),
        head = make('div', 'line');
      if (index < earlier) row.classList.add('cr-earlier');
      const accepted = item.decision === 'approve';
      head.append(
        mark(
          accepted ? '接收材料' : item.decision === 'return' ? '退回修订' : '审阅意见',
          accepted ? 'success' : 'warn',
        ),
        make('span', 'muted', 'r' + text(item.rev) + ' · ' + when(item.at)),
      );
      row.append(head, make('p', 'prose', item.note));
      if (item.sha) row.append(make('p', 'hash', 'SHA-256　' + text(item.sha)));
      history.append(row);
    }
    if (d.note && !feedback.some((row) => row.note === d.note)) history.append(make('p', 'prose', d.note));
    for (const src of array(d.sourceHistory)) {
      const row = make('div', 'feedback');
      row.append(
        make('b', '', '原工作来源 · r' + src.rev + ' · ' + src.sourceJob + ' V' + src.sourceRev),
        make('p', 'hash', 'SHA-256　' + src.sourceHash),
      );
      history.append(row);
    }
    if (!d.note && !feedback.length) history.append(make('p', 'muted', '此材料尚无人工审阅记录。'));
    left.append(history);
    cleanups.push(watchClamps(root,
      '.cr-title, .cr-summary .cr-prose, .cr-checkRow .cr-prose, .cr-history .cr-prose, .cr-changes .cr-clamp'));
    if (actions?.anchor) left.querySelector('.cr-position')?.scrollIntoView({ block: 'center' });
    let editsLocked = false;
    const editButtons = root.querySelectorAll(
      '[data-review=changeItem], [data-review=diffItem], [data-review=sample], [data-review=useFeedback]',
    );
    refresh();
    return {
      hasDraft,
      hasReviewDraft,
      hasSourceDraft,
      refreshMaterial,
      refreshVerification,
      fit: () => viewer?.fit(),
      select: (id) => viewer?.select(id) ?? false,
    };
  }
  window.CoreReview = Object.freeze({
    auditStatus,
    bindAttachments,
    readAttachments,
    inspect,
    renderRecord: (container, d, options = {}) => render(container, d, null, options.offline === true),
    open: (host, d, actions = {}) => render(host, d, actions, false),
  });
})();
