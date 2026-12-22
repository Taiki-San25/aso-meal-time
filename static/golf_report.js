/* golf_report.js — ゴルフ帳票: 期間のAG名別集計・日別の送迎・予約明細(#golfReport に描画) */
(function () {
  const root = document.getElementById('golfReport');
  const { esc, api, toast } = AMT;

  const pad = n => String(n).padStart(2, '0');
  const fmt = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const monthRange = (y, m) => [fmt(new Date(y, m, 1)), fmt(new Date(y, m + 1, 0))];
  const slash = s => s.replace(/-/g, '/');
  const dow = s => new Date(s + 'T00:00:00').getDay();
  const md = s => `${+s.slice(5, 7)}/${+s.slice(8)}(${'日月火水木金土'[dow(s)]})`;
  const num = n => Number(n).toLocaleString('ja-JP');
  const dayCls = s => ({ 0: 'sun', 6: 'sat' }[dow(s)] || '');

  const params = new URLSearchParams(location.search);
  const now = new Date();
  const [defStart, defEnd] = monthRange(now.getFullYear(), now.getMonth());
  const valid = s => /^\d{4}-\d{2}-\d{2}$/.test(s || '');
  const state = {
    start: valid(params.get('start')) ? params.get('start') : defStart,
    end: valid(params.get('end')) ? params.get('end') : defEnd,
  };

  root.innerHTML = `
    <div class="toolbar noPrint">
      <div class="dateNav">
        <button class="iconBtn" data-act="prevMonth" aria-label="前月"><i class="ti ti-chevron-left"></i></button>
        <input type="date" id="grStart" aria-label="開始日">
        <span class="muted">〜</span>
        <input type="date" id="grEnd" aria-label="終了日">
        <button class="iconBtn" data-act="nextMonth" aria-label="翌月"><i class="ti ti-chevron-right"></i></button>
        <button class="btn" data-act="thisMonth">今月</button>
      </div>
      <a class="btn" id="grGolf"><i class="ti ti-golf"></i>この期間のチャート</a>
      <div class="barRight">
        <button class="btn" data-act="print"><i class="ti ti-printer"></i>印刷</button>
        <button class="btn primary" data-act="excel"><i class="ti ti-file-spreadsheet"></i>Excel出力</button>
      </div>
    </div>
    <h2 class="printTitle" id="grTitle"></h2>
    <p class="pageNote">AG名別集計と予約明細はチェックインが期間内の予約、日別送迎は送迎日が期間内の予約です。削除済みの予約は含みません。</p>
    <div class="pageBody">
    <div class="grTop">
      <section class="rpSec">
        <h3>AG名別集計</h3>
        <div class="tableWrap"><table class="grid grAgents">
          <thead><tr><th>AG名</th><th class="num">組数</th><th class="num">人数</th><th class="num">宿泊延べ</th><th class="num">ゴルフ延べ</th></tr></thead>
          <tbody id="grAgents"></tbody>
        </table></div>
      </section>
      <section class="rpSec">
        <h3>日別送迎</h3>
        <div class="tableWrap"><table class="grid grRides">
          <thead><tr><th>日付</th><th class="num">迎え</th><th>空港</th><th>車両</th><th class="num sep">送り</th><th>空港</th><th>車両</th></tr></thead>
          <tbody id="grRides"></tbody>
        </table></div>
      </section>
    </div>
    <section class="rpSec">
      <h3>予約明細 <span class="muted" id="grCount"></span></h3>
      <div class="tableWrap"><table class="grid rpRows">
        <thead><tr><th>イン</th><th>アウト</th><th class="num">泊数</th><th class="num">人数</th><th>予約名</th><th class="num" title="宿泊延べ人数">宿泊延</th><th class="num" title="ゴルフ延べ人数">ゴルフ延</th><th>AG名</th><th>迎え</th><th>送り</th></tr></thead>
        <tbody id="grRows"></tbody>
      </table></div>
    </section></div>`;

  const $ = id => document.getElementById(id);
  const none = (cols, text) => `<tr><td colspan="${cols}" class="empty">${text}</td></tr>`;

  let loadNo = 0;
  async function load() {
    const no = ++loadNo, q = `start=${state.start}&end=${state.end}`;
    const u = new URL(location.href);
    u.searchParams.set('start', state.start);
    u.searchParams.set('end', state.end);
    history.replaceState(null, '', u);
    $('grStart').value = state.start;
    $('grEnd').value = state.end;
    $('grGolf').href = `/golf?d=${state.start}`;
    const d = await api(`/api/golf-report?${q}`);
    if (no === loadNo) render(d);  // 続けて期間を変えたときは、最後に頼んだ期間だけ使う
  }

  const totals = t => `<td class="num">${num(t.pax)}</td><td class="num">${num(t.stay_total)}</td><td class="num">${num(t.golf_total)}</td>`;
  const side = (r, sep) => `<td class="num amt${sep}">${r.pax ? num(r.pax) : '<span class="muted">―</span>'}</td>
    <td class="wrap">${esc(r.airports)}</td><td class="${r.vehicles === '未定' ? 'nap' : ''}">${esc(r.vehicles)}</td>`;
  const ride = (day, airport) => day ? `${md(day)} ${airport ? esc(airport) : '<span class="nap">空港未定</span>'}` : '<span class="muted">―</span>';

  function render(d) {
    const t = d.total;
    $('grTitle').textContent = `ゴルフ帳票　${slash(d.start)}〜${slash(d.end)}`;
    $('grCount').textContent = `${num(t.groups)}組`;
    $('grAgents').innerHTML = d.agents.length ? d.agents.map(a => `<tr><td>${esc(a.agent)}</td><td class="num">${num(a.groups)}</td>${totals(a)}</tr>`).join('') +
      `<tr class="totalRow"><td>合計</td><td class="num">${num(t.groups)}</td>${totals(t)}</tr>` : none(5, 'この期間の予約はありません');
    $('grRides').innerHTML = d.rides.length ? d.rides.map(r => `<tr><td class="${dayCls(r.date)}">${md(r.date)}</td>${side(r.in, '')}${side(r.out, ' sep')}</tr>`).join('') +
      `<tr class="totalRow"><td>合計</td><td class="num">${num(d.ride_total.in)}</td><td></td><td></td><td class="num sep">${num(d.ride_total.out)}</td><td></td><td></td></tr>` : none(7, 'この期間の送迎はありません');
    $('grRows').innerHTML = d.rows.length ? d.rows.map(r => `<tr>
        <td class="${dayCls(r.check_in)}">${md(r.check_in)}</td><td>${md(r.check_out)}</td><td class="num">${r.nights}</td><td class="num">${r.pax}</td>
        <td>${esc(r.name)}</td><td class="num">${num(r.stay_total)}</td><td class="num">${num(r.golf_total)}</td><td>${esc(r.agent)}</td>
        <td>${ride(r.pickup_date, r.pickup_airport)}</td><td>${ride(r.dropoff_date, r.dropoff_airport)}</td></tr>`).join('') +
      `<tr class="totalRow"><td colspan="3">合計</td><td class="num">${num(t.pax)}</td><td></td><td class="num">${num(t.stay_total)}</td><td class="num">${num(t.golf_total)}</td><td></td><td></td><td></td></tr>` : none(10, 'この期間の予約はありません');
  }

  function setRange(start, end) {
    if (end < start) { $('grEnd').value = state.end; return toast('終了日は開始日以降にしてください', true); }
    state.start = start;
    state.end = end;
    load().catch(() => {});
  }
  const shiftMonth = n => {
    const s = new Date(state.start + 'T00:00:00');
    setRange(...monthRange(s.getFullYear(), s.getMonth() + n));
  };

  root.addEventListener('click', e => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'prevMonth') shiftMonth(-1);
    else if (act === 'nextMonth') shiftMonth(1);
    else if (act === 'thisMonth') setRange(defStart, defEnd);
    else if (act === 'print') window.print();
    else if (act === 'excel') location.href = `/api/golf-report.xlsx?start=${state.start}&end=${state.end}`;
  });
  $('grStart').addEventListener('change', e => { if (e.target.value) setRange(e.target.value, state.end < e.target.value ? e.target.value : state.end); });
  $('grEnd').addEventListener('change', e => { if (e.target.value) setRange(state.start, e.target.value); });

  load().catch(() => {});
})();
