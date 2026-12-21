/* save.js — window.SavePanel */
(function () {
  'use strict';

  var dialog = null;

  function fmtDur(sec) {
    if (typeof sec === 'string') return sec;
    if (typeof sec !== 'number' || !isFinite(sec) || sec < 0) return '—';
    var total = Math.round(sec);
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement('dialog');
    dialog.className = 'sv-dialog';
    dialog.setAttribute('aria-labelledby', 'sv-title');
    document.body.appendChild(dialog);
    return dialog;
  }

  function hide() {
    if (dialog && dialog.open) {
      dialog.close();
    }
  }

  function show(options) {
    var opts = options || {};
    var files = Array.isArray(opts.files) ? opts.files : [];
    var folder = opts.folder || '더빙 원본과 같은 폴더';
    var unresolved = Array.isArray(opts.unresolved) ? opts.unresolved : [];
    var onShowLine = opts.onShowLine;
    var any = files.some(function (f) { return f.changed; });

    var dlg = ensureDialog();
    dlg.innerHTML = '';

    // Header
    var head = el('div', 'sv-head');
    var title = el('h2', 'sv-title', any ? '저장할 파일' : '저장할 수정이 없습니다');
    title.id = 'sv-title';
    head.appendChild(title);
    dlg.appendChild(head);

    // Body
    var body = el('div', 'sv-body');

    // File list
    if (files.length > 0) {
      var list = el('ul', 'sv-files');
      for (var i = 0; i < files.length; i++) {
        var f = files[i];
        var li = el('li', 'sv-file');
        var left = el('div', 'sv-file-left');
        left.appendChild(el('span', 'sv-file-name', f.name || ''));
        if (f.changed) {
          left.appendChild(el('span', 'sv-file-changed', '저장'));
        } else if (any) left.appendChild(el('span', 'sv-file-kept', '저장되어 있음'));
        li.appendChild(left);
        li.appendChild(el('span', 'sv-file-dur', fmtDur(f.dur)));
        list.appendChild(li);
      }
      body.appendChild(list);
    }

    // Folder & skipped
    var meta = el('div', 'sv-meta');
    var folderRow = el('div', 'sv-folder');
    folderRow.appendChild(el('span', 'sv-folder-label', '저장 위치'));
    folderRow.appendChild(el('span', 'sv-folder-val', folder));
    meta.appendChild(folderRow);

    body.appendChild(meta);

    // Unresolved
    if (unresolved.length > 0) {
      var unBox = el('div', 'sv-unresolved');
      unBox.appendChild(el('p', 'sv-unresolved-title', '녹음에 없는 문장 ' + unresolved.length + '개'));
      var unList = el('ul', 'sv-unresolved-list');
      for (var u = 0; u < unresolved.length; u++) {
        (function (item) {
          var li = el('li', 'sv-unresolved-item');
          li.appendChild(el('span', 'sv-unresolved-text', item.text || ''));
          var showBtn = el('button', 'sv-btn', '문장 보기');
          showBtn.type = 'button';
          showBtn.addEventListener('click', function () {
            hide();
            if (typeof onShowLine === 'function') onShowLine(item.line);
          });
          li.appendChild(showBtn);
          unList.appendChild(li);
        })(unresolved[u]);
      }
      unBox.appendChild(unList);
      body.appendChild(unBox);
    }

    dlg.appendChild(body);

    // Footer
    if (opts.left) body.appendChild(el('p', 'sv-left', '아직 확인하지 않은 곳이 ' + opts.left + '개 있습니다.'));
    var foot = el('div', 'sv-foot');
    if (any) meta.appendChild(el('p', 'sv-skipped', '원본 녹음은 그대로 둡니다. 다시 저장하면 같은 파일에 덮어씁니다.'));
    var folderBtn = el('button', 'sv-btn', '폴더 열기');
    folderBtn.type = 'button';
    folderBtn.addEventListener('click', opts.onOpenFolder);
    var closeBtn = el('button', 'sv-btn', '닫기');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', hide);

    var saveBtn = el('button', 'sv-btn sv-btn-primary', '저장');
    saveBtn.type = 'button';
    saveBtn.id = 'sv-save';
    var errEl = el('p', 'sv-error', '');
    errEl.setAttribute('role', 'alert');
    errEl.hidden = true;
    body.appendChild(errEl);
    saveBtn.addEventListener('click', function () {
      saveBtn.disabled = closeBtn.disabled = true;
      saveBtn.textContent = '저장하는 중';
      opts.onSave().then(function (done) {
        title.textContent = '저장했습니다';
        body.innerHTML = '';
        var ul = el('ul', 'sv-files');
        done.forEach(function (f) {
          var li = el('li', 'sv-file');
          li.appendChild(el('span', 'sv-file-name', f.name));
          li.appendChild(el('span', 'sv-file-dur', fmtDur(f.dur)));
          ul.appendChild(li);
        });
        body.appendChild(ul);
        body.appendChild(meta);
        meta.lastChild.remove();
        foot.innerHTML = '';
        closeBtn.disabled = false;
        folderBtn.classList.add('sv-btn-primary');
        foot.appendChild(closeBtn);
        foot.appendChild(folderBtn);
        folderBtn.focus();
      }, function (e) {
        saveBtn.disabled = closeBtn.disabled = false;
        saveBtn.textContent = '저장';
        errEl.textContent = '저장하지 못했습니다. ' + e.message;
        errEl.hidden = false;
      });
    });

    foot.appendChild(closeBtn);
    foot.appendChild(any ? saveBtn : folderBtn);
    dlg.appendChild(foot);

    if (!dlg.open) {
      dlg.showModal();
    }
  }

  window.SavePanel = {
    show: show,
    hide: hide
  };
})();
