/* golf.js — 韓国ゴルフツアーの予約管理(日別: カレンダーと選んだ日 / 一覧: 月の全予約) */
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
  const st = { view: 'day', day: validDate(d0) ? d0 : today, tab: 'in', page: 0, q: '', ag: '' };
  st.month = st.day.slice(0, 7);
  let data = { can_edit: false, bookings: [], agents: [], airports: [], vehicle_names: [], vehicles: {} };

  root.innerHTML = `
    <div class="bar">
      <h1>韓国ゴルフツアー</h1>
      <span class="seg"><button type="button" data-v="day">日別</button><button type="button" data-v="list">一覧</button></span>
      <span class="sp"></span>
      <button type="button" class="btn" data-mon="-1" aria-label="前の月">‹</button>
      <span class="mon" id="gfMon"></span>
      <button type="button" class="btn" data-mon="1" aria-label="次の月">›</button>
      <button type="button" class="btn" data-today>今日</button>
      <span class="sp"></span>
      <span id="gfKpi" class="bar"></span>
      <button type="button" class="btn primary" data-add hidden>＋ 新規予約</button>
    </div>
    <div id="gfView"></div>
    <dialog id="gfDlg"><form id="gfForm" novalidate>
      <h2 id="gfTitle"></h2>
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
      <div class="act"><button type="button" class="btn danger" id="gfDel">削除</button><span class="sp"></span><button type="button" class="btn" id="gfCancel">キャンセル</button><button class="btn primary" id="gfSave">保存</button></div>
    </form></dialog>`;
  const view = $('gfView'), dlg = $('gfDlg'), form = $('gfForm'), f = form.elements;

  // ---------- 読み込み ----------
  let raw = '', loadNo = 0;
  async function load(force) {
    const no = ++loadNo, d = await api(`/api/golf/month?m=${st.month}`);
    if (no !== loadNo) return;  // 続けて月を変えたときは、最後に頼んだ月だけ使う
    const text = JSON.stringify(d);
    if (!force && text === raw) return;
    raw = text;
    data = d;
    draw();
  }

  // ---------- 集計 ----------
  const arrivals = d => data.bookings.filter(b => b.check_in === d);
  const departures = d => data.bookings.filter(b => b.check_out === d);
  const staying = d => data.bookings.filter(b => b.check_in <= d && b.check_out > d);
  const monthRows = () => data.bookings.filter(b => b.check_in.startsWith(st.month));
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
    <div class="foot"><span id="gfTotal" class="bar"></span><span class="sp"></span><span id="gfPager"></span></div></div>`;

  function fillRows(rows) {
    const box = view.querySelector('.rows'), em = parseFloat(getComputedStyle(box).fontSize);
    const fit = Math.max(1, Math.floor((box.clientHeight - box.querySelector('thead').offsetHeight) / (em * 2.15 + .5)));
    const pages = Math.max(1, Math.ceil(rows.length / fit));
    st.page = Math.min(st.page, pages - 1);
    box.querySelector('tbody').innerHTML = rows.slice(st.page * fit, (st.page + 1) * fit).map(b => `
      <tr data-id="${b.id}" style="${color(b.agent)}"><td>${md(b.check_in)}</td><td>${md(b.check_out)}</td><td class="n">${b.nights}</td><td class="n">${b.pax}</td>
        <td title="${esc(b.name)}"><button type="button" class="lnk">${esc(b.name)}</button></td><td class="n">${stayOf(b)}</td><td class="n">${b.golf_total}</td>
        <td class="ag" title="${esc(b.agent)}">${esc(b.agent)}</td><td title="${esc(rideTip(b))}">${esc(rideText(b))}</td></tr>`).join('');
    box.querySelector('.empty').hidden = rows.length > 0;
    $('gfTotal').innerHTML = `<span>${rows.length}組</span><span>${sum(rows, px).toLocaleString()}名</span><span>宿泊延べ <b>${sum(rows, stayOf).toLocaleString()}</b></span><span>ゴルフ延べ <b>${sum(rows, b => b.golf_total).toLocaleString()}</b></span>`;
    $('gfPager').innerHTML = pages > 1 ? `<button type="button" class="btn" data-p="-1" aria-label="前のページ" ${st.page ? '' : 'disabled'}>‹</button> ${st.page + 1} / ${pages} <button type="button" class="btn" data-p="1" aria-label="次のページ" ${st.page < pages - 1 ? '' : 'disabled'}>›</button>` : '';
  }

  function calendar() {
    const first = st.month + '-01', lead = dow(first);
    let h = [...WD].map((w, i) => `<div class="wd ${i === 0 ? 'sun' : i === 6 ? 'sat' : ''}">${w}</div>`).join('') + '<div class="blank"></div>'.repeat(lead);
    let n = lead;
    for (let d = first; d.startsWith(st.month); d = add(d, 1), n++) {
      const a = sum(arrivals(d), px), o = sum(departures(d), px), s = sum(staying(d), px), w = dow(d);
      h += `<button type="button" class="cell ${w === 0 ? 'sun' : w === 6 ? 'sat' : ''}${d === st.day ? ' on' : ''}${d === today ? ' today' : ''}" data-d="${d}" ${d === st.day ? 'aria-current="date"' : ''}>
        <p class="st"><span class="d">${+d.slice(8)}</span>${s ? `<span title="宿泊中 ${s}名"><i class="lg">宿</i>泊<b>${s}</b></span>` : ''}</p>${a ? `<p class="in">到着<b>${a}</b></p>` : ''}${o ? `<p class="out">出発<b>${o}</b></p>` : ''}</button>`;
    }
    return `<div class="cal">${h}${'<div class="blank"></div>'.repeat((7 - n % 7) % 7)}</div>`;
  }

  function rideCard(way) {
    const list = rides(st.day, way), total = sum(list, px), nic = sum(list.filter(b => b.agent === 'NIC'), px);
    const ap = byAirport(list, way), on = data.vehicles[st.day + way] || [];
    return `<section class="tr"><h3 class="${way}"><i class="ti ti-${way === 'in' ? 'plane-arrival' : 'plane-departure'}"></i>${way === 'in' ? '迎え' : '送り'}<small>${way === 'in' ? '空港→ホテル' : 'ホテル→空港'}</small><b>${total}名</b></h3>
      <div class="grp aps" title="${esc(ap.map(([a, n]) => `${apName(a)} ${n}名`).join('、'))}">${ap.map(([a, n]) => `<span class="${a ? '' : 'nap'}">${esc(apName(a))} <b>${n}</b>名</span>`).join('') || '<span>―</span>'}</div>
      <div class="grp"><span>COOL・JPほか <b>${total - nic}</b>名</span><span>NIC <b>${nic}</b>名</span></div>
      <div class="veh">${data.vehicle_names.map(v => `<button type="button" data-veh="${esc(v)}" data-way="${way}" aria-pressed="${on.includes(v)}" ${data.can_edit ? '' : 'disabled'}>${esc(v)}</button>`).join('')}${total && !on.length ? '<span class="warn">車両未定</span>' : ''}</div></section>`;
  }

  const TABS = { in: ['到着', arrivals], out: ['出発', departures], stay: ['宿泊中', staying] };
  const norm = s => s.normalize('NFKC').trim().replace(/\s+/g, ' ').toUpperCase();
  const listRows = () => monthRows().filter(b => (!st.ag || b.agent === st.ag) && b.name.includes(norm(st.q)));
  const refill = () => fillRows(st.view === 'day' ? TABS[st.tab][1](st.day) : listRows());

  function draw() {
    root.querySelectorAll('[data-v]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.v === st.view)));
    $('gfMon').textContent = `${st.month.slice(0, 4)}年${+st.month.slice(5)}月`;
    const m = monthRows();
    $('gfKpi').innerHTML = `<span class="kpi opt">予約<b>${m.length}</b>組</span><span class="kpi">宿泊延べ<b>${sum(m, stayOf).toLocaleString()}</b></span><span class="kpi">ゴルフ延べ<b>${sum(m, b => b.golf_total).toLocaleString()}</b></span>`;
    root.querySelector('[data-add]').hidden = !data.can_edit;
    view.className = st.view;
    if (st.view === 'day') {
      const focus = view.contains(document.activeElement) ? { ...document.activeElement.dataset } : null;
      view.innerHTML = `${calendar()}<div class="side"><div class="bar"><h2>${md(st.day)}</h2><span class="sp"></span><span class="seg">${Object.entries(TABS).map(([k, [label, get]]) => {
        const r = get(st.day);
        return `<button type="button" data-tab="${k}" aria-pressed="${st.tab === k}">${label} ${r.length}組 ${sum(r, px)}名</button>`;
      }).join('')}</span></div><div class="trs">${rideCard('in')}${rideCard('out')}</div>${TABLE}</div>`;
      // 描き直しでキーボードの位置を失わないようにする
      if (focus?.d) view.querySelector(`[data-d="${focus.d}"]`)?.focus();
      else if (focus?.tab) view.querySelector(`[data-tab="${focus.tab}"]`)?.focus();
      else if (focus?.veh) view.querySelector(`[data-veh="${focus.veh}"][data-way="${focus.way}"]`)?.focus();
    } else {
      if (!$('gfQ')) {  // 検索欄は作り直さない(日本語の変換中に消えないように)
        view.innerHTML = `<div class="side"><div class="bar"><input id="gfQ" type="search" placeholder="予約名で検索" aria-label="予約名で検索"><select id="gfAg" aria-label="AG名"></select><span class="sp"></span>${AMT.meInfo?.is_admin ? '<button type="button" class="btn" data-import><i class="ti ti-file-import"></i>Excel取り込み</button>' : ''}</div>${TABLE}</div>`;
        $('gfQ').value = st.q;
      }
      if (!data.agents.includes(st.ag)) st.ag = '';
      $('gfAg').innerHTML = '<option value="">すべてのAG</option>' + data.agents.map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join('');
      $('gfAg').value = st.ag;
    }
    refill();
    const u = new URL(location.href);
    u.searchParams.set('d', st.day);
    history.replaceState(null, '', u);
  }

  // 日別⇔一覧: 一覧は右から、日別は左から入る
  let swTimer = 0;
  function switchView(v) {
    if (v === st.view) return;
    st.view = v;
    st.page = 0;
    const dir = v === 'list' ? 1 : -1;
    root.querySelectorAll('[data-v]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.v === v)));
    clearTimeout(swTimer);
    view.getAnimations().forEach(a => a.cancel());
    if (matchMedia('(prefers-reduced-motion:reduce)').matches) return draw();
    view.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: `translateX(${-2 * dir}em)` }], { duration: 110, easing: 'ease-in', fill: 'forwards' });
    swTimer = setTimeout(() => {
      view.getAnimations().forEach(a => a.cancel());
      draw();
      view.animate([{ opacity: 0, transform: `translateX(${4 * dir}em)` }, { opacity: 1, transform: 'none' }], { duration: 240, easing: 'cubic-bezier(.2,.8,.2,1)' });
    }, 110);
  }

  function goTo(day) {
    const changed = day.slice(0, 7) !== st.month;
    st.day = day;
    st.month = day.slice(0, 7);
    st.page = 0;
    if (changed) load(true).catch(() => {}); else draw();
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
    $('gfTitle').textContent = ro ? '予約の内容' : b ? '予約の編集' : '新規予約';
    $('gfDel').hidden = !b || ro;
    $('gfSave').hidden = ro;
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
      if (r.check_in) { st.day = r.check_in; st.month = r.check_in.slice(0, 7); st.tab = 'in'; st.page = 0; }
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
  $('gfCancel').addEventListener('click', () => dlg.close());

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
    const t = e.target.closest('[data-v],[data-d],[data-tab],[data-p],[data-veh],[data-mon],[data-today],[data-add],[data-import],tr[data-id]');
    if (!t) return;
    const s = t.dataset;
    if (s.v) switchView(s.v);
    else if (s.d) goTo(s.d);
    else if (s.tab) { st.tab = s.tab; st.page = 0; draw(); }
    else if (s.p) { st.page += +s.p; refill(); }
    else if (s.mon) { const d = parse(st.month + '-01'); d.setUTCMonth(d.getUTCMonth() + +s.mon); const first = iso(d); goTo(today.startsWith(first.slice(0, 7)) ? today : first); }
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
    if (e.target.id === 'gfQ') st.q = e.target.value;
    else if (e.target.id === 'gfAg') st.ag = e.target.value;
    else return;
    st.page = 0;
    refill();
  });
  addEventListener('resize', () => refill());
  document.fonts?.ready.then(() => refill());

  // 他の端末の更新を反映(入力中は止める)
  const refresh = () => { if (!document.hidden && !dlg.open && !AMT.isModalOpen()) load().catch(() => {}); };
  setInterval(refresh, REFRESH_MS);
  document.addEventListener('visibilitychange', refresh);

  draw();
  load(true).catch(() => {});
})();
