/* golf.js — 韓国ゴルフツアーの予約管理(チャート: 宿泊期間の棒と選んだ日の送迎 / 一覧: 月の全予約) */
(function () {
  const { esc, api, toast } = AMT;
  const root = document.getElementById('golf');
  const $ = id => document.getElementById(id);
  const REFRESH_MS = 30000;
  const WD = '日月火水木金土';
  // 行の色(背景・文字)。JP=赤、COOL=青、NIC=緑 は従来の管理表に合わせる。9社目からは4色目以降を順に使い回す
  const COLORS = [['#fbdcdc', '#6b1818'], ['#d3e5f8', '#0a3a69'], ['#dcedc6', '#24480a'], ['#fbe3b8', '#5a3405'],
    ['#e0dcfb', '#352c78'], ['#c9eee1', '#06463a'], ['#f8d5e3', '#65203f'], ['#e2e2e2', '#333333']];

  // 日付は "YYYY-MM-DD" の文字列で扱う(計算だけ UTC で行い、時差の影響を受けないようにする)
  const parse = s => new Date(s + 'T00:00:00Z');
  const iso = d => d.toISOString().slice(0, 10);
  const add = (s, n) => { const d = parse(s); d.setUTCDate(d.getUTCDate() + n); return iso(d); };
  const dow = s => parse(s).getUTCDay();
  const md = s => `${+s.slice(5, 7)}/${+s.slice(8)}(${WD[dow(s)]})`;
  const now = new Date();
  const today = iso(new Date(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())));
  const validDate = s => /^20\d\d-\d\d-\d\d$/.test(s || '') && !isNaN(parse(s)) && iso(parse(s)) === s;
  const sum = (a, f) => a.reduce((t, b) => t + f(b), 0);
  const px = b => b.pax, stayOf = b => b.pax * b.nights;

  const d0 = new URLSearchParams(location.search).get('d');
  // range: チャートに出す日数(0 = 1か月)、from: 2週間表示の最初の日、off: 隠しているAG名
  const st = { view: 'day', day: validDate(d0) ? d0 : today, range: innerWidth < 900 ? 14 : 0, from: '', q: '', off: new Set(), focus: 0 };
  function setDay(day) {
    st.day = day;
    st.month = day.slice(0, 7);
    if (st.range && !(st.from && day >= st.from && day < add(st.from, st.range))) st.from = add(day, -3);
  }
  setDay(st.day);
  let data = { can_edit: false, bookings: [], agents: [], airports: [], vehicle_names: [], vehicles: {} };

  root.innerHTML = `
    <div class="toolbar">
      <div class="dateNav">
        <button type="button" class="iconBtn" data-mon="-1" aria-label="前へ"><i class="ti ti-chevron-left"></i></button>
        <span class="mon" id="gfMon"></span>
        <button type="button" class="iconBtn" data-mon="1" aria-label="次へ"><i class="ti ti-chevron-right"></i></button>
        <button type="button" class="btn" data-today>今日</button>
      </div>
      <span class="seg"><button type="button" data-v="day">チャート</button><button type="button" data-v="list">一覧</button></span>
      <span class="seg" id="gfRange"><button type="button" data-range="0">1か月</button><button type="button" data-range="14">2週間</button></span>
      <input id="gfQ" type="search" placeholder="予約名で検索" aria-label="予約名で検索">
      <span class="ags" id="gfAgs" role="group" aria-label="AG名(押すと表示を切り替え)"></span>
      <div class="barRight">
        <button type="button" class="btn" data-import hidden><i class="ti ti-file-import"></i>Excel取り込み</button>
        <button type="button" class="btn primary" data-add hidden><i class="ti ti-plus"></i>新規予約</button>
      </div>
    </div>
    <div id="gfView"></div>
    <div id="gfTip" hidden></div>
    <dialog id="gfDlg"><form id="gfForm" novalidate>
      <div class="modalHead"><h2 id="gfTitle"></h2><button type="button" class="iconBtn" id="gfX" aria-label="閉じる"><i class="ti ti-x"></i></button></div>
      <div class="modalBody">
      <div class="g">
        <label><span>チェックイン<em>必須</em></span><input type="date" name="ci"></label>
        <label><span>泊数<em>必須</em></span><input type="number" name="nt" min="1" max="60"><small id="gfOut"></small></label>
        <label><span>人数<em>必須</em></span><input type="number" name="px" min="1" max="999"></label>
        <label class="w3"><span>予約名<em>必須</em></span><input type="text" name="nm" maxlength="128" autocomplete="off"></label>
        <div class="w3 fld"><label for="gfAs"><span>AG名<em>必須</em></span></label><select name="as" id="gfAs"></select><input type="text" name="ag" maxlength="64" autocomplete="off" placeholder="AG名を入力" aria-label="AG名を直接入力" hidden></div>
        <label class="w3"><span>宿泊延べ人数<em>必須</em></span><input type="text" name="sn" readonly tabindex="-1"><small>人数 × 泊数で自動計算</small></label>
        <label class="w3"><span>ゴルフ延べ人数<em>必須</em></span><input type="number" name="gf" min="0" max="99999"><small id="gfHint"></small></label>
      </div>
      <fieldset><legend>送迎</legend>
        <label><input type="checkbox" name="pu"> 迎え(空港→ホテル)</label><label><input type="checkbox" name="dr"> 送り(ホテル→空港)</label>
        <label>日付 <input type="date" name="pd"></label><label>日付 <input type="date" name="dd"></label>
        <div class="ap"><label for="gfPas">空港</label><select name="pas" id="gfPas"></select><input type="text" name="pa" maxlength="32" autocomplete="off" placeholder="空港名を入力" aria-label="迎えの空港名を直接入力" hidden></div>
        <div class="ap"><label for="gfDas">空港</label><select name="das" id="gfDas"></select><input type="text" name="da" maxlength="32" autocomplete="off" placeholder="空港名を入力" aria-label="送りの空港名を直接入力" hidden></div>
      </fieldset>
      <p class="err" id="gfErr" role="alert"></p>
      </div>
      <div class="modalFoot"><button type="button" class="btn danger" id="gfDel">削除</button><button type="button" class="btn" id="gfCancel">キャンセル</button><button class="btn primary" id="gfSave"></button></div>
    </form></dialog>`;
  const view = $('gfView'), tip = $('gfTip'), dlg = $('gfDlg'), form = $('gfForm'), f = form.elements;

  // ---------- 表示する期間 ----------
  const twoWeeks = () => st.view === 'day' && st.range > 0;
  const firstDay = () => twoWeeks() ? st.from : st.month + '-01';
  const dayCount = () => twoWeeks() ? st.range : new Date(Date.UTC(+st.month.slice(0, 4), +st.month.slice(5), 0)).getUTCDate();
  const lastDay = () => add(firstDay(), dayCount() - 1);
  const diff = (a, b) => Math.round((parse(b) - parse(a)) / 864e5);

  // ---------- 読み込み ----------
  let raw = '', loaded = '', loadNo = 0;
  const query = () => {
    const to = lastDay().slice(0, 7), m = firstDay().slice(0, 7);
    return `m=${m}${to !== m ? `&to=${to}` : ''}`;
  };
  async function load(force) {
    const no = ++loadNo, q = query(), d = await api(`/api/golf/month?${q}`);
    if (no !== loadNo) return;  // 続けて期間を変えたときは、最後に頼んだ期間だけ使う
    const text = JSON.stringify(d);
    if (!force && text === raw) return;
    raw = text;
    loaded = q;
    data = d;
    tip.dataset.id = '';
    draw();
  }

  // ---------- 集計 ----------
  const arrivals = d => data.bookings.filter(b => b.check_in === d);
  const departures = d => data.bookings.filter(b => b.check_out === d);
  const staying = d => data.bookings.filter(b => b.check_in <= d && b.check_out > d);
  const periodRows = () => { const a = firstDay(), z = lastDay(); return data.bookings.filter(b => b.check_in >= a && b.check_in <= z); };
  const rides = (d, way) => data.bookings.filter(b => (way === 'in' ? b.pickup_date : b.dropoff_date) === d);
  const airportOf = (b, way) => way === 'in' ? b.pickup_airport : b.dropoff_airport;
  function byAirport(list, way) {
    const m = new Map();
    list.forEach(b => m.set(airportOf(b, way), (m.get(airportOf(b, way)) || 0) + b.pax));
    return [...m].sort((a, b) => b[1] - a[1]);
  }
  const color = ag => {
    const i = data.agents.indexOf(ag), [bg, fg] = COLORS[i < 0 ? 7 : i < COLORS.length ? i : 3 + (i - 3) % 5];
    return `--bg:${bg};--fg:${fg}`;
  };
  const rideText = b => {
    const p = b.pickup_airport || '未定', d = b.dropoff_airport || '未定';
    if (b.pickup_date && b.dropoff_date) return p === d ? `往復 ${p}` : `${p}/${d}`;
    return b.pickup_date ? `迎え ${p}` : b.dropoff_date ? `送り ${d}` : '―';
  };
  const apName = a => a ? a + '空港' : '空港未定';
  const rideTip = b => [b.pickup_date && `迎え: ${md(b.pickup_date)} ${apName(b.pickup_airport)}`,
    b.dropoff_date && `送り: ${md(b.dropoff_date)} ${apName(b.dropoff_airport)}`].filter(Boolean).join('\n');

  // ---------- 描画 ----------
  const TABLE = `<div class="tbl"><div class="rows"><table>
    <colgroup><col style="width:11%"><col style="width:11%"><col style="width:6.5%"><col style="width:6.5%"><col><col style="width:8.5%"><col style="width:9.5%"><col style="width:12.5%"><col style="width:12.5%"></colgroup>
    <thead><tr><th>イン</th><th>アウト</th><th class="n">泊数</th><th class="n">人数</th><th>予約名</th><th class="n" title="宿泊延べ人数">宿泊延</th><th class="n" title="ゴルフ延べ人数">ゴルフ延</th><th>AG名</th><th>送迎</th></tr></thead>
    <tbody></tbody></table><div class="empty" hidden>予約はありません</div></div>
    <div class="foot"><span id="gfTotal" class="bar"></span></div></div>`;

  let scroll = { key: '', top: 0 };
  view.addEventListener('scroll', e => { if (e.target.matches?.('.rows,.gantt')) scroll.top = e.target.scrollTop; }, true);

  // 同じ内容の描き直し(自動更新など)ではスクロール位置を保ち、期間や検索が変わったら先頭に戻す
  function keepScroll(box, key) {
    if (key !== scroll.key) scroll = { key, top: 0 };
    box.scrollTop = scroll.top;
  }

  function fillRows(rows) {
    const box = view.querySelector('.rows');
    box.querySelector('tbody').innerHTML = rows.map(b => `
      <tr data-id="${b.id}" style="${color(b.agent)}"><td>${md(b.check_in)}</td><td>${md(b.check_out)}</td><td class="n">${b.nights}</td><td class="n">${b.pax}</td>
        <td title="${esc(b.name)}"><button type="button" class="lnk">${esc(b.name)}</button></td><td class="n">${stayOf(b)}</td><td class="n">${b.golf_total}</td>
        <td class="ag" title="${esc(b.agent)}">${esc(b.agent)}</td><td title="${esc(rideTip(b))}">${esc(rideText(b))}</td></tr>`).join('');
    box.querySelector('.empty').hidden = rows.length > 0;
    $('gfTotal').innerHTML = `<span>${rows.length}組</span><span>${sum(rows, px).toLocaleString()}名</span><span>宿泊延べ <b>${sum(rows, stayOf).toLocaleString()}</b></span><span>ゴルフ延べ <b>${sum(rows, b => b.golf_total).toLocaleString()}</b></span>`;
    keepScroll(box, [st.view, st.month, st.q, ...st.off].join('|'));
  }

  const norm = s => s.normalize('NFKC').trim().replace(/\s+/g, ' ').toUpperCase();
  const shown = b => !st.off.has(b.agent) && b.name.includes(norm(st.q));
  const rideMark = b => b.pickup_date && b.dropoff_date ? '' : b.pickup_date ? '迎えのみ' : b.dropoff_date ? '送りのみ' : '送迎×';

  function gantt() {
    const a = firstDay(), n = dayCount(), z = lastDay(), days = Array.from({ length: n }, (_, i) => add(a, i));
    const cls = d => `${dow(d) === 0 ? ' sun' : dow(d) === 6 ? ' sat' : ''}${d === st.day ? ' on' : ''}${d === today ? ' today' : ''}`;
    const line = (label, count, c, way) => `<div class="gRow"><span>${label}</span>${days.map(d => {
      const v = count(d), warn = way && v && !data.vehicles[d + way]?.length;
      return `<span class="${v ? c : 'z'}${warn ? ' noVeh' : ''}${d === st.day ? ' on' : ''}"${warn ? ' title="車両未定"' : ''}>${v || '·'}</span>`;
    }).join('')}</div>`;
    // 空いた行に次の予約を詰める。棒は到着日の真ん中から出発日の真ん中まで(同じ日の出発と到着が1行に並ぶ)
    const vis = data.bookings.filter(b => b.check_out >= a && b.check_in <= z)
      .sort((x, y) => x.check_in < y.check_in ? -1 : x.check_in > y.check_in ? 1 : y.nights - x.nights || x.id - y.id);
    const ends = [];
    const bars = vis.map(b => {
      let lane = ends.findIndex(e => e <= b.check_in);
      if (lane < 0) lane = ends.length;
      ends[lane] = b.check_out;
      const from = Math.max(0, diff(a, b.check_in) + .5), to = Math.min(n, diff(a, b.check_out) + .5), mark = rideMark(b);
      return `<button type="button" class="gBar${shown(b) ? '' : ' dim'}${b.check_in < a ? ' cutL' : ''}${b.check_out > z ? ' cutR' : ''}" data-id="${b.id}"
        style="${color(b.agent)};--l:${lane};--x:${from / n};--w:${(to - from) / n}" aria-label="${esc(`${b.name} ${b.pax}名 ${b.agent} ${md(b.check_in)}から${b.nights}泊`)}"><b>${b.pax}</b><span>${esc(b.name)}</span>${mark ? `<i>${mark}</i>` : ''}</button>`;
    }).join('');
    return `<div class="gantt" style="--n:${n}"><div class="gTop">
        <div class="gRow gDays"><span></span>${days.map(d => `<button type="button" class="${cls(d)}" data-d="${d}" aria-label="${md(d)}" ${d === st.day ? 'aria-current="date"' : ''}><b>${+d.slice(8)}</b>${WD[dow(d)]}</button>`).join('')}</div>
        ${line('宿泊(名)', d => sum(staying(d), px), 'st')}${line('迎え(名)', d => sum(rides(d, 'in'), px), 'in', 'in')}${line('送り(名)', d => sum(rides(d, 'out'), px), 'out', 'out')}
      </div><div class="gBody" style="--rows:${ends.length}">${days.map((d, i) => `<i class="gCol${dow(d) % 6 ? '' : ' we'}${d === st.day ? ' on' : ''}" style="--x:${i / n}"></i>`).join('')}${bars}</div>
      ${vis.length ? '' : '<div class="empty">この期間の予約はありません</div>'}</div>`;
  }

  // 選んだ日の到着・出発と送迎
  function dayPart(way) {
    const isIn = way === 'in', list = rides(st.day, way), total = sum(list, px), nic = sum(list.filter(b => b.agent === 'NIC'), px);
    const groups = (isIn ? arrivals : departures)(st.day), all = [...groups, ...list.filter(b => !groups.includes(b))];
    const on = data.vehicles[st.day + way] || [];
    return `<section><div class="dLine"><span>${isIn ? '到着' : '出発'} <b>${groups.length}</b>組 <b>${sum(groups, px)}</b>名</span>
        <strong class="${way}"><i class="ti ti-${isIn ? 'plane-arrival' : 'plane-departure'}"></i>${isIn ? '迎え' : '送り'} ${total}名</strong>
        ${total ? `<span>${byAirport(list, way).map(([a, n]) => `<span class="${a ? '' : 'nap'}">${esc(apName(a))} <b>${n}</b></span>`).join('　')}</span><span class="muted2">NIC <b>${nic}</b>／ほか <b>${total - nic}</b></span>` : ''}
        <span class="veh">${data.vehicle_names.map(v => `<button type="button" data-veh="${esc(v)}" data-way="${way}" aria-pressed="${on.includes(v)}" ${data.can_edit ? '' : 'disabled'}>${esc(v)}</button>`).join('')}${total && !on.length ? '<span class="warn">車両未定</span>' : ''}</span></div>
      <div class="dNames">${all.map(b => `<button type="button" data-id="${b.id}" data-way="${way}" style="${color(b.agent)}" title="${esc([b.agent, rideTip(b) || '送迎なし'].join('\n'))}"><b>${b.pax}</b> ${esc(b.name)}</button>`).join('') || `<span class="muted2">${isIn ? '到着' : '出発'}する組はありません</span>`}</div></section>`;
  }

  function drawChart() {
    // 描き直しでキーボードの位置を失わないようにする
    const el = view.contains(document.activeElement) ? document.activeElement : null, box = el?.closest('.gantt') ? '.gantt' : '.gDay';
    const at = el && Object.entries(el.dataset).map(([k, v]) => `[data-${k}="${CSS.escape(v)}"]`).join('');
    view.innerHTML = `${gantt()}<div class="gDay"><h2>${md(st.day)}<small>宿泊 ${sum(staying(st.day), px)}名</small></h2>${dayPart('in')}${dayPart('out')}</div>`;
    const g = view.querySelector('.gantt');
    keepScroll(g, ['day', firstDay(), dayCount()].join('|'));
    if (at) view.querySelector(`${box} ${at}`)?.focus({ preventScroll: true });
    const bar = st.focus && g.querySelector(`[data-id="${st.focus}"]`);
    if (bar) {  // 登録・変更した予約が見える位置まで動かして目立たせる
      bar.scrollIntoView({ block: 'center' });
      bar.classList.add('flash');
    }
    st.focus = 0;
  }

  function drawContent() {
    tip.hidden = true;
    if (st.view === 'day') return drawChart();
    if (!view.querySelector('.tbl')) view.innerHTML = TABLE;
    fillRows(periodRows().filter(shown));
  }

  function draw() {
    root.querySelectorAll('[data-v]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.v === st.view)));
    root.querySelectorAll('[data-range]').forEach(b => b.setAttribute('aria-pressed', String(+b.dataset.range === st.range)));
    $('gfMon').textContent = twoWeeks() ? `${md(firstDay())}〜` : `${st.month.slice(0, 4)}年${+st.month.slice(5)}月`;
    const m = periodRows(), list = st.view === 'list', a = firstDay(), z = lastDay();
    $('gfKpi').innerHTML = `<span>${twoWeeks() ? '2週間の到着' : '予約'} <b>${m.length}</b>組</span><span>宿泊延べ <b>${sum(m, stayOf).toLocaleString()}</b></span><span>ゴルフ延べ <b>${sum(m, b => b.golf_total).toLocaleString()}</b></span>`;
    root.querySelector('[data-add]').hidden = !data.can_edit;
    $('gfRange').hidden = list;
    root.querySelector('[data-import]').hidden = !(list && AMT.meInfo?.is_admin);
    const used = new Set((list ? m : data.bookings.filter(b => b.check_out >= a && b.check_in <= z)).map(b => b.agent));
    const focus = $('gfAgs').contains(document.activeElement) ? document.activeElement.dataset.ag : null;
    $('gfAgs').innerHTML = data.agents.filter(ag => used.has(ag)).map(ag => `<button type="button" data-ag="${esc(ag)}" aria-pressed="${!st.off.has(ag)}" style="${color(ag)}">${esc(ag)}</button>`).join('');
    if (focus) $('gfAgs').querySelector(`[data-ag="${CSS.escape(focus)}"]`)?.focus();
    view.className = st.view;
    drawContent();
    const u = new URL(location.href);
    u.searchParams.set('d', st.day);
    history.replaceState(null, '', u);
  }

  // チャート⇔一覧: 一覧は右から、チャートは左から入る
  let swTimer = 0;
  function switchView(v) {
    if (v === st.view) return;
    st.view = v;
    const dir = v === 'list' ? 1 : -1;
    root.querySelectorAll('[data-v]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.v === v)));
    clearTimeout(swTimer);
    view.getAnimations().forEach(a => a.cancel());
    if (matchMedia('(prefers-reduced-motion:reduce)').matches) return sync();
    view.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: `translateX(${-2 * dir}em)` }], { duration: 110, easing: 'ease-in', fill: 'forwards' });
    swTimer = setTimeout(() => {
      view.getAnimations().forEach(a => a.cancel());
      sync();
      view.animate([{ opacity: 0, transform: `translateX(${4 * dir}em)` }, { opacity: 1, transform: 'none' }], { duration: 240, easing: 'cubic-bezier(.2,.8,.2,1)' });
    }, 110);
  }

  // 表示して、足りない期間があれば読み込む
  function sync() {
    draw();
    if (query() !== loaded) load(true).catch(() => {});
  }
  function goTo(day) {
    setDay(day);
    if (query() !== loaded) load(true).catch(() => {}); else draw();
  }
  function move(step) {
    if (twoWeeks()) {
      st.from = add(st.from, 7 * step);
      return goTo(st.day >= st.from && st.day <= lastDay() ? st.day : st.from);
    }
    const d = parse(st.month + '-01');
    d.setUTCMonth(d.getUTCMonth() + step);
    const first = iso(d);
    goTo(today.startsWith(first.slice(0, 7)) ? today : first);
  }

  // ---------- 登録・編集 ----------
  // [プルダウン, 直接入力欄, 空のときの表示, 選択肢, 表示名]
  const COMBO = [['as', 'ag', '選択してください', () => data.agents, a => a],
    ['pas', 'pa', '未定', () => data.airports, a => a + '空港'], ['das', 'da', '未定', () => data.airports, a => a + '空港']];
  const airport = s => norm(s).replace(/空港$/, '').trim();
  let editing = null, touched = {};

  function calc() {
    const n = +f.nt.value, p = +f.px.value, ok = n > 0 && p > 0;
    f.sn.value = ok ? n * p : '';
    if (!touched.gf) f.gf.value = ok ? n * p : '';
    $('gfHint').textContent = ok && f.gf.value !== '' ? `1人あたり ${+(+f.gf.value / p).toFixed(2)}ラウンド` : '初期値は人数 × 泊数';
    const out = validDate(f.ci.value) && Number.isInteger(n) && n > 0 && n <= 60 ? add(f.ci.value, n) : '';
    $('gfOut').textContent = out ? `アウト ${md(out)}` : '';
    if (!touched.pd) f.pd.value = f.ci.value;
    if (!touched.dd) f.dd.value = out;
    f.pd.disabled = f.pas.disabled = f.pa.disabled = !f.pu.checked;
    f.dd.disabled = f.das.disabled = f.da.disabled = !f.dr.checked;
  }

  function openForm(b) {
    editing = b || null;
    const ro = !data.can_edit;  // レストランは内容を見るだけ
    $('gfTitle').textContent = ro ? '予約の内容' : b ? '予約を編集' : '予約を追加';
    $('gfDel').hidden = !b || ro;
    $('gfSave').hidden = ro;
    $('gfSave').textContent = b ? '保存する' : '追加する';
    $('gfCancel').textContent = ro ? '閉じる' : 'キャンセル';
    $('gfErr').textContent = '';
    for (const [s, , empty, list, label] of COMBO) {
      f[s].innerHTML = `<option value="">${empty}</option>${list().map(a => `<option value="${esc(a)}">${esc(label(a))}</option>`).join('')}<option value="*">その他(入力)</option>`;
    }
    f.ci.value = b ? b.check_in : st.view === 'day' ? st.day : st.month + '-01';
    f.nt.value = b ? b.nights : 3;
    f.px.value = b ? b.pax : 4;
    f.nm.value = b ? b.name : '';
    f.gf.value = b ? b.golf_total : '';
    f.pu.checked = b ? !!b.pickup_date : true;
    f.dr.checked = b ? !!b.dropoff_date : true;
    f.pd.value = b?.pickup_date || '';
    f.dd.value = b?.dropoff_date || '';
    const v = { ag: b?.agent || '', pa: b?.pickup_airport || '', da: b?.dropoff_airport || '' };
    for (const [s, k] of COMBO) { f[s].value = f[k].value = v[k]; f[k].hidden = true; }
    // 自動計算と違う値が入っている項目は、泊数などを変えても上書きしない
    touched = b ? { gf: b.golf_total !== stayOf(b), pd: !!b.pickup_date && b.pickup_date !== b.check_in, dd: !!b.dropoff_date && b.dropoff_date !== b.check_out } : {};
    calc();
    form.querySelectorAll('.g,fieldset').forEach(g => { g.inert = ro; });
    form.classList.toggle('ro', ro);
    dlg.showModal();
    (ro ? $('gfCancel') : f.nm).focus();
  }

  form.addEventListener('input', e => {
    for (const [s, k] of COMBO) {
      if (e.target !== f[s]) continue;
      const other = f[s].value === '*';
      f[k].hidden = !other;
      f[k].value = other ? '' : f[s].value;
      if (other) f[k].focus();
    }
    if (['gf', 'pd', 'dd'].includes(e.target.name)) touched[e.target.name] = true;
    $('gfErr').textContent = '';
    calc();
  });

  async function submit(send, done) {
    const btns = [$('gfSave'), $('gfDel')];
    if (btns[0].disabled) return;
    btns.forEach(b => { b.disabled = true; });
    try {
      const r = await send();
      dlg.close();
      toast(done);
      if (r.check_in) { setDay(r.check_in); st.focus = r.id; }
      await load(true);
    } catch (e) {
      if (dlg.open) $('gfErr').textContent = e.message;  // お知らせは小窓の後ろに隠れるため、小窓の中にも出す
    } finally {
      btns.forEach(b => { b.disabled = false; });
    }
  }

  form.addEventListener('submit', e => {
    e.preventDefault();
    if (!data.can_edit) return;
    const int = (v, lo, hi) => /^\d+$/.test(v) && +v >= lo && +v <= hi;
    const bad = [[f.ci, 'チェックイン', validDate(f.ci.value)], [f.nt, '泊数', int(f.nt.value, 1, 60)], [f.px, '人数', int(f.px.value, 1, 999)],
      [f.nm, '予約名', !!norm(f.nm.value)], [f.ag.hidden ? f.as : f.ag, 'AG名', !!norm(f.ag.value)], [f.gf, 'ゴルフ延べ人数', int(f.gf.value, 0, 99999)],
      [f.pd, '迎えの日付', !f.pu.checked || validDate(f.pd.value)], [f.dd, '送りの日付', !f.dr.checked || validDate(f.dd.value)],
      [f.pa, '迎えの空港名', !f.pu.checked || f.pa.hidden || !!airport(f.pa.value)], [f.da, '送りの空港名', !f.dr.checked || f.da.hidden || !!airport(f.da.value)]].find(x => !x[2]);
    if (bad) { $('gfErr').textContent = `${bad[1]}を正しく入力してください`; bad[0].focus(); return; }
    const body = { check_in: f.ci.value, nights: +f.nt.value, pax: +f.px.value, name: f.nm.value, agent: f.ag.value, golf_total: +f.gf.value,
      pickup_date: f.pu.checked ? f.pd.value : null, pickup_airport: f.pu.checked ? f.pa.value : '',
      dropoff_date: f.dr.checked ? f.dd.value : null, dropoff_airport: f.dr.checked ? f.da.value : '' };
    submit(() => api('/api/golf/bookings' + (editing ? `/${editing.id}` : ''), { method: editing ? 'PUT' : 'POST', body }), editing ? '予約を変更しました' : '予約を登録しました');
  });
  $('gfDel').addEventListener('click', () => {
    if (confirm(`${editing.name} の予約を削除しますか?`)) submit(() => api(`/api/golf/bookings/${editing.id}`, { method: 'DELETE' }), '予約を削除しました');
  });
  for (const id of ['gfCancel', 'gfX']) $(id).addEventListener('click', () => dlg.close());

  // ---------- Excel取り込み(管理者のみ) ----------
  async function sendFile(file, commit) {
    const r = await fetch(`/api/golf/import?commit=${commit}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
    if (r.status === 401) { location.href = '/login'; throw new Error('401'); }
    const d = await r.json().catch(() => null);
    if (!r.ok) { const msg = typeof d?.detail === 'string' ? d.detail : '取り込めませんでした'; toast(msg, true); throw new Error(msg); }
    return d;
  }
  function openImport() {
    let file = null, checked = null;
    const m = AMT.modal({
      title: 'Excelの管理表を取り込む', wide: true,
      body: `<div class="gfImp"><label>従来の管理表(.xlsx)を選んでください。内容を確認してから登録します。<input type="file" accept=".xlsx"></label><div class="res" role="status"></div></div>`,
      buttons: [{ label: 'キャンセル' }, { label: '登録する', primary: true, onClick: async () => {
        if (!checked?.new) return false;
        const r = await sendFile(file, true);
        toast(`${r.new}件を登録しました`);
        goTo(r.first);
        load(true).catch(() => {});
      } }],
    });
    const ok = m.querySelector('.modalFoot .primary'), res = m.querySelector('.res');
    ok.disabled = true;
    m.querySelector('input').addEventListener('change', async e => {
      file = e.target.files[0] || null;
      checked = null;
      ok.disabled = true;
      res.textContent = file ? '確認しています…' : '';
      if (!file) return;
      const mine = file;
      try {
        const r = await sendFile(mine, false);
        if (mine !== file) return;
        checked = r;
        res.innerHTML = `<div class="sum">${r.new ? `<b>${r.new}件</b>を登録します(${r.first} 〜 ${r.last} のチェックイン、${r.pax.toLocaleString()}名)<br>宿泊延べ ${r.stay.toLocaleString()}／ゴルフ延べ ${r.golf.toLocaleString()}<br>送迎あり ${r.rides}件(色の付いた行)。空港は「未定」で登録します` : '新しく登録する予約はありません'}${r.skipped ? `<br>登録済みの${r.skipped}件は飛ばします` : ''}</div>
          ${r.notes.length ? `<p style="margin:10px 0 4px">確認が必要な点</p><ul>${r.notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}`;
        ok.disabled = !r.new;
      } catch (err) { if (mine === file) res.textContent = err.message; }
    });
  }

  // ---------- 操作 ----------
  root.addEventListener('click', async e => {
    if (dlg.contains(e.target)) return;
    const t = e.target.closest('[data-v],[data-range],[data-ag],[data-d],[data-veh],[data-mon],[data-today],[data-add],[data-import],[data-id]');
    if (!t) return;
    const s = t.dataset;
    if (s.v) switchView(s.v);
    else if (s.d) goTo(s.d);
    else if (s.range) { st.range = +s.range; st.from = ''; goTo(st.day); }
    else if (s.ag) { if (!st.off.delete(s.ag)) st.off.add(s.ag); draw(); }
    else if (s.mon) move(+s.mon);
    else if ('today' in s) goTo(today);
    else if ('add' in s) openForm();
    else if ('import' in s) openImport();
    else if (s.veh) {
      t.disabled = true;
      try {
        await api('/api/golf/vehicles', { method: 'PUT', body: { date: st.day, direction: s.way, name: s.veh, on: t.getAttribute('aria-pressed') !== 'true' } });
        await load(true);
      } catch (err) { t.disabled = false; }
    } else openForm(data.bookings.find(b => b.id === +s.id));
  });
  root.addEventListener('input', e => {
    if (e.target.id !== 'gfQ') return;
    st.q = e.target.value;
    drawContent();
  });

  // 棒にマウスを合わせたときの詳細
  view.addEventListener('mousemove', e => {
    const id = +e.target.closest('.gBar')?.dataset.id, b = id && data.bookings.find(x => x.id === id);
    tip.hidden = !b;
    if (!b) return;
    if (tip.dataset.id !== String(id)) {
      tip.dataset.id = id;
      tip.innerHTML = `<b>${esc(b.name)}</b>　${esc(b.agent)}<br>${md(b.check_in)} 〜 ${md(b.check_out)}　${b.nights}泊 ${b.pax}名<br>宿泊延べ ${stayOf(b)}／ゴルフ延べ ${b.golf_total}<br>${esc(rideTip(b) || '送迎なし').replace('\n', '<br>')}`;
    }
    const r = tip.getBoundingClientRect();
    tip.style.left = `${Math.min(e.clientX + 14, innerWidth - r.width - 8)}px`;
    tip.style.top = `${e.clientY + 14 + r.height > innerHeight - 8 ? e.clientY - r.height - 10 : e.clientY + 14}px`;
  });
  view.addEventListener('mouseleave', () => { tip.hidden = true; });
  view.addEventListener('scroll', () => { tip.hidden = true; }, true);

  // 他の端末の更新を反映(入力中は止める)
  const refresh = () => { if (!document.hidden && !dlg.open && !AMT.isModalOpen()) load().catch(() => {}); };
  setInterval(refresh, REFRESH_MS);
  document.addEventListener('visibilitychange', refresh);

  draw();
  load(true).catch(() => {});
})();
