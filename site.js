// 縣市設定：/api/public/site-config.js 先載入 window.SITE（承辦機關、聯絡資訊等），
// 這裡把頁面上標記 data-site 的文字換成該縣市的內容；HTML 內原本的文字是基隆市的備援值。
//   data-site="agency"                    → 元素文字
//   data-site-attr="placeholder:address_example" → 屬性（多個以 ; 分隔）
//   data-site-tel                          → href="tel:…"

// 字級切換（CR-07）：放在 <span data-font-size></span>，前後台共用並記住選擇。
// 頁面字級皆以 rem 設定，調整 <html> 字級即可整頁縮放；本檔於 <head> 同步載入，不會閃動。
(function () {
  const KEY = 'drv_font_size';
  const SIZES = { small: ['小', '90%'], medium: ['中', '100%'], large: ['大', '130%'] };
  let current = 'medium';
  try { if (Object.hasOwn(SIZES, localStorage.getItem(KEY))) current = localStorage.getItem(KEY); } catch { /* 無法存取時用預設 */ }

  function apply() {
    document.documentElement.style.fontSize = SIZES[current][1];
    document.querySelectorAll('[data-font-size] button').forEach((b) => {
      b.setAttribute('aria-pressed', String(b.dataset.size === current));
    });
  }
  apply();

  function render() {
    const style = document.createElement('style');
    style.textContent = `
      [data-font-size] { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
      [data-font-size] button { font: inherit; line-height: 1; color: inherit; min-width: 2.25em; padding: 6px 8px; margin: 0; cursor: pointer;
        background: #fff; border: 1px solid currentColor; border-radius: 6px; }
      [data-font-size] button[aria-pressed="true"] { background: #1a1a1a; border-color: #1a1a1a; color: #fff; font-weight: 700; }`;
    document.head.append(style);
    document.querySelectorAll('[data-font-size]').forEach((el) => {
      el.setAttribute('role', 'group');
      el.setAttribute('aria-label', '字級大小');
      el.innerHTML = '<span aria-hidden="true">字級</span>' + Object.entries(SIZES)
        .map(([k, [label]]) => `<button type="button" data-size="${k}" aria-label="字級${label}">${label}</button>`).join('');
      el.addEventListener('click', (e) => {
        const b = e.target.closest('button[data-size]');
        if (!b) return;
        current = b.dataset.size;
        try { localStorage.setItem(KEY, current); } catch { /* 無法儲存時僅本頁有效 */ }
        apply();
      });
    });
    apply();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', render);
  else render();
})();

// 出生年月日以民國年輸入（CR-06），系統內部仍以西元 YYYY-MM-DD 儲存與比對。
// 回傳 { date } 或 { error }；民國年不超過 3 位數，因此 4 位數一律視為西元年，不會混淆。
window.parseBirthDate = function (year, month, day) {
  const [y, m, d] = [year, month, day].map((v) => String(v).trim()
    .replace(/[０-９]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xFEE0)));
  if (!y || !m || !d) return { error: '請完整填寫出生年月日。' };
  if (!/^\d{1,4}$/.test(y) || !/^\d{1,2}$/.test(m) || !/^\d{1,2}$/.test(d)) return { error: '出生年月日請填數字，年份請填民國年（例：79）。' };
  const ad = y.length === 4 ? Number(y) : Number(y) + 1911;
  const dt = new Date(ad, Number(m) - 1, Number(d));
  if (ad < 1912 || dt.getFullYear() !== ad || dt.getMonth() !== Number(m) - 1 || dt.getDate() !== Number(d) || dt > new Date()) {
    return { error: '出生年月日不正確，請確認民國年、月、日。' };
  }
  return { date: `${ad}-${m.padStart(2, '0')}-${d.padStart(2, '0')}` };
};
// 1990-05-12 → 民國 79 年 5 月 12 日
window.rocDate = function (iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
  return m && m[1] > 1911 ? `民國 ${m[1] - 1911} 年 ${Number(m[2])} 月 ${Number(m[3])} 日` : (iso || '');
};

// 梯次的報名狀態，介紹頁（/）與報名系統首頁（/portal）共用；判斷與 /register、API 一致：
// open 開放中、waitlist 已額滿但可登記候補（須設有截止日）、upcoming 尚未開放、ended 已截止、full、closed
window.taipeiToday = () => new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Taipei' });
window.regState = function (b) {
  const today = window.taipeiToday();
  const rs = String(b.register_start || '').slice(0, 10), re = String(b.register_end || '').slice(0, 10);
  if (b.status === 'full') return re && today <= re && (!rs || today >= rs) ? 'waitlist' : 'full';
  if (b.status !== 'open') return b.status;
  if (rs && today < rs) return 'upcoming';
  if (re && today > re) return 'ended';
  return 'open';
};

(function () {
  const DEFAULT_SITE_NAME = '基隆市防災士培訓報名系統';
  const s = window.SITE || null;

  // 頁面腳本組字串時使用，例：site('agency', '基隆市政府消防局')
  window.site = (key, fallback) => (s && s[key]) || fallback || '';
  window.siteName = () => window.site('site_name', DEFAULT_SITE_NAME);

  if (!s) return;
  document.title = document.title.replace(DEFAULT_SITE_NAME, s.site_name);

  function fill() {
    document.querySelectorAll('[data-site]').forEach((el) => {
      const v = s[el.dataset.site];
      if (v) el.textContent = v;
    });
    document.querySelectorAll('[data-site-attr]').forEach((el) => {
      el.dataset.siteAttr.split(';').forEach((pair) => {
        const [attr, key] = pair.split(':').map((x) => x.trim());
        if (attr && s[key]) el.setAttribute(attr, s[key]);
      });
    });
    document.querySelectorAll('[data-site-tel]').forEach((el) => {
      if (s.tel_uri) el.setAttribute('href', `tel:${s.tel_uri}`);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fill);
  else fill();
})();
