/* SuperPage Pro – giao diện các tính năng mới.
   File này nạp TRƯỚC script chính của index.html: chỉ khai báo hàm; mọi thứ chạy trong proInit()
   (gọi khi app đã kích hoạt bản quyền) và proAfterLoad() (gọi sau mỗi lần nạp lại /api/state). */
'use strict';
const PRO = {pf: {files: {avatar: [], cover: []}, jobTimer: 0}, ai: {cur: 0, timer: 0, items: [], kind: 'avatar'},
  rt: {hours: 6, metric: 'views', data: null, timer: 0}, dt: {tab: 'apps', data: null, sel: new Set()},
  up: {timer: 0, st: null}};
const fimg = p => `/api/file?t=${TDT}&path=${encodeURIComponent(p)}`;
const n0 = v => (+v || 0).toLocaleString('vi-VN');
const hm = t => {const d = new Date(t * 1000); return d.toLocaleTimeString('vi-VN', {hour: '2-digit', minute: '2-digit'})};
const dmhm = t => t ? new Date(t * 1000).toLocaleString('vi-VN', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : '–';
function seg(id, cb) {const el = $(id); if (!el) return; el.onclick = e => {const b = e.target.closest('button'); if (!b) return;
  el.querySelectorAll('button').forEach(x => x.classList.remove('on')); b.classList.add('on'); cb && cb(b.dataset.v)}}
const segVal = id => {const b = $(id) && $(id).querySelector('button.on'); return b ? b.dataset.v : ''};
function segSet(id, v) {$(id).querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.v === v))}
const isOn = id => $(id) && $(id).classList.contains('on');

/* ================= khung chung: breadcrumb + pill trạng thái ================= */
function proCrumb(a) {let g = a.previousElementSibling; while (g && !g.classList.contains('grp')) g = g.previousElementSibling;
  $('tb-grp').textContent = g ? g.textContent : ''; $('tb-title').textContent = [...a.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim()}
const fmtB = b => b >= 1073741824 ? (b / 1073741824).toFixed(2) + ' GB' : (b / 1048576).toFixed(1) + ' MB';
async function vcSave(el) {
  if (el.dataset.k === 'video_autodel' && el.value === '1' && !confirm('Bật tự xoá video đã đăng xong?\n\nTừ giờ, video của bài đăng xong sẽ bị ' +
      (ST.settings.video_autodel_mode === 'permanent' ? 'XOÁ VĨNH VIỄN' : 'chuyển vào Thùng rác') + ' khỏi thư mục trên máy.\nVideo của bài đã đăng trước đây không bị đụng tới.')) {el.value = '0'; return}
  if (el.dataset.k === 'video_autodel_mode' && el.value === 'permanent' && !confirm('Xoá VĨNH VIỄN (không vào Thùng rác, không khôi phục được)?')) {el.value = 'trash'; return}
  await post('/api/settings', {[el.dataset.k]: el.value}); toast('Đã lưu'); await load(); vcLoad();
}
async function vcLoad() {
  try {
    const s = await get('/api/videoclean');
    $('vc-stat').innerHTML = (s.on ? `<span class="tag ok">ĐANG BẬT</span> từ ${s.since ? new Date(s.since * 1000).toLocaleString('vi-VN') : 'bây giờ'} · `
      : '<span class="tag">TẮT</span> · ') + `Đã xoá <b>${n0(s.count)}</b> video, giải phóng <b>${fmtB(s.bytes)}</b>` +
      (s.waiting ? ` · <b>${n0(s.waiting)}</b> video chờ các Page khác đăng xong` : '');
    $('vc-list').innerHTML = s.recent.map(r => `<div>${new Date(r.at * 1000).toLocaleString('vi-VN')} · ${r.how === 'trash' ? '♻️' : '🗑'} ${esc(r.path)} (${fmtB(r.size)})</div>`).join('');
  } catch (e) {}
}
function vcHint() {
  const on = ST.settings && ST.settings.video_autodel === '1';
  $('bv-vc').innerHTML = on ? '🗑 <b>Tự xoá video đã đăng xong: BẬT</b> (' + (ST.settings.video_autodel_mode === 'permanent' ? 'xoá vĩnh viễn' : 'vào Thùng rác') + ') – đổi ở Cài đặt.'
    : '<span class="mut">🗑 Tự xoá video đã đăng xong: tắt (bật ở Cài đặt).</span>';
}
const PRO_LOAD = {rt: () => {rtScopes(); rtLoad()}, safe: () => sfLoad(), aiimg: () => {aiEst(); aiLoad()},
  data: () => dtLoad(), update: () => upLoad(), settings: () => vcLoad(), bulkv: () => vcHint(), bulk: () => {pfBatches(); pfJobs()}};
function proPills() {
  if (typeof ST === 'undefined' || !ST.settings || !ST.counts) return;
  const lt = +ST.settings.last_tick || 0, age = Date.now() / 1000 - lt, s = $('tb-sched');
  const ok = lt && age < 90 && !ST.settings.api_blocked;
  const pz = ST.settings.sched_paused === '1';
  s.className = 'pill ' + (ST.settings.api_blocked ? 'bad' : pz ? 'warn' : ok ? 'ok' : 'bad');
  s.lastElementChild.textContent = ST.settings.api_blocked ? 'FB chặn API' : pz ? `⏸ Lịch TẠM DỪNG · ${ST.counts.scheduled || 0} chờ`
    : ok ? `Lịch đăng · ${ST.counts.scheduled || 0} chờ` : 'Lịch đăng dừng';
  const f = $('tb-safe'); f.className = 'pill ' + (ST.settings.safe_mode === '1' ? 'ok' : 'warn');
  f.lastElementChild.textContent = ST.settings.safe_mode === '1' ? 'Đăng an toàn' : 'An toàn: TẮT';
}
async function proPause() {
  const pz = ST.settings.sched_paused === '1';
  if (!pz && !confirm('Tạm dừng TOÀN BỘ lịch đăng?\n\nKhông bài nào được đăng cho tới khi bấm lại để tiếp tục. Lịch đã hẹn giữ nguyên.')) return;
  await post('/api/sched/pause', {paused: !pz});
  toast(pz ? '▶ Đã tiếp tục lịch đăng – bài quá giờ được giãn đều lại' : '⏸ Đã tạm dừng toàn bộ lịch đăng');
  load();
}
async function proRtPill() {
  try {const r = await get('/api/rt?hours=1'); const p = $('tb-rt');
    p.className = 'pill ' + (r.auto ? (r.last && Date.now() / 1000 - r.last < r.every_min * 60 * 3 ? 'ok' : 'warn') : '');
    p.lastElementChild.textContent = r.auto ? `Realtime · ${n0(r.k60.views)} xem/60p` : 'Realtime tắt';
    $('rtdot').style.display = r.auto ? '' : 'none';
  } catch (e) {}
}
function proInit() {
  document.querySelectorAll('nav a[data-t]').forEach(a => a.addEventListener('click', () => {proCrumb(a); const f = PRO_LOAD[a.dataset.t]; f && f()}));
  const on = document.querySelector('nav a.on'); on && proCrumb(on);
  pfBuild(); seg('rt-hours', v => {PRO.rt.hours = +v; rtLoad()}); seg('rt-metric', v => {PRO.rt.metric = v; rtChart()});
  seg('sf-preset', v => sfPreset(v)); chips('ai-kind', 0, aiEst); chips('ai-style', 0); $('ai-per').onchange = aiEst; $('ai-count').oninput = aiEst;
  $('dt-tabs').onclick = e => {const b = e.target.closest('button'); if (!b) return; $('dt-tabs').querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    PRO.dt.tab = b.dataset.v; PRO.dt.sel.clear(); dtRender()};
  $('guide-toc') && $('guide-toc').addEventListener('click', e => {const a = e.target.closest('a[data-g]'); if (!a) return; e.preventDefault();
    const t = document.getElementById(a.dataset.g); t && t.scrollIntoView({behavior: 'smooth', block: 'start'})});
  proPills(); proRtPill(); upPoll(true);
  setInterval(proPills, 15000); setInterval(proRtPill, 60000); setInterval(() => upPoll(false), 30 * 60000);
  setInterval(() => {if (isOn('s-rt')) rtLoad(true)}, 20000);
}
function proAfterLoad() {
  proPills(); if ($('pk-aiimg')) {const el = $('pk-aiimg'); el.querySelectorAll('input[type=checkbox]').forEach(c => c.addEventListener('change', aiEst)); el.querySelector('select') && el.querySelector('select').addEventListener('change', () => setTimeout(aiEst))}
  aiEst();
}

/* ================= HỒ SƠ PAGE HÀNG LOẠT ================= */
const PF_LIM = {about: 101, description: 255};
function pfImgBody(k) {
  const cover = k === 'cover';
  return `<div class="seg" data-src="${k}"><button data-v="files" class="on">📁 Ảnh của tôi</button><button data-v="batch">🗂 Lô ảnh AI</button><button data-v="ai">✨ AI tạo riêng từng Page</button></div>
  <div class="src" data-s="files" style="margin-top:10px">
   <div class="dz" onclick="this.querySelector('input').click()"><input type="file" accept="image/*" multiple hidden onchange="pfUp('${k}',this)">
    <b>Bấm để chọn ảnh</b><span class="mut small">JPG / PNG / WEBP · chọn nhiều ảnh để mỗi Page một ảnh khác nhau · ${cover ? 'nên ≥ 1640×624' : 'nên ≥ 720×720'}</span></div>
   <div class="thumbs" id="pf-th-${k}"></div><div class="small mut" id="pf-ii-${k}"></div>
   <label>Chia ảnh cho các Page</label><select data-k2="assign"><option value="rotate">Lần lượt (Page 1 → ảnh 1, Page 2 → ảnh 2 …, hết ảnh thì quay vòng)</option><option value="random">Ngẫu nhiên</option></select></div>
  <div class="src" data-s="batch" style="margin-top:10px;display:none"><label>Chọn lô ảnh AI đã tạo (mục AI tạo ảnh hàng loạt)</label><select data-k2="batch_id" class="pf-batch" data-kind="${k}"></select>
   <div class="small mut" style="margin-top:6px">Page nào có ảnh tạo riêng trong lô sẽ dùng đúng ảnh đó; Page khác dùng lần lượt các ảnh đã chọn trong lô.</div></div>
  <div class="src" data-s="ai" style="margin-top:10px;display:none"><label>Mô tả ảnh cho AI (dùng được {page} {category} {keyword})</label>
   <textarea data-k2="prompt" style="min-height:64px" placeholder="${cover ? 'VD: ảnh bìa cho fanpage {page}, chủ đề {keyword}, không gian rộng, ánh sáng đẹp' : 'VD: logo tối giản cho fanpage {page} về {keyword}, nền trơn'}"></textarea>
   <label>Từ khoá ({keyword})</label><input data-k2="keyword" placeholder="VD: mỹ phẩm thiên nhiên">
   <div class="small mut" style="margin-top:6px">Mỗi Page được AI tạo 1 ảnh riêng ngay lúc chạy (cần Gemini API key). Muốn duyệt ảnh trước khi đổi → dùng mục <a style="cursor:pointer" onclick="goTab('aiimg')">AI tạo ảnh hàng loạt</a> rồi chọn "Lô ảnh AI".</div></div>
  <label>Giữ phần ảnh theo chiều dọc: <b data-fy>giữa</b></label><input type="range" min="0" max="100" value="50" data-k2="focus_y" oninput="this.previousElementSibling.querySelector('b').textContent=this.value<34?'phía trên':this.value>66?'phía dưới':'giữa'">
  <div class="small mut">Ảnh được cắt tự động đúng tỉ lệ ${cover ? '1640×624 (bìa)' : '1:1, 720×720 (đại diện hiển thị dạng tròn – để chủ thể ở giữa)'}.</div>`;
}
function pfTxtBody(k) {
  const lim = PF_LIM[k];
  return `<div class="seg" data-src="${k}"><button data-v="text" class="on">✍️ Tự viết (có biến & spin)</button><button data-v="ai">✨ AI viết riêng từng Page</button></div>
  <div class="src" data-s="text" style="margin-top:10px"><textarea data-k2="text" style="min-height:${k === 'about' ? 64 : 96}px" maxlength="${lim * 3}" oninput="pfCnt('${k}')"
   placeholder="${k === 'about' ? 'VD: {page} – {Chuyên|Chuyên trang} {keyword} chính hãng, giao nhanh toàn quốc' : 'VD: {page} chia sẻ kiến thức {keyword} mỗi ngày. Liên hệ inbox để được tư vấn miễn phí.'}"></textarea>
   <div class="row small mut" style="margin-top:4px"><span>Biến: <code>{page}</code> tên Page · <code>{category}</code> lĩnh vực · <code>{keyword}</code> · <code>{followers}</code> · spin <code>{a|b|c}</code></span><span class="fit" id="pf-cnt-${k}">0/${lim}</span></div></div>
  <div class="src" data-s="ai" style="margin-top:10px;display:none"><div class="small mut">AI viết nội dung khác nhau cho từng Page dựa trên tên + lĩnh vực + từ khoá (≤ ${lim} ký tự).</div>
   <label>Giọng văn (tuỳ chọn)</label><input data-k2="tone" placeholder="VD: thân thiện, chuyên nghiệp, trẻ trung"></div>
  <label>Từ khoá ({keyword})</label><input data-k2="keyword" placeholder="VD: thời trang công sở">`;
}
function pfBuild() {
  ['avatar', 'cover'].forEach(k => $('pf-' + k).querySelector('.bd').innerHTML = pfImgBody(k));
  ['about', 'description'].forEach(k => $('pf-' + k).querySelector('.bd').innerHTML = pfTxtBody(k));
  document.querySelectorAll('#s-bulk .field-card').forEach(c => {
    const sw = c.querySelector('.hd input');
    sw.onchange = () => c.classList.toggle('on', sw.checked);
    c.querySelector('.hd').addEventListener('click', e => {if (!e.target.closest('label.switch')) {sw.checked = !sw.checked; sw.onchange()}});
    const sg = c.querySelector('.seg[data-src]');
    seg_el(sg, v => c.querySelectorAll('.src').forEach(s => s.style.display = s.dataset.s === v ? '' : 'none'));
  });
}
function seg_el(el, cb) {el.onclick = e => {const b = e.target.closest('button'); if (!b) return; el.querySelectorAll('button').forEach(x => x.classList.remove('on')); b.classList.add('on'); cb(b.dataset.v)}}
function pfCnt(k) {const t = $('pf-' + k).querySelector('[data-k2=text]').value, lim = PF_LIM[k], el = $('pf-cnt-' + k);
  const n = t.replace(/\{[^{}]*\|[^{}]*\}/g, m => m.slice(1, -1).split('|')[0]).length;
  el.textContent = n + '/' + lim + (/\{(page|category|keyword|followers)\}/.test(t) ? ' (trước khi thay biến)' : ''); el.style.color = n > lim ? 'var(--warn)' : ''}
async function pfUp(k, input) {
  const fs = await up(input); PRO.pf.files[k].push(...fs); pfThumbs(k);
  try {const r = await post('/api/image/info', {files: fs.map(f => f.path)});
    const sp = k === 'cover' ? [1640, 624] : [720, 720];
    const bad = r.items.filter(i => i.error || i.w < sp[0] * 0.5 || i.h < sp[1] * 0.5);
    $('pf-ii-' + k).innerHTML = bad.length ? `<span style="color:var(--warn)">⚠ ${bad.length} ảnh nhỏ/lỗi – có thể bị mờ: ${bad.map(b => esc(b.error || (b.w + '×' + b.h))).join(', ')}</span>` : `✓ ${PRO.pf.files[k].length} ảnh hợp lệ`;
  } catch (e) {}
}
function pfThumbs(k) {const fs = PRO.pf.files[k];
  $('pf-th-' + k).innerHTML = fs.map((f, i) => `<div title="${esc(f.name)}"><img src="${fimg(f.path)}"><b onclick="PRO.pf.files['${k}'].splice(${i},1);pfThumbs('${k}')">✕</b></div>`).join('')}
async function pfBatches() {
  try {const r = await get('/api/aiimg/batches');
    document.querySelectorAll('.pf-batch').forEach(sel => {const k = sel.dataset.kind, cur = sel.value;
      const ls = r.items.filter(b => b.ok > 0 && (k === 'cover' ? b.kind === 'cover' : b.kind !== 'cover'));
      sel.innerHTML = ls.length ? ls.map(b => `<option value="${b.id}">#${b.id} · ${esc(b.keyword)} · ${esc(b.kind_vn)} · ${b.ok} ảnh</option>`).join('') : '<option value="">(chưa có lô ảnh phù hợp)</option>';
      if (cur) sel.value = cur})} catch (e) {}
}
function pfSpec() {
  const fields = {};
  ['avatar', 'cover', 'about', 'description'].forEach(k => {
    const c = $('pf-' + k); if (!c.classList.contains('on')) return;
    const src = c.querySelector('.seg[data-src] button.on').dataset.v, sp = {on: true};
    c.querySelectorAll('[data-k2]').forEach(i => {const box = i.closest('.src'); if (box && box.dataset.s !== src) return; sp[i.dataset.k2] = i.value});
    if (k === 'avatar' || k === 'cover') {sp.source = src; sp.files = PRO.pf.files[k].map(f => f.path); sp.focus_y = (+sp.focus_y || 50) / 100}
    else sp.mode = src;
    fields[k] = sp;
  });
  return {page_ids: picked('pk-bulk'), fields, force: $('pf-force').checked, delay_min: +$('pf-dmin').value || 8, delay_max: +$('pf-dmax').value || 20};
}
async function pfPlan(b, ai) {
  const d = pfSpec(); if (!d.page_ids.length) return toast('Chọn Page trước', 1);
  if (!Object.keys(d.fields).length) return toast('Bật ít nhất 1 mục: ảnh đại diện / ảnh bìa / tiểu sử / mô tả', 1);
  if (ai && d.page_ids.length > 12 && !confirm(`AI sẽ viết thử cho ${d.page_ids.length} Page (tốn lượt AI). Tiếp tục?`)) return;
  await busy(b, async () => {const r = await post('/api/profile/plan', {...d, ai_preview: ai}); pfRender(r)});
}
function pfRender(r) {
  $('pf-warn').innerHTML = r.warnings.map(w => `<li>${esc(w)}</li>`).join('');
  const pv = (it, fb) => it ? (it.ai ? '' : it.value ? `background-image:url('${fimg(it.value)}')` : '') : fb;
  $('pf-preview').innerHTML = r.rows.slice(0, 60).map(x => {const I = x.items, sk = Object.values(I).filter(i => i.skip).map(i => i.skip);
    return `<div class="pv"><div class="cov" style="${pv(I.cover, '')}">${I.cover && I.cover.ai ? '<span class="ph">✨ AI tạo lúc chạy</span>' : ''}
      <div class="av2" style="${pv(I.avatar, x.picture ? `background-image:url('${esc(x.picture)}')` : '')}"></div></div>
     <div class="bd"><div class="nm">${esc(x.name)}</div>
      ${I.about ? `<div class="ab">${I.about.ai ? '<i class="mut">✨ AI viết lúc chạy</i>' : esc(I.about.value)}</div>` : ''}
      ${I.description ? `<div class="ds">${I.description.ai ? '<i>✨ AI viết lúc chạy</i>' : esc(I.description.value)}</div>` : ''}
      ${sk.map(s => `<div class="sk">⏭ ${esc(s)}</div>`).join('')}</div></div>`}).join('') + (r.rows.length > 60 ? `<p class="mut small">… và ${r.rows.length - 60} Page khác</p>` : '');
}
async function pfStart(b) {
  const d = pfSpec(); if (!d.page_ids.length) return toast('Chọn Page trước', 1);
  if (!Object.keys(d.fields).length) return toast('Bật ít nhất 1 mục để cập nhật', 1);
  const names = Object.keys(d.fields).map(k => ({avatar: 'ảnh đại diện', cover: 'ảnh bìa', about: 'tiểu sử', description: 'mô tả'}[k])).join(', ');
  if (!confirm(`Cập nhật ${names} cho ${d.page_ids.length} Page?\nTool chạy lần lượt từng Page, nghỉ ${d.delay_min}–${d.delay_max} giây giữa các Page.`)) return;
  await busy(b, async () => {await post('/api/profile/start', d); toast('Đã bắt đầu – theo dõi ở khung Tiến trình'); pfJobs()});
}
const PF_ST = {running: ['active', 'Đang chạy'], done: ['done', 'Xong'], stopped: ['paused', 'Đã dừng']};
async function pfJobs() {
  const r = await get('/api/profile/jobs'); clearTimeout(PRO.pf.jobTimer);
  $('pf-jobs').innerHTML = r.items.length ? r.items.map(j => {const s = PF_ST[j.status] || ['', j.status], dn = j.ok + j.fail + j.skip, pct = j.total ? Math.round(dn * 100 / j.total) : 0;
    return `<div class="job"><div class="row"><b class="fit">#${j.id} · ${esc(j.kinds.join(', '))}</b><span class="tag ${s[0]} fit">${s[1]}</span><span class="small mut fit">${dmhm(j.created)}</span><span></span>
      <button class="btn sec sm fit" onclick="pfItems(${j.id})">Chi tiết</button>
      ${j.status === 'running' ? `<button class="btn sec sm fit" onclick="pfAct('stop',${j.id})">⏸ Dừng</button>` : ''}
      ${j.status === 'stopped' && j.pending ? `<button class="btn sm fit" onclick="pfAct('resume',${j.id})">▶ Tiếp tục</button>` : ''}
      ${j.status !== 'running' && j.fail ? `<button class="btn sec sm fit" onclick="pfAct('retry',${j.id})">↻ Làm lại mục lỗi</button>` : ''}</div>
     <div class="prog" style="margin-top:8px"><div class="bar"><b style="width:${pct}%"></b></div><span class="small">✅ ${j.ok} · ❌ ${j.fail} · ⏭ ${j.skip} / ${j.total}</span></div>
     ${j.msg ? `<div class="small mut" style="margin-top:4px">${esc(j.msg)}</div>` : ''}</div>`}).join('') : '<p class="mut small">Chưa có lượt cập nhật nào.</p>';
  if (r.running && isOn('s-bulk')) PRO.pf.jobTimer = setTimeout(pfJobs, 3000);
}
async function pfAct(a, id) {await post('/api/profile/action', {action: a, job: id}); toast(a === 'stop' ? 'Đang dừng sau Page hiện tại…' : 'Đã tiếp tục'); setTimeout(pfJobs, 600)}
const IST = {ok: '✅', fail: '❌', skip: '⏭', pending: '⏳', running: '🔄', stopped: '⏸'};
async function pfItems(id) {
  const r = await get('/api/profile/items?job=' + id);
  $('pf-modal-c').innerHTML = `<h2 style="margin-top:0">Chi tiết lượt #${id}</h2><div class="scroll" style="max-height:62vh"><table><thead><tr><th>Page</th><th>Mục</th><th>Giá trị</th><th>Kết quả</th></tr></thead><tbody>
   ${r.items.map(i => `<tr><td>${esc(i.page_name)}</td><td>${esc(i.field_vn)}</td><td>${i.is_file && i.value ? `<img src="${fimg(i.value)}" style="height:38px;border-radius:6px">` : `<span class="small">${esc(i.value)}</span>`}</td>
    <td>${IST[i.state] || ''} ${i.state === 'ok' ? (i.verified ? 'Đã xác minh trên Facebook' : 'Facebook đã nhận') : esc(i.error || '')}</td></tr>`).join('')}</tbody></table></div>
   <div class="row" style="margin-top:12px"><span></span><button class="btn sec fit" onclick="$('pf-modal').style.display='none'">Đóng</button></div>`;
  $('pf-modal').style.display = 'flex';
}

/* ================= AI TẠO ẢNH HÀNG LOẠT ================= */
const AI_AR = {avatar: 1, cover: 1640 / 624, post: 1, post45: 0.8};
function aiEst() {
  if (!$('ai-est')) return; const n = picked('pk-aiimg').length, per = +$('ai-per').value || 1, cnt = +$('ai-count').value || 0;
  $('ai-est').textContent = n ? `${n} Page × ${per} = ${n * per} ảnh` : `Không chọn Page → tạo ${cnt * per} ảnh theo từ khoá`;
}
async function aiCreate(b) {
  const d = {keyword: $('ai-kw').value.trim(), kind: chipVal('ai-kind')[0], style: chipVal('ai-style')[0] || '', extra: $('ai-extra').value.trim(),
    per_page: +$('ai-per').value, page_ids: picked('pk-aiimg'), count: +$('ai-count').value || 4, use_page: $('ai-usepage').checked};
  if (!d.keyword) return toast('Nhập từ khoá', 1);
  await busy(b, async () => {const r = await post('/api/aiimg/create', d); toast('Đang tạo ảnh – ảnh hiện dần bên dưới'); await aiLoad(); aiView(r.id)});
}
const AB_ST = {running: ['active', 'Đang tạo'], done: ['done', 'Xong'], stopped: ['paused', 'Đã dừng']};
async function aiLoad() {
  const r = await get('/api/aiimg/batches');
  $('ai-batches').innerHTML = r.items.length ? `<table><thead><tr><th>Lô</th><th>Từ khoá</th><th>Loại</th><th>Tiến độ</th><th>Trạng thái</th><th></th></tr></thead><tbody>${r.items.map(b => {const s = AB_ST[b.status] || ['', b.status];
    return `<tr${b.id === PRO.ai.cur ? ' style="background:var(--accbg)"' : ''}><td>#${b.id}<div class="small mut">${dmhm(b.created)}</div></td><td>${esc(b.keyword)}${b.style ? ` <span class="tag">${esc(b.style)}</span>` : ''}</td><td>${esc(b.kind_vn)}</td>
     <td>✅ ${b.ok} · ❌ ${b.fail} / ${b.total}</td><td><span class="tag ${s[0]}">${s[1]}</span>${b.msg ? `<div class="small mut">${esc(b.msg)}</div>` : ''}</td>
     <td style="white-space:nowrap"><button class="btn sm fit" onclick="aiView(${b.id})">Xem ảnh</button>
      ${b.status === 'running' ? `<button class="btn sec sm fit" onclick="aiAct('stop',${b.id})">⏸</button>` : (b.ok + b.fail < b.total || b.fail) ? `<button class="btn sec sm fit" onclick="aiAct('resume',${b.id})" title="Tạo tiếp ảnh chưa xong / bị lỗi">▶</button>` : ''}
      <button class="btn sec sm fit" onclick="aiDel(${b.id})" title="Xoá lô và toàn bộ ảnh">🗑</button></td></tr>`}).join('')}</tbody></table>` : '<p class="mut small">Chưa có lô ảnh nào.</p>';
  return r;
}
async function aiAct(a, id, extra) {await post('/api/aiimg/action', {action: a, id, ...(extra || {})}); if (a !== 'pick') {setTimeout(aiLoad, 400); if (PRO.ai.cur) setTimeout(() => aiView(PRO.ai.cur), 700)}}
async function aiDel(id) {if (!confirm(`Xoá lô ảnh #${id} và toàn bộ file ảnh của lô?`)) return; await post('/api/aiimg/action', {action: 'delete', id}); if (PRO.ai.cur === id) {PRO.ai.cur = 0; $('ai-galc').style.display = 'none'} aiLoad()}
async function aiView(id) {
  clearTimeout(PRO.ai.timer); PRO.ai.cur = id;
  const [bs, r] = await Promise.all([get('/api/aiimg/batches'), get('/api/aiimg/items?id=' + id)]);
  const b = bs.items.find(x => x.id === id); if (!b) {$('ai-galc').style.display = 'none'; return}
  PRO.ai.items = r.items; PRO.ai.kind = b.kind; $('ai-galc').style.display = '';
  $('ai-galt').textContent = `Lô #${id} · ${b.keyword} · ${b.kind_vn}`;
  $('ai-apply').style.display = b.kind === 'avatar' || b.kind === 'cover' ? '' : 'none';
  const g = $('ai-gal'); g.style.setProperty('--ar', AI_AR[b.kind] || 1);
  g.style.gridTemplateColumns = b.kind === 'cover' ? 'repeat(auto-fill,minmax(300px,1fr))' : '';
  g.innerHTML = r.items.map(i => `<div class="im${i.picked ? '' : ' off'}">
    ${i.state === 'ok' ? `<img src="${fimg(i.path)}&v=${i.id}_${Date.now() % 1e6 >> 10}" loading="lazy" onclick="aiZoom(${i.id})" style="cursor:zoom-in">` : `<div class="ph">${i.state === 'fail' ? '❌ ' + esc(i.error || 'Lỗi') : i.state === 'stopped' ? '⏸ Đã dừng' : '⏳ Đang tạo…'}</div>`}
    ${i.state === 'ok' ? `<input type="checkbox" class="ck" ${i.picked ? 'checked' : ''} onchange="aiPick(${i.id},this)" title="Dùng ảnh này">` : ''}
    <div class="ft"><span title="${esc(i.prompt)}">${esc(i.page_name || 'Ảnh ' + i.id)}</span><button class="btn sec sm fit" onclick="aiAct('regen',${id},{item:${i.id}})" title="Tạo lại ảnh này">↻</button></div></div>`).join('');
  if (b.status === 'running' && isOn('s-aiimg')) PRO.ai.timer = setTimeout(() => {aiView(id); aiLoad()}, 4000);
}
function aiPick(item, cb) {cb.closest('.im').classList.toggle('off', !cb.checked); aiAct('pick', PRO.ai.cur, {item, on: cb.checked})}
function aiZoom(item) {const i = PRO.ai.items.find(x => x.id === item); if (!i) return;
  $('pf-modal-c').innerHTML = `<img src="${fimg(i.path)}" style="max-width:100%;max-height:70vh;display:block;margin:0 auto;border-radius:10px"><p class="small mut" style="margin:10px 0 0">${esc(i.page_name || '')} – ${esc(i.prompt)}</p>`;
  $('pf-modal').style.display = 'flex'}
function aiOpen() {PRO.ai.cur && post('/api/aiimg/action', {action: 'open', id: PRO.ai.cur})}
async function aiApply() {
  const k = PRO.ai.kind === 'cover' ? 'cover' : 'avatar', ok = PRO.ai.items.filter(i => i.state === 'ok' && i.picked);
  if (!ok.length) return toast('Lô này chưa có ảnh nào được chọn', 1);
  goTab('bulk'); await pfBatches();
  const c = $('pf-' + k), sw = c.querySelector('.hd input'); sw.checked = true; sw.onchange();
  c.querySelector(`.seg[data-src] button[data-v=batch]`).click(); c.querySelector('.pf-batch').value = PRO.ai.cur;
  const ids = new Set(ok.map(i => i.page_id).filter(Boolean));
  if (ids.size) {$('pk-bulk').querySelectorAll('input[type=checkbox]').forEach(x => x.checked = ids.has(x.value)); cntPk('pk-bulk')}
  toast(`Đã chọn lô #${PRO.ai.cur} cho ${k === 'cover' ? 'ảnh bìa' : 'ảnh đại diện'}${ids.size ? ` và ${ids.size} Page tương ứng` : ' – hãy chọn Page'}. Bấm Xem trước rồi Bắt đầu.`);
}

/* ================= REALTIME 5 PHÚT ================= */
function rtScopes() {const el = $('rt-scope'), cur = el.value || 'all', gs = [...new Set(ST.pages.map(p => p.grp).filter(Boolean))].sort();
  el.innerHTML = `<option value="all">🌐 Tất cả Page (${ST.pages.filter(p => p.enabled).length})</option>` + (gs.length ? `<optgroup label="Nhóm Page">${gs.map(g => `<option value="group:${esc(g)}">📁 ${esc(g)}</option>`).join('')}</optgroup>` : '')
    + `<optgroup label="Từng Page">${ST.pages.filter(p => p.enabled).map(p => `<option value="page:${p.id}">${esc(p.name)}</option>`).join('')}</optgroup>`;
  el.value = cur; if (!el.value) el.value = 'all'}
const trend = v => v == null ? '' : `<span style="color:${v >= 0 ? 'var(--ok)' : 'var(--bad)'}">${v >= 0 ? '▲' : '▼'} ${Math.abs(v)}%</span> so với 60 phút trước`;
async function rtLoad(quiet) {
  const r = await get(`/api/rt?scope=${encodeURIComponent($('rt-scope').value || 'all')}&hours=${PRO.rt.hours}`); PRO.rt.data = r;
  if (!quiet || document.activeElement !== $('rt-every')) {$('rt-auto').checked = r.auto; $('rt-every').value = String(r.every_min)}
  const p = r.progress, now = Date.now() / 1000;
  $('rt-status').innerHTML = (p.running ? `<span class="live"></span> Đang đo ${p.done}/${p.total} Page… · ` : '') +
    (r.last ? `Lần đo gần nhất: <b>${hm(r.last)}</b> (${ago(r.last)})` : 'Chưa đo lần nào – bấm <b>Đo ngay</b> để lấy mốc.') +
    (r.next ? ` · Lần tới: <b>${hm(r.next)}</b>${r.next > now ? ` (còn ${Math.max(1, Math.round((r.next - now) / 60))} phút)` : ''}` : r.auto ? '' : ' · <span style="color:var(--warn)">Tự đo đang tắt</span>') +
    ` · Theo dõi ${r.tracked}/${r.n_pages} Page` + (r.n_errors ? ` · <span style="color:var(--bad)">${r.n_errors} Page lỗi</span>` : '');
  const k = (l, n, d) => `<div class="stat"><span class="l">${l}</span><span class="n">${n}</span><span class="d">${d || '&nbsp;'}</span></div>`;
  $('rt-kpi').innerHTML = k('👁 Lượt xem · 5 phút', n0(r.k5.views), 'khung 5 phút gần nhất') + k('👁 Lượt xem · 60 phút', n0(r.k60.views), trend(r.trend_views)) +
    k('💬 Tương tác · 60 phút', n0(r.k60.eng), trend(r.trend_eng)) + k('➕ Follow hôm nay', (r.today.fdelta > 0 ? '+' : '') + n0(r.today.fdelta), `Tổng ${n0(r.followers)} người theo dõi`) +
    k('📝 Bài mới hôm nay', n0(r.today.new_posts), `${n0(r.today.views)} lượt xem hôm nay`);
  $('rt-top').innerHTML = r.top.length ? r.top.map(t => `<tr><td><div class="row" style="gap:8px"><img src="${esc(t.picture || '')}" style="width:24px;height:24px;border-radius:50%;flex:none" onerror="this.style.visibility='hidden'"><span>${esc(t.name)}</span></div></td><td>${n0(t.views)}</td><td>${n0(t.eng)}</td><td>${t.fdelta > 0 ? '+' : ''}${n0(t.fdelta)}</td></tr>`).join('')
    : '<tr><td colspan="4" class="mut small">Chưa có số liệu trong 60 phút qua.</td></tr>';
  $('rt-errs').innerHTML = r.errors.map(e => `<div class="small" style="color:var(--bad)">⚠ ${esc(e.name)}: ${esc(e.error)}</div>`).join('');
  rtChart();
  clearTimeout(PRO.rt.timer); if (p.running && isOn('s-rt')) PRO.rt.timer = setTimeout(() => rtLoad(true), 3000);
}
function rtChart() {
  const r = PRO.rt.data, el = $('rt-chart'); if (!r) return; const m = PRO.rt.metric, S = r.series;
  const W = Math.max(600, el.clientWidth || 900), H = 280, L = 48, B = 26, T = 10, iw = W - L - 10, ih = H - B - T;
  const vals = S.map(s => s[m] || 0), mx = Math.max(1, ...vals), mn = Math.min(0, ...vals), rg = mx - mn || 1;
  const y = v => T + ih - (v - mn) / rg * ih, bw = iw / S.length;
  const ticks = [0, .25, .5, .75, 1].map(f => mn + rg * f);
  const lab = Math.max(1, Math.ceil(S.length / 8));
  let g = ticks.map(t => `<line x1="${L}" x2="${W - 10}" y1="${y(t)}" y2="${y(t)}" stroke="rgba(255,255,255,.06)"/><text x="${L - 6}" y="${y(t) + 4}" fill="#7d8494" font-size="11" text-anchor="end">${Math.round(t).toLocaleString('vi-VN')}</text>`).join('');
  g += S.map((s, i) => {const v = s[m] || 0, h = Math.abs(y(v) - y(0)); return `<rect data-i="${i}" x="${L + i * bw + bw * .12}" y="${v >= 0 ? y(v) : y(0)}" width="${Math.max(1, bw * .76)}" height="${Math.max(v ? 1 : 0, h)}" rx="${Math.min(3, bw / 4)}" fill="${v < 0 ? '#F0524D' : '#FF7A1A'}" opacity=".9"/>`}).join('');
  g += S.map((s, i) => i % lab ? '' : `<text x="${L + i * bw + bw / 2}" y="${H - 8}" fill="#7d8494" font-size="11" text-anchor="middle">${r.step >= 3600 ? dmhm(s.t).slice(0, 11) : hm(s.t)}</text>`).join('');
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${g}<rect x="${L}" y="${T}" width="${iw}" height="${ih}" fill="transparent" id="rt-hit"/></svg><div class="tip"></div>`;
  const tip = el.querySelector('.tip'), svg = el.querySelector('svg');
  svg.onmousemove = e => {const bx = svg.getBoundingClientRect(), x = (e.clientX - bx.left) * W / bx.width, i = Math.floor((x - L) / bw); const s = S[i];
    if (!s) {tip.style.display = 'none'; return}
    tip.innerHTML = `<div class="small mut">${dmhm(s.t)} – ${hm(s.t + r.step)}</div><b>${n0(s[m])}</b> ${{views: 'lượt xem', eng: 'tương tác', fdelta: 'follow', new_posts: 'bài mới'}[m]}<div class="small mut">👍 ${n0(s.reactions)} · 💬 ${n0(s.comments)} · ↗ ${n0(s.shares)}</div>`;
    tip.style.display = 'block'; const px = (e.clientX - bx.left); tip.style.left = Math.min(px + 14, bx.width - tip.offsetWidth - 4) + 'px'; tip.style.top = '8px'};
  svg.onmouseleave = () => tip.style.display = 'none';
}
async function rtSet() {await post('/api/rt/settings', {auto: $('rt-auto').checked, every_min: +$('rt-every').value}); toast('Đã lưu'); rtLoad(); proRtPill()}
async function rtRefresh(b) {await busy(b, async () => {const r = await post('/api/rt/refresh', {scope: $('rt-scope').value}); toast(r.running ? 'Đang đo dở – chờ chút' : `Đang đo ${r.n} Page…`); setTimeout(() => rtLoad(true), 1500)})}

/* ================= ĐĂNG AN TOÀN ================= */
const SF_KEYS = ['safe_quiet', 'safe_page_gap_min', 'safe_account_gap_sec', 'safe_max_day', 'safe_max_video_day', 'safe_link_day', 'safe_warmup_days', 'safe_spam_hours', 'safe_jitter_pct', 'safe_profile_gap_h'];
const SF_PRESET = {can_than: {safe_page_gap_min: '60', safe_max_day: '5'}, can_bang: {safe_page_gap_min: '30', safe_max_day: '8'}, nhanh: {safe_page_gap_min: '15', safe_max_day: '15'}};
async function sfLoad() {
  const r = await get('/api/safety'), v = r.values; SF_KEYS.forEach(k => $('sf-' + k).value = v[k] ?? '');
  const on = v.safe_mode === '1'; $('sf-on').checked = on; $('sf-banner').classList.toggle('off', !on);
  $('sf-title').textContent = on ? 'Đăng an toàn đang BẬT' : 'Đăng an toàn đang TẮT';
  $('sf-desc').textContent = on ? 'Mọi bài đều qua bộ lọc trước khi đăng. Khuyên luôn bật khi chạy nhiều Page.' : 'Bài đăng đúng giờ hẹn, không kiểm tra tần suất – rủi ro bị Facebook hạn chế cao hơn.';
  const pr = Object.keys(SF_PRESET).find(p => Object.entries(SF_PRESET[p]).every(([k, x]) => v[k] === x)) || '';
  segSet('sf-preset', pr);
  const by = r.by_rule_24h, ks = Object.keys(by);
  $('sf-rules').innerHTML = ks.length ? ks.map(k => `<span class="chip">${esc(k)} · ${by[k]}</span>`).join('') : '<span class="small mut">24 giờ qua chưa phải dời bài nào.</span>';
  $('sf-log').innerHTML = r.items.length ? r.items.map(i => `<tr><td class="small">${dmhm(i.at)}</td><td>${esc(i.page_name || i.page_id)}</td><td class="small">${esc(i.msg)}</td><td class="small">${dmhm(i.defer_to)}</td></tr>`).join('')
    : '<tr><td colspan="4" class="mut small">Chưa có bài nào bị dời.</td></tr>';
  if (ST.settings) {ST.settings.safe_mode = v.safe_mode; proPills()}
}
async function sfSave(b) {const d = {}; SF_KEYS.forEach(k => d[k] = $('sf-' + k).value.trim());
  await busy(b, async () => {await post('/api/safety/settings', d); toast('Đã lưu quy tắc đăng an toàn'); sfLoad()})}
async function sfToggle() {const on = $('sf-on').checked;
  if (!on && !confirm('Tắt Đăng an toàn? Bài sẽ đăng đúng giờ hẹn mà không kiểm tra tần suất – dễ bị Facebook đánh dấu spam hơn.')) {$('sf-on').checked = true; return}
  await post('/api/safety/settings', {safe_mode: on ? '1' : '0'}); toast(on ? 'Đã bật Đăng an toàn' : 'Đã tắt Đăng an toàn', !on); sfLoad()}
async function sfPreset(p) {await post('/api/safety/settings', {preset: p}); toast('Đã áp dụng mức ' + {can_than: 'Cẩn thận', can_bang: 'Cân bằng', nhanh: 'Nhanh'}[p]); sfLoad()}

/* ================= QUẢN LÝ & XOÁ DỮ LIỆU ================= */
const DT_ST = s => s === 'dead' || s === 'error' || s === 'fail' ? `<span class="tag failed">${esc(s)}</span>` : s ? `<span class="tag">${esc(s)}</span>` : '';
async function dtLoad() {
  const r = await get('/api/data/overview'); PRO.dt.data = r; PRO.dt.sel.clear();
  const k = (l, n, d) => `<div class="stat"><span class="l">${l}</span><span class="n">${n}</span><span class="d">${d || '&nbsp;'}</span></div>`;
  $('dt-kpi').innerHTML = k('🧩 Ứng dụng (App)', r.apps.length) + k('🔑 Token', r.tokens.length) + k('📄 Page', r.pages.length, `${n0(r.pages.reduce((a, p) => a + p.n_posts, 0))} bài trong lịch sử`) +
    k('💾 Dung lượng dữ liệu', r.db_mb + ' MB', `<a style="cursor:pointer" onclick="post('/api/open',{path:${esc(JSON.stringify(r.data_dir))}})">Mở thư mục</a>`) + k('🗄 Bản sao lưu', r.n_backups, 'trong data\\backups');
  dtRender();
}
function dtRows() {
  const r = PRO.dt.data; if (!r) return []; const q = ($('dt-q').value || '').toLowerCase().trim();
  const L = PRO.dt.tab === 'apps' ? r.apps : PRO.dt.tab === 'tokens' ? r.tokens : r.pages;
  return q ? L.filter(x => JSON.stringify([x.id, x.name, x.uid, x.app_name, x.grp]).toLowerCase().includes(q)) : L;
}
function dtRender() {
  const t = PRO.dt.tab, rows = dtRows(), S = PRO.dt.sel;
  const all = `<input type="checkbox" onchange="dtAll(this.checked)" ${rows.length && rows.every(x => S.has(x.id)) ? 'checked' : ''}>`;
  const cb = x => `<td style="width:30px"><input type="checkbox" ${S.has(x.id) ? 'checked' : ''} onchange="dtTick('${esc(x.id)}',this.checked)"></td>`;
  if (t === 'apps') {
    $('dt-head').innerHTML = `<tr><th>${all}</th><th>Ứng dụng</th><th>App ID</th><th>Trạng thái</th><th>Token</th><th>Page</th><th>Ghi chú</th></tr>`;
    $('dt-body').innerHTML = rows.map(x => `<tr>${cb(x)}<td><b>${esc(x.name || '(không tên)')}</b></td><td class="mono small">${esc(x.id)}</td><td>${DT_ST(x.status)}${x.reason ? `<div class="small mut">${esc(x.reason)}</div>` : ''}</td><td>${x.n_tokens}</td><td>${x.n_pages}</td><td class="small">${x.in_settings ? '⚙️ Đang khai báo trong Cài đặt' : ''}</td></tr>`).join('');
    $('dt-opts').innerHTML = `<label class="fit" style="color:var(--txt)"><input type="checkbox" id="dt-wt" checked> Xoá cả token thuộc App</label><label class="fit" style="color:var(--txt)"><input type="checkbox" id="dt-wp" checked> Xoá cả Page + toàn bộ bài/lịch sử của Page</label>`;
  } else if (t === 'tokens') {
    $('dt-head').innerHTML = `<tr><th>${all}</th><th>Tài khoản</th><th>Token</th><th>App</th><th>Page</th><th>Trạng thái</th><th>Thêm lúc</th></tr>`;
    $('dt-body').innerHTML = rows.map(x => `<tr>${cb(x)}<td><b>${esc(x.name || '')}</b><div class="small mut">${esc(x.uid || '')}</div></td><td class="mono small">${esc(x.token_mask || '')}</td><td class="small">${esc(x.app_name || x.app_id || '–')}</td><td>${x.n_pages}</td><td>${DT_ST(x.status)}</td><td class="small">${dmhm(x.created)}</td></tr>`).join('');
    $('dt-opts').innerHTML = `<label class="fit" style="color:var(--txt)"><input type="checkbox" id="dt-wp" checked> Xoá cả các Page lấy từ token + toàn bộ bài/lịch sử của các Page đó</label>`;
  } else {
    $('dt-head').innerHTML = `<tr><th>${all}</th><th>Page</th><th>ID</th><th>Nhóm</th><th>Follow</th><th>Bài trong tool</th><th>Trạng thái</th></tr>`;
    $('dt-body').innerHTML = rows.map(x => `<tr>${cb(x)}<td><div class="row" style="gap:8px"><img src="${esc(x.picture || '')}" style="width:26px;height:26px;border-radius:50%;flex:none" onerror="this.style.visibility='hidden'"><b>${esc(x.name)}</b></div></td><td class="mono small">${esc(x.id)}</td><td>${esc(x.grp || '')}</td><td>${n0(x.followers)}</td><td>${n0(x.n_posts)}</td><td>${x.enabled ? '' : '<span class="tag">tắt</span>'} ${DT_ST(x.dg_status && x.dg_status !== 'ok' ? x.dg_status : '')}</td></tr>`).join('');
    $('dt-opts').innerHTML = `<span class="small mut">Xoá Page = xoá Page khỏi tool cùng toàn bộ bài đã lên lịch, lịch sử đăng, Reels, số liệu đo lường, realtime, hồ sơ, ảnh AI gắn với Page.</span>`;
  }
  if (!rows.length) $('dt-body').innerHTML = `<tr><td colspan="7" class="mut small">Không có mục nào.</td></tr>`;
  $('dt-n').textContent = rows.length + ' mục'; dtSel();
}
function dtTick(id, on) {on ? PRO.dt.sel.add(id) : PRO.dt.sel.delete(id); dtSel()}
function dtAll(on) {dtRows().forEach(x => on ? PRO.dt.sel.add(x.id) : PRO.dt.sel.delete(x.id)); dtRender()}
function dtSel() {const n = PRO.dt.sel.size; $('dt-sel').innerHTML = n ? `Đã chọn <b>${n}</b> ${{apps: 'ứng dụng', tokens: 'token', pages: 'Page'}[PRO.dt.tab]}` : 'Chưa chọn mục nào'}
function dtAsk() {
  const S = PRO.dt.sel, t = PRO.dt.tab, r = PRO.dt.data; if (!S.size) return toast('Tick chọn mục cần xoá', 1);
  const L = (t === 'apps' ? r.apps : t === 'tokens' ? r.tokens : r.pages).filter(x => S.has(x.id));
  const wt = $('dt-wt') ? $('dt-wt').checked : false, wp = $('dt-wp') ? $('dt-wp').checked : true;
  let np = 0, nt = 0;
  if (t === 'pages') np = L.length;
  if (t === 'tokens') {nt = L.length; np = wp ? r.pages.filter(p => S.has(p.account_id)).length : 0}
  if (t === 'apps') {nt = wt ? r.tokens.filter(x => S.has(x.app_id || '')).length : 0; np = wp ? r.pages.filter(p => S.has(p.app_id || '')).length : 0}
  const pids = new Set(t === 'pages' ? [...S] : r.pages.filter(p => t === 'tokens' ? S.has(p.account_id) : S.has(p.app_id || '')).map(p => p.id));
  const posts = wp || t === 'pages' ? r.pages.filter(p => pids.has(p.id)).reduce((a, p) => a + p.n_posts, 0) : 0;
  $('dt-sum').innerHTML = `Sẽ xoá vĩnh viễn khỏi SuperPage Pro:<ul style="margin:6px 0 8px;padding-left:18px">
    ${t === 'apps' ? `<li><b>${L.length}</b> ứng dụng: ${L.slice(0, 6).map(x => esc(x.name || x.id)).join(', ')}${L.length > 6 ? '…' : ''} (kể cả App ID/Secret trong Cài đặt nếu trùng)</li>` : ''}
    ${nt ? `<li><b>${nt}</b> token tài khoản${t === 'tokens' ? ': ' + L.slice(0, 6).map(x => esc(x.name || x.uid)).join(', ') + (L.length > 6 ? '…' : '') : ''}</li>` : ''}
    ${np ? `<li><b>${np}</b> Page${t === 'pages' ? ': ' + L.slice(0, 6).map(x => esc(x.name)).join(', ') + (L.length > 6 ? '…' : '') : ''} và <b>${n0(posts)}</b> bài (đã lên lịch + lịch sử), số liệu đo lường, Reels, hồ sơ, ảnh AI gắn với Page</li>` : ''}
    ${$('dt-bak').checked ? '<li>Toàn bộ <b>bản sao lưu cũ</b> trong data\\backups</li>' : ''}</ul>
    <div style="color:var(--warn)">Không thể hoàn tác${$('dt-bak').checked ? '' : ' (trừ khi khôi phục từ bản sao lưu cũ)'}. Không ảnh hưởng gì tới Page / App thật trên Facebook.</div>`;
  $('dt-confirm').value = ''; $('dt-modal').style.display = 'flex'; setTimeout(() => $('dt-confirm').focus(), 50);
}
async function dtGo(b) {
  if ($('dt-confirm').value.trim().toUpperCase() !== 'XOA') return toast('Gõ XOA để xác nhận', 1);
  const t = PRO.dt.tab, d = {what: t, ids: [...PRO.dt.sel], wipe_backups: $('dt-bak').checked,
    with_pages: $('dt-wp') ? $('dt-wp').checked : true, with_tokens: $('dt-wt') ? $('dt-wt').checked : true};
  await busy(b, async () => {const r = await post('/api/data/purge', d); $('dt-modal').style.display = 'none'; toast(r.msg || 'Đã xoá sạch'); $('dt-bak').checked = false; await load(); dtLoad()});
}

/* ================= CẬP NHẬT ================= */
function upShow(s) {
  PRO.up.st = s; const lt = s.latest || {}, av = s.available;
  $('tb-upd').style.display = av ? '' : 'none'; $('updbadge').style.display = av ? '' : 'none';
  if (av) $('tb-upd').firstElementChild.textContent = `⬆️ Có bản ${lt.version}`;
  if (!$('up-cur')) return;
  $('up-cur').textContent = s.current; $('up-repo').textContent = s.repo; $('up-auto').checked = s.auto;
  $('up-latest').innerHTML = lt.version ? `<b>${esc(lt.version)}</b> ${av ? '<span class="tag active">Mới</span>' : '<span class="tag done">Đang dùng bản mới nhất</span>'}${lt.published ? ` <span class="small mut">· ${new Date(lt.published).toLocaleDateString('vi-VN')}</span>` : ''}` : '–';
  $('up-checked').textContent = s.checked ? dmhm(s.checked) : 'chưa kiểm tra';
  $('up-notes').textContent = lt.notes || (lt.version ? '(Bản phát hành không có ghi chú)' : '–');
  const p = s.progress || {}; $('up-go').style.display = av ? '' : 'none';
  $('up-go').textContent = p.state === 'ready' ? '🚀 Cài đặt & khởi động lại' : p.state === 'downloading' ? '⏳ Đang tải…' : '⬆️ Tải & cài bản mới';
  $('up-go').disabled = p.state === 'downloading';
  $('up-prog').style.display = p.state && p.state !== 'idle' ? '' : 'none';
  const pct = p.total ? Math.round(p.done * 100 / p.total) : p.state === 'ready' ? 100 : 0;
  $('up-bar').style.width = pct + '%';
  $('up-pct').innerHTML = p.state === 'error' ? `<span style="color:var(--bad)">❌ ${esc(p.error)}</span>` : p.state === 'ready' ? '✅ Đã tải & kiểm tra SHA-256 xong' : `${pct}% · ${(p.done / 1048576).toFixed(1)} / ${(p.total / 1048576).toFixed(1)} MB`;
  if (av && !s.frozen) $('up-pct').innerHTML += ' <span class="small mut">(đang chạy từ mã nguồn – chỉ bản cài đặt .exe mới tự cài được)</span>';
}
async function upPoll(first) {try {upShow(await get('/api/update/state'))} catch (e) {}}
async function upLoad() {clearTimeout(PRO.up.timer); const s = await get('/api/update/state'); upShow(s);
  if (s.progress && s.progress.state === 'downloading') PRO.up.timer = setTimeout(upLoad, 1000)}
async function upCheck(b) {await busy(b, async () => {const s = await post('/api/update/check'); upShow(s); toast(s.available ? `Có bản mới ${s.latest.version}` : 'Bạn đang dùng bản mới nhất')})}
async function upGo(b) {
  const s = PRO.up.st || {};
  if (s.progress && s.progress.state === 'ready') {
    let r = await post('/api/update/install', {});
    if (r.need_confirm) {if (!confirm(r.msg)) return; r = await post('/api/update/install', {confirm: true})}
    toast('Đang cài bản mới – SuperPage Pro sẽ tự đóng và mở lại sau ít giây…'); return;
  }
  if (!s.latest || !s.latest.sha256) return toast('Bản phát hành thiếu file SHA256SUMS.txt – vì an toàn tool không tải. Hãy tải thủ công trên GitHub.', 1);
  await post('/api/update/download'); toast('Đang tải bản cập nhật…'); upLoad();
}
