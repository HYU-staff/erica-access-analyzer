/* ERICA 공간별 출입현황 분석기 — 화면 스크립트.
   같은 PC의 로컬 서버(127.0.0.1)하고만 통신한다. 데스크톱(EXE)에서는 Windows 파일 열기/저장 대화상자를 쓴다. */
(function () {
  'use strict';
  function meta(n) { var m = document.querySelector('meta[name="' + n + '"]'); return m ? m.content : ''; }
  var TOKEN = meta('analyzer-token'), MODE = meta('analyzer-mode') === 'desktop' ? 'desktop' : 'browser';
  var H = { 'X-Analyzer': '1', 'X-Analyzer-Token': TOKEN };
  var S = { source: null, master: null, sourceFile: null, masterFile: null, sourcePicked: '', masterPicked: '', run: null, runParams: null,
    page: 0, buildings: [], sel: {}, polling: 0, stages: [], savedPath: '', pending: null };
  function $(id) { return document.getElementById(id); }
  function esc(s) { return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function num(n) { return Number(n).toLocaleString('ko-KR'); }
  function mb(n) { return (n / 1048576).toFixed(1) + 'MB'; }
  function api(path, body) {
    var opt = body === undefined ? { headers: { 'X-Analyzer-Token': TOKEN } } : { method: 'POST', headers: Object.assign({ 'Content-Type': 'application/json' }, H), body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) { return r.json().then(function (j) { if (!j.ok) throw new Error(j.error || '오류'); return j; }); });
  }
  function bridge() { return window.pywebview && window.pywebview.api; }
  function msg(text, bad) { var m = $('setupMsg'); m.textContent = text || ''; m.className = 'msg' + (bad ? ' bad' : ''); }
  function step(n) { [1, 2, 3].forEach(function (i) { $('step' + i).className = i < n ? 'done' : i === n ? 'on' : ''; }); }

  /* ---------------- 날짜: YYYYMMDD / YYYY-MM-DD, 기간 붙여넣기, 달력 ---------------- */
  function pad(n) { return ('0' + n).slice(-2); }
  /** 완성된 날짜 문자열 → 'YYYY-MM-DD'. 형식 오류 'FORMAT', 없는 날짜 'INVALID', 입력 중(숫자 8자리 미만) 'PARTIAL', 빈칸 ''. */
  function parseDate(s) {
    s = String(s || '').trim();
    if (!s) return '';
    var m = /^(\d{4})(\d{2})(\d{2})$/.exec(s) || /^(\d{4})[-./](\d{1,2})[-./](\d{1,2})$/.exec(s);
    if (!m) return /^\d{1,7}$/.test(s) ? 'PARTIAL' : 'FORMAT';
    var y = +m[1], mo = +m[2], d = +m[3], dt = new Date(Date.UTC(y, mo - 1, d));
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return 'INVALID';
    return y + '-' + pad(mo) + '-' + pad(d);
  }
  var RANGE_RE = /^\s*(\d{8}|\d{4}[-./]\d{1,2}[-./]\d{1,2})\s*[~∼〜]\s*(\d{8}|\d{4}[-./]\d{1,2}[-./]\d{1,2})\s*$/;
  function dateErr(id, text) { $(id + 'Err').textContent = text || ''; $(id).classList.toggle('err', !!text); }
  function checkDate(id, final) {
    var raw = $(id).value, v = parseDate(raw), name = id === 'start' ? '분석 시작일' : '분석 종료일';
    if (v === '' ) { dateErr(id, final ? name + '을(를) 입력하세요.' : ''); return null; }
    if (v === 'PARTIAL') { dateErr(id, final ? '날짜 8자리(YYYYMMDD)를 모두 입력하세요. 지금 ' + raw.length + '자리입니다.' : ''); return null; }
    if (v === 'FORMAT') { dateErr(id, '형식이 올바르지 않습니다. 예: 20260301 또는 2026-03-01'); return null; }
    if (v === 'INVALID') { dateErr(id, raw + '은(는) 달력에 없는 날짜입니다.'); return null; }
    dateErr(id, '');
    return v;
  }
  function onDateInput(e) {
    var el = e.target, m = RANGE_RE.exec(el.value);
    if (m) { // 기간 문자열을 붙여 넣으면 두 칸으로 나눈다
      $('start').value = m[1]; $('end').value = m[2];
      ['start', 'end'].forEach(function (id) { var v = checkDate(id, true); if (v) $(id).value = v; });
    } else if (/^\d{8}$/.test(el.value.trim())) { // 8자리가 완성되면 바로 맞춰 준다(입력 중인 202603 은 건드리지 않음)
      var v = checkDate(el.id, true); if (v) el.value = v;
    } else checkDate(el.id, false);
    periodChanged();
  }
  function onDateBlur(e) { var v = checkDate(e.target.id, !!e.target.value.trim()); if (v) e.target.value = v; periodChanged(); }
  ['start', 'end'].forEach(function (id) {
    $(id).addEventListener('input', onDateInput);
    $(id).addEventListener('blur', onDateBlur);
    $(id).addEventListener('keydown', function (e) { if (e.key === 'Enter') onDateBlur(e); });
    $(id + 'Cal').addEventListener('change', function () { if (this.value) { $(id).value = this.value; checkDate(id, true); periodChanged(); } });
  });
  document.querySelectorAll('[data-cal]').forEach(function (b) {
    b.addEventListener('click', function () {
      var id = b.dataset.cal, c = $(id + 'Cal'), v = parseDate($(id).value);
      if (v && v.length === 10) c.value = v;
      try { c.showPicker(); } catch (e) { c.click(); }
    });
  });
  function weeksMode() { return document.querySelector('input[name=wmode]:checked').value; }
  document.querySelectorAll('input[name=wmode]').forEach(function (r) { r.addEventListener('change', function () { $('manualBox').classList.toggle('hidden', weeksMode() !== 'manual'); periodChanged(); }); });
  $('weeks').addEventListener('input', periodChanged);
  function period() {
    var s = parseDate($('start').value), e = parseDate($('end').value);
    if (!s || !e || s.length !== 10 || e.length !== 10) return null;
    var days = Math.round((Date.parse(e + 'T00:00:00Z') - Date.parse(s + 'T00:00:00Z')) / 86400000) + 1;
    var manual = weeksMode() === 'manual', w = manual ? Number($('weeks').value) : days / 7;
    return { start: s, end: e, days: days, weeks: w, manual: manual };
  }
  function periodChanged() {
    var p = period(), line = $('periodLine');
    if (!p) line.innerHTML = '시작일과 종료일을 입력하면 조사기간과 평균 산정 주수를 보여 줍니다. 8자리(20260301) 또는 2026-03-01 형식, 기간(20260301~20260831)을 붙여 넣어도 됩니다.';
    else if (p.days < 1) line.innerHTML = '<b class="bad-t">분석 종료일(' + p.end + ')이 시작일(' + p.start + ')보다 빠릅니다.</b>';
    else line.innerHTML = '조사기간: <b>' + p.start + ' ~ ' + p.end + ' (' + num(p.days) + '일, 양 끝 포함)</b> · 평균 산정: <b>' +
      (p.manual ? (p.weeks > 0 ? p.weeks + '주 (수동, 자동 계산 아님)' : '고정 주수를 입력하세요') : (p.days / 7).toFixed(4) + '주 (자동: ' + p.days + '일 ÷ 7)') + '</b>';
    refresh(); markStale();
  }

  /* ---------------- 파일 선택 ---------------- */
  function showSource(j) {
    S.source = j; $('dropSource').className = 'drop ok';
    $('sourceText').textContent = j.name + ' (' + mb(j.size) + ')';
    $('sourceSub').textContent = '형식 확인됨(인코딩 ' + j.info.encoding + ').' + (MODE === 'desktop' ? ' 원본 파일은 복사하지 않고 그 자리에서 읽기만 합니다.' : '');
    markStale(); refresh();
  }
  function showMaster(j) {
    S.master = j; $('dropMaster').className = 'drop small ok';
    $('masterText').textContent = j.name;
    $('masterSub').textContent = '호실 ' + num(j.info.rooms) + '개 · 건물 ' + j.info.buildings + '개 (원본 ' + num(j.info.rows) + '행, 중복 제거). 기록 없는 호실을 함께 표시합니다.';
    $('btnMasterClear').classList.remove('hidden'); markStale(); refresh();
  }
  function fileError(kind, e) {
    var box = kind === 'source' ? 'dropSource' : 'dropMaster';
    $(box).className = 'drop' + (kind === 'master' ? ' small' : '') + ' bad';
    $(kind === 'source' ? 'sourceSub' : 'masterSub').textContent = e.message || String(e);
    if (kind === 'source') { S.source = null; S.sourceFile = null; S.sourcePicked = ''; } else { S.master = null; S.masterFile = null; S.masterPicked = ''; }
    refresh();
  }
  // 데스크톱: Windows 파일 열기 대화상자(원본을 브라우저 메모리에 올리지 않음)
  function pickNative(kind) {
    var b = bridge();
    if (!b) return msg('창 연결을 준비하는 중입니다. 잠시 후 다시 누르세요.', true);
    (kind === 'source' ? b.pick_source() : b.pick_master()).then(function (j) {
      if (!j || j.cancelled) return;
      if (!j.ok) return fileError(kind, new Error(j.error));
      if (kind === 'source') { S.sourcePicked = j.name + ':' + j.size; showSource(j); } else { S.masterPicked = j.name; showMaster(j); }
    }).catch(function (e) { fileError(kind, e); });
  }
  // 브라우저: 같은 PC의 로컬 서버로만 업로드
  function upload(kind, file, onProgress) {
    return new Promise(function (resolve, reject) {
      var x = new XMLHttpRequest();
      x.open('POST', '/api/upload?kind=' + kind);
      Object.keys(H).forEach(function (k) { x.setRequestHeader(k, H[k]); });
      x.setRequestHeader('X-File-Name', encodeURIComponent(file.name));
      x.upload.onprogress = function (e) { if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total); };
      x.onload = function () { var j; try { j = JSON.parse(x.responseText); } catch (e) { return reject(new Error('서버 응답을 읽지 못했습니다.')); } if (j.ok) resolve(j); else reject(new Error(j.error)); };
      x.onerror = function () { reject(new Error('로컬 분석기와 연결이 끊겼습니다.')); };
      x.send(file);
    });
  }
  function takeSource(file) {
    if (!file) return;
    if (!/\.csv$/i.test(file.name)) return fileError('source', new Error('보안 출입기록은 CSV 파일만 사용할 수 있습니다: ' + file.name));
    S.sourceFile = file; S.source = null; S.sourcePicked = file.name + ':' + file.size;
    $('dropSource').className = 'drop'; $('sourceText').textContent = file.name + ' (' + mb(file.size) + ')'; $('sourceSub').textContent = '확인 중…';
    sendSource().catch(function () {});
  }
  function sendSource() {
    var file = S.sourceFile;
    return upload('source', file, function (l, t) { $('sourceSub').textContent = '이 PC의 분석기로 옮기는 중 ' + mb(l) + ' / ' + mb(t); })
      .then(function (j) { if (S.sourceFile === file) showSource(j); return j; }, function (e) { if (S.sourceFile === file) fileError('source', e); throw e; });
  }
  function takeMaster(file) {
    if (!file) return;
    S.masterFile = file; S.master = null; S.masterPicked = file.name;
    $('masterText').textContent = file.name; $('masterSub').textContent = '확인 중…'; $('dropMaster').className = 'drop small';
    sendMaster().catch(function () {});
  }
  function sendMaster() {
    var file = S.masterFile;
    return upload('master', file).then(function (j) { if (S.masterFile === file) showMaster(j); return j; }, function (e) { if (S.masterFile === file) fileError('master', e); throw e; });
  }
  function bindPick(id, input, kind, fn) {
    var el = $(id);
    el.addEventListener('click', function (e) { if (MODE === 'desktop') { e.preventDefault(); pickNative(kind); } });
    el.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (MODE === 'desktop') pickNative(kind); else $(input).click(); } });
    el.addEventListener('dragover', function (e) { e.preventDefault(); if (MODE !== 'desktop') el.classList.add('over'); });
    el.addEventListener('dragleave', function () { el.classList.remove('over'); });
    el.addEventListener('drop', function (e) {
      e.preventDefault(); el.classList.remove('over');
      if (MODE === 'desktop') return msg('데스크톱 프로그램에서는 칸을 눌러 Windows 파일 선택 창으로 고르세요.', true);
      if (e.dataTransfer.files.length > 1) return msg('파일은 한 번에 하나만 놓으세요.', true);
      fn(e.dataTransfer.files[0]);
    });
    $(input).addEventListener('change', function () { fn(this.files[0]); this.value = ''; });
  }
  bindPick('dropSource', 'fileSource', 'source', takeSource);
  bindPick('dropMaster', 'fileMaster', 'master', takeMaster);
  $('btnMasterClear').addEventListener('click', function () {
    if (S.master) { if (MODE === 'desktop' && bridge()) bridge().forget('master'); else api('/api/discard', { id: S.master.id }).catch(function () {}); }
    S.master = null; S.masterFile = null; S.masterPicked = ''; $('dropMaster').className = 'drop small'; $('masterText').textContent = '공간정보 파일 선택(예: 공간정보_261111.xlsx의 호실현황 시트)';
    $('masterSub').textContent = '출입기록이 없는 호실을 찾을 때만 씁니다. 없어도 분석할 수 있습니다.'; this.classList.add('hidden'); markStale();
  });

  /* ---------------- 입력 검증·실행 ---------------- */
  function params() { var p = period() || {}; return { start: p.start || '', end: p.end || '', mode: weeksMode(), weeks: weeksMode() === 'manual' ? $('weeks').value : '', source: S.sourcePicked, master: S.masterPicked }; }
  function validate(final) {
    if (!S.sourcePicked) return '보안 출입기록 CSV를 선택하세요.';
    var s = checkDate('start', final), e = checkDate('end', final);
    if (!s || !e) return '분석 시작일과 종료일을 확인하세요.';
    if (e < s) return '분석 종료일이 시작일보다 빠릅니다.';
    if (weeksMode() === 'manual') { var w = Number($('weeks').value); if (!$('weeks').value || !isFinite(w) || w <= 0) return '고정 주수는 0보다 큰 숫자여야 합니다.'; }
    return '';
  }
  function refresh() { var v = validate(false); $('btnRun').disabled = !!v; if (!v) msg(''); }
  function markStale() {
    if (!S.runParams) return;
    var p = params(), r = S.runParams;
    var same = ['start', 'end', 'mode', 'weeks', 'source', 'master'].every(function (k) { return String(p[k]) === String(r[k]); });
    $('staleBanner').classList.toggle('hidden', same);
  }

  $('btnRun').addEventListener('click', function () {
    var v = validate(true);
    if (v) return msg(v, true);
    var btn = this; btn.disabled = true;
    // 분석이 끝나면 서버가 등록을 지우므로, 다시 분석할 때는 같은 파일을 다시 등록(데스크톱) 또는 다시 전송(브라우저)한다.
    var ready;
    if (MODE === 'desktop') {
      ready = (S.source ? Promise.resolve() : bridge().reselect('source').then(function (j) { if (!j.ok) throw new Error(j.error); S.source = j; }))
        .then(function () { return S.masterPicked && !S.master ? bridge().reselect('master').then(function (j) { if (!j.ok) throw new Error(j.error); S.master = j; }) : null; });
    } else {
      ready = (S.source ? Promise.resolve() : (msg('파일을 분석기로 옮기는 중…'), sendSource()))
        .then(function () { return S.masterFile && !S.master ? sendMaster() : null; });
    }
    ready.then(function () {
      var p = params();
      return api('/api/analyze', { source_id: S.source.id, master_id: S.master ? S.master.id : '', start: p.start, end: p.end, weeks_mode: p.mode, weeks: p.weeks }).then(function () {
        S.pending = p; S.source = null; S.master = null;
        msg(''); $('errorBox').classList.add('hidden'); showProgress(); poll();
      });
    }).catch(function (e) { msg(e.message, true); btn.disabled = false; });
  });

  function showProgress() { $('progress').classList.remove('hidden'); $('btnCancel').disabled = false; $('progress').scrollIntoView({ block: 'nearest' }); }
  function poll() {
    clearTimeout(S.polling);
    api('/api/job').then(function (j) {
      var job = j.job;
      if (!job) return;
      renderStages(job);
      if (job.state === 'running') { S.polling = setTimeout(poll, 600); return; }
      $('progress').classList.add('hidden');
      refresh();
      if (job.state === 'done') { S.runParams = S.pending; loadRun(job.run_id); }
      else { $('errorText').textContent = job.error; $('errorBox').classList.remove('hidden'); }
    }).catch(function (e) { S.polling = setTimeout(poll, 1500); $('progLine').textContent = e.message; });
  }
  function renderStages(job) {
    var names = S.stages.length ? S.stages : ['파일 확인', '출입기록 정제', '호실별 집계', '엑셀 생성', '완료'];
    $('stages').innerHTML = names.map(function (n, i) { return '<li class="' + (i < job.stage || job.state === 'done' ? 'done' : i === job.stage ? 'now' : '') + '">' + esc(n) + '</li>'; }).join('');
    // 전체 행 수를 미리 알 수 없으므로 진행률(%)·남은 시간은 표시하지 않는다. 실제로 처리한 행 수와 경과 시간만 보여 준다.
    var p = job.params || {};
    $('progLine').textContent = '기간 ' + p.start + ' ~ ' + p.end + ' (' + p.days + '일) · ' + p.weeks_label + ' · ' +
      (job.processed_rows ? '정제 처리 ' + num(job.processed_rows) + '행 · ' : '') + (job.scanned_rows ? '날짜 범위 확인 ' + num(job.scanned_rows) + '행 · ' : '') + '경과 ' + Math.round(job.elapsed) + '초';
  }
  $('btnCancel').addEventListener('click', function () { this.disabled = true; api('/api/cancel', {}).catch(function () {}); });

  /* ---------------- 결과 ---------------- */
  function loadRun(id) {
    api('/api/run/' + id + '/summary').then(function (j) {
      var r = j.run, p = r.period; S.run = r; S.page = 0; S.sel = {}; S.buildings = r.buildings; S.savedPath = '';
      $('result').classList.remove('hidden'); $('staleBanner').classList.add('hidden'); $('savedBox').classList.add('hidden'); step(2);
      $('resultMeta').textContent = r.source_name + ' · ' + (r.has_master ? '공간정보 ' + r.master_name + ' 대조' : '공간정보 없음(출입기록만)') + (r.outdir ? ' · 결과 폴더 ' + r.outdir : '');
      $('periodInfo').innerHTML = '조사기간 <b>' + esc(p.start) + ' ~ ' + esc(p.end) + ' (' + num(p.days) + '일)</b> · 평균 산정 <b>' + esc(p.label) + '</b> · 원본 기록 범위 <b>' +
        (r.dates.first ? esc(r.dates.first) + ' ~ ' + esc(r.dates.last) : '확인 불가') + '</b>';
      $('sTotal').textContent = num(r.counts['원본전체'] || 0);
      $('sAccepted').textContent = num(r.counts['호실집계인정'] || 0);
      $('sRooms').textContent = num(r.unique_rooms);
      $('sBuildings').textContent = num(r.buildings_recognized);
      var w = [];
      var cw = [];
      if (!r.coverage.covered && r.counts['호실집계인정'] > 0 && r.dates.first) cw.push('원본 기록이 <b>' + esc(r.dates.first + ' ~ ' + r.dates.last) + '</b>까지만 있어 선택 기간 일부가 비어 있습니다. 주간 평균이 실제보다 낮게 나올 수 있습니다.');
      if (cw.length && r.excel_limit_warning) cw.push('원본이 1,048,575행(Excel 최대 행 수)이라 잘렸을 수 있습니다.');
      if (cw.length) w.push('<div class="warn">' + cw.join(' ') + '</div>');
      if (!(r.counts['호실집계인정'] > 0)) w.push('<div class="warn">선택 기간에 인정된 출입기록이 없습니다(기간 외 ' + num(r.counts['기간외'] || 0) + '건). 기간이 원본 기록 범위와 맞는지 확인하세요. 0건은 출입이 없었다는 뜻이 아니라 미수집일 수 있습니다.</div>');
      if (p.mode === 'manual') w.push('<div class="info">주간 평균을 <b>고정 ' + esc(p.weeks) + '주</b>로 나눴습니다(기존 방식 비교, 자동 계산 아님). 달력 기준이면 ' + (p.days / 7).toFixed(4) + '주입니다.</div>');
      if (!r.has_master) w.push('<div class="info">공간정보 없이 출입기록만 분석했습니다. 선택 기간에 기록이 한 번도 없는 호실은 표에 나타나지 않으며, <b>주 0회</b> 호실은 확정할 수 없습니다.</div>');
      else {
        var mi = r.master_info;
        w.push('<div class="info">공간정보 ' + esc(r.master_name) + ': 목록 호실 ' + num(mi.master_rooms) + '개(중복 ' + num(mi.duplicates) + '행 제거) 중 기간 내 기록 없는 호실 <b>' + num(mi.zero_rooms_added) + '개</b>를 "기록 없음(장치 유무 확인)"으로 추가했습니다. 출입기록은 있으나 목록에 없는 호실 ' + num(mi.recorded_not_in_master) + '개는 그대로 남겼습니다.</div>');
        if (mi.master_buildings_without_records.length) w.push('<div class="warn">출입기록이 하나도 연결되지 않은 공간정보 건물 ' + mi.master_buildings_without_records.length + '개: ' + esc(mi.master_buildings_without_records.join(', ')) + ' — 출입기록의 건물명 표기가 다를 수 있어(예: 약학관/약학대학) 자동으로 합치지 않았습니다. 이 건물의 0건 호실은 그대로 믿지 마세요.</div>');
        if (mi.record_buildings_not_in_master.length) w.push('<div class="info">공간정보에 없는 출입기록 건물명 ' + mi.record_buildings_not_in_master.length + '개: ' + esc(mi.record_buildings_not_in_master.join(', ')) + '</div>');
      }
      var rc = r.reconcile;
      if (!rc.balance_ok || !rc.room_sum_ok || rc.building_sum_ok === false || rc.date_scan_rows_ok === false || rc.date_scan_unparsed_ok === false) w.push('<div class="warn">건수 검산이 맞지 않습니다. 아래 "분석 검증"을 확인하세요.</div>');
      $('warnings').innerHTML = w.join('');
      renderBuildingPicker(); renderSummary(r); renderVerify(r);
      $('foot').textContent = '출입횟수는 인증 성공 이벤트 수(같은 사람의 반복 출입 포함)이며 고유 인원 수가 아닙니다. 공동 출입장치는 출입문명의 대표 호실로 귀속됩니다. "기록 없음"은 공간 미사용 확정이 아니며 장치 미설치·미연동·현관만 통과·무기록 사용일 수 있습니다.' +
        (r.has_master ? ' 공간정보 기준일과 출입기록 기간이 다르면(예: 2026-11-11 공간정보 / 2026년 1학기 출입) 시점 차이가 있습니다.' : '') + ' 이 자료는 공간실사 사전 참고자료이며 유휴공간을 자동으로 확정하지 않습니다.';
      loadRows();
      $('result').scrollIntoView({ block: 'start' });
    }).catch(function (e) { $('errorText').textContent = e.message; $('errorBox').classList.remove('hidden'); });
  }
  function filterObj() { var s = $('fSort').value.split(':'); return { b: Object.keys(S.sel), weekly: $('fWeekly').value, q: $('fQ').value.trim(), sort: s[0], dir: s[1] }; }
  function filterQuery() {
    var f = filterObj(), qs = f.b.map(function (b) { return 'b=' + encodeURIComponent(b); });
    qs.push('weekly=' + f.weekly, 'q=' + encodeURIComponent(f.q), 'sort=' + f.sort, 'dir=' + f.dir);
    return qs.join('&');
  }
  function loadRows() {
    if (!S.run) return;
    var id = S.run.run_id, fq = filterQuery(), t = '&t=' + encodeURIComponent(TOKEN);
    $('dlAll').href = '/api/run/' + id + '/export?scope=all' + t;
    $('dlFiltered').href = '/api/run/' + id + '/export?scope=filtered&' + fq + t;
    api('/api/run/' + id + '/rows?' + fq + '&page=' + S.page).then(function (j) {
      $('filterNotice').textContent = j.notice; $('filterNotice').classList.toggle('hidden', !j.notice);
      $('countLine').innerHTML = '조건에 맞는 호실 <b>' + num(j.total) + '개</b> · 총 출입횟수 합계 <b>' + num(j.sum_total) + '회</b>' + (Object.keys(S.sel).length ? ' · 건물: ' + esc(Object.keys(S.sel).join(', ')) : '');
      $('tbody').innerHTML = j.rows.length ? j.rows.map(function (r) {
        var none = r.total === 0;
        return '<tr><td>' + esc(r.building) + '</td><td><b>' + esc(r.room) + '</b></td><td class="num' + (none ? ' none' : '') + '">' + num(r.total) + '</td><td class="num' + (none ? ' none' : '') + '">' + r.weekly.toFixed(2) + '</td><td>' +
          (none ? '<span class="st-none">' + esc(r.status) + '</span>' : '<span class="st-rec">' + esc(r.status) + '</span>') + '</td></tr>';
      }).join('') : '<tr><td colspan="5" class="none">조건에 맞는 호실이 없습니다.</td></tr>';
      $('pager').innerHTML = (j.pages > 1 ? '<button class="btn" type="button" data-p="-1"' + (j.page <= 0 ? ' disabled' : '') + '>이전</button>' : '') +
        '<span>' + (j.page + 1) + ' / ' + j.pages + ' 쪽 (100행 단위)</span>' + (j.pages > 1 ? '<button class="btn" type="button" data-p="1"' + (j.page >= j.pages - 1 ? ' disabled' : '') + '>다음</button>' : '');
      S.page = j.page;
    }).catch(function (e) { $('countLine').textContent = e.message; });
  }
  $('pager').addEventListener('click', function (e) { var b = e.target.closest('[data-p]'); if (b) { S.page += Number(b.dataset.p); loadRows(); } });
  ['fWeekly', 'fSort'].forEach(function (id) { $(id).addEventListener('change', function () { S.page = 0; loadRows(); }); });
  var qTimer = 0;
  $('fQ').addEventListener('input', function () { clearTimeout(qTimer); qTimer = setTimeout(function () { S.page = 0; loadRows(); }, 250); });

  /* ③ 엑셀 저장: 데스크톱은 Windows '다른 이름으로 저장', 브라우저는 다운로드 */
  function saveNative(scope, e) {
    if (MODE !== 'desktop') return;
    e.preventDefault();
    var b = bridge();
    if (!b || !S.run) return;
    $('savedBox').classList.remove('hidden'); $('savedText').textContent = '저장 위치를 고르는 중…'; $('btnOpenFolder').classList.add('hidden');
    b.save_excel(S.run.run_id, scope, filterObj()).then(function (j) {
      if (j.cancelled) { $('savedText').textContent = '저장을 취소했습니다. 파일을 만들지 않았습니다.'; return; }
      if (!j.ok) { $('savedText').innerHTML = '<span class="bad-t">' + esc(j.error) + '</span>'; return; }
      S.savedPath = j.path; step(3);
      $('savedText').innerHTML = '저장했습니다: <b>' + esc(j.path) + '</b> (' + num(j.rows) + '행 · 총 출입 ' + num(j.total) + '회)';
      $('btnOpenFolder').classList.remove('hidden');
    }).catch(function (err) { $('savedText').innerHTML = '<span class="bad-t">' + esc(err.message || err) + '</span>'; });
  }
  $('dlAll').addEventListener('click', function (e) { saveNative('all', e); if (MODE !== 'desktop') step(3); });
  $('dlFiltered').addEventListener('click', function (e) { saveNative('filtered', e); if (MODE !== 'desktop') step(3); });
  $('btnOpenFolder').addEventListener('click', function () { if (bridge() && S.savedPath) bridge().open_folder(S.savedPath); });

  /* 건물 선택: 기본은 '전체 건물', 하나를 고르면 그 건물 전체 호실. 여러 개도 체크할 수 있다. */
  function renderBuildingPicker() {
    var q = $('bSearch').value.trim(), counts = {};
    (S.run.building_summary || []).forEach(function (b) { counts[b.building] = b.recorded_rooms + (b.zero_rooms || 0); });
    $('bList').innerHTML = S.buildings.filter(function (b) { return !q || b.indexOf(q) >= 0; }).map(function (b) {
      return '<label><input type="checkbox" value="' + esc(b) + '"' + (S.sel[b] ? ' checked' : '') + '> ' + esc(b) + '<span class="cnt">' + num(counts[b] || 0) + '실</span></label>';
    }).join('') || '<p class="sub">검색 결과 없음</p>';
    var n = Object.keys(S.sel);
    $('bToggle').textContent = n.length === 0 ? '전체 건물' : n.length === 1 ? n[0] : n[0] + ' 외 ' + (n.length - 1) + '개';
  }
  $('bToggle').addEventListener('click', function (e) { e.stopPropagation(); var p = $('bPanel'), open = p.classList.toggle('hidden'); this.setAttribute('aria-expanded', String(!open)); if (!open) $('bSearch').focus(); });
  $('bPanel').addEventListener('click', function (e) { e.stopPropagation(); });
  document.addEventListener('click', function () { $('bPanel').classList.add('hidden'); $('bToggle').setAttribute('aria-expanded', 'false'); });
  $('bSearch').addEventListener('input', renderBuildingPicker);
  $('bList').addEventListener('change', function (e) { var c = e.target; if (c.checked) S.sel[c.value] = true; else delete S.sel[c.value]; S.page = 0; renderBuildingPicker(); loadRows(); });
  $('bAll').addEventListener('click', function () { S.sel = {}; S.page = 0; renderBuildingPicker(); loadRows(); $('bPanel').classList.add('hidden'); });

  function renderSummary(r) {
    var na = function (v) { return v === null || v === undefined ? 'N/A' : num(v); };
    $('bSummary').innerHTML = r.building_summary.map(function (b) {
      return '<tr><td>' + esc(b.building) + '</td><td class="num">' + na(b.master_rooms) + '</td><td class="num">' + num(b.recorded_rooms) + '</td><td class="num">' + na(b.recorded_not_in_master) + '</td><td class="num">' + na(b.zero_rooms) + '</td><td class="num">' + num(b.total) + '</td></tr>';
    }).join('');
  }
  function renderVerify(r) {
    var c = r.counts, rc = r.reconcile, p = r.period, ok = function (v) { return v === null || v === undefined ? '<span>확인 안 함</span>' : v ? '<span class="ok-t">일치</span>' : '<span class="bad-t">불일치</span>'; };
    var rows = [['분석시작일 / 분석종료일', esc(p.start) + ' / ' + esc(p.end)], ['포함일수', num(p.days) + '일'], ['주수(분모)', esc(p.label)],
      ['수집가능일자범위(원본 실제 기록)', r.dates.first ? esc(r.dates.first + ' ~ ' + r.dates.last) : '확인 불가'], ['기간 수집범위', r.coverage.covered ? '<span class="ok-t">선택 기간이 원본 기록 범위 안</span>' : '<span class="bad-t">' + esc(r.coverage.message) + '</span>'],
      ['원본전체', num(c['원본전체'] || 0)], ['기간외', num(c['기간외'] || 0)], ['일시확인필요(날짜 해석 불가)', num(c['일시확인필요'] || 0)],
      ['기간내_인증실패', num(c['인증실패또는불명'] || 0)], ['기간내_필수근무자(순찰 포함)', num(c['필수근무자또는순찰'] || 0)], ['기간내_공용문또는미분류', num(c['호실미확정'] || 0)],
      ['기간내_호실인정', num(c['호실집계인정'] || 0)], ['그중 건물명 자동추출 인정', num(c['건물명자동추출_인정'] || 0)],
      ['검산: 원본 = 인정 + 제외 합계', ok(rc.balance_ok) + ' (' + num(rc.source_total) + ' = ' + num(rc.accepted) + ' + ' + num(rc.excluded) + ')'], ['검산: 인정 = 호실별 합계', ok(rc.room_sum_ok) + ' (' + num(rc.room_sum) + ')'],
      ['검산: 호실별 합계 = 건물별 합계', ok(rc.building_sum_ok) + (rc.building_sum !== null ? ' (' + num(rc.building_sum) + ')' : '')],
      ['검산: 날짜 확인 행 수 = 원본전체', ok(rc.date_scan_rows_ok)], ['검산: 날짜 해석 불가 = 일시확인필요', ok(rc.date_scan_unparsed_ok)], ['정제 기준', 'v4.2 AUTO 엔진(수정 없음, SHA-256 확인)']];
    $('verify').innerHTML = '<table class="kv">' + rows.map(function (x) { return '<tr><td>' + x[0] + '</td><td>' + x[1] + '</td></tr>'; }).join('') + '</table>';
  }

  /* ---------------- 시작·종료 ---------------- */
  if (MODE === 'browser') $('btnQuit').classList.remove('hidden');
  $('btnQuit').addEventListener('click', function () {
    if (!confirm('분석기를 종료할까요? 진행 중인 분석은 취소되고, 다시 쓰려면 RUN_ANALYZER.cmd를 다시 실행해야 합니다.')) return;
    api('/api/shutdown', {}).then(function () { document.body.innerHTML = '<main><div class="card"><h2>분석기를 종료했습니다</h2><p class="sub">이 창을 닫아도 됩니다.</p></div></main>'; });
  });
  if (MODE === 'desktop') { $('sourceSub').textContent = '눌러서 Windows 파일 선택 창으로 고르세요. 10만~100만 행 이상 원본도 이 PC 안에서만 처리합니다.'; }
  api('/api/status').then(function (s) {
    S.stages = s.stages;
    var e = $('engineState');
    if (s.engine_problems.length) { e.textContent = '정제 엔진 확인 필요'; e.className = 'badge bad'; e.title = s.engine_problems.join(', '); }
    else { e.textContent = '엔진 v4.2'; e.className = 'badge'; e.title = 'v4.2 AUTO 정제 엔진(수정 없음)'; }
    if (s.busy) { showProgress(); poll(); }
    periodChanged();
  }).catch(function () { $('engineState').textContent = '분석기 연결 안 됨'; $('engineState').className = 'badge bad'; });
})();
