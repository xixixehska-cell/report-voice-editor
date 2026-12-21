/* 리포트 음성 편집기 화면.
   자르고 붙이는 계산은 하지 않는다. 고친 값(edits)을 보내면 엔진이 만든 소리와 자리(info)가 돌아온다. */
(() => {
  'use strict';
  const $ = s => document.querySelector(s);
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
  const clone = o => JSON.parse(JSON.stringify(o));
  const r3 = v => Math.round(v * 1000) / 1000, r2 = v => Math.round(v * 100) / 100;
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const fmt = (s, tenth = false) => {
    s = Math.max(0, s || 0);
    const d = Math.floor(s * 10 + 1e-6);
    return `${Math.floor(d / 600)}:${String(Math.floor(d / 10) % 60).padStart(2, '0')}${tenth ? '.' + d % 10 : ''}`;
  };
  const KEY = { 'X-Key': new URLSearchParams(location.search).get('key') || '' };       // 이 창만 아는 열쇠
  const get = window.get = url => fetch(url, { headers: KEY });
  async function api(name, body = {}) {
    let r;
    try { r = await fetch('/api/' + name, { method: 'POST', headers: KEY, body: JSON.stringify(body) }); }
    catch (_) { throw new Error('프로그램과 연결이 끊겼습니다. 프로그램을 다시 켜 주세요.'); }
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || '알 수 없는 오류');
    return j;
  }
  window.api = api;

  const EDGE = 6, RULER = 26, LABEL = 28, MAX_PPS = 800, PEAK_RATE = 800;
  const GAP_MAX = 4, TAIL_MIN = .1, TAIL_MAX = 5;                 // 엔진의 파형 편집과 같은 범위
  // 파형 색: [파형, 조각 바탕, 글, 고른 조각 바탕, 고른 조각 파형, 고른 조각 글]
  const K = { bg: '#131315', tick: '#4b4b52', num: '#a6a6ad', gap: '#1d1d20', raw: '#5c5c64', red: '#ff7466', green: '#6fd69b', sel: 'rgba(255,255,255,.3)', play: '#ff3b30', pill: '#ffffff', rad: 8,
    dub: ['#e9e7e2', '#29292e', '#c9c8c5', '#f5f4f1', '#2c2c31', '#131315'], iv: ['#8fdcb2', '#1c2f26', '#a9e4c4', '#bff0d4', '#1b5a39', '#0d3020'] };
  const FONT = '"Pretendard Variable",Pretendard,"Malgun Gothic",sans-serif';
  const el = {
    app: $('.app'), title: $('#doc-title'), status: $('#doc-status'), paper: $('#script-paper'), scroll: $('#script-scroll'),
    inspector: $('#inspector'), tabs: $('#file-tabs'), time: $('#time-readout'), viewport: $('#tl-viewport'), space: $('#tl-space'), canvas: $('#tl-canvas'),
    play: $('#play'), playIcon: $('#play-icon'), zoom: $('#zoom-slider'), undo: $('#undo'), redo: $('#redo'), save: $('#save'), change: $('#change-input'),
    prevIssue: $('#prev-issue'), nextIssue: $('#next-issue'), issueCount: $('#issue-count'), issueDot: $('#issue-dot'), keys: $('#keys-help'), note: $('.demo-note'), selBar: $('#sel-bar')
  };
  const cx = el.canvas.getContext('2d');

  /* ---------- 글 ---------- */
  const NUM = /^(한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|열한|열두|스무|서른|마흔|쉰|예순|일흔|여든|아흔|십|이십|삼십|사십|오십|육십|칠십|팔십|구십|백|천|만|\d+([.,]\d+)?)$/;
  function bindPhrases(text, closing = '') {
    const units = /^(개|분|번|명|곳|시)/, aux = /^(있|없|않|드리|드렸|드립|주|줬|주었|줍)/;
    const parts = String(text).split(/,\s+/);
    return parts.map((p, pi) => {
      const w = p.trim().split(/\s+/);
      let out = w[0] || '';
      for (let i = 0; i < w.length - 1; i++)
        out += ((w[i].length === 1 || (NUM.test(w[i]) && units.test(w[i + 1])) || aux.test(w[i + 1])) ? '\u00a0' : ' ') + w[i + 1];
      out += pi < parts.length - 1 ? ',' : closing;
      const words = out.replace(/[^\s\u00a0]+/g, m => `<i class="w">${esc(m)}</i>`);
      return parts.length === 1 ? words : `<span class="clause"><span>${words}</span></span>`;
    }).join(' ');
  }

  /* ---------- 상태 ----------
     F: 출력 파일(더빙 하나, 인터뷰마다 하나). rows: 고칠 수 있는 단위(더빙 문장, 인터뷰 조각)
     data: 고친 값. 되돌리기는 data만 바꾼다 */
  let J = null, F = {}, rows = [], data = {}, saved = {}, layout = null;
  const state = { file: null, selected: null, sel: null, playPos: 0, playing: false, processing: false, undo: [], redo: [], drag: null, zoomBy: {}, viewBy: {}, run: 0, busy: '' };
  let ac = null, active = null, playAt = 0, playOffset = 0, playUntil = 0, raf = 0, playSeq = 0;

  const edit = i => rows[i].file ? data[rows[i].file].rows[rows[i].k] : null;
  const sent = i => rows[i].file ? F[rows[i].file].sentences[rows[i].k] : null;
  const takeOf = i => { const e = edit(i); return e && e.take != null ? sent(i).takes[e.take] : null; };
  const isIv = i => J.lines[rows[i].line].kind === 'interview';
  const lineOf = i => J.lines[rows[i].line];
  const pieces = i => isIv(i) && rows[i].file ? F[rows[i].file].sentences.length : 1;
  const rowName = i => isIv(i) ? lineOf(i).name + (pieces(i) > 1 ? ` · 조각 ${rows[i].k + 1}/${pieces(i)}` : '') : `문장 ${lineOf(i).no}`;
  const isNone = i => !rows[i].file;                                // 더빙 없이 처리한 기자 문장, 건너뛴 인터뷰
  const isDropped = i => !!edit(i)?.dropped;
  const isMissing = i => !isNone(i) && !isDropped(i) && edit(i).take == null;
  // 이름이 맞는 녹음을 넣었는데 그 안에서 못 찾은 인터뷰. 영상 인터뷰라 건너뛴 것과 다르다
  const lostFile = i => isNone(i) && isIv(i) ? J.inputs.interviews.find(f => f.name.normalize('NFC').includes(lineOf(i).name.normalize('NFC')))?.name : null;
  const issueRows = () => rows.map((_, i) => i).filter(i => sent(i)?.issue || lostFile(i));
  const isOpen = i => isNone(i) ? !!lostFile(i) && !data.skip[rows[i].line] : !!sent(i)?.issue && !isDropped(i) && (isMissing(i) || !edit(i).confirmed);
  const openIssues = () => issueRows().filter(isOpen);
  const autoRow = i => ({ take: sent(i).auto_take, ds: 0, de: 0, keep: [], gap: null, xcuts: [], dropped: false, confirmed: edit(i).confirmed });
  const sound = e => JSON.stringify([e.tail, e.denoise, e.clarity, e.rows.map(({ confirmed, ...r }) => r)]);
  const changedFiles = () => Object.keys(F).filter(k => !F[k].savedName || sound(data[k]) !== sound(saved[k]));   // 저장할 파일: 아직 저장 안 했거나 저장 뒤 고친 것
  const rowChanged = i => { const { confirmed, ...a } = edit(i), { confirmed: _, ...b } = autoRow(i); return JSON.stringify(a) !== JSON.stringify(b); };
  const rowsIn = key => rows.map((_, i) => i).filter(i => rows[i].file === key);
  const gapMin = key => F[key].kind === 'interview' ? .03 : .2;

  function build(view) {
    J = view; F = {}; data = { skip: Object.fromEntries(view.skip.map(n => [n, true])) };                           // skip: 빼고 쓰기로 한 인터뷰
    for (const k of Object.keys(view.files).sort((a, b) => (a !== 'dub') - (b !== 'dub') || a.slice(2) - b.slice(2))) addFile(k, view.files[k]);
    saved = clone(data); Object.assign(state, { undo: [], redo: [], zoomBy: {}, viewBy: {}, sel: null, selected: null, playPos: 0, file: Object.keys(F)[0] });
    makeRows();
  }
  function addFile(key, f) {
    F[key] = Object.assign(F[key] || {}, f, { key, buf: null, peaks: null, label: f.kind === 'dub' ? '더빙' : J.lines.find(l => l.file === key).name });
    data[key] = clone(f.edits); delete F[key].edits; loadPeaks(key);
  }
  function makeRows() {
    let k = 0; rows = [];
    J.lines.forEach((l, i) => {
      if (!l.file) rows.push({ file: null, k: 0, line: i });
      else if (l.kind === 'dub') rows.push({ file: 'dub', k: k++, line: i });
      else F[l.file].sentences.forEach((_, n) => rows.push({ file: l.file, k: n, line: i }));
    });
  }
  async function getPeaks(q) {
    const r = await get('/api/peaks?' + q); if (!r.ok) return null;
    const u = new Uint8Array(await r.arrayBuffer()), a = new Float32Array(u.length);
    for (let i = 0; i < u.length; i++) a[i] = u[i] / 255;
    return { data: a, duration: a.length / PEAK_RATE };
  }
  async function loadPeaks(key) {
    const f = F[key], p = await getPeaks('file=' + key);
    if (F[key] === f && p) { f.peaks = p; if (J && !state.processing && state.file === key) { renderInspector(); draw(); } }
  }

  function push() { state.undo.push(clone(data)); if (state.undo.length > 200) state.undo.shift(); state.redo = []; }
  function step(from, to) {
    if (!from.length || state.processing || state.busy) return;
    const before = data; to.push(clone(data)); data = from.pop(); state.sel = null;
    edited(Object.keys(F).find(k => JSON.stringify(before[k]) !== JSON.stringify(data[k])));
  }
  const undo = () => step(state.undo, state.redo), redo = () => step(state.redo, state.undo);

  /* ---------- 엔진에 다시 만들기 요청 ---------- */
  const pending = new Set();
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  // 고친 파일만 다시 만든다. 기다리는 동안 또 고치면 마지막 값으로 한 번 더 만든다
  async function sync() {
    await Promise.all(Object.keys(F).map(async key => {
      const f = F[key]; if (f.working) return f.working;
      if (same(strip(data[key]), f.done ?? (f.done = strip(saved[key])))) return;
      pending.add(key);
      f.working = (async () => {
        while (!same(strip(data[key]), f.done)) {
          const want = clone(data[key]), slow = f.doneSound && f.doneSound !== want.denoise + want.clarity;
          const r = await api(slow ? 'sound' : 'render', { file: key, edits: want });
          if (F[key] !== f) return;
          Object.assign(f, r, { buf: null, done: strip(want), doneSound: want.denoise + want.clarity });
        }
      })();
      try { await f.working; } finally { f.working = null; pending.delete(key); }
    }));
  }
  const strip = e => ({ tail: e.tail, denoise: e.denoise, clarity: e.clarity, rows: e.rows.map(({ confirmed, ...r }) => r) });
  let dirtyN = 0;
  const tellDirty = d => api('dirty', { dirty: d ?? changedFiles().length > 0, n: dirtyN = Math.max(dirtyN + 1, Date.now()) }).catch(() => { });
  async function edited(key, then) {
    pause(); tellDirty();
    if (key && key !== state.file) setFile(key, true);
    try { await sync(); } catch (e) { fail(e); data = state.undo.pop() || data; renderAll(); return; }
    layout = compute(); state.playPos = clamp(state.playPos, 0, layout.total); renderAll();
    if (then) then();
  }
  function fail(e) { toast(e.message || String(e)); }
  // 되돌릴 수 없는 일 앞에서만 묻는다
  function ask(title, text, yes) {
    return new Promise(done => {
      const d = document.createElement('dialog'); d.className = 'sv-dialog ask';
      d.innerHTML = `<h2 class="ask-title">${esc(title)}</h2><p class="insp-text">${esc(text)}</p><div class="ask-foot"><button class="sv-btn" value="no">취소</button><button class="sv-btn ask-yes" value="yes">${esc(yes)}</button></div>`;
      document.body.appendChild(d); d.onclick = e => { const b = e.target.closest('button'); if (b) d.close(b.value); };
      d.onclose = () => { d.remove(); done(d.returnValue === 'yes'); }; d.showModal();
    });
  }
  window.askQuit = async () => { if (!$('.ask') && await ask('저장하지 않은 수정이 있습니다', '저장하지 않으면 편집본 파일이 만들어지지 않습니다. 자동 편집 결과는 처음 화면의 지난 작업에서 다시 열 수 있습니다.', '저장하지 않고 닫기')) api('quit').catch(() => { }); };
  window.closing = () => toast('처리를 멈추고 닫는 중입니다.');
  function toast(t) {
    $('.toast')?.remove(); const n = document.createElement('div'); n.className = 'toast'; n.setAttribute('role', 'alert'); n.textContent = t; document.body.appendChild(n);
    clearTimeout(toast.t); toast.t = setTimeout(() => n.remove(), 6000);
  }

  /* ---------- 엔진이 준 자리 → 화면 자리 ---------- */
  function compute(key = state.file) {
    const out = { key, clips: [], gaps: [], seams: [], restored: [], tail: null, total: F[key].total }, sents = F[key].sentences;
    const ids = rowsIn(key);
    F[key].info.forEach((x, k) => {
      if (!x) return; const i = ids[k], t = sents[k].takes[data[key].rows[k].take], word = u => t?.drops.find(d => d.u === u)?.text || '';
      if (x.gap_tl) out.gaps.push({ row: i, start: x.gap_tl[0], end: x.gap_tl[1], val: x.gap });
      out.clips.push({ row: i, start: x.pieces[0][0], end: x.pieces[x.pieces.length - 1][1], parts: x.pieces.map(p => ({ outStart: p[0], outEnd: p[1], s: p[2], e: p[3] })) });
      for (const s of x.seams) out.seams.push({ row: i, time: s.t, kind: s.kind, id: s.id, text: s.kind === 'drop' ? word(s.id) : '' });
      for (const s of x.restored) out.restored.push({ row: i, u: s.u, start: s.t0, end: s.t1, text: word(s.u) });
      if (x.tail_tl) out.tail = { start: x.tail_tl[0], end: x.tail_tl[1], val: x.tail };
    });
    return out;
  }
  const clipOf = i => layout.clips.find(c => c.row === i);
  // 끄는 동안의 미리보기: 놓으면 엔진이 정확히 다시 만든다
  function previewDrag(base, h, dt) {
    const L = clone(base), after = (t, d) => {
      const mv = v => v >= t - 1e-6 ? v + d : v;
      for (const c of L.clips) { c.start = mv(c.start); c.end = mv(c.end); for (const p of c.parts) { p.outStart = mv(p.outStart); p.outEnd = mv(p.outEnd); } }
      for (const g of [...L.gaps, ...L.restored, ...(L.tail ? [L.tail] : [])]) { g.start = mv(g.start); g.end = mv(g.end); }
      for (const s of L.seams) s.time = mv(s.time); L.total += d;
    };
    if (h.kind === 'gap') { const g = L.gaps.find(g => g.row === h.row), v = r2(clamp(g.val + dt, gapMin(L.key), GAP_MAX)), d = v - g.val; after(g.end, d); g.val = v; L.value = v; }
    else if (h.kind === 'tail') { const v = r2(clamp(L.tail.val + dt, TAIL_MIN, TAIL_MAX)), d = v - L.tail.val; L.tail.end += d; L.total += d; L.tail.val = v; L.value = v; }
    else {
      const c = L.clips.find(c => c.row === h.row), p = h.kind === 'start' ? c.parts[0] : c.parts[c.parts.length - 1], len = p.e - p.s, dur = F[L.key].duration;
      if (h.kind === 'start') { const d = clamp(dt, -p.s, len - .1); after(p.outEnd, -d); p.s += d; L.value = d; }
      else { const d = clamp(dt, .1 - len, dur - p.e); after(p.outEnd, d); p.e += d; L.value = d; }
    }
    return L;
  }

  /* ---------- 재생: 저장될 소리를 그대로 듣는다 ---------- */
  function audio() { ac = ac || new AudioContext(); if (ac.state === 'suspended') ac.resume(); return ac; }
  async function decode(url) { const r = await get(url); if (!r.ok) return null; return audio().decodeAudioData(await r.arrayBuffer()); }
  async function buffer(key) {
    const f = F[key]; if (f.buf) return f.buf;
    const rev = f.rev; f.loading = f.loading?.rev === rev ? f.loading : { rev, p: decode(`/api/audio?file=${key}&rev=${rev}`) };
    const b = await f.loading.p; if (f.rev === rev) f.buf = b; return b;
  }
  const nowPos = () => clamp(playOffset + Math.max(0, ac.currentTime - playAt), 0, playUntil);
  function pause() {
    playSeq++;
    if (active) { active.onended = null; try { active.stop(); } catch (_) { } active = null; if (state.playing) state.playPos = nowPos(); }
    state.playing = state.raw = false; cancelAnimationFrame(raf); transport();
  }
  async function play(from = state.playPos, until = null) {
    if (state.processing || !layout) return;
    pause(); const seq = playSeq, ctx = audio(); state.playing = true; transport();
    let b = null; try { await sync(); b = await buffer(state.file); } catch (e) { fail(e); }
    if (seq !== playSeq) return;
    if (!b) { state.playing = false; transport(); return; }
    const s = ctx.createBufferSource(); if (from >= layout.total - .02) from = 0;
    s.buffer = b; s.connect(ctx.destination);
    playOffset = clamp(from, 0, layout.total); playUntil = until == null ? layout.total : clamp(until, playOffset + .05, layout.total);
    playAt = ctx.currentTime; active = s; state.playPos = playOffset;
    s.onended = () => { if (active !== s) return; active = null; state.playing = false; state.playPos = playUntil; cancelAnimationFrame(raf); transport(); draw(); };
    s.start(0, playOffset, playUntil - playOffset);
    reveal(playOffset);
    const loop = () => { if (!state.playing) return; state.playPos = nowPos(); if (!state.drag) reveal(state.playPos); transport(); draw(); raf = requestAnimationFrame(loop); };
    loop();
  }
  const toggle = () => state.playing || state.raw ? pause() : state.sel && state.sel[1] - state.sel[0] > .05 ? play(...state.sel) : play();
  async function playRaw(i) {
    pause(); const seq = playSeq, t = takeOf(i), ctx = audio();
    const b = await decode(`/api/raw?file=${rows[i].file}&s=${t.s - .3}&e=${t.e + .3}`); if (seq !== playSeq || !b) return;
    const s = ctx.createBufferSource(); s.buffer = b; s.connect(ctx.destination); active = s; state.raw = true; transport(); s.onended = () => { if (active === s) pause(); }; s.start();
  }
  function seek(t) { const was = state.playing; pause(); state.playPos = clamp(t, 0, layout.total); if (was) play(); else { transport(); draw(); } }
  // 앞 2초부터 문장 끝 0.5초 뒤까지. 빠진 문장은 앞뒤 문장이 이어지는 곳
  function around(i) {
    const c = clipOf(i);
    if (c) return [Math.max(0, c.start - 2), c.end + .5];
    const prev = layout.clips.filter(c => c.row < i).pop(), next = layout.clips.find(c => c.row > i), at = prev ? prev.end : next ? next.start : 0;
    return [Math.max(0, at - 2), at + 2.5];
  }
  const listen = i => { if (i != null && !isNone(i)) play(...around(i)); else pause(); };

  /* ---------- 파형 ---------- */
  const viewW = () => el.viewport.clientWidth || 800;
  const basePps = () => viewW() / (state.drag?.total || layout.total);
  const maxZoom = () => Math.max(1, MAX_PPS / (viewW() / layout.total));
  const zoom = () => clamp(state.zoomBy[state.file] || 1, 1, maxZoom());
  const pps = () => basePps() * zoom();
  const tx = t => t * pps(), xt = x => x / pps();
  function setZoom(z, anchor, offset) {
    anchor = anchor ?? state.playPos; offset = offset ?? tx(anchor) - el.viewport.scrollLeft;
    if (offset < 0 || offset > viewW()) offset = viewW() / 2;
    state.zoomBy[state.file] = clamp(z, 1, maxZoom()); draw();
    el.viewport.scrollLeft = tx(anchor) - offset; draw();
  }
  function reveal(t) {
    if (zoom() <= 1) return;
    const x = tx(t), s = el.viewport.scrollLeft, w = viewW();
    if (x < s || x > s + w - 24) el.viewport.scrollLeft = x - 60;
  }
  function canvasSize() {
    const w = viewW(), h = el.viewport.clientHeight || 160, d = devicePixelRatio || 1;
    if (el.canvas.width !== Math.round(w * d) || el.canvas.height !== Math.round(h * d)) {
      el.canvas.width = Math.round(w * d); el.canvas.height = Math.round(h * d); el.canvas.style.width = w + 'px'; el.canvas.style.height = h + 'px';
    }
    cx.setTransform(d, 0, 0, d, 0, 0); cx.clearRect(0, 0, w, h);
    return [w, h];
  }
  const round = (color, x, y, w, h, rad) => { cx.fillStyle = color; cx.beginPath(); cx.roundRect(x, y, Math.max(1, w), h, Math.min(rad, w / 2)); cx.fill(); };
  const rect = (color, x, y, w, h) => { cx.fillStyle = color; cx.fillRect(x, y, w, h); };
  function peakIn(d, a, b) { let m = 0; for (let j = Math.max(0, a), z = Math.min(d.length, b); j < z; j++) if (d[j] > m) m = d[j]; return m; }
  function wave(P, s, e, x, w, y, h, color, vw) {
    if (!P || w < 1) return;
    const per = (e - s) * PEAK_RATE / w, mid = y + h / 2, a0 = Math.max(0, Math.floor(-x)), a1 = Math.min(w, vw - x), pk = [];
    for (let px = a0; px < a1; px += .5) { const a = Math.floor(s * PEAK_RATE + px * per); pk.push(peakIn(P.data, a, Math.max(a + 1, Math.floor(a + per * .5)))); }
    if (pk.length < 2) return;
    const q = i => Math.max(.6, ((pk[i - 1] ?? pk[i]) + pk[i] * 2 + (pk[i + 1] ?? pk[i])) / 4 * h * .47);
    cx.fillStyle = color; cx.beginPath(); cx.moveTo(x + a0, mid);
    for (let i = 0; i < pk.length; i++) cx.lineTo(x + a0 + i * .5, mid - q(i));
    for (let i = pk.length - 1; i >= 0; i--) cx.lineTo(x + a0 + i * .5, mid + q(i));
    cx.closePath(); cx.fill();
  }
  function fit(text, w) {
    if (w < 22) return '';
    if (cx.measureText(text).width <= w) return text;
    let n = Math.min(text.length, Math.ceil(w / 5));
    while (n > 1 && cx.measureText(text.slice(0, n) + '…').width > w) n--;
    return n > 1 ? text.slice(0, n).trimEnd() + '…' : '';
  }
  function ruler(w, scale, off, total) {
    rect(K.bg, 0, 0, w, RULER);
    const st = [.1, .2, .5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find(s => s * scale >= 70) || 1200;
    cx.font = `12px ${FONT}`;
    for (let k = Math.max(0, Math.floor(off / scale / st)); k * st <= total && k * st * scale - off < w; k++) {
      const x = k * st * scale - off; rect(K.tick, x, RULER - 9, 1, 6); cx.fillStyle = K.num; cx.fillText(fmt(k * st, st < 1), x + 5, 16);
    }
  }
  function label(text, x, w, y, color, vw) {
    const left = Math.max(x, 0) + 5, room = Math.min(x + w, vw) - left - 4;
    cx.font = `13px ${FONT}`; cx.fillStyle = color; const s = fit(text, room); if (s) cx.fillText(s, left, y);
  }
  const clipLabel = i => String(isIv(i) ? rows[i].k + 1 : lineOf(i).no);       // 칸에는 번호만 (문장은 위 원고에서)
  function head(x, h) { rect(K.play, x - 1, 8, 2, h); round(K.play, x - 5, 4, 10, 12, 4); }
  function draw() {
    if (state.processing || !layout) return;
    const L = state.drag?.preview || layout, f = F[state.file];
    el.space.style.width = Math.max(viewW(), Math.floor(tx(L.total))) + 'px';
    const [w, h] = canvasSize(), off = el.viewport.scrollLeft, X = t => tx(t) - off, top = RULER, wy = RULER + LABEL, wh = h - wy;
    rect(K.bg, 0, 0, w, h); ruler(w, pps(), off, L.total);
    const foot = h - 6, ch = foot - top;
    const gapBox = (g, text, on) => {
      const x = X(g.start) + 1, ww = X(g.end) - x - 1; if (x > w || x + ww < 0 || ww < 1) return;
      cx.font = `12px ${FONT}`; const tw = cx.measureText(text).width, big = ww > tw + 10;
      if (big || on) round(K.gap, x, top, ww, ch, 4); if (big) { cx.fillStyle = K.num; cx.fillText(text, x + (ww - tw) / 2, wy + wh / 2 + 1); }
    };
    for (const g of L.gaps) gapBox(g, `${g.val.toFixed(2)}초`, state.selected === g.row);
    if (L.tail) gapBox(L.tail, `끝 ${L.tail.val.toFixed(2)}초`, true);
    for (const c of L.clips) {
      const x = X(c.start), ww = X(c.end) - x; if (x > w || x + ww < 0) continue;
      const P = K[isIv(c.row) ? 'iv' : 'dub'], on = state.selected === c.row, [main, tint, dark] = on ? [P[4], P[3], P[5]] : P;
      round(tint, x, top, ww, ch, K.rad);
      cx.save(); cx.beginPath(); cx.roundRect(x, top, Math.max(1, ww), ch, Math.min(K.rad, Math.max(1, ww) / 2)); cx.clip();
      label(clipLabel(c.row), x + 2, ww - 2, top + 18, dark, w);
      for (const p of c.parts) wave(f.peaks, p.s, p.e, X(p.outStart), X(p.outEnd) - X(p.outStart), wy, foot - wy - 4, main, w);
      cx.restore();
      if (on && ww > 30) for (const hx of [x + 4, x + ww - 7]) { round(tint, hx - 3, wy + (foot - wy) / 2 - 16, 9, 32, 4); round(P[5], hx, wy + (foot - wy) / 2 - 12, 3, 24, 2); }
    }
    for (const i of rowsIn(state.file)) if (isMissing(i)) {
      const prev = L.clips.filter(c => c.row < i).pop(), x = X(prev ? prev.end : 0), on = state.selected === i;
      round(K.red, x + 1, top, 3, ch, 2);
      if (on) { const s = '녹음에 없음'; cx.font = `600 12px ${FONT}`; const sw = cx.measureText(s).width + 16, sx = Math.min(x + 2, w - sw - 4); round(K.red, sx, wy + 2, sw, 24, 6); cx.fillStyle = K.bg; cx.fillText(s, sx + 8, wy + 18); }
    }
    for (const r of L.restored) { const x = X(r.start), ww = Math.max(16, X(r.end) - x), s = '↺' + (r.text ? ' ' + r.text : ''); cx.font = `600 12px ${FONT}`; const tw = cx.measureText(s).width + 12; round(K.green, x, foot - 4, ww, 4, 2); round(K.bg, x + ww / 2 - tw / 2, wy, tw, 20, 10); cx.fillStyle = K.green; cx.fillText(s, x + ww / 2 - tw / 2 + 6, wy + 14); }
    for (const s of L.seams) {
      const x = X(s.time), word = '✂' + (s.text ? ' ' + s.text : ''); cx.font = `600 12px ${FONT}`; const tw = cx.measureText(word).width + 12;
      rect(K.bg, x - 1, wy, 2, foot - wy); round(K.bg, x - 10, wy, tw, 20, 10); cx.fillStyle = K.red; cx.fillText(word, x - 4, wy + 14);
    }
    const d = state.drag, pill = (t, x) => { cx.font = `600 13px ${FONT}`; const pw = cx.measureText(t).width + 18, px = clamp(x - pw / 2, 4, w - pw - 4); round(K.pill, px, 1, pw, 24, 8); cx.fillStyle = K.bg; cx.fillText(t, px + 9, 17.5); };
    if (state.sel) { const x = X(state.sel[0]), sw = X(state.sel[1]) - x; round(K.sel, x, top, sw, ch, 3); rect(K.num, x, top, 1, ch); rect(K.num, x + sw - 1, top, 1, ch); }
    head(X(state.playPos), h);
    if (d?.moved && d.preview) {
      const v = d.preview.value, k = d.h.kind, c = k === 'tail' ? L.tail : k === 'gap' ? L.gaps.find(g => g.row === d.h.row) : L.clips.find(c => c.row === d.h.row), less = k === 'start' ? v > 0 : v < 0;
      pill(k === 'gap' ? `쉼 ${v.toFixed(2)}초` : k === 'tail' ? `끝 여백 ${v.toFixed(2)}초` : `${Math.abs(v).toFixed(2)}초 ${less ? '짧게' : '길게'}`, k === 'start' ? X(c.start) : k === 'end' ? X(c.end) : X((c.start + c.end) / 2));
    } else if (d?.moved && state.sel) pill(`${(state.sel[1] - state.sel[0]).toFixed(2)}초`, X((state.sel[0] + state.sel[1]) / 2));
    const bar = el.selBar, on = !!state.sel && !d && state.sel[1] - state.sel[0] > .02; bar.hidden = !on;
    if (on) { $('#sel-len').textContent = (state.sel[1] - state.sel[0]).toFixed(2) + '초'; bar.style.left = clamp(X((state.sel[0] + state.sel[1]) / 2) - bar.offsetWidth / 2, 0, w - bar.offsetWidth) + 'px'; }
    el.zoom.value = String(Math.log(zoom()) / Math.log(Math.max(1.01, maxZoom())) * 100);
  }
  function hit(clientX, clientY) {
    const r = el.canvas.getBoundingClientRect(), x = clientX - r.left + el.viewport.scrollLeft, y = clientY - r.top, t = xt(x), wy = RULER + LABEL;
    if (y >= wy && y <= wy + 22) {
      const s = layout.seams.find(s => Math.abs(tx(s.time) - x) <= 10); if (s) return { kind: 'seam', row: s.row, x, t, mark: s };
      const q = layout.restored.find(r => x >= tx(r.start) - 12 && x <= tx(r.end) + 12); if (q) return { kind: 'restored', row: q.row, x, t, mark: q };
    }
    if (y > RULER) {
      const near = layout.clips.flatMap(c => [['start', c.start, c.row], ['end', c.end, c.row]]).map(a => [...a, Math.abs(tx(a[1]) - x)]).filter(a => a[3] <= EDGE)
        .sort((a, b) => (b[2] === state.selected) - (a[2] === state.selected) || a[3] - b[3])[0];
      if (near) return { kind: near[0], row: near[2], x, t };
      const g = layout.gaps.find(g => t > g.start && t < g.end); if (g) return { kind: 'gap', row: g.row, x, t };
      if (layout.tail && t >= layout.tail.start) return { kind: 'tail', x, t };
    }
    const c = layout.clips.find(c => t >= c.start && t <= c.end);
    return c ? { kind: 'body', row: c.row, x, t } : { kind: 'none', x, t };
  }
  const CURSOR = { start: 'ew-resize', end: 'ew-resize', gap: 'ew-resize', tail: 'ew-resize', seam: 'pointer', restored: 'pointer', body: 'text' };
  const TIP = { start: '끌어서 시작 조절', end: '끌어서 끝 조절', gap: '끌어서 쉼 조절 · 두 번 누르면 자동 값', tail: '끌어서 끝 여백 조절 · 두 번 누르면 자동 값', seam: '눌러서 되살리기', restored: '눌러서 다시 자르기', body: '' };
  const locked = () => state.processing || !layout || !!state.busy || pending.size > 0;

  el.canvas.addEventListener('pointerdown', e => {
    if (locked() || e.button !== 0) return;
    const h = hit(e.clientX, e.clientY);
    state.drag = { h, x0: h.x, total: layout.total, moved: false, preview: null };
    el.canvas.setPointerCapture(e.pointerId);
  });
  el.canvas.addEventListener('pointermove', e => {
    if (state.processing || !layout) return;
    const d = state.drag;
    if (!d) { const h = hit(e.clientX, e.clientY); el.canvas.style.cursor = CURSOR[h.kind] || 'default'; el.canvas.title = TIP[h.kind] || ''; return; }
    const r = el.canvas.getBoundingClientRect(), x = e.clientX - r.left + el.viewport.scrollLeft;
    if (!d.moved && Math.abs(x - d.x0) <= 3) return;
    const edits = ['gap', 'tail', 'start', 'end'].includes(d.h.kind);
    if (!d.moved) { d.moved = true; pause(); state.sel = null; if (edits && d.h.row != null) state.selected = d.h.row; }
    if (edits) d.preview = previewDrag(layout, d.h, xt(x - d.x0));
    else { const a = clamp(d.h.t, 0, layout.total), b = clamp(xt(x), 0, layout.total); state.sel = [Math.min(a, b), Math.max(a, b)]; }
    draw();
  });
  function endDrag(e) {
    const d = state.drag; state.drag = null; if (!d) return;
    const { kind, row } = d.h;
    if (e?.type === 'pointercancel') return draw();
    if (!d.moved) {
      if (kind === 'seam' || kind === 'restored') return toggleCut(row, kind === 'seam' ? d.h.mark : { kind: 'keep', id: d.h.mark.u });
      state.sel = null; const was = state.playing; pause(); state.playPos = clamp(d.h.t, 0, layout.total);
      if (row != null) { state.selected = row; renderAll(); } else { transport(); draw(); }
      if (was) play(); return;
    }
    if (!d.preview) return draw();
    const v = d.preview.value, at = d.preview; if (v == null) return draw();
    push();
    if (kind === 'gap') edit(row).gap = v; else if (kind === 'tail') data[state.file].tail = v;
    else if (kind === 'start') edit(row).ds = r3(edit(row).ds + v); else edit(row).de = r3(edit(row).de + v);
    layout = at; edited(null, () => listenEdge(kind, row));
  }
  // 고친 자리를 바로 들려준다 (원래 프로그램과 같음)
  function listenEdge(kind, row) {
    const c = row != null && clipOf(row), g = layout.gaps.find(g => g.row === row);
    if (kind === 'tail') return play(Math.max(0, layout.tail ? layout.tail.start - 3 : 0));
    if (kind === 'gap' && g) return play(Math.max(0, g.start - 2), g.end + 1.5);
    if (kind === 'start' && c) return play(Math.max(0, c.start - .6), c.start + 2.5);
    if (kind === 'end' && c) return play(Math.max(0, c.end - 2.5), c.end + .8);
  }
  el.canvas.addEventListener('pointerup', endDrag);
  el.canvas.addEventListener('pointercancel', endDrag);
  el.canvas.addEventListener('dblclick', e => {
    if (locked()) return;
    const h = hit(e.clientX, e.clientY);
    if (h.kind === 'gap' && edit(h.row).gap != null) { push(); edit(h.row).gap = null; edited(null); }
    else if (h.kind === 'tail' && data[state.file].tail != null) { push(); data[state.file].tail = null; edited(null); }
    else if (h.kind === 'body') { const c = clipOf(h.row), span = c.end - c.start + 1; pause(); state.zoomBy[state.file] = layout.total / span; draw(); el.viewport.scrollLeft = tx(c.start - .5); draw(); }
  });
  el.canvas.addEventListener('contextmenu', e => { e.preventDefault(); if (locked()) return; const h = hit(e.clientX, e.clientY); if (h.row != null) { selectRow(h.row, false); menu(e, h.row); } });
  el.viewport.addEventListener('wheel', e => {
    if (state.processing || !layout) return;
    e.preventDefault();
    if (e.ctrlKey || e.metaKey) { const o = e.clientX - el.viewport.getBoundingClientRect().left; setZoom(zoom() * Math.exp(-clamp(e.deltaY, -120, 120) * .004), xt(o + el.viewport.scrollLeft), o); }
    else el.viewport.scrollLeft += Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
  }, { passive: false });
  el.viewport.addEventListener('scroll', () => { state.viewBy[state.file] = el.viewport.scrollLeft; draw(); });
  el.zoom.min = 0; el.zoom.max = 100; el.zoom.step = 1;
  el.zoom.oninput = () => setZoom(Math.pow(maxZoom(), el.zoom.value / 100));
  $('#zoom-fit').onclick = () => setZoom(1);

  function closeMenu() { $('.context-menu')?.remove(); }
  function menu(e, i) {
    closeMenu();
    const m = document.createElement('div'), c = clipOf(i), unit = isIv(i) ? '조각' : '문장'; m.className = 'context-menu'; m.setAttribute('role', 'menu');
    const row = (t, fn) => { const b = document.createElement('button'); b.textContent = t; b.setAttribute('role', 'menuitem'); b.onclick = () => { closeMenu(); fn(); }; m.appendChild(b); };
    if (c) { row(`이 ${unit} 듣기`, () => play(c.start, c.end)); row('앞에서부터 이어 듣기', () => listen(i)); }
    if (takeOf(i)) row('자르기 전 원본 듣기', () => playRaw(i));
    sent(i).takes.forEach((t, k) => { if (k !== edit(i).take) row(`녹음 ${k + 1}로 바꾸기`, () => setTake(i, k)); });
    if (!isIv(i)) row('다시 읽은 녹음 넣기', () => pickRecording(i));
    if (!isDropped(i) && canDrop([i])) row(isIv(i) ? '이 조각 빼기' : '원고에서 빼기', () => dropRow(i));
    if (rowChanged(i)) row(`이 ${unit} 자동 편집대로`, () => resetRow(i));
    if (changedFromAuto(state.file)) row(`${F[state.file].label} 전체 자동 편집대로`, () => resetFile(state.file));
    document.body.appendChild(m);
    m.style.left = Math.min(e.clientX, innerWidth - m.offsetWidth - 8) + 'px'; m.style.top = Math.min(e.clientY, innerHeight - m.offsetHeight - 8) + 'px';
  }

  /* ---------- 편집 동작 ---------- */
  // 파일에 소리가 하나는 남아야 한다
  const canDrop = ids => { const key = rows[ids[0]].file; return rowsIn(key).some(i => !ids.includes(i) && takeOf(i) && !isDropped(i)); };
  function deleteSelection() {
    if (!state.sel || locked()) return;
    const [a, b] = state.sel; if (b - a < .02) return;
    const whole = layout.clips.filter(c => a <= c.start + .03 && b >= c.end - .03).map(c => c.row);
    if (whole.length && !canDrop(whole)) return toast('문장을 모두 지울 수는 없습니다. 일부만 골라 주세요.');
    push();
    for (const i of whole) edit(i).dropped = true;
    for (const c of layout.clips) if (!whole.includes(c.row)) for (const p of c.parts) { const s = Math.max(a, p.outStart), z = Math.min(b, p.outEnd); if (z > s + .005) edit(c.row).xcuts.push([r4(p.s + s - p.outStart), r4(p.s + z - p.outStart)]); }
    for (const g of layout.gaps) { const n = Math.min(b, g.end) - Math.max(a, g.start); if (n > .005 && !whole.includes(g.row)) edit(g.row).gap = r2(Math.max(gapMin(state.file), g.val - n)); }
    state.sel = null; state.playPos = Math.max(0, a - 1.5); edited(null, () => play(Math.max(0, a - 1.5), a + 1.5));
  }
  const r4 = v => Math.round(v * 1e4) / 1e4;
  function toggleCut(i, m) {
    if (locked()) return;
    const e = edit(i);
    if (m.kind === 'drop') { push(); e.keep.push(m.id); }
    else if (m.kind === 'keep') { push(); e.keep = e.keep.filter(u => u !== m.id); }
    else if (m.id >= 0) { push(); e.xcuts.splice(m.id, 1); } else return;
    state.selected = i; edited(null, () => listen(i));
  }
  function setTake(i, k) {
    if (!sent(i)?.takes[k] || locked()) return;
    if (edit(i).take === k && !isDropped(i)) return listen(i);
    push(); Object.assign(edit(i), { take: k, ds: 0, de: 0, keep: [], xcuts: [], dropped: false }); state.selected = i; edited(null, () => listen(i));
  }
  function resetRow(i) { push(); data[rows[i].file].rows[rows[i].k] = autoRow(i); edited(null); }
  const changedFromAuto = key => data[key].tail != null || rowsIn(key).some(rowChanged);
  function resetFile(key) { push(); for (const i of rowsIn(key)) data[key].rows[rows[i].k] = autoRow(i); data[key].tail = null; edited(null); }
  function dropRow(i) {
    if (!canDrop([i])) return toast('파일에 문장이 하나는 남아야 합니다.');
    const was = isOpen(i); push(); edit(i).dropped = true; edited(null, () => { if (was && openIssues().length) nextIssue(1); });
  }
  async function busy(text, fn) {
    if (state.busy) return; pause(); state.busy = text; renderInspector(); toolbar();
    try { await fn(); } catch (e) { fail(e); } finally { state.busy = ''; renderAll(); }
  }
  async function pickRecording(i) {
    let p; try { [p] = await api('pick', { kind: 'audio' }); } catch (e) { return fail(e); }
    if (p) useRecording(i, p.path);
  }
  // 다시 읽은 녹음: 엔진이 그 문장을 찾아 테이크로 넣는다. 건너뛴 인터뷰면 새 파일이 생긴다
  async function useRecording(i, path) {
    let after = null;
    await busy('녹음에서 문장을 찾는 중', async () => {
      await sync();
      if (isNone(i)) {
        const line = rows[i].line, r = await api('add_interview', { no: J.lines[line].no, path });
        J.inputs.interviews = r.interviews; J.lines[line].file = r.key; addFile(r.key, r.file); saved[r.key] = clone(data[r.key]);
        state.undo.forEach(d => { d[r.key] = clone(data[r.key]); }); state.redo = [];
        const order = Object.keys(F).sort((a, b) => (a !== 'dub') - (b !== 'dub') || a.slice(2) - b.slice(2)); F = Object.fromEntries(order.map(k => [k, F[k]]));
        makeRows(); const n = rows.findIndex(x => x.line === line); setFile(r.key, true); state.selected = n; layout = compute(); after = () => listen(n);
      } else {
        const key = rows[i].file, k = rows[i].k, r = await api('add_recording', { file: key, k, path }), f = F[key];
        f.sentences = r.file.sentences; f.duration = r.file.duration; loadPeaks(key);
        push(); Object.assign(data[key].rows[k], { take: r.take, ds: 0, de: 0, keep: [], xcuts: [], dropped: false, confirmed: true });
        state.selected = i; f.done = null; await sync(); layout = compute(); tellDirty();
        if (f.sentences[k].takes[r.take].warn) toast('넣은 녹음이 원고와 덜 맞습니다. 들어보세요.');
        after = () => listen(i);
      }
    });
    after?.();
  }
  function confirm() {
    const i = state.selected;
    if (i == null || locked() || !isOpen(i) || isMissing(i)) return;
    push(); if (isNone(i)) data.skip[rows[i].line] = true; else edit(i).confirmed = true; pause(); renderAll(); if (openIssues().length) nextIssue(1);
  }
  function nextIssue(dir) {
    const a = openIssues(); if (!a.length) return pause();
    const at = state.selected ?? (dir > 0 ? -1 : rows.length);
    const n = dir > 0 ? a.find(i => i > at) ?? a[0] : [...a].reverse().find(i => i < at) ?? a[a.length - 1];
    selectRow(n); listen(n);
  }
  function showList() { if (state.processing || state.busy) return; pause(); state.selected = null; renderAll(); el.inspector.scrollTop = 0; }
  function setFile(key, keep) {
    if (state.processing || !F[key] || (key === state.file && keep)) return;
    pause(); state.file = key; state.sel = null; layout = compute(); state.playPos = 0; draw(); el.viewport.scrollLeft = state.viewBy[key] || 0;
    if (!keep) { state.selected = key === 'dub' ? null : rowsIn(key)[0]; renderAll(); }
  }
  function selectRow(i, move = true) {
    if (state.processing || !rows[i]) return;
    const was = state.playing, key = rows[i].file;
    if (key && key !== state.file) setFile(key, true);
    state.selected = i; layout = compute();
    if (move) {
      const c = clipOf(i); state.sel = null;
      if (c) { pause(); state.playPos = c.start; } else if (key) { pause(); state.playPos = Math.min(around(i)[0] + 2, layout.total); }
      renderAll(); reveal(state.playPos); if (c && was) play(c.start);
    } else renderAll();
    $(`.script-line[data-line="${rows[i].line}"]`)?.scrollIntoView({ block: 'nearest' });
  }

  /* ---------- 화면 ---------- */
  function renderTabs() {
    const ch = changedFiles();
    el.tabs.innerHTML = Object.values(F).map(f => `<button class="file-tab" role="tab" data-file="${f.key}" aria-selected="${f.key === state.file}" title="${esc(f.name)}">${esc(f.label)} <span class="tabular">${fmt(Math.round(f.total))}</span>${ch.includes(f.key) ? '<span class="tab-mark" title="아직 저장하지 않았습니다">저장 전</span>' : ''}</button>`).join('');
    el.tabs.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  // 확인을 마친 곳을 기억해 둔다: 닫았다 열어도 그대로
  let checkedAt = '';
  function tellChecked() {
    const b = { checked: Object.fromEntries(Object.keys(F).map(k => [k, data[k].rows.map(r => !!r.confirmed)])), skip: Object.keys(data.skip).map(Number) }, now = JSON.stringify(b);
    if (now === checkedAt) return; const first = !checkedAt; checkedAt = now; if (!first) api('check', b).catch(() => { });
  }
  function renderIssues() {
    const all = state.processing ? [] : issueRows(), open = state.processing ? [] : openIssues(), busy = state.processing;
    el.prevIssue.hidden = el.nextIssue.hidden = busy || !open.length;
    el.issueDot.classList.toggle('is-clear', !open.length && !busy);
    el.issueCount.textContent = busy ? '편집하는 중' : !all.length ? '확인할 곳 없음' : !open.length ? '모두 확인함' : all.includes(state.selected) && isOpen(state.selected) ? `확인할 곳 ${all.indexOf(state.selected) + 1} / ${all.length}` : `확인할 곳 ${open.length}개 남음`;
    el.prevIssue.disabled = el.nextIssue.disabled = busy || !open.length;
  }
  const scriptRow = (l, i, prev, cls, dot, meta) => {
    const iv = l.kind === 'interview', who = iv ? `<b title="${esc([l.name, l.role].filter(Boolean).join(' '))}">${esc(l.name)}</b>` : prev === 'dub' ? '' : '<b>기자</b>';
    return `<div class="script-line ${iv ? 'is-interview ' : ''}${cls}" data-line="${i}" tabindex="0" role="button"><div class="line-gutter">${dot}</div><div class="line-who">${who}</div><div class="line-body"><div class="line-text">${iv ? '<span class="quote-open">“</span>' : ''}${bindPhrases(l.text, iv ? '”' : '')}</div></div><div class="line-meta"><span class="line-time tabular">${meta}</span></div></div>`;
  };
  function renderScript() {
    renderIssues();
    const at = {}, byLine = J.lines.map(() => []); rows.forEach((r, i) => byLine[r.line].push(i));
    for (const k in F) compute(k).clips.forEach(c => { at[c.row] = c; });
    el.paper.innerHTML = J.lines.map((l, n) => {
      const ids = byLine[n], iv = l.kind === 'interview', none = isNone(ids[0]), miss = ids.every(isMissing), drop = ids.every(isDropped), open = ids.filter(isOpen);
      const cls = [ids.includes(state.selected) && 'is-selected', none && 'is-skipped', miss && 'is-missing', drop && 'is-dropped'].filter(Boolean).join(' ');
      const meta = none ? (!iv ? '' : open.length ? '<span class="line-missing-label">못 찾음</span>' : '건너뜀') : drop ? '뺌' : miss ? '<span class="line-missing-label">녹음에 없음</span>' : iv ? `${Math.round(F[l.file].total)}초` : at[ids[0]] ? fmt(at[ids[0]].start) : '';
      const fixed = !drop && !miss && ids.some(i => !isNone(i) && rowChanged(i)) ? '<span class="line-edited">고침</span>' : '';
      const nums = drop || miss || none ? [] : ids.flatMap(i => sent(i)?.nums || []);
      const numMark = nums.length ? `<span class="line-num" title="${esc(nums.map(n => `${n.expr} → ${n.read}`).join('\n'))}">숫자</span>` : '';
      const dot = open.length ? `<span class="line-dot${miss ? ' is-missing' : ''}"></span>` : '';
      return scriptRow(l, n, J.lines[n - 1]?.kind, cls, dot, numMark + fixed + meta);
    }).join('');
    fitScript();
  }
  const noIv = () => !J.inputs.interviews.length;
  const key = s => `<span class="shortcut">${s}</span>`;
  const ihead = (a, b, red) => `<div class="insp-head"><div class="insp-title">${a}</div><div class="insp-sub${red ? ' is-red' : ''}">${b}</div></div>`;
  const quote = t => `<p class="insp-quote">${esc(t)}</p>`;
  const sect = (t, b) => `<div class="insp-section">${t ? `<div class="insp-label">${t}</div>` : ''}${b}</div>`;
  const note = (t, red) => `<div class="issue-note${red ? ' is-red' : ''}"><span>${esc(t)}</span></div>`;
  const acts = b => `<div class="insp-actions">${b}</div>`;
  const takeList = i => `<div class="take-list">${sent(i).takes.map((t, k) => { const on = k === edit(i).take; return `<button class="take-row ${on ? 'is-selected' : ''}" data-take="${k}" title="${esc(t.name)}"><span class="take-num">${k + 1}</span><span>${t.name ? esc(t.name) : `녹음 ${k + 1}`}</span><canvas class="take-wave" data-k="${k}"></canvas><span class="take-dur tabular">${(t.e - t.s).toFixed(1)}초</span><span class="take-check">${on ? '사용 중' : ''}</span></button>`; }).join('')}</div>`;
  function renderInspector() {
    if (state.processing) return;
    const i = state.selected; let h;
    if (state.busy) h = ihead(i == null ? '' : esc(rowName(i)), '') + (i == null ? '' : quote(sent(i)?.text ?? lineOf(i).text)) + sect('', `<p class="insp-text is-working">${esc(state.busy)}</p>`);
    else if (i == null) {
      const sk = [...new Set(rows.map((_, n) => n).filter(n => isNone(n) && isIv(n)).map(n => lineOf(n).name))];
      const all = issueRows(), n = openIssues().length, at = {};
      for (const k in F) compute(k).clips.forEach(c => { at[c.row] = c.start; });
      const why = i => isNone(i) ? '넣은 녹음에서 찾지 못했습니다.' : sent(i).issue.text;
      h = ihead(n ? '자동 편집이 끝났습니다' : '확인이 끝났습니다', '') + (F.dub ? `<p class="insp-total tabular"><span class="insp-from">${fmt(Math.round(F.dub.sourceDur))} →</span>${fmt(Math.round(F.dub.total))}</p>` : '') +
        (all.length ? sect(n ? `확인할 곳 ${n}개` : '확인할 곳', `<div class="issue-list">${all.map(i => `<button class="issue-row${isOpen(i) ? '' : ' is-done'}${isMissing(i) || sent(i)?.issue.warn || isNone(i) ? ' is-red' : ''}" data-row="${i}"><i></i><span><b>${esc(rowName(i))}</b>${esc(why(i))}</span><em class="tabular">${!isOpen(i) ? '확인함' : !isIv(i) && at[i] != null ? fmt(at[i]) : ''}</em></button>`).join('')}</div>`) : '') +
        sect(Object.values(F).every(f => f.savedName) ? '저장한 파일' : '저장할 파일', Object.values(F).map(f => `<div class="file-row"><span class="file-name" title="${esc(f.savedName || f.name + '.wav')}">${esc(f.savedName || f.name + '.wav')}</span><span class="file-dur tabular">${fmt(Math.round(f.total))}</span></div>`).join('')) +
        (sk.length ? sect('', `<p class="insp-text">건너뛴 인터뷰: ${esc(sk.join(', '))}. ${noIv() ? '인터뷰 녹음을 넣지 않아 건너뛰었습니다.' : '녹음에서 찾지 못해 영상 인터뷰로 보고 건너뛰었습니다.'}</p>`) : '') +
        acts(`${n ? `<button id="go-next" class="btn-primary">하나씩 보기 ${key('N')}</button>` : ''}<button id="open-folder" class="btn-secondary">폴더 열기</button>${J.report ? '<button id="open-report" class="btn-secondary">편집 기록 열기</button>' : ''}`);
    } else if (isNone(i)) {
      const lost = isOpen(i) && lostFile(i);
      h = lost ? ihead(esc(lineOf(i).name), '못 찾음', true) + quote(lineOf(i).text) + sect('', note(`${lost}에서 이 말을 찾지 못했습니다.`, true)) + acts(`<button id="pick-audio" class="btn-primary">다른 녹음 넣기</button><button id="confirm" class="btn-secondary">빼고 쓰기 ${key('Enter')}</button>`)
        : isIv(i) ? ihead(esc(lineOf(i).name), '건너뜀') + quote(lineOf(i).text) + sect('', `<p class="insp-text">${noIv() ? '인터뷰 녹음을 넣지 않아 건너뛰었습니다.' : '넣은 녹음에서 이 말을 찾지 못해 영상 인터뷰로 보고 건너뛰었습니다.'}</p>`) + acts('<button id="pick-audio" class="btn-secondary">녹음 파일 넣기</button>')
        : ihead(rowName(i), '더빙 없음') + quote(lineOf(i).text) + sect('', '<p class="insp-text">더빙 파일 없이 인터뷰만 편집했습니다.</p>');
    } else if (isDropped(i)) h = ihead(esc(rowName(i)), '뺌') + quote(sent(i).text) + acts('<button id="undrop" class="btn-secondary">다시 넣기</button>');
    else if (isMissing(i)) {
      h = ihead(rowName(i), '녹음에 없음', true) + quote(sent(i).text) + sect('', note('더빙 녹음에서 이 문장을 찾지 못했습니다.', true)) + (sent(i).takes.length ? sect('녹음', takeList(i)) : '') +
        acts(`<button id="add-recording" class="btn-primary">다시 읽은 녹음 넣기</button><button id="relisten" class="btn-secondary">빠진 자리 듣기 ${key('R')}</button>${canDrop([i]) ? '<button id="drop-line" class="btn-secondary">원고에서 빼기</button>' : ''}${openIssues().length > 1 ? `<button id="later" class="btn-secondary">나중에 ${key('N')}</button>` : ''}`);
    } else {
      const e = edit(i), s = sent(i), open = isOpen(i), t = takeOf(i), g = layout.gaps.find(g => g.row === i), f = data[rows[i].file];
      const cuts = [...t.drops.map(d => ({ text: d.text, len: d.e - d.s, off: e.keep.includes(d.u), m: { kind: e.keep.includes(d.u) ? 'keep' : 'drop', id: d.u } })), ...e.xcuts.map((c, k) => ({ len: c[1] - c[0], m: { kind: 'x', id: k } }))];
      const pick = (id, name, v) => `<label class="sound-field"><span>${name}</span><select id="${id}" class="ss-select">${['끄기', '약', '중', '강'].map(x => `<option${x === v ? ' selected' : ''}>${x}</option>`).join('')}</select></label>`;
      h = ihead(esc(rowName(i)), isIv(i) ? '인터뷰' : '더빙') + quote(s.text) + (open ? sect('', note(s.issue.text, s.issue.warn) + (s.issue.warn ? '<p class="insp-text insp-hint">잘못 잘렸으면 아래 파형의 양 끝을 끌어 맞추세요.</p>' : '')) : '') +
        (s.takes.length > 1 || t.name ? sect('녹음', takeList(i)) : '') +
        (cuts.length ? sect('잘라낸 곳', cuts.map((c, k) => `<div class="cut-row"><span>${c.text ? `“${esc(c.text)}” ` : ''}${c.len.toFixed(2)}초${c.off ? ' 되살림' : ''}</span><button class="btn-secondary" data-cut="${k}">${c.off ? '다시 자르기' : '되살리기'}</button></div>`).join('')) : '') +
        (g ? sect(`<span>앞 ${isIv(i) ? '조각' : '문장'}과의 쉼</span>${e.gap != null ? '<button id="gap-auto" class="link">자동 값으로</button>' : ''}`, `<div class="slider-row"><button class="btn-secondary gap-step" data-gap="-0.05" aria-label="0.05초 줄이기">−</button><input id="gap-slider" type="range" min="${gapMin(rows[i].file)}" max="${GAP_MAX}" step="0.01" value="${g.val}" aria-label="앞과의 쉼"><button class="btn-secondary gap-step" data-gap="0.05" aria-label="0.05초 늘리기">+</button><span id="gap-val" class="slider-val tabular">${g.val.toFixed(2)}초</span></div>`) : '') +
        (isIv(i) ? sect('이 인터뷰 소리', `<div class="sound-grid">${pick('iv-denoise', '잡음 제거', f.denoise)}${pick('iv-clarity', '목소리 또렷하게', f.clarity)}</div>`) : '') +
        acts(`${!open && s.issue && openIssues().length ? `<button id="go-next" class="btn-primary">다음 확인할 곳 ${key('N')}</button>` : ''}${open ? `<button id="confirm" class="btn-primary">그대로 쓰기 ${key('Enter')}</button>` : ''}<button id="relisten" class="btn-secondary">${open ? '다시 듣기' : '앞에서부터 듣기'} ${key('R')}</button>${open && s.issue.warn && !isIv(i) ? '<button id="add-recording" class="btn-secondary">다시 읽은 녹음 넣기</button>' : ''}${rowChanged(i) ? '<button id="btn-reset-line" class="btn-secondary">자동 편집대로 되돌리기</button>' : ''}`);
      el.inspector._cuts = cuts;
    }
    if (i != null && !state.busy && issueRows().length) h = '<button id="to-list" class="to-list">‹ 확인할 곳 목록</button>' + h;
    el.inspector.innerHTML = h;
    miniWaves(i);
  }
  function miniWaves(i) {
    el.inspector.querySelectorAll('.take-wave').forEach(cv => {
      const t = sent(i).takes[+cv.dataset.k], P = F[rows[i].file].peaks, w = cv.clientWidth, h = cv.clientHeight, d = devicePixelRatio || 1; if (!P || !w) return;
      cv.width = w * d; cv.height = h * d; const c = cv.getContext('2d'), n = Math.floor(w / 3), at = k => Math.floor((t.s + (t.e - t.s) * k / n) * PEAK_RATE); c.scale(d, d); c.fillStyle = getComputedStyle(cv).color;
      for (let k = 0; k < n; k++) { const q = Math.max(2, peakIn(P.data, at(k), at(k + 1)) * h); c.beginPath(); c.roundRect(k * 3, (h - q) / 2, 2, q, 1); c.fill(); }
    });
  }
  function toolbar() {
    const stop = state.processing || !!state.busy, due = !state.processing && changedFiles().length > 0;
    el.undo.disabled = stop || !state.undo.length; el.redo.disabled = stop || !state.redo.length;
    el.save.disabled = el.change.disabled = stop; el.save.classList.toggle('is-due', due);
    el.play.disabled = $('#prev-line').disabled = $('#next-line').disabled = state.processing;
    el.status.classList.toggle('is-busy', state.processing);
    if (!state.processing) {
      el.status.textContent = !due ? '저장됨' : Object.values(F).some(f => f.savedName) ? '저장 안 한 수정 있음' : '아직 저장 안 함';
      el.note.textContent = F.dub ? `더빙 원본 ${fmt(Math.round(F.dub.sourceDur))} → 편집본 ${fmt(Math.round(F.dub.total))}` : '';
    } else el.note.textContent = '';
  }
  function transport() {
    if (!layout) return;
    el.time.innerHTML = `${fmt(state.playPos, true)} <span>/ ${fmt(layout.total, true)}</span>`;
    el.playIcon.innerHTML = state.playing || state.raw ? '<rect x="3.5" y="3" width="3.2" height="10"/><rect x="9.3" y="3" width="3.2" height="10"/>' : '<path d="M4.5 3.2L12.8 8l-8.3 4.8V3.2z"/>';
    el.play.setAttribute('aria-label', state.playing || state.raw ? '멈춤' : '재생');
    const c = state.playing && active ? layout.clips.find(c => state.playPos >= c.start && state.playPos < c.end) : null, at = c ? rows[c.row].line : null;
    if (c) {
      const ws = [...($(`.script-line[data-line="${at}"]`) || el.paper).querySelectorAll('.w')], n = ws.reduce((s, w) => s + w.textContent.length, 0);
      const mates = layout.clips.filter(x => rows[x.row].line === at), chars = x => sent(x.row).text.replace(/\s/g, '').length, all = mates.reduce((s, x) => s + chars(x), 0) || 1;
      let left = (mates.filter(x => x.row < c.row).reduce((s, x) => s + chars(x), 0) + (state.playPos - c.start) / (c.end - c.start) * chars(c)) / all * n;
      ws.forEach(w => { w.classList.toggle('is-said', left > 0); left -= w.textContent.length; });
    }
    if (at !== transport.at) { transport.at = at; el.paper.querySelectorAll('.is-playing').forEach(n => n.classList.remove('is-playing')); if (at != null) $(`.script-line[data-line="${at}"]`)?.classList.add('is-playing'); }
  }
  function fitScript() {
    const s = el.scroll, keep = s.scrollTop; s.dataset.fit = '0';
    if (getComputedStyle(s).overflowY === 'visible') { s.dataset.fit = '1'; return; }
    for (const x of ['0', '1', '2', '3', '4']) { s.dataset.fit = x; if (s.scrollHeight <= s.clientHeight) break; }
    s.scrollTop = keep;
  }
  function renderAll() { if (!J || state.processing) return; el.title.textContent = J.title; layout = compute(); transport.at = null; tellChecked(); renderTabs(); renderScript(); renderInspector(); toolbar(); transport(); draw(); }

  /* ---------- 누르기 ---------- */
  el.paper.onclick = e => { const n = e.target.closest('[data-line]'); if (n && !state.processing && !state.busy) selectRow(rows.findIndex(r => r.line === +n.dataset.line)); };
  el.tabs.onclick = e => { const n = e.target.closest('[data-file]'); if (n && !state.busy) setFile(n.dataset.file); };
  el.inspector.onclick = e => {
    const b = e.target.closest('button'), i = state.selected; if (!b) return;
    if (b.dataset.row) { selectRow(+b.dataset.row); return listen(+b.dataset.row); }
    const act = {
      'to-list': showList,      'cancel-process': cancelProcessing, confirm, relisten: () => listen(i), later: () => nextIssue(1), 'go-next': () => nextIssue(1), 'drop-line': () => dropRow(i), undrop: () => { push(); edit(i).dropped = false; edited(null); },
      'add-recording': () => pickRecording(i), 'pick-audio': () => pickRecording(i), 'btn-reset-line': () => resetRow(i), 'gap-auto': () => { push(); edit(i).gap = null; edited(null); },
      'open-folder': () => api('reveal', { what: 'folder' }).catch(fail), 'open-report': () => api('reveal', { what: 'report' }).catch(fail)
    }[b.id];
    if (b.id === 'cancel-process') return act(); if (locked()) return;
    if (act) act();
    else if (b.dataset.gap) { push(); edit(i).gap = r2(clamp(layout.gaps.find(g => g.row === i).val + +b.dataset.gap, gapMin(rows[i].file), GAP_MAX)); edited(null, () => $(`[data-gap="${b.dataset.gap}"]`)?.focus({ preventScroll: true })); }
    else if (b.dataset.take) setTake(i, +b.dataset.take);
    else if (b.dataset.cut) toggleCut(i, el.inspector._cuts[+b.dataset.cut].m);
  };
  el.inspector.oninput = e => {
    if (e.target.id !== 'gap-slider' || locked() && !state.slide) return;
    const i = state.selected, v = +e.target.value;
    if (!state.slide) { pause(); state.slide = layout; }
    layout = previewDrag(state.slide, { kind: 'gap', row: i }, v - state.slide.gaps.find(g => g.row === i).val); $('#gap-val').textContent = v.toFixed(2) + '초'; draw(); transport();
  };
  el.inspector.onchange = e => {
    const i = state.selected;
    if (e.target.id === 'gap-slider') { state.slide = null; push(); edit(i).gap = r2(+e.target.value); edited(null, () => listenEdge('gap', i)); }
    if (e.target.id === 'iv-denoise' || e.target.id === 'iv-clarity') {
      const k = e.target.id.slice(3), v = e.target.value, keyOf = rows[i].file; push(); data[keyOf][k] = v;
      const f = F[keyOf]; f.doneSound = f.doneSound ?? saved[keyOf].denoise + saved[keyOf].clarity; f.done = f.done ?? strip(saved[keyOf]);
      busy('소리 다듬는 중. 녹음이 길면 1분쯤 걸립니다.', async () => { try { await sync(); } catch (x) { data = state.undo.pop(); throw x; } loadPeaks(keyOf); tellDirty(); }).then(() => listen(i));
    }
  };
  const move = d => { if (state.busy) return; const i = (state.selected ?? (d > 0 ? -1 : rows.length)) + d; if (rows[i]) selectRow(i); };
  $('#sel-play').onclick = () => state.sel && play(...state.sel); $('#sel-cut').onclick = deleteSelection;
  el.undo.onclick = undo; el.redo.onclick = redo; el.play.onclick = toggle;
  $('#prev-line').onclick = () => move(-1); $('#next-line').onclick = () => move(1); el.prevIssue.onclick = () => nextIssue(-1); el.nextIssue.onclick = () => nextIssue(1);
  const KEYS = [['클릭', '재생 위치 옮기기'], ['끌기', '구간 고르기'], ['Delete', '고른 구간 지우기'], ['문장 양 끝 끌기', '시작과 끝 조절'], ['문장 사이 끌기', '쉼 조절, 두 번 누르면 자동 값'], ['✂ / ↺', '되살리기 / 다시 자르기'], ['문장 두 번 누르기', '그 문장 확대'], ['오른쪽 클릭', '듣기, 녹음 바꾸기'], ['휠', '좌우로 이동'], ['Ctrl + 휠', '확대와 축소'], ['Space', '재생과 멈춤, 고른 구간 듣기'], ['← →', '앞뒤 문장'], ['N / Shift + N', '다음 / 이전 확인할 곳'], ['Enter', '그대로 쓰고 다음으로'], ['R', '다시 듣기'], ['1 2 3', '그 번호 녹음으로 바꾸기'], ['Home', '처음으로'], ['Esc', '멈춤, 선택 해제'], ['Ctrl + Z', '되돌리기'], ['Ctrl + Shift + Z', '다시 실행'], ['Ctrl + S', '저장']];
  function toggleKeys(on) {
    const p = $('.keys-popover'); el.keys.setAttribute('aria-expanded', String(!!on));
    if (!on) return p?.remove(); if (p) return;
    const d = document.createElement('div'); d.className = 'keys-popover'; d.setAttribute('role', 'dialog'); d.setAttribute('aria-label', '단축키');
    d.innerHTML = `<dl>${KEYS.map(([a, b]) => `<div><dt>${a}</dt><dd>${b}</dd></div>`).join('')}</dl>`; document.body.appendChild(d);
  }
  el.keys.onclick = () => toggleKeys(!$('.keys-popover'));
  document.addEventListener('pointerdown', e => { if (!e.target.closest('.context-menu')) closeMenu(); if (!e.target.closest('.keys-popover,#keys-help')) toggleKeys(false); });
  // 마우스로 누른 버튼에 포커스가 남아 Space·Enter를 가로채지 않게
  document.addEventListener('click', e => { if (e.detail > 0) e.target.closest('.app button')?.blur(); });

  async function save() {
    if (state.processing || state.busy) return;
    pause(); $('.toast')?.remove(); try { await sync(); } catch (e) { return fail(e); }
    const ch = changedFiles(), miss = rows.map((_, i) => i).filter(isMissing); let names; try { names = await api('names', { files: ch }); } catch (e) { return fail(e); }
    window.SavePanel.show({
      files: Object.values(F).map(f => ({ name: names[f.key] || f.savedName || f.name + '.wav', kind: f.kind === 'dub' ? 'dub' : 'iv', dur: f.total, changed: ch.includes(f.key) })),
      folder: J.folder, left: openIssues().filter(i => !isMissing(i)).length, unresolved: miss.map(i => ({ line: i, text: sent(i).text })), onShowLine: i => selectRow(i), onOpenFolder: () => api('reveal', { what: 'folder' }).catch(fail),
      onSave: async () => {
        const now = changedFiles(), r = await api('save', { files: Object.fromEntries(now.map(k => [k, data[k]])) });
        for (const k of now) saved[k] = clone(data[k]); r.files.forEach(x => { F[x.key].savedName = x.name; });
        await tellDirty(); renderAll(); return r.files;
      }
    });
  }
  el.save.onclick = save; el.change.onclick = () => api('desk').catch(fail); el.issueCount.onclick = showList;
  window.addEventListener('keydown', e => {
    const mod = e.ctrlKey || e.metaKey, t = e.target, k = e.key.toLowerCase();
    if (el.app.hidden || document.querySelector('dialog[open]')) return;
    if (mod && (k === 's' || e.code === 'KeyS')) { e.preventDefault(); return save(); }
    if (state.processing || state.busy || /^(TEXTAREA|SELECT)$/.test(t.tagName) || (t.tagName === 'INPUT' && t.type !== 'range')) return;
    if (mod) { if (e.code === 'KeyZ') { e.preventDefault(); e.shiftKey ? redo() : undo(); } else if (e.code === 'KeyY') { e.preventDefault(); redo(); } return; }
    if (t.tagName === 'INPUT' && /^(Arrow|Home)/.test(e.key)) return;
    if (t.closest?.('button') && (e.code === 'Space' || e.key === 'Enter')) return;
    const n = t.closest?.('[data-line]'), at = n ? rows.findIndex(r => r.line === +n.dataset.line) : -1;
    if (e.code === 'Space') { e.preventDefault(); toggle(); }
    else if (e.key === 'Enter') { if (n && +n.dataset.line !== rows[state.selected]?.line) selectRow(at); else confirm(); }
    else if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); deleteSelection(); }
    else if (e.key === 'Escape') { if ($('.context-menu') || $('.keys-popover')) { closeMenu(); toggleKeys(false); } else if (state.playing || state.raw) pause(); else { state.sel = null; draw(); } }
    else if (e.key === 'Home') { e.preventDefault(); seek(0); el.viewport.scrollLeft = 0; }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); move(-1); } else if (e.key === 'ArrowRight') { e.preventDefault(); move(1); }
    else if (e.code === 'KeyN') nextIssue(e.shiftKey ? -1 : 1); else if (e.code === 'KeyR') listen(state.selected);
    else if (/^[1-9]$/.test(e.key) && state.selected != null && !isNone(state.selected)) setTake(state.selected, +e.key - 1);
  });
  window.addEventListener('resize', () => { if (el.app.hidden || !J || state.processing) return; fitScript(); draw(); });
  const stage = new ResizeObserver(() => { if (el.app.hidden || !J || state.processing) return; fitScript(); draw(); }); stage.observe(el.viewport);   // 처리가 끝나고 파형 칸이 줄어드는 동안

  /* ---------- 처리 화면: 엔진이 알려 주는 진행만큼 원본 파형이 칠해진다 ---------- */
  const STEPS = ['원고 읽기', '더빙 받아쓰기', '인터뷰 찾기', '저장'];
  const wait = ms => new Promise(r => setTimeout(r, ms));
  function showSteps(p, skip) {
    const t = `<span class="tabular">${fmt(p.elapsed)} 지남</span>`;
    const html = ihead('편집하는 중', t) + sect('', STEPS.map((x, k) => { const off = skip.includes(k), s = off ? '' : k < p.step ? 'is-done' : k === p.step ? 'is-current' : ''; return `<div class="processing-step ${s}"><span>${x}</span><span>${off ? '건너뜀' : k < p.step ? '✓' : k === p.step ? (p.part ? `${p.part[0]} / ${p.part[1]}` : '진행 중') : ''}</span></div>`; }).join('')) + acts('<button id="cancel-process" class="btn-secondary">취소</button>');
    if (html !== showSteps.last) el.inspector.innerHTML = showSteps.last = html;
    el.status.textContent = p.text;
  }
  function drawRaw(P, frac, iv) {
    const [w, h] = canvasSize(), wy = RULER + LABEL, foot = h - 6, x = frac * w, c = K[iv ? 'iv' : 'dub']; el.space.style.width = w + 'px';
    rect(K.bg, 0, 0, w, h); if (!P) return; ruler(w, w / P.duration, 0, P.duration);
    if (x > 1) round(c[1], 0, RULER, x, foot - RULER, K.rad);
    const H = foot - wy - 4, part = (a, b, color, k) => { cx.save(); cx.beginPath(); cx.rect(a, 0, b - a, h); cx.clip(); wave(P, 0, P.duration, 0, w, wy + H * (1 - k) / 2, H * k, color, w); cx.restore(); };
    part(x, w, K.raw, .72); part(0, x, c[0], .86);
    if (frac > 0 && frac < 1) for (let k = 0; k < 6; k++) part(Math.max(0, x - 72 + k * 12), x - 60 + k * 12, '#ffffff', .88 + k * .024);   // 지금 듣는 곳
    if (frac > 0 && frac < 1) head(x, h);
  }
  // 마무리: 쓰지 않는 소리는 붉게 떨어지고, 찾은 문장이 차례로 원고 순서에 붙는다
  async function join(run) {
    const f = F[state.file]; if (!f.peaks) f.peaks = await getPeaks('file=' + f.key); const P = f.peaks, L = compute(state.file), iv = f.kind === 'interview';
    if (!P || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const t0 = performance.now();
    await new Promise(done => {
      const loop = () => {
        if (state.run !== run) return done();
        const t = (performance.now() - t0) / 1900, ease = x => { x = clamp(x, 0, 1); return x < .5 ? 4 * x ** 3 : 1 - (2 - 2 * x) ** 3 / 2; }, z = ease((t - .3) / .7), [w, h] = canvasSize(), wy = RULER + LABEL, foot = h - 6, c = K[iv ? 'iv' : 'dub'], a = w / P.duration, b = w / L.total, parts = L.clips.flatMap(q => q.parts), used = parts.slice().sort((m, n) => m.s - n.s), fall = clamp((t - .12) / .4, 0, 1);
        rect(K.bg, 0, 0, w, h); if (t < .25 || t > .95) ruler(w, t < .5 ? a : b, 0, t < .5 ? P.duration : L.total);
        let from = 0; cx.globalAlpha = 1 - fall;
        for (const p of [...used, { s: P.duration, e: P.duration }]) { if (p.s > from) wave(P, from, p.s, from * a, (p.s - from) * a, wy + fall * fall * h * .5, foot - wy - 4, K.red, w); from = Math.max(from, p.e); }
        cx.globalAlpha = 1;
        parts.forEach((p, k) => { const y = ease((t - .25 - k / parts.length * .35) / .4), x = p.s * a + (p.outStart * b - p.s * a) * y, ww = (p.e - p.s) * (a + (b - a) * y), up = Math.sin(y * Math.PI) * h * .07; round(c[1], x, RULER - up, ww, foot - RULER, K.rad); wave(P, p.s, p.e, x, ww, wy - up, foot - wy - 4, y > 0 && y < 1 ? '#ffffff' : c[0], w); });
        t < 1 ? (document.hidden ? setTimeout(loop, 60) : requestAnimationFrame(loop)) : done();
      }; loop();
    });
  }
  async function startProcessing(o) {
    const run = ++state.run; pause(); el.app.hidden = false; Object.assign(state, { processing: true, sel: null }); el.app.classList.add('is-processing');
    const parsed = await api('parse', { script: o.script, full: true }), lines = parsed.lines, skip = [...(o.dub ? [] : [1]), ...(o.interviews.length ? [] : [2])];
    el.title.textContent = o.title; layout = null; el.time.innerHTML = '0:00.0'; el.tabs.innerHTML = ''; showSteps.last = ''; toolbar(); renderIssues();
    el.paper.innerHTML = lines.map((l, i) => scriptRow(l, i, lines[i - 1]?.kind, 'is-pending', '', '')).join(''); fitScript();
    const dubs = lines.map((l, i) => i).filter(i => lines[i].kind === 'dub'); let input = null, P = null, shown = 0, goal = 0, p = { step: 0, text: '원고 읽는 중', elapsed: 0 }, anim = 0;
    const found = n => dubs.slice(0, n).forEach(i => $(`.script-line[data-line="${i}"]`)?.classList.remove('is-pending'));
    drawRaw(null, 0, false);   // 처리 중에는 그림을 그리지 않음 (음성인식이 CPU를 다 쓰게)
    try {
      for (; ;) {
        p = await api('progress'); if (state.run !== run) return;
        if (p.input) input = p.input;
        if (p.part && p.unit === '조각') goal = p.part[0] / p.part[1];
        if (p.unit === '문장') { goal = 1; if (p.part) found(p.part[0]); } if (p.step > 1) found(dubs.length);
        showSteps(p, skip); if (p.state !== 'running') break; await wait(150);
      }
      if (p.state === 'error') throw new Error(p.error); if (p.state !== 'done') throw null;
      const v = await api('job'); if (state.run !== run) return; cancelAnimationFrame(anim); build(v); if (state.run === run) openEditor();
    } catch (_) { cancelAnimationFrame(anim); if (state.run === run) api('quit').catch(() => { }); }              // 오류는 입력 창이 알려 준다
  }
  async function cancelProcessing() {
    state.run++;
    const r = await api('cancel').catch(() => ({}));
    if (r.done) { build(await api('job')); openEditor(); } else { $('#cancel-process').disabled = true; api('quit').catch(() => { }); }   // 누르는 사이에 끝났으면 결과를 연다
  }
  function openEditor() {
    state.processing = el.app.hidden = false; el.app.classList.remove('is-processing'); document.body.dataset.done = '1'; el.title.textContent = J.title; document.title = J.title + ' - 리포트 음성 편집기';
    if (F.dub) F.dub.sourceDur = J.inputs.dub?.duration ?? F.dub.duration;
    layout = compute(); state.selected = null; renderAll(); tellDirty();     // 아직 저장 안 한 파일이 있으면 닫을 때 물음
    buffer(state.file).catch(() => { });                              // 처음 누른 재생이 바로 나오게
  }
  // 입력 창: 처리가 도는 동안 지켜보다가 끝나면 시작 버튼을 다시 연다
  async function inputWindow() {
    const S = window.StartScreen, recent = () => api('recent').catch(() => []);
    let timer = 0;
    // 뒤에 있는 창은 시계가 느려지므로, 앞으로 나올 때도 바로 확인한다
    async function watch() {
      clearTimeout(timer); let s; try { s = await api('status'); } catch (_) { return; }
      const was = S.state.running; if (s.running !== was) S.running(s.running);
      if (s.running) { clearTimeout(timer); timer = setTimeout(watch, 400); } else { if (was && s.error) S.error(s.error); S.recent(await recent()); }
    }
    S.show({
      recent: await recent(),
      onStart: async o => { try { await api('start', { script: o.script, dub: o.dub?.path || null, interviews: o.interviews.map(x => x.path), denoise: o.denoise, clarity: o.clarity }); S.running(true); watch(); } catch (e) { S.error(e.message); } },
      onOpen: async q => { try { await api('open', q); S.recent(await recent()); } catch (e) { S.error(e.message); } }
    });
    window.addEventListener('focus', watch); document.addEventListener('visibilitychange', watch); watch();
  }
  async function boot() {
    el.app.hidden = true; const t = await api('task');
    if (t.role === 'input') return inputWindow();
    if (t.state === 'done') { build(await api('job')); return openEditor(); }
    startProcessing(t);
  }

  window.__app = {
    state, play, pause, select: selectRow, setTake, total: () => layout.total, clips: () => layout.clips.map(c => ({ line: c.row, start: c.start, end: c.end })), files: () => F, file: () => state.file, setFile, rows: () => rows,
    edits: () => clone(data), issues: openIssues, sel: () => state.sel && state.sel.slice(), layout: () => layout, tx, changed: changedFiles, buffer, useRecording, idle: () => !pending.size && !state.busy && !state.processing, row: i => clone(edit(i)), toast
  };
  document.fonts?.ready.then(() => { if (layout) draw(); });
  boot();
})();
