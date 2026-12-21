/* start.js — window.StartScreen */
(function () {
  'use strict';

  var root = null;
  var opts = {};

  var state = {
    script: '',
    dub: null,         // { path, name, duration }
    interviews: [],    // [{ path, name, duration }]
    denoise: '끄기',
    clarity: '끄기',
    parsed: { reporter: 0, interviews: [] },
    running: false     // 앞 리포트를 처리하는 중 (처리는 한 번에 하나)
  };

  function fmtDur(sec) {
    if (typeof sec !== 'number' || !isFinite(sec) || sec < 0) return '—';
    var total = Math.round(sec);
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  // 원고 나누기는 엔진에 물어본다 (처리 결과와 같은 기준)
  var parseTimer = null, parseSeq = 0;
  function parseSoon() {
    clearTimeout(parseTimer);
    parseTimer = setTimeout(function () {
      var n = ++parseSeq;
      window.api('parse', { script: state.script }).then(function (p) {
        if (n !== parseSeq) return;
        state.parsed = p;
        updateView();
      }, function () { });
    }, 150);
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  var dropKind = null;
  function zone(kind, title, hint) {
    return '<section class="ld-zone" data-kind="' + kind + '"><div class="ld-row"><span class="ss-label">' + title + '</span></div><div class="ld-list"><ul class="ss-files"></ul></div>' +
      '<button type="button" class="ss-drop" aria-label="' + title + ' 파일 찾기"><b>' + title + ' 파일을 놓으세요</b><span class="ld-hint">' + hint + '</span><span class="ss-drop-action">찾기</span></button></section>';
  }

  function buildDom() {
    if (root) return root;
    root = el('section', 'ss-root');
    root.hidden = true;
    root.innerHTML =
      '<canvas class="ld-wave" aria-hidden="true"></canvas>' +
      '<header class="ss-bar"><img class="ss-icon" src="icon.png" alt="" width="28" height="28"><div class="ss-recent"></div>' +
      '<div class="ss-bar-right"><button type="button" class="ss-btn" id="ss-clear">모두 비우기</button></div></header>' +
      '<div class="ld">' +
      '<div class="ld-cards"><section class="ld-script"><div class="ld-row"><label class="ss-label" for="ss-script">원고</label><span class="ss-count"></span></div>' +
      '<textarea id="ss-script" class="ss-textarea" spellcheck="false" placeholder="원고를 여기에 붙여넣으세요"></textarea></section>' +
      '<div class="ld-files">' + zone('dub', '더빙', '문장을 읽은 녹음 하나') + zone('interview', '인터뷰', '여러 개를 한꺼번에 넣어도 됩니다') + '</div></div>' +
      '<div class="ss-actions"><p class="ss-missing" role="status"></p><button type="button" class="ss-btn-primary" id="ss-start"></button></div></div>';
    var q = function (x) { return root.querySelector(x); };
    var openInfoBtn = el('button', 'ss-btn ss-btn-text', '지난 편집 열기');
    openInfoBtn.type = 'button';
    openInfoBtn.addEventListener('click', function () {
      pick('project', false, function (files) { opts.onOpen({ path: files[0].path }); });
    });
    var denoise = makeSelect('ss-denoise', '인터뷰 잡음 제거', state.denoise, function (v) { state.denoise = v; });
    var clarity = makeSelect('ss-clarity', '목소리 또렷하게', state.clarity, function (v) { state.clarity = v; });
    var sound = el('div', 'ss-sound-grid');
    sound.append(denoise.wrap, clarity.wrap);
    var matches = el('ul', 'ss-matches');
    q('[data-kind=interview] .ld-list').append(matches, sound);
    root._refs = {
      recent: q('.ss-recent'), clearBtn: q('#ss-clear'), openInfoBtn: openInfoBtn,
      countEl: q('.ss-count'), textarea: q('textarea'), matchList: matches, sound: sound,
      denoise: denoise.select, clarity: clarity.select, missingEl: q('.ss-missing'), startBtn: q('#ss-start'), wave: q('.ld-wave')
    };
    var r = root._refs;
    r.clearBtn.addEventListener('click', function () {
      state.script = r.textarea.value = '';
      state.dub = null; state.interviews = []; state.error = '';
      r.denoise.value = state.denoise = r.clarity.value = state.clarity = '끄기';
      updateView();
      r.textarea.focus();
    });
    r.textarea.addEventListener('input', function () { state.script = r.textarea.value; updateView(); parseSoon(); });
    root.querySelectorAll('.ld-zone').forEach(function (z) {
      var kind = z.dataset.kind;
      z.querySelector('.ss-drop').addEventListener('click', function () { pick('audio', kind === 'interview', function (files) { set(kind, files); }); });
    });
    r.startBtn.addEventListener('click', triggerStart);
    // 놓은 칸을 기억해 둔다. 파일의 위치는 창이 알려 준다 (report_editor_app.py → dropped)
    var isFile = function (e) { return e.dataTransfer && [].indexOf.call(e.dataTransfer.types, 'Files') >= 0; };
    var over = function (z) { root.querySelectorAll('.ld-zone').forEach(function (x) { x.classList.toggle('is-over', x === z); }); };
    root.addEventListener('dragover', function (e) { if (isFile(e)) { e.preventDefault(); over(e.target.closest('.ld-zone')); } });
    root.addEventListener('dragleave', function (e) { if (!e.relatedTarget || !root.contains(e.relatedTarget)) over(null); });
    root.addEventListener('drop', function (e) {
      if (!isFile(e)) return;
      e.preventDefault(); over(null);
      var z = e.target.closest('.ld-zone');
      dropKind = z ? z.dataset.kind : null;
    });
    root.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !r.startBtn.disabled) { e.preventDefault(); triggerStart(); }
    });
    window.addEventListener('resize', drawWave);
    document.body.appendChild(root);
    return root;
  }

  // 제목 뒤 파형: 더빙을 넣으면 그 녹음의 실제 파형이 나타난다
  var wave = { path: null, data: null, at: 0 };
  function loadWave() {
    var f = state.dub || state.interviews[0], path = f ? f.path : null;
    if (path === wave.path) return;
    wave = { path: path, data: null, at: 0 };
    drawWave();
    if (!path) return;
    window.get('/api/peaks?input=' + encodeURIComponent(path)).then(function (r) { return r.ok ? r.arrayBuffer() : null; }).then(function (b) {
      if (!b || wave.path !== path) return;
      wave.data = new Uint8Array(b); wave.at = performance.now();
      drawWave();
    }, function () { });
  }
  function drawWave() {
    if (!root || root.hidden) return;
    var c = root._refs.wave, w = c.clientWidth, h = c.clientHeight, d = devicePixelRatio || 1, g = c.getContext('2d');
    c.width = w * d; c.height = h * d; g.scale(d, d); g.fillStyle = '#f5f4f1';
    var calm = matchMedia('(prefers-reduced-motion: reduce)').matches, t = calm ? 9 : (performance.now() - wave.at) / 1000, n = Math.floor(w / 7), P = wave.data;
    for (var i = 0; P && i < n; i++) {
      var v = 0, k = Math.floor(i / n * P.length), z = Math.max(k + 1, Math.floor((i + 1) / n * P.length)), st = Math.max(1, Math.floor((z - k) / 60));
      for (; k < z; k += st) v = Math.max(v, P[k] / 255);
      var e = Math.min(1, Math.max(0, (t - i / n * .7) / .5)), q = Math.max(4, v * (1 - Math.pow(1 - e, 3)) * h * .94);
      g.beginPath(); g.roundRect(i * 7 + 1.5, (h - q) / 2, 4, q, 2); g.fill();
    }
    if (P && t < 1.3) requestAnimationFrame(drawWave);
  }

  function makeSelect(id, labelText, initial, onChange) {
    var wrap = el('div', 'ss-field');
    var label = el('label', 'ss-field-label', labelText);
    label.setAttribute('for', id);
    var select = document.createElement('select');
    select.id = id;
    select.className = 'ss-select';

    var levels = ['끄기', '약', '중', '강'];
    for (var i = 0; i < levels.length; i++) {
      var opt = document.createElement('option');
      opt.value = levels[i];
      opt.textContent = levels[i];
      if (levels[i] === initial) opt.selected = true;
      select.appendChild(opt);
    }

    select.addEventListener('change', function () {
      onChange(select.value);
    });

    wrap.appendChild(label);
    wrap.appendChild(select);
    return { wrap: wrap, select: select };
  }

  function pick(kind, multiple, fn) {
    window.api('pick', { kind: kind, multiple: multiple }).then(function (files) { if (files.length) fn(files); }, function (e) { error(e.message); });
  }
  // 원래 프로그램과 같다: 더빙은 새 파일로 바뀌고, 인터뷰는 찾기로 고르면 바뀌고 끌어다 놓으면 더해진다
  function set(kind, files) {
    var ok = files.filter(function (f) { return f.duration != null; });
    state.error = ok.length < files.length ? files.filter(function (f) { return f.duration == null; })[0].name + ': 소리를 읽을 수 없는 파일입니다.' : '';
    if (ok.length && kind === 'dub') {
      state.dub = ok[ok.length - 1];
      if (ok.length > 1) state.error = '더빙은 하나만 넣을 수 있어 마지막 파일만 넣었습니다.';
    } else if (ok.length) state.interviews = ok.filter(function (f, i) { return ok.findIndex(function (x) { return x.path === f.path; }) === i; });
    updateView();
  }
  function dropped(paths) {
    var kind = dropKind;
    dropKind = null;
    if (!kind) return error('더빙 칸이나 인터뷰 칸 위에 놓아 주세요.');
    window.api('info', { paths: paths }).then(function (files) { set(kind, kind === 'dub' ? files : state.interviews.concat(files)); }, function (e) { error(e.message); });
  }
  function error(text) {
    state.error = text;
    updateView();
  }

  function renderFiles() {
    var r = root._refs;
    root.querySelectorAll('.ld-zone').forEach(function (z) {
      var dub = z.dataset.kind === 'dub', list = dub ? (state.dub ? [state.dub] : []) : state.interviews, ul = z.querySelector('.ss-files');
      z.classList.toggle('has-files', !!list.length);
      z.querySelector('b').textContent = !list.length ? (dub ? '더빙' : '인터뷰') + ' 파일을 놓으세요' : dub ? '다른 파일로 바꾸기' : '끌어다 놓아 더 넣기';
      var now = list.map(function (f) { return f.path; }).join('\n');
      if (ul._shown === now) return;                 // 그대로면 다시 그리지 않는다
      ul._shown = now;
      ul.innerHTML = '';
      list.forEach(function (f) {
        var li = el('li', 'ss-file'), del = el('button', 'ss-file-del', '×');
        del.type = 'button';
        del.setAttribute('aria-label', f.name + ' 빼기');
        del.addEventListener('click', function () {
          if (dub) state.dub = null; else state.interviews = state.interviews.filter(function (x) { return x !== f; });
          updateView();
        });
        var name = el('span', 'ss-file-name', f.name);
        name.title = f.path;
        li.append(name, el('span', 'ss-file-dur', fmtDur(f.duration)), del);
        ul.appendChild(li);
      });
    });
    loadWave();
  }

  function when(t) {
    var d = new Date(t * 1000), now = new Date(), hm = d.getHours() + ':' + (d.getMinutes() < 10 ? '0' : '') + d.getMinutes();
    return (d.toDateString() === now.toDateString() ? '오늘' : d.getMonth() + 1 + '월 ' + d.getDate() + '일') + ' ' + hm;
  }
  function renderRecent(list) {
    var box = root._refs.recent;
    box.innerHTML = '';
    if (list.length) box.appendChild(el('span', 'ss-recent-label', '지난 작업'));
    list.forEach(function (j) {
      var b = el('button', 'ss-btn', j.title + ' · ' + when(j.time));
      b.type = 'button';
      b.title = j.title;
      b.addEventListener('click', function () { opts.onOpen({ id: j.id }); });
      box.appendChild(b);
    });
    root.querySelector('.ss-bar-right').prepend(root._refs.openInfoBtn);
  }

  function updateView() {
    if (!root || !root._refs) return;
    var r = root._refs;

    var parsed = state.script.trim() ? state.parsed : { reporter: 0, interviews: [] };
    if (state.script.trim()) {
      r.countEl.textContent = '기자 문장 ' + parsed.reporter + '개 · 인터뷰 ' + parsed.interviews.length + '개';
    } else {
      r.countEl.textContent = '';
    }

    r.clearBtn.hidden = !(state.script || state.dub || state.interviews.length);
    var hasScript = state.script.trim().length > 0;
    var hasAudio = !!(state.dub || state.interviews.length > 0);

    renderFiles();

    // 원고 속 인터뷰 가운데 파일이 안 보이는 사람만 알린다
    r.matchList.innerHTML = '';
    var names = parsed.interviews.filter(function (n, i, a) { return a.indexOf(n) === i; });
    if (names.length > 0 && state.interviews.length) {
      r.matchList.hidden = false;
      for (var i = 0; i < names.length; i++) {
        var name = names[i];
        var matched = null;
        for (var j = 0; j < state.interviews.length; j++) {
          if (state.interviews[j].name.normalize('NFC').indexOf(name) !== -1) {
            matched = state.interviews[j].name;
            break;
          }
        }
        if (matched) continue;
        var li = el('li', 'ss-match');
        li.appendChild(el('span', 'ss-match-name', name));
        li.appendChild(el('span', 'ss-match-miss', '이름이 맞는 파일 없음'));
        r.matchList.appendChild(li);
      }
    } else {
      r.matchList.hidden = true;
    }

    var need = [hasScript ? '' : '원고', hasAudio ? '' : '녹음'].filter(Boolean).join('와 ');
    r.startBtn.disabled = !!need || state.running;
    r.startBtn.textContent = state.running ? '편집하는 중' : '편집 시작';
    r.missingEl.textContent = state.error || (state.running ? '' : need ? need + (hasAudio ? '가' : '이') + ' 필요합니다' : '');
    r.missingEl.classList.toggle('is-error', !!state.error);
  }

  function triggerStart() {
    if (root._refs.startBtn.disabled) return;
    state.error = '';
    updateView();
    opts.onStart({
      script: state.script,
      dub: state.dub,
      interviews: state.interviews.slice(),
      denoise: state.denoise,
      clarity: state.clarity
    });
  }

  function show(options) {
    opts = options;
    buildDom();
    renderRecent(opts.recent);
    updateView();
    root.hidden = false;
    drawWave();
  }
  function running(on) { state.running = on; updateView(); }

  window.StartScreen = {
    show: show,
    dropped: dropped,
    error: error,
    set: set,
    running: running,
    recent: renderRecent,
    state: state,
    get element() {
      return buildDom();
    }
  };
})();
